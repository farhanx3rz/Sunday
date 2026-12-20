import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { ApiError, apiClient } from '../api/apiClient'
import { EventStreamClient } from '../api/events'
import { useSession } from '../api/session'
import { syncWidgetState } from '../lib/nativeBridge'
import type { HoloActivityEvent } from '../components/holocore/HoloCoreController'
import {
  isPastLogTask,
  isPriorSessionTask,
  type CapabilitySummary,
  type DeviceCapabilityStatus,
  type Mode,
  type PairedDevice,
  type ProposalApproval,
  type SystemStatus,
  type Task,
  type WsEventEntry,
} from '../api/types'

export interface CommandActivityItem {
  id: string
  label: string
  stage?: string
  timestamp: string
}

export interface SundayStoreState {
  tasks: Task[]
  systemStatus: SystemStatus | null
  devices: PairedDevice[]
  systemCapabilities: DeviceCapabilityStatus[]
  capabilitySummary: CapabilitySummary | null
  pendingApprovals: ProposalApproval[]
  recentEvents: WsEventEntry[]
  currentOperation: string | null
  currentStage: string | null
  recentOperations: CommandActivityItem[]
  listening: boolean
  speaking: boolean
  thinking: boolean
  audioLevel: number
  coreEvent: HoloActivityEvent | null
  loading: boolean
  refreshingDevices: boolean
  lastDevicesRefreshedAt: string | null
  devicesError: string | null
  lastSyncedAt: string | null
  pendingOfflineMode: Mode | null
  reconcile: () => Promise<void>
  refreshDevices: () => Promise<void>
  patchSystemStatus: (patch: Partial<SystemStatus>) => void
  queueOfflineMode: (mode: Mode | null) => void
  pushActivity: (label: string, stage?: string) => void
  setVoiceState: (patch: { listening?: boolean; speaking?: boolean; thinking?: boolean; audioLevel?: number }) => void
  emitCoreSignal: (ev: HoloActivityEvent) => void
}

const SundayStoreContext = createContext<SundayStoreState | null>(null)

function describeWsEvent(ev: WsEventEntry): { label: string; stage?: string } | null {
  const p = ev.payload || {}
  if (ev.type === 'task.progress') {
    const tool = typeof p.tool_id === 'string' ? p.tool_id : ''
    const summary =
      typeof p.summary === 'string' && p.summary
        ? p.summary
        : typeof p.action_summary === 'string' && p.action_summary
          ? p.action_summary
          : typeof p.message === 'string' && p.message
            ? p.message
            : typeof p.reason === 'string' && p.reason
              ? p.reason
              : ''
    const stage = typeof p.stage === 'string' ? p.stage.toUpperCase() : 'ACT'
    if (tool && summary) return { label: `${tool}: ${summary}`, stage }
    if (tool) return { label: `Executing ${tool}`, stage }
    if (summary) return { label: summary, stage }
    return { label: 'Executing operation', stage }
  }
  if (ev.type === 'task.started') return { label: 'Executing task on Core', stage: 'ACT' }
  if (ev.type === 'task.planned') return { label: 'Planning execution steps', stage: 'PLAN' }
  if (ev.type === 'task.created' || ev.type === 'task.queued') return { label: 'Analyzing your request', stage: 'PLAN' }
  if (ev.type === 'task.verifying') return { label: 'Verifying outcome', stage: 'VERIFY' }
  if (ev.type === 'task.approval_requested') return { label: 'Waiting for approval', stage: 'APPROVAL' }
  if (ev.type === 'task.completed') return { label: 'Completed operation', stage: 'DONE' }
  if (ev.type === 'task.failed') return { label: 'Operation reported an error', stage: 'ERROR' }
  if (ev.type === 'task.past_logs_cleared' || ev.type === 'task.deleted') return null
  if (ev.type === 'conversation.turn') {
    const phase = String(p.phase || '')
    if (phase === 'started') return { label: 'Generating response', stage: 'THINK' }
    if (phase === 'completed') return { label: 'Response delivered', stage: 'DONE' }
  }
  return null
}

export const SundayStoreProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { authenticated, setConnectionState, logout } = useSession()
  const [tasks, setTasks] = useState<Task[]>([])
  const [systemStatus, setSystemStatus] = useState<SystemStatus | null>(null)
  const [devices, setDevices] = useState<PairedDevice[]>([])
  const [systemCapabilities, setSystemCapabilities] = useState<DeviceCapabilityStatus[]>([])
  const [capabilitySummary, setCapabilitySummary] = useState<CapabilitySummary | null>(null)
  const [refreshingDevices, setRefreshingDevices] = useState(false)
  const [lastDevicesRefreshedAt, setLastDevicesRefreshedAt] = useState<string | null>(null)
  const [devicesError, setDevicesError] = useState<string | null>(null)
  const [pendingApprovals, setPendingApprovals] = useState<ProposalApproval[]>([])
  const [recentEvents, setRecentEvents] = useState<WsEventEntry[]>([])
  const [currentOperation, setCurrentOperation] = useState<string | null>(null)
  const [currentStage, setCurrentStage] = useState<string | null>(null)
  const [recentOperations, setRecentOperations] = useState<CommandActivityItem[]>([])
  const [listening, setListening] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [thinking, setThinking] = useState(false)
  const [audioLevel, setAudioLevel] = useState(0)
  const [coreEvent, setCoreEvent] = useState<HoloActivityEvent | null>(null)
  const [loading, setLoading] = useState<boolean>(false)
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null)
  const reconcileTimerRef = useRef<number | null>(null)
  const clearOpTimerRef = useRef<number | null>(null)
  const eventCounterRef = useRef(0)
  const [pendingOfflineMode, setPendingOfflineMode] = useState<Mode | null>(() => {
    try {
      const stored = window.sessionStorage.getItem('sunday_mobile_pending_mode')
      return stored === 'local' || stored === 'online' || stored === 'auto' ? stored : null
    } catch {
      return null
    }
  })
  const pendingModeRef = useRef<Mode | null>(pendingOfflineMode)

  const queueOfflineMode = useCallback((mode: Mode | null) => {
    pendingModeRef.current = mode
    setPendingOfflineMode(mode)
    try {
      if (mode) {
        window.sessionStorage.setItem('sunday_mobile_pending_mode', mode)
      } else {
        window.sessionStorage.removeItem('sunday_mobile_pending_mode')
      }
    } catch {
      // ignore storage failure
    }
  }, [])

  const emitCoreSignal = useCallback((ev: HoloActivityEvent) => {
    eventCounterRef.current += 1
    setCoreEvent({ ...ev, id: eventCounterRef.current })
  }, [])

  const pushActivity = useCallback((label: string, stage?: string) => {
    const item: CommandActivityItem = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      label,
      stage,
      timestamp: new Date().toISOString(),
    }
    setCurrentOperation(label)
    setCurrentStage(stage ?? null)
    setRecentOperations((prev) => [item, ...prev.filter((p) => p.label !== label)].slice(0, 4))

    if (clearOpTimerRef.current !== null) {
      window.clearTimeout(clearOpTimerRef.current)
      clearOpTimerRef.current = null
    }
    if (stage === 'DONE' || stage === 'ERROR') {
      clearOpTimerRef.current = window.setTimeout(() => {
        setCurrentOperation(null)
        setCurrentStage(null)
      }, 2800)
    }
  }, [])

  const setVoiceState = useCallback(
    (patch: { listening?: boolean; speaking?: boolean; thinking?: boolean; audioLevel?: number }) => {
      if (patch.listening !== undefined) setListening(patch.listening)
      if (patch.speaking !== undefined) setSpeaking(patch.speaking)
      if (patch.thinking !== undefined) setThinking(patch.thinking)
      if (patch.audioLevel !== undefined) setAudioLevel(patch.audioLevel)
      if (patch.speaking === true || (patch.listening && (patch.audioLevel ?? 0) > 0.22)) {
        emitCoreSignal({ type: 'conversation.stream', phase: 'speaking' })
      }
    },
    [emitCoreSignal],
  )

  const reconcile = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    try {
      if (pendingModeRef.current) {
        const queuedMode = pendingModeRef.current
        try {
          await apiClient.putJson('/system/modes', { mode: queuedMode }, { timeoutMs: 5000 })
          queueOfflineMode(null)
        } catch (modeErr) {
          if (modeErr instanceof ApiError) {
            queueOfflineMode(null)
          }
        }
      }

      const [statusRes, tasksRes, devicesRes] = await Promise.all([
        apiClient.getJson<SystemStatus>('/system/status', { timeoutMs: 5000 }),
        apiClient.getJson<{ tasks: Task[] }>('/tasks', { timeoutMs: 5000 }),
        apiClient
          .getJson<{
            devices: PairedDevice[]
            system_capabilities?: DeviceCapabilityStatus[]
            capability_summary?: CapabilitySummary
          }>('/devices', { timeoutMs: 5000 })
          .catch(() => ({ devices: [] })),
      ])

      const taskList = tasksRes.tasks ?? []
      setSystemStatus(
        pendingModeRef.current
          ? { ...statusRes, mode: pendingModeRef.current }
          : statusRes,
      )
      setTasks(taskList)
      setDevices(devicesRes.devices ?? [])
      if ('system_capabilities' in devicesRes && Array.isArray(devicesRes.system_capabilities)) {
        setSystemCapabilities(devicesRes.system_capabilities)
      }
      if ('capability_summary' in devicesRes && devicesRes.capability_summary) {
        setCapabilitySummary(devicesRes.capability_summary)
      }

      const waitingTasks = taskList.filter(
        (t) => !isPriorSessionTask(t) && t.status.toLowerCase() === 'waiting_approval',
      )
      if (waitingTasks.length > 0) {
        const approvalResponses = await Promise.all(
          waitingTasks.map((t) =>
            apiClient
              .getJson<{ approvals: ProposalApproval[] }>(`/tasks/${t.id}/approvals`, {
                timeoutMs: 5000,
              })
              .catch(() => ({ approvals: [] })),
          ),
        )
        const allPending = approvalResponses
          .flatMap((r) => r.approvals ?? [])
          .filter((a) => a.status === 'pending')
        setPendingApprovals(allPending)
      } else {
        setPendingApprovals([])
      }

      setLastSyncedAt(new Date().toISOString())
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        setConnectionState('disconnected')
      }
    } finally {
      setLoading(false)
    }
  }, [authenticated, queueOfflineMode, setConnectionState])

  const refreshDevices = useCallback(async () => {
    if (!authenticated) return
    setRefreshingDevices(true)
    setDevicesError(null)
    try {
      type DevicesPayload = {
        devices: PairedDevice[]
        system_capabilities?: DeviceCapabilityStatus[]
        capability_summary?: CapabilitySummary
        refreshed_at?: string
      }
      let devRes: DevicesPayload
      try {
        devRes = await apiClient.postJson<DevicesPayload>('/devices/refresh', {}, { timeoutMs: 6000 })
        if (!Array.isArray(devRes?.devices)) {
          devRes = await apiClient.getJson<DevicesPayload>('/devices', { timeoutMs: 5000 })
        }
      } catch (err) {
        if (err instanceof ApiError && (err.status === 404 || err.status === 405)) {
          devRes = await apiClient.getJson<DevicesPayload>('/devices', { timeoutMs: 5000 })
        } else {
          throw err
        }
      }
      const statusRes = await apiClient
        .getJson<SystemStatus>('/system/status', { timeoutMs: 5000 })
        .catch(() => null)
      if (statusRes) {
        setSystemStatus(pendingModeRef.current ? { ...statusRes, mode: pendingModeRef.current } : statusRes)
      }
      setDevices(devRes.devices ?? [])
      if (Array.isArray(devRes.system_capabilities)) {
        setSystemCapabilities(devRes.system_capabilities)
      }
      if (devRes.capability_summary) {
        setCapabilitySummary(devRes.capability_summary)
      }
      setLastDevicesRefreshedAt(devRes.refreshed_at || new Date().toISOString())
    } catch (err) {
      setDevicesError(err instanceof Error ? err.message : 'Failed to refresh devices.')
    } finally {
      setRefreshingDevices(false)
    }
  }, [authenticated])

  const patchSystemStatus = useCallback((patch: Partial<SystemStatus>) => {
    setSystemStatus((prev) =>
      prev
        ? { ...prev, ...patch }
        : ({
            mode: 'local',
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            ...patch,
          } as SystemStatus),
    )
  }, [])

  const scheduleReconcile = useCallback(() => {
    if (reconcileTimerRef.current !== null) {
      window.clearTimeout(reconcileTimerRef.current)
    }
    reconcileTimerRef.current = window.setTimeout(() => {
      reconcileTimerRef.current = null
      void reconcile()
    }, 300)
  }, [reconcile])

  useEffect(() => {
    if (!authenticated) {
      setTasks([])
      setSystemStatus(null)
      setDevices([])
      setSystemCapabilities([])
      setCapabilitySummary(null)
      setDevicesError(null)
      setLastDevicesRefreshedAt(null)
      setPendingApprovals([])
      setRecentEvents([])
      setCurrentOperation(null)
      setCurrentStage(null)
      setRecentOperations([])
      return
    }

    const client = new EventStreamClient({
      onEvent: (ev) => {
        setRecentEvents((prev) => [ev, ...prev].slice(0, 50))
        const desc = describeWsEvent(ev)
        if (desc) {
          pushActivity(desc.label, desc.stage)
        }
        if (ev.type === 'task.past_logs_cleared') {
          const deletedIds = new Set<string>(
            Array.isArray(ev.payload?.deleted_ids) ? ev.payload.deleted_ids.map(String) : [],
          )
          setTasks((prev) =>
            prev.filter((t) => (deletedIds.size > 0 ? !deletedIds.has(t.id) : !isPastLogTask(t))),
          )
          setPendingApprovals((prev) =>
            deletedIds.size > 0 ? prev.filter((a) => !deletedIds.has(a.task_id)) : [],
          )
        } else if (ev.type === 'task.deleted' && ev.task_id) {
          const delId = String(ev.task_id)
          setTasks((prev) => prev.filter((t) => t.id !== delId))
          setPendingApprovals((prev) => prev.filter((a) => a.task_id !== delId))
        }
        if (ev.type.startsWith('task.')) {
          emitCoreSignal({ type: 'task.event', eventType: ev.type })
        } else if (ev.type === 'conversation.turn') {
          const ph = ev.payload?.phase === 'completed' ? 'done' : 'start'
          setThinking(ph === 'start')
          emitCoreSignal({ type: 'conversation.stream', phase: ph })
        } else if (ev.type === 'system.mode_changed') {
          emitCoreSignal({ type: 'subsystem.pulse', sector: 'mode' })
        } else if (ev.type === 'system.offline_lock_changed') {
          emitCoreSignal({ type: 'subsystem.pulse', sector: 'security' })
        }
        scheduleReconcile()
      },
      onReconnect: () => {
        void reconcile()
      },
      onStateChange: (st) => {
        setConnectionState(st)
      },
      onUnauthorized: () => {
        void logout()
      },
    })

    client.start()
    void reconcile()

    let lastResumeAt = 0
    const handleResume = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      const now = Date.now()
      if (now - lastResumeAt < 1500) return
      lastResumeAt = now
      client.stop()
      client.start()
      void reconcile()
    }

    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleResume)
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('focus', handleResume)
      window.addEventListener('online', handleResume)
    }

    return () => {
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleResume)
      }
      if (typeof window !== 'undefined') {
        window.removeEventListener('focus', handleResume)
        window.removeEventListener('online', handleResume)
      }
      if (reconcileTimerRef.current !== null) {
        window.clearTimeout(reconcileTimerRef.current)
        reconcileTimerRef.current = null
      }
      if (clearOpTimerRef.current !== null) {
        window.clearTimeout(clearOpTimerRef.current)
        clearOpTimerRef.current = null
      }
      client.stop()
    }
  }, [authenticated, reconcile, scheduleReconcile, setConnectionState, logout, pushActivity, emitCoreSignal])

  useEffect(() => {
    if (!systemStatus) return
    syncWidgetState({
      mode: systemStatus.mode || 'local',
      offlineLock: systemStatus.offline_lock || 'unlocked',
      activeProvider: systemStatus.active_provider || (systemStatus.mode === 'local' ? 'ollama' : 'cloud'),
      pendingApprovals: pendingApprovals.length,
    })
  }, [systemStatus, pendingApprovals.length])

  return (
    <SundayStoreContext.Provider
      value={{
        tasks,
        systemStatus,
        devices,
        systemCapabilities,
        capabilitySummary,
        pendingApprovals,
        recentEvents,
        currentOperation,
        currentStage,
        recentOperations,
        listening,
        speaking,
        thinking,
        audioLevel,
        coreEvent,
        loading,
        refreshingDevices,
        lastDevicesRefreshedAt,
        devicesError,
        lastSyncedAt,
        pendingOfflineMode,
        reconcile,
        refreshDevices,
        patchSystemStatus,
        queueOfflineMode,
        pushActivity,
        setVoiceState,
        emitCoreSignal,
      }}
    >
      {children}
    </SundayStoreContext.Provider>
  )
}

export function useSundayStore(): SundayStoreState {
  const ctx = useContext(SundayStoreContext)
  if (!ctx) {
    throw new Error('useSundayStore must be used inside SundayStoreProvider')
  }
  return ctx
}
