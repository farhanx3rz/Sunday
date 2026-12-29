import { startTransition, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { emit, listen } from '@tauri-apps/api/event'
import {
  Bell,
  Command,
  Cpu,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Monitor,
  Radio,
  Search,
  Share2,
  ShieldCheck,
  X,
} from 'lucide-react'
import { AuthPage } from './AuthPage'
import { WakeWordOrb } from './components/WakeWordOrb'
import { Sidebar, SundayBrandMark } from './components/Sidebar'
import { CommandPalette } from './components/CommandPalette'
import { NeuralBrainVisualizer } from './components/NeuralBrainVisualizer'
import { NeuralBrainVisualizerV2 } from './components/NeuralBrainVisualizerV2'
import { isAbliteratedModel, type HoloActivityEvent, type IntelligenceMode } from './components/holocore/HoloCoreController'
import { TasksWorkspace } from './components/TasksWorkspace'
import { ConversationPanel, type ConversationAttachment, type ConversationTurn, type LiveExecutionStep } from './components/ConversationPanel'
import { takeSpeechChunk } from './voiceChunking'
import { MemoryGraphPanel } from './components/MemoryGraphPanel'
import { ModelsRoutingPanel } from './components/ModelsRoutingPanel'
import { OnlineProviderModal } from './components/OnlineProviderModal'
import { OrbSettingsPanel } from './components/OrbSettingsPanel'
import { SystemSecurityPanel } from './components/SystemSecurityPanel'
import { RemoteStreamPanel } from './components/RemoteStreamPanel'
import { cn } from './lib/utils'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from './components/ui/alert-dialog'
import { Button } from './components/ui/button'
import { Kbd } from './components/ui/kbd'
import { Popover, PopoverContent, PopoverTrigger } from './components/ui/popover'
import {
  clearToken,
  getBackendUrl,
  getStoredToken,
  getUserDisplayName,
  isTauriEnvironment,
} from './credentialService'
import { apiClient, setApiBaseUrl, setUnauthorizedHandler } from './services/apiClient'
import {
  isPastLogTask,
  isPriorSessionTask,
  parseUtcDate,
  type AuthStatus,
  AutonomyMode,
  CatalogModel,
  Mode,
  CapabilitySummary,
  DeviceCapabilityStatus,
  ModelHealthResponse,
  ModelRoutingInfo,
  NavSection,
  OfflineLock,
  OfflineLockSecurityStatus,
  PairedDevice,
  PairingChallengeResponse,
  ProposalApproval,
  ProviderConfigStatus,
  ProviderDetail,
  RotatedDeviceCredential,
  RoutingHistoryEntry,
  RoutingPreferences,
  SystemStatus,
  Task,
  TaskType,
  VisualizerState,
  WsEventEntry,
} from './types'

async function fetchStatusData(token: string | null, backendUrl: string): Promise<SystemStatus> {
  if (isTauriEnvironment()) {
    try {
      return await invoke<SystemStatus>('get_system_status')
    } catch {}
  }
  const res = await apiClient.request('/system/status', { baseUrl: backendUrl, token })
  if (!res.ok) throw new Error(`Status ${res.status}`)
  return await res.json()
}

async function fetchTasksData(token: string | null, backendUrl: string): Promise<Task[]> {
  if (isTauriEnvironment()) {
    try {
      const res = await invoke<{ tasks: Task[] }>('list_tasks')
      return res.tasks || []
    } catch {}
  }
  const res = await apiClient.request('/tasks', { baseUrl: backendUrl, token })
  if (!res.ok) return []
  const data = await res.json()
  return Array.isArray(data) ? data : (data.tasks || [])
}

async function createTaskData(
  request: string,
  taskType: TaskType,
  token: string | null,
  backendUrl: string,
): Promise<Task> {
  if (isTauriEnvironment()) {
    try {
      return await invoke<Task>('create_task', { user_request: request, task_type: taskType })
    } catch {}
  }
  const res = await apiClient.request('/tasks', {
    baseUrl: backendUrl,
    token,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_request: request, task_type: taskType, auto_execute: true }),
  })
  if (!res.ok) {
    const errText = await res.text().catch(() => '')
    throw new Error(errText || `Failed to create task (${res.status})`)
  }
  return await res.json()
}

function isLoopbackBackend(backendUrl: string): boolean {
  try {
    return ['127.0.0.1', 'localhost', '::1'].includes(new URL(backendUrl).hostname)
  } catch {
    return false
  }
}

async function cancelTaskData(taskId: string, token: string | null, backendUrl: string): Promise<void> {
  if (isTauriEnvironment()) {
    try {
      await invoke('cancel_task', { task_id: taskId })
      return
    } catch {}
  }
  const res = await apiClient.request(`/tasks/${taskId}/cancel`, {
    baseUrl: backendUrl,
    token,
    method: 'POST',
  })
  if (!res.ok) {
    const errData = await res.json().catch(() => null)
    throw new Error(errData?.error || errData?.detail || `Failed to cancel task (${res.status})`)
  }
}

const CLOUD_BACKEND_URL = ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_CLOUD_BACKEND_URL || '').trim()
const LOCAL_BACKEND_URL = 'http://127.0.0.1:8000'

export function App() {
  const [connected, setConnected] = useState(false)
  const [authenticated, setAuthenticated] = useState(false)
  const [authStatus, setAuthStatus] = useState<AuthStatus>({
    hasToken: false,
    backendUrl: LOCAL_BACKEND_URL,
  })
  const [showAuthPage, setShowAuthPage] = useState(false)
  const [bootingBackend, setBootingBackend] = useState(() => isTauriEnvironment())
  const [backendOnline, setBackendOnline] = useState<boolean | null>(null)

  // Core System & Task State
  const [status, setStatus] = useState<SystemStatus | null>(null)
  const [modes, setModes] = useState<{ mode: Mode; offline_lock: OfflineLock; autonomy_mode?: AutonomyMode } | null>(null)
  const [tasks, setTasks] = useState<Task[]>([])
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null)
  const [newTask, setNewTask] = useState('')
  const [taskType, setTaskType] = useState<TaskType>('query')
  const [lastError, setLastError] = useState<string | null>(null)

  // Visualizer & UI State
  const [wsVisualizerOverride, setWsVisualizerOverride] = useState<VisualizerState | null>(null)
  const [coreEvent, setCoreEvent] = useState<HoloActivityEvent | null>(null)
  const [activeSection, setActiveSection] = useState<NavSection>('dashboard')
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [eventsOpen, setEventsOpen] = useState(false)
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false)
  const [visualizerVersion, setVisualizerVersion] = useState<'v1' | 'v2'>(() => {
    try {
      const saved = window.localStorage.getItem('sunday:visualizer-version')
      return saved === 'v1' ? 'v1' : 'v2'
    } catch {
      return 'v2'
    }
  })
  const [showUnlockModal, setShowUnlockModal] = useState(false)
  const [wsEvents, setWsEvents] = useState<WsEventEntry[]>([])

  // Models, Routing & Security Telemetry
  const [modelInfo, setModelInfo] = useState<ModelRoutingInfo | null>(null)
  const [previewResult, setPreviewResult] = useState<ModelRoutingInfo | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [providers, setProviders] = useState<ProviderDetail[]>([])
  const [catalogModels, setCatalogModels] = useState<CatalogModel[]>([])
  const [modelHealth, setModelHealth] = useState<ModelHealthResponse | null>(null)
  const [healthRefreshing, setHealthRefreshing] = useState(false)
  const [routingHistory, setRoutingHistory] = useState<RoutingHistoryEntry[]>([])
  const [routingPrefs, setRoutingPrefs] = useState<RoutingPreferences>({
    prefer_local: true,
    allow_cloud_fallback: false,
  })
  const [securityStatus, setSecurityStatus] = useState<OfflineLockSecurityStatus | null>(null)
  const [pairedDevices, setPairedDevices] = useState<PairedDevice[]>([])
  const [systemCapabilities, setSystemCapabilities] = useState<DeviceCapabilityStatus[]>([])
  const [capabilitySummary, setCapabilitySummary] = useState<CapabilitySummary | null>(null)
  const [refreshingSecurity, setRefreshingSecurity] = useState(false)
  const [lastDevicesRefreshedAt, setLastDevicesRefreshedAt] = useState<string | null>(null)
  const [devicesError, setDevicesError] = useState<string | null>(null)
  const [activePairingChallenge, setActivePairingChallenge] = useState<PairingChallengeResponse | null>(null)
  const [rotatedCredential, setRotatedCredential] = useState<RotatedDeviceCredential | null>(null)
  const [voiceAvailable, setVoiceAvailable] = useState(false)
  const [ttsAvailable, setTtsAvailable] = useState(false)
  const [conversation, setConversation] = useState<ConversationTurn[]>([])
  const [conversationId, setConversationId] = useState<string | null>(null)
  const conversationIdRef = useRef<string | null>(null)
  conversationIdRef.current = conversationId
  const [conversationStreaming, setConversationStreaming] = useState(false)
  const [assistantSpeaking, setAssistantSpeaking] = useState(false)
  const [conversationModel, setConversationModel] = useState('auto')
  const [providerConfig, setProviderConfig] = useState<ProviderConfigStatus | null>(null)
  const [onlineModalOpen, setOnlineModalOpen] = useState(false)
  const [onlineConnecting, setOnlineConnecting] = useState(false)
  const [onlineRemoving, setOnlineRemoving] = useState(false)
  const [onlineModalError, setOnlineModalError] = useState<string | null>(null)
  const [lockPoweringDown, setLockPoweringDown] = useState(false)
  const [taskApprovals, setTaskApprovals] = useState<ProposalApproval[]>([])
  const [busyApprovalId, setBusyApprovalId] = useState<string | null>(null)
  const [memorySyncNonce, setMemorySyncNonce] = useState(0)
  const [alwaysOn, setAlwaysOn] = useState(true)
  const [alwaysOnBusy, setAlwaysOnBusy] = useState(false)
  const [holdToTalk, setHoldToTalk] = useState(false)
  const [holdToTalkBusy, setHoldToTalkBusy] = useState(false)
  const [clearingPastLogs, setClearingPastLogs] = useState(false)

  const wsRef = useRef<WebSocket | null>(null)
  const eventsDrawerRef = useRef<HTMLDivElement>(null)
  const reconnectTimerRef = useRef<number | null>(null)
  const thinkingTimerRef = useRef<number | null>(null)
  const settleTimerRef = useRef<number | null>(null)
  const lockPowerDownTimerRef = useRef<number | null>(null)
  const coreEventSeqRef = useRef(0)
  const lastPresenceEmitRef = useRef(0)
  const lastDeltaEmitRef = useRef(0)
  const commandInputRef = useRef<HTMLInputElement>(null)
  const activitySectionRef = useRef<HTMLElement>(null)
  const mainSectionRef = useRef<HTMLDivElement>(null)
  const authenticatedRef = useRef(authenticated)
  authenticatedRef.current = authenticated
  const connectWsRef = useRef<((token: string, backendUrl: string) => void) | null>(null)
  const localTokenRef = useRef<string | null>(null)
  const conversationAbortRef = useRef<AbortController | null>(null)
  const activeChatTaskIdRef = useRef<string | null>(null)
  // Synthesis stays ordered, but it must not wait for previous playback. That
  // lets the next CPU-generated chunk be decoded and scheduled before the
  // preceding sentence ends.
  const speechSynthesisRef = useRef<Promise<void>>(Promise.resolve())
  const audioContextRef = useRef<AudioContext | null>(null)
  const activeSpeechSourcesRef = useRef<Set<AudioBufferSourceNode>>(new Set())
  const nextSpeechStartRef = useRef(0)
  const conversationRunRef = useRef(0)

  const emitCoreEvent = useCallback((event: HoloActivityEvent) => {
    coreEventSeqRef.current += 1
    setCoreEvent({ ...event, id: coreEventSeqRef.current })
  }, [])

  const notifyUserPresence = useCallback(
    (kind: 'pointer' | 'typing' | 'focus' | 'hover') => {
      const now = performance.now()
      if (now - lastPresenceEmitRef.current < 420) return
      lastPresenceEmitRef.current = now
      emitCoreEvent({ type: 'user.presence', kind })
    },
    [emitCoreEvent],
  )

  useEffect(() => () => {
    for (const source of activeSpeechSourcesRef.current) {
      try { source.stop() } catch {}
    }
    activeSpeechSourcesRef.current.clear()
    void audioContextRef.current?.close()
  }, [])

  const isOnlineIntelligenceActive = Boolean(
    modes?.offline_lock !== 'locked' &&
      providerConfig?.online_ready &&
      (modes?.mode === 'online' ||
        (modes?.mode === 'auto' &&
          (modelInfo?.eligible ? !modelInfo.is_local : !routingPrefs.prefer_local))),
  )

  const isOnlinePoweredDown = Boolean(
    lockPoweringDown ||
      (modes?.offline_lock === 'locked' && (modes?.mode === 'online' || modes?.mode === 'auto')),
  )

  const visualizerIntelligenceMode: 'local' | 'online' =
    isOnlineIntelligenceActive || isOnlinePoweredDown ? 'online' : 'local'

  const coreIntelligenceMode: IntelligenceMode =
    modes?.offline_lock === 'locked'
      ? isOnlinePoweredDown
        ? 'online'
        : 'local'
      : modes?.mode === 'auto'
      ? 'auto'
      : isOnlineIntelligenceActive || isOnlinePoweredDown
      ? 'online'
      : 'local'

  const activeVisualModel = useMemo(() => {
    const activeMode = modes?.mode ?? 'local'
    const convModel = conversationModel !== 'auto' ? conversationModel : null
    if (modes?.offline_lock === 'locked') {
      if (activeMode === 'online') return null
      return (
        convModel ||
        (modelInfo?.eligible && modelInfo.is_local ? modelInfo.model : null) ||
        status?.mode_routing?.local?.model ||
        status?.active_model ||
        null
      )
    }
    if (activeMode === 'local') {
      return (
        convModel ||
        (modelInfo?.eligible && modelInfo.is_local ? modelInfo.model : null) ||
        status?.mode_routing?.local?.model ||
        status?.active_model ||
        null
      )
    }
    if (activeMode === 'online') {
      return (
        convModel ||
        (modelInfo?.eligible && !modelInfo.is_local ? modelInfo.model : null) ||
        status?.mode_routing?.online?.model ||
        status?.active_model ||
        providerConfig?.active_model ||
        null
      )
    }
    return (
      convModel ||
      (modelInfo?.eligible && modelInfo.model ? modelInfo.model : null) ||
      status?.mode_routing?.auto?.model ||
      status?.active_model ||
      (!routingPrefs.prefer_local && providerConfig?.online_ready ? providerConfig?.active_model : null) ||
      null
    )
  }, [
    modes?.mode,
    modes?.offline_lock,
    conversationModel,
    modelInfo,
    status?.mode_routing,
    status?.active_model,
    providerConfig?.online_ready,
    providerConfig?.active_model,
    routingPrefs.prefer_local,
  ])

  const isAbliteratedActive = !isOnlinePoweredDown && isAbliteratedModel(activeVisualModel)

  // Compute honest visualizer state from actual running tasks + active dispatch/WS state
  const effectiveVisualizer: VisualizerState = useMemo(() => {
    if (isOnlinePoweredDown) return 'IDLE'
    if (status && status.tasks.running > 0) return 'EXECUTING'
    if (tasks.some((t) => !isPriorSessionTask(t) && (t.status === 'running' || t.status === 'verifying'))) return 'EXECUTING'
    if (wsVisualizerOverride) return wsVisualizerOverride
    const now = Date.now()
    if (
      tasks.some(
        (t) =>
          !isPriorSessionTask(t) &&
          (t.status === 'planning' ||
            (t.status === 'created' &&
              Number.isFinite(Date.parse(t.created_at)) &&
              now - Date.parse(t.created_at) < 15_000)),
      )
    ) {
      return 'THINKING'
    }
    return 'IDLE'
  }, [isOnlinePoweredDown, status, tasks, wsVisualizerOverride])

  const loadDashboardData = useCallback(
    async (token?: string, url?: string) => {
      const activeToken = token || (await getStoredToken())
      const activeUrl = url || authStatus.backendUrl || (await getBackendUrl())
      if (!activeToken) return
      setApiBaseUrl(activeUrl)

      try {
        const statusData = await fetchStatusData(activeToken, activeUrl)
        setStatus(statusData)
        setModes({
          mode: statusData.mode,
          offline_lock: statusData.offline_lock,
          autonomy_mode: statusData.autonomy_mode ?? 'restricted',
        })
        setConnected(true)
      } catch (err) {
        console.warn('Status fetch error:', err)
      }

      try {
        const tasksData = await fetchTasksData(activeToken, activeUrl)
        setTasks(tasksData)
      } catch (err) {
        console.warn('Tasks fetch error:', err)
      }

      // Preview routing
      try {
        const res = await apiClient.request('/models/routing/preview?prompt=general%20query', {
          baseUrl: activeUrl,
          token: activeToken,
        })
        if (res.ok) {
          const data = await res.json()
          setModelInfo({
            eligible: Boolean(data.eligible),
            provider: data.selected_provider || '',
            model: data.selected_model || '',
            is_local: Boolean(data.is_local),
            reason: data.reason || data.error || '',
            error: data.error,
          })
        }
      } catch {}

      // Routing preferences
      try {
        const res = await apiClient.request('/models/routing/preferences', {
          baseUrl: activeUrl,
          token: activeToken,
        })
        if (res.ok) {
          const data = await res.json()
          setRoutingPrefs({
            prefer_local: Boolean(data.prefer_local),
            prefer_fast: Boolean(data.prefer_fast),
            prefer_cost: Boolean(data.prefer_cost),
            allow_cloud_fallback: Boolean(data.allow_cloud_fallback),
            allow_cloud_for_sensitive: Boolean(data.allow_cloud_for_sensitive),
            preferred_provider: data.preferred_provider ?? null,
            preferred_model: data.preferred_model ?? null,
          })
        }
      } catch {}

      // Discovered models & providers
      try {
        const res = await apiClient.request('/models', { baseUrl: activeUrl, token: activeToken })
        if (res.ok) {
          const data = await res.json()
          setProviders(Array.isArray(data.provider_details) ? data.provider_details : [])
          setCatalogModels(Array.isArray(data.models) ? data.models : [])
        }
      } catch {}

      // Model health
      try {
        const res = await apiClient.request('/models/health', { baseUrl: activeUrl, token: activeToken })
        if (res.ok) {
          setModelHealth(await res.json())
        }
      } catch {}

      // Routing history
      try {
        const res = await apiClient.request('/models/routing/history?limit=25', {
          baseUrl: activeUrl,
          token: activeToken,
        })
        if (res.ok) {
          const data = await res.json()
          setRoutingHistory(Array.isArray(data.history) ? data.history : [])
        }
      } catch {}

      // Offline lock security details
      try {
        const res = await apiClient.request('/security/offline-lock', {
          baseUrl: activeUrl,
          token: activeToken,
        })
        if (res.ok) {
          setSecurityStatus(await res.json())
        }
      } catch {}

      // Paired PC Worker devices & mode-evaluated system capabilities
      try {
        const res = await apiClient.request('/devices', { baseUrl: activeUrl, token: activeToken })
        if (res.ok) {
          const devData = await res.json()
          setPairedDevices(Array.isArray(devData.devices) ? devData.devices : [])
          if (Array.isArray(devData.system_capabilities)) {
            setSystemCapabilities(devData.system_capabilities)
          }
          if (devData.capability_summary) {
            setCapabilitySummary(devData.capability_summary)
          }
          setLastDevicesRefreshedAt(new Date().toISOString())
        }
      } catch {}

      // Voice remains local-only; the UI exposes recording only after the server
      // verifies the fixed Whistle runtime is present.
      try {
        const res = await apiClient.request('/voice/status', { baseUrl: activeUrl, token: activeToken })
        if (res.ok) {
          const voice = await res.json()
          setVoiceAvailable(isLoopbackBackend(activeUrl) && Boolean(voice.stt?.available))
          setTtsAvailable(isLoopbackBackend(activeUrl) && Boolean(voice.tts?.available))
        }
      } catch { setVoiceAvailable(false); setTtsAvailable(false) }

      // Online provider configuration status (masked metadata only; never receives secrets)
      try {
        const res = await apiClient.request('/models/providers/config', {
          baseUrl: activeUrl,
          token: activeToken,
        })
        if (res.ok) {
          setProviderConfig(await res.json())
        }
      } catch {}
    },
    [authStatus.backendUrl],
  )

  const fetchProviderConfig = useCallback(async () => {
    try {
      const res = await apiClient.request('/models/providers/config', { baseUrl: authStatus.backendUrl })
      if (res.ok) {
        setProviderConfig(await res.json())
      }
    } catch {}
  }, [authStatus.backendUrl])

  const refreshSecurityStatus = useCallback(async () => {
    setRefreshingSecurity(true)
    setDevicesError(null)
    try {
      const [secRes, modesRes] = await Promise.all([
        apiClient.request('/security/offline-lock', { baseUrl: authStatus.backendUrl }).catch(() => null),
        apiClient.request('/system/modes', { baseUrl: authStatus.backendUrl }).catch(() => null),
      ])
      if (secRes && secRes.ok) {
        setSecurityStatus(await secRes.json())
      }
      if (modesRes && modesRes.ok) {
        const mData = await modesRes.json()
        if (mData?.mode) {
          setModes((prev) => ({
            mode: mData.mode,
            offline_lock: mData.offline_lock ?? prev?.offline_lock ?? 'unlocked',
            autonomy_mode: mData.autonomy_mode ?? prev?.autonomy_mode ?? 'restricted',
          }))
        }
      }
      let devRes = await apiClient.request('/devices/refresh', {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
      })
      let devData = devRes.ok ? await devRes.json().catch(() => null) : null
      if (!devRes.ok || !devData || !Array.isArray(devData.devices)) {
        const fallbackRes = await apiClient.request('/devices', { baseUrl: authStatus.backendUrl })
        if (fallbackRes.ok) {
          devRes = fallbackRes
          devData = await fallbackRes.json().catch(() => null)
        }
      }
      if (devRes.ok && devData && Array.isArray(devData.devices)) {
        setPairedDevices(devData.devices)
        if (Array.isArray(devData.system_capabilities)) {
          setSystemCapabilities(devData.system_capabilities)
        }
        if (devData.capability_summary) {
          setCapabilitySummary(devData.capability_summary)
        }
        setLastDevicesRefreshedAt(devData.refreshed_at || new Date().toISOString())
      } else if (!devRes.ok) {
        setDevicesError(`Failed to refresh devices (${devRes.status})`)
      }
    } catch (err) {
      setDevicesError(err instanceof Error ? err.message : 'Failed to refresh devices')
    } finally {
      setRefreshingSecurity(false)
    }
  }, [authStatus.backendUrl])

  const handleCreatePairingChallenge = useCallback(async () => {
    try {
      const res = await apiClient.request('/devices/pairing-challenges', {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
      })
      if (res.ok) {
        setActivePairingChallenge(await res.json())
      }
    } catch {}
  }, [authStatus.backendUrl])

  const handleRevokeDevice = useCallback(async (deviceId: string) => {
    try {
      const res = await apiClient.request(`/devices/${deviceId}/revoke`, {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
      })
      if (res.ok) {
        await refreshSecurityStatus()
      }
    } catch {}
  }, [authStatus.backendUrl, refreshSecurityStatus])

  const handleRotateDeviceCredential = useCallback(async (deviceId: string) => {
    try {
      const res = await apiClient.request(`/devices/${deviceId}/rotate-credential`, {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
      })
      if (res.ok) {
        setRotatedCredential(await res.json())
        await refreshSecurityStatus()
      }
    } catch {}
  }, [authStatus.backendUrl, refreshSecurityStatus])

  const fetchSystem = useCallback(async () => {
    if (!authenticatedRef.current) return
    try {
      const token = await getStoredToken()
      const data = await fetchStatusData(token, authStatus.backendUrl)
      setStatus(data)
      setModes((prev) =>
        lockPowerDownTimerRef.current !== null && prev
          ? {
              mode: prev.mode,
              offline_lock: 'locked',
              autonomy_mode: data.autonomy_mode ?? prev.autonomy_mode ?? 'restricted',
            }
          : {
              mode: data.mode,
              offline_lock: data.offline_lock,
              autonomy_mode: data.autonomy_mode ?? prev?.autonomy_mode ?? 'restricted',
            },
      )
      setConnected(true)
    } catch (err) {
      console.error('Failed to fetch system status:', err)
      setConnected(false)
    }
  }, [authStatus.backendUrl])

  const fetchTasks = useCallback(async () => {
    if (!authenticatedRef.current) return
    try {
      const token = await getStoredToken()
      const data = await fetchTasksData(token, authStatus.backendUrl)
      setTasks(data)
    } catch {}
  }, [authStatus.backendUrl])

  const fetchApprovalsForTask = useCallback(async (taskId: string) => {
    if (!authenticatedRef.current || !taskId) return
    try {
      const res = await apiClient.request(`/tasks/${taskId}/approvals`, {
        baseUrl: authStatus.backendUrl,
      })
      if (res.ok) {
        const data = await res.json()
        if (Array.isArray(data.approvals)) {
          setTaskApprovals((prev) => [
            ...prev.filter((a) => a.task_id !== taskId),
            ...data.approvals,
          ])
        }
      }
    } catch {}
  }, [authStatus.backendUrl])

  const fetchModelInfo = useCallback(async () => {
    try {
      const backendUrl = await getBackendUrl()
      const res = await apiClient.request('/models/routing/preview?prompt=general%20query', {
        baseUrl: backendUrl,
      })
      if (res.ok) {
        const data = await res.json()
        setModelInfo({
          eligible: Boolean(data.eligible),
          provider: data.selected_provider || '',
          model: data.selected_model || '',
          is_local: Boolean(data.is_local),
          reason: data.reason || data.error || '',
          error: data.error,
        })
      }
      const histRes = await apiClient.request('/models/routing/history?limit=25', {
        baseUrl: backendUrl,
      })
      if (histRes.ok) {
        const histData = await histRes.json()
        setRoutingHistory(Array.isArray(histData.history) ? histData.history : [])
      }
    } catch {}
  }, [])

  const connectWebSocket = useCallback(
    (token: string, backendUrl: string) => {
      if (wsRef.current) {
        wsRef.current.onclose = null
        wsRef.current.close()
        wsRef.current = null
      }
      if (reconnectTimerRef.current) {
        window.clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = null
      }

      const wsUrl = backendUrl.replace(/^http/, 'ws') + '/events'
      const ws = new WebSocket(wsUrl, `bearer.${token}`)
      wsRef.current = ws

      ws.onopen = () => {
        setConnected(true)
        setAuthenticated(true)
        authenticatedRef.current = true
        setLastError(null)
      }

      ws.onclose = () => {
        wsRef.current = null
        if (!authenticatedRef.current) return
        // Only mark disconnected if HTTP health check actually fails.
        fetchSystem()
        reconnectTimerRef.current = window.setTimeout(() => {
          if (!authenticatedRef.current) return
          fetchSystem()
          connectWsRef.current?.(token, backendUrl)
        }, 5000)
      }

      ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data)
          const entry: WsEventEntry = {
            id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
            type: data.type || 'event',
            task_id: data.task_id ?? null,
            payload: data.payload || {},
            timestamp: data.timestamp || new Date().toISOString(),
          }
          setWsEvents((prev) => [entry, ...prev].slice(0, 40))

          if (data.type === 'conversation.turn') {
            const p = (data.payload || {}) as Record<string, unknown>
            const phase = String(p.phase || '')
            const userMsg = String(p.user_message || '').trim()
            const assistantMsg = String(p.assistant_message || '')
            const turnTaskId = p.task_id ? String(p.task_id) : (data.task_id ? String(data.task_id) : '')
            const turnModel = typeof p.model === 'string' ? p.model : undefined
            const turnProvider = typeof p.provider === 'string' ? p.provider : undefined

            if (phase === 'started') {
              emitCoreEvent({ type: 'command.received', source: 'conversation' })
              emitCoreEvent({ type: 'conversation.stream', phase: 'start' })
              setWsVisualizerOverride(turnTaskId ? 'EXECUTING' : 'THINKING')
              if (userMsg && (!turnTaskId || activeChatTaskIdRef.current !== turnTaskId)) {
                setConversation((prior) => {
                  const lastUser = [...prior].reverse().find((t) => t.role === 'user')
                  if (lastUser && lastUser.content === userMsg && prior[prior.length - 1]?.role === 'assistant' && !prior[prior.length - 1]?.content) {
                    return prior
                  }
                  return [
                    ...prior,
                    { role: 'user', content: userMsg },
                    {
                      role: 'assistant',
                      content: '',
                      routedModel: turnModel,
                      routedProvider: turnProvider,
                      ...(turnTaskId
                        ? {
                            execution: {
                              taskId: turnTaskId,
                              status: 'running',
                              startedAt: Date.now(),
                              steps: [],
                            },
                          }
                        : {}),
                    },
                  ]
                })
              }
            } else if (phase === 'completed') {
              emitCoreEvent({ type: 'conversation.stream', phase: 'done' })
              if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
              setWsVisualizerOverride('COMPLETED')
              settleTimerRef.current = window.setTimeout(() => {
                setWsVisualizerOverride((cur) => (cur === 'COMPLETED' ? null : cur))
              }, 1350)
              if (assistantMsg && (!turnTaskId || activeChatTaskIdRef.current !== turnTaskId)) {
                setConversation((prior) => {
                  const last = prior[prior.length - 1]
                  if (last && last.role === 'assistant' && (!last.content || (turnTaskId && last.execution?.taskId === turnTaskId))) {
                    return prior.map((t, idx) =>
                      idx === prior.length - 1
                        ? {
                            ...t,
                            content: assistantMsg,
                            routedModel: turnModel ?? t.routedModel,
                            routedProvider: turnProvider ?? t.routedProvider,
                            execution: t.execution ? { ...t.execution, status: String(p.status || 'completed'), completedAt: Date.now() } : undefined,
                          }
                        : t,
                    )
                  }
                  return prior
                })
              }
            }
          } else if (data.type?.startsWith('task.')) {
            if (data.type === 'task.past_logs_cleared') {
              const clearedIds = new Set<string>(
                Array.isArray(data.payload?.deleted_ids) ? data.payload.deleted_ids.map(String) : [],
              )
              setTasks((prev) =>
                prev.filter((t) => (clearedIds.size > 0 ? !clearedIds.has(t.id) : !isPastLogTask(t))),
              )
              setSelectedTaskId((cur) => {
                if (!cur) return cur
                return clearedIds.size > 0 && clearedIds.has(cur) ? null : cur
              })
            } else if (data.type === 'task.deleted' && data.task_id) {
              const delId = String(data.task_id)
              setTasks((prev) => prev.filter((t) => t.id !== delId))
              setSelectedTaskId((cur) => (cur === delId ? null : cur))
            }
            fetchTasks()
            fetchSystem()
            if (data.type === 'task.approval_requested' && data.task_id) {
              void fetchApprovalsForTask(String(data.task_id))
            }
            if (data.type === 'task.progress' && data.task_id && activeChatTaskIdRef.current !== String(data.task_id)) {
              const p = (data.payload || {}) as Record<string, unknown>
              const tid = String(data.task_id)
              const stepItem: LiveExecutionStep = {
                id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
                stage: String(p.stage || 'ACT').toUpperCase(),
                stepId: p.step_id ? String(p.step_id) : undefined,
                toolId: p.tool_id ? String(p.tool_id) : undefined,
                toolTarget: p.tool_target ? String(p.tool_target) : undefined,
                summary: String(p.summary || p.action_summary || p.message || p.reason || 'Executing step...'),
                resultSummary: p.tool_result_summary ? String(p.tool_result_summary) : undefined,
                timestamp: data.timestamp || new Date().toISOString(),
              }
              setConversation((prior) =>
                prior.map((t) =>
                  t.role === 'assistant' && t.execution?.taskId === tid
                    ? { ...t, execution: { ...t.execution, steps: [...t.execution.steps, stepItem] } }
                    : t,
                ),
              )
            }
            emitCoreEvent({
              type: 'task.event',
              eventType: data.type,
              taskType: typeof data.payload?.task_type === 'string' ? data.payload.task_type : undefined,
            })
            if (data.type === 'task.started' || data.type === 'task.verifying' || data.type === 'task.progress' || data.type === 'task.resumed') {
              if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
              setWsVisualizerOverride('EXECUTING')
            } else if (data.type === 'task.created') {
              setWsVisualizerOverride((cur) => cur ?? 'ACTIVATING')
            } else if (data.type === 'task.planned' || data.type === 'task.queued' || data.type === 'task.approval_requested') {
              setWsVisualizerOverride((cur) => (cur === 'EXECUTING' ? cur : 'THINKING'))
            } else if (data.type === 'task.completed') {
              if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
              setWsVisualizerOverride('COMPLETED')
              settleTimerRef.current = window.setTimeout(() => {
                setWsVisualizerOverride((cur) => (cur === 'COMPLETED' ? null : cur))
              }, 1350)
              if (data.task_id && isTauriEnvironment()) {
                void import('@tauri-apps/api/event')
                  .then(({ emit }) => emit('sunday:task-update', { task_id: data.task_id, status: 'completed' }))
                  .catch(() => {})
              }
            } else if (data.type === 'task.cancelled' || data.type === 'task.paused') {
              setWsVisualizerOverride(null)
            } else if (data.type === 'task.failed') {
              if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
              setWsVisualizerOverride('ERROR')
              if (data.task_id && isTauriEnvironment()) {
                void import('@tauri-apps/api/event')
                  .then(({ emit }) => emit('sunday:task-update', { task_id: data.task_id, status: 'failed' }))
                  .catch(() => {})
              }
            }
          } else if (data.type === 'system.mode_changed') {
            emitCoreEvent({ type: 'subsystem.pulse', sector: 'mode' })
            fetchSystem()
            fetchProviderConfig()
            refreshSecurityStatus()
            fetchModelInfo()
          } else if (data.type === 'system.offline_lock_changed') {
            emitCoreEvent({ type: 'subsystem.pulse', sector: 'security' })
            fetchSystem()
            fetchProviderConfig()
            refreshSecurityStatus()
            fetchModelInfo()
          } else if (data.type === 'system.error') {
            emitCoreEvent({ type: 'task.event', eventType: 'task.failed' })
            setWsVisualizerOverride('ERROR')
          } else {
            emitCoreEvent({ type: 'subsystem.pulse', sector: 'telemetry' })
          }
        } catch (e) {
          console.error('Failed to parse WS message:', e)
        }
      }

      ws.onerror = (err) => {
        console.error('WebSocket error:', err)
      }
    },
      [fetchTasks, fetchSystem, fetchProviderConfig, refreshSecurityStatus, fetchModelInfo, fetchApprovalsForTask, emitCoreEvent],
  )
  connectWsRef.current = connectWebSocket

  const checkAuthStatus = useCallback(async () => {
    try {
      let backendUrl = await getBackendUrl().catch(() => LOCAL_BACKEND_URL)
      // If an optional cloud core URL is configured via VITE_CLOUD_BACKEND_URL, prefer it when reachable; otherwise use local 127.0.0.1:8000.
      if (CLOUD_BACKEND_URL && (backendUrl === CLOUD_BACKEND_URL || backendUrl === LOCAL_BACKEND_URL || !backendUrl)) {
        try {
          const ctrl = new AbortController()
          const tid = window.setTimeout(() => ctrl.abort(), 2500)
          const cloudRes = await apiClient.request('/health', {
            baseUrl: CLOUD_BACKEND_URL,
            skipAuth: true,
            skipUnauthorizedHandler: true,
            signal: ctrl.signal,
          })
          window.clearTimeout(tid)
          if (cloudRes.ok) {
            backendUrl = CLOUD_BACKEND_URL
            if (isTauriEnvironment()) void invoke('set_backend_url', { url: CLOUD_BACKEND_URL }).catch(() => {})
          } else {
            backendUrl = LOCAL_BACKEND_URL
            if (isTauriEnvironment()) void invoke('set_backend_url', { url: LOCAL_BACKEND_URL }).catch(() => {})
          }
        } catch {
          backendUrl = LOCAL_BACKEND_URL
          if (isTauriEnvironment()) void invoke('set_backend_url', { url: LOCAL_BACKEND_URL }).catch(() => {})
        }
      } else if (!backendUrl) {
        backendUrl = LOCAL_BACKEND_URL
      }
      setApiBaseUrl(backendUrl)
      setAuthStatus((prev) => ({ ...prev, backendUrl }))

      // Poll up to 30 attempts (15 seconds) for backend startup
      let backendReady = false
      for (let attempt = 0; attempt < 30; attempt++) {
        try {
          const healthRes = await apiClient.request('/health', {
            baseUrl: backendUrl,
            skipAuth: true,
            skipUnauthorizedHandler: true,
          })
          if (healthRes.ok) {
            backendReady = true
            setBackendOnline(true)
            break
          }
        } catch {
          // Backend still starting up, wait 500ms
        }
        await new Promise((r) => setTimeout(r, 500))
      }

      if (!backendReady) {
        setBackendOnline(false)
        setShowAuthPage(true)
        return
      }

      // Check stored token for automatic instant login
      const token = await getStoredToken()
      if (token) {
        try {
          const res = await apiClient.request('/auth/validate', {
            baseUrl: backendUrl,
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token }),
            skipAuth: true,
            skipUnauthorizedHandler: true,
          })
          if (res.ok) {
            const valData = await res.json().catch(() => ({}))
            if (isLoopbackBackend(backendUrl)) {
              localTokenRef.current = token
              if (isTauriEnvironment()) {
                void emit('sunday:local-token', { token, authenticated: true }).catch(() => {})
              }
            }
            setBackendOnline(true)
            setAuthStatus({ hasToken: true, tokenName: valData.name || 'desktop', backendUrl })
            authenticatedRef.current = true
            setAuthenticated(true)
            setShowAuthPage(false)
            connectWebSocket(token, backendUrl)
            loadDashboardData(token, backendUrl)
            return
          } else if (res.status === 401) {
            setBackendOnline(true)
            await clearToken()
          }
        } catch {
          // Ignore token error and proceed to login screen
        }
      }

      setAuthStatus({ hasToken: false, backendUrl })
      authenticatedRef.current = false
      setAuthenticated(false)
      setShowAuthPage(true)
    } catch (err) {
      console.error('Failed to check auth status:', err)
      setShowAuthPage(true)
    } finally {
      setBootingBackend(false)
    }
  }, [connectWebSocket, loadDashboardData])

  useEffect(() => {
    checkAuthStatus()
    let unlistenReq: (() => void) | undefined
    if (isTauriEnvironment()) {
      void listen('sunday:request-local-token', () => {
        void emit('sunday:local-token', {
          token: localTokenRef.current,
          authenticated: authenticatedRef.current,
        }).catch(() => {})
      }).then((fn) => {
        unlistenReq = fn
      })
    }
    return () => {
      unlistenReq?.()
      if (wsRef.current) {
        wsRef.current.onclose = null
        wsRef.current.close()
      }
      if (reconnectTimerRef.current) window.clearTimeout(reconnectTimerRef.current)
      if (thinkingTimerRef.current) window.clearTimeout(thinkingTimerRef.current)
      if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
      if (lockPowerDownTimerRef.current) window.clearTimeout(lockPowerDownTimerRef.current)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!authenticated) return
    const timer = window.setInterval(() => {
      fetchSystem()
      fetchTasks()
    }, 10000)
    return () => window.clearInterval(timer)
  }, [authenticated, fetchSystem, fetchTasks])

  useEffect(() => {
    if (!authenticated) return
    let cancelled = false
    const voiceBase = isTauriEnvironment() && !isLoopbackBackend(authStatus.backendUrl)
      ? LOCAL_BACKEND_URL
      : authStatus.backendUrl
    const voiceSkipAuth = isTauriEnvironment() && !isLoopbackBackend(authStatus.backendUrl)
    void apiClient
      .request('/voice/wake-config', {
        baseUrl: voiceBase,
        skipAuth: voiceSkipAuth,
        skipUnauthorizedHandler: true,
      })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { always_on?: boolean; enabled?: boolean; hold_to_talk?: boolean } | null) => {
        if (!data || cancelled) return
        const resolved = typeof data.always_on === 'boolean' ? data.always_on : Boolean(data.enabled ?? true)
        const resolvedHold = Boolean(data.hold_to_talk ?? false)
        setAlwaysOn(resolved)
        setHoldToTalk(resolvedHold)
        if (isTauriEnvironment()) {
          void invoke('set_always_on_mode', { enabled: resolved }).catch(() => {})
          void invoke('set_hold_to_talk', { enabled: resolvedHold }).catch(() => {})
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [authenticated, authStatus.backendUrl])

  const handleToggleAlwaysOn = useCallback(
    async (next: boolean) => {
      if (!authenticated || alwaysOnBusy) return
      setAlwaysOnBusy(true)
      setAlwaysOn(next)
      const voiceBase = isTauriEnvironment() && !isLoopbackBackend(authStatus.backendUrl)
        ? LOCAL_BACKEND_URL
        : authStatus.backendUrl
      const voiceSkipAuth = isTauriEnvironment() && !isLoopbackBackend(authStatus.backendUrl)
      try {
        const res = await apiClient.request('/voice/wake-config', {
          baseUrl: voiceBase,
          skipAuth: voiceSkipAuth,
          skipUnauthorizedHandler: voiceSkipAuth,
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            always_on: next,
            enabled: next,
            autostart_windows: next,
          }),
        })
        if (res.ok) {
          const data = (await res.json()) as { always_on?: boolean; enabled?: boolean }
          const resolved = typeof data.always_on === 'boolean' ? data.always_on : Boolean(data.enabled ?? next)
          setAlwaysOn(resolved)
          if (isTauriEnvironment()) {
            await invoke('set_always_on_mode', { enabled: resolved }).catch(() => {})
          }
          window.dispatchEvent(new CustomEvent('sunday:always-on-changed', { detail: { enabled: resolved } }))
        }
      } catch (err) {
        setLastError(err instanceof Error ? err.message : 'Failed to update Always-On setting')
      } finally {
        setAlwaysOnBusy(false)
      }
    },
    [authenticated, alwaysOnBusy, authStatus.backendUrl],
  )

  const handleToggleHoldToTalk = useCallback(
    async (next: boolean) => {
      if (!authenticated || holdToTalkBusy) return
      setHoldToTalkBusy(true)
      setHoldToTalk(next)
      const voiceBase = isTauriEnvironment() && !isLoopbackBackend(authStatus.backendUrl)
        ? LOCAL_BACKEND_URL
        : authStatus.backendUrl
      const voiceSkipAuth = isTauriEnvironment() && !isLoopbackBackend(authStatus.backendUrl)
      try {
        const res = await apiClient.request('/voice/wake-config', {
          baseUrl: voiceBase,
          skipAuth: voiceSkipAuth,
          skipUnauthorizedHandler: voiceSkipAuth,
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ hold_to_talk: next }),
        })
        if (res.ok) {
          const data = (await res.json()) as { hold_to_talk?: boolean }
          const resolved = Boolean(data.hold_to_talk ?? next)
          setHoldToTalk(resolved)
          if (isTauriEnvironment()) {
            await invoke('set_hold_to_talk', { enabled: resolved }).catch(() => {})
          }
          window.dispatchEvent(new CustomEvent('sunday:hold-to-talk-changed', { detail: { enabled: resolved } }))
        }
      } catch (err) {
        setLastError(err instanceof Error ? err.message : 'Failed to update Hold-to-Talk setting')
      } finally {
        setHoldToTalkBusy(false)
      }
    },
    [authenticated, holdToTalkBusy, authStatus.backendUrl],
  )

  const handleLocalAuthenticated = useCallback((localToken: string | null) => {
    localTokenRef.current = localToken
    if (isTauriEnvironment()) {
      void emit('sunday:local-token', {
        token: localToken,
        authenticated: Boolean(localToken || authenticatedRef.current),
      }).catch(() => {})
    }
  }, [])

  useEffect(() => {
    if (!isTauriEnvironment()) return
    let cancelled = false
    void emit('sunday:local-token', {
      token: localTokenRef.current,
      authenticated,
    }).catch(() => {})

    const syncLocalDesktopSession = async () => {
      for (let attempt = 0; attempt < 30 && !cancelled; attempt += 1) {
        try {
          const localTok = localTokenRef.current?.trim() || undefined
          const res = await apiClient.request('/voice/desktop-session', {
            baseUrl: LOCAL_BACKEND_URL,
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              authenticated,
              issue_local_token: authenticated && !localTok,
            }),
            ...(localTok ? { token: localTok } : {}),
            skipAuth: !authenticated,
            skipUnauthorizedHandler: true,
          })
          if (res.ok) {
            const sessionData = (await res.json().catch(() => ({}))) as { local_token?: string }
            if (typeof sessionData?.local_token === 'string' && sessionData.local_token.trim()) {
              localTokenRef.current = sessionData.local_token.trim()
            }
            void emit('sunday:local-token', {
              token: localTokenRef.current,
              authenticated,
            }).catch(() => {})
            return
          }
        } catch {
          // Local backend on port 8000 may still be starting up; retry shortly.
        }
        await new Promise((r) => window.setTimeout(r, 1000))
      }
    }
    void syncLocalDesktopSession()
    return () => {
      cancelled = true
    }
  }, [authenticated])

  const handleAuthenticated = useCallback(
    async (token: string) => {
      try {
        const backendUrl = authStatus.backendUrl || (await getBackendUrl())
        setApiBaseUrl(backendUrl)
        if (isLoopbackBackend(backendUrl)) {
          localTokenRef.current = token
          if (isTauriEnvironment()) {
            void emit('sunday:local-token', { token }).catch(() => {})
          }
        }
        setAuthStatus({ hasToken: true, tokenName: 'desktop', backendUrl })
        authenticatedRef.current = true
        setAuthenticated(true)
        setShowAuthPage(false)
        connectWebSocket(token, backendUrl)
        loadDashboardData(token, backendUrl)
      } catch (err) {
        console.error('Failed to finalize authentication:', err)
        authenticatedRef.current = true
        setAuthenticated(true)
        setShowAuthPage(false)
      }
    },
    [authStatus.backendUrl, connectWebSocket, loadDashboardData],
  )

  const handleLogout = useCallback(async () => {
    try {
      await apiClient
        .request('/auth/logout', {
          baseUrl: authStatus.backendUrl,
          method: 'POST',
          skipUnauthorizedHandler: true,
        })
        .catch(() => {})
      if (localTokenRef.current && !isLoopbackBackend(authStatus.backendUrl)) {
        await apiClient
          .request('/auth/logout', {
            baseUrl: LOCAL_BACKEND_URL,
            method: 'POST',
            token: localTokenRef.current,
            skipUnauthorizedHandler: true,
          })
          .catch(() => {})
      }
      localTokenRef.current = null
      if (isTauriEnvironment()) {
        void emit('sunday:local-token', { token: null }).catch(() => {})
      }
      await clearToken()
      if (wsRef.current) {
        wsRef.current.onclose = null
        wsRef.current.close()
        wsRef.current = null
      }
      if (reconnectTimerRef.current) {
        window.clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = null
      }
      authenticatedRef.current = false
      setAuthenticated(false)
      setConnected(false)
      setAuthStatus((prev) => ({ ...prev, hasToken: false }))
      setTasks([])
      setTaskApprovals([])
      setWsEvents([])
      setStatus(null)
      setModes(null)
      setProviderConfig(null)
      setOnlineModalOpen(false)
      setWsVisualizerOverride(null)
      setShowAuthPage(true)
    } catch (err) {
      setLastError(err instanceof Error ? err.message : 'Failed to logout')
    }
  }, [authStatus.backendUrl])

  const logoutRef = useRef(handleLogout)
  logoutRef.current = handleLogout

  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (authenticatedRef.current) {
        void logoutRef.current()
      }
    })
    return () => setUnauthorizedHandler(null)
  }, [])

  const waitingApprovalKey = useMemo(
    () =>
      tasks
        .filter((t) => !isPriorSessionTask(t) && t.status === 'waiting_approval')
        .map((t) => t.id)
        .sort()
        .join(','),
    [tasks],
  )

  useEffect(() => {
    if (!authenticated) return
    const targetIds = new Set<string>(waitingApprovalKey ? waitingApprovalKey.split(',') : [])
    if (selectedTaskId) {
      targetIds.add(selectedTaskId)
    }
    for (const tid of targetIds) {
      void fetchApprovalsForTask(tid)
    }
  }, [authenticated, selectedTaskId, waitingApprovalKey, fetchApprovalsForTask])

  useEffect(() => {
    if (!eventsOpen) return
    const handlePointerDown = (e: PointerEvent) => {
      if (eventsDrawerRef.current && !eventsDrawerRef.current.contains(e.target as Node)) {
        setEventsOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setEventsOpen(false)
      }
    }
    document.addEventListener('pointerdown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [eventsOpen])

  const toggleVisualizerVersion = useCallback(() => {
    setVisualizerVersion((prev) => {
      const next = prev === 'v2' ? 'v1' : 'v2'
      try {
        window.localStorage.setItem('sunday:visualizer-version', next)
      } catch {}
      return next
    })
  }, [])

  useEffect(() => {
    const onGlobalKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        if (activeSection === 'memory') return
        e.preventDefault()
        setCommandPaletteOpen((o) => !o)
      }
    }
    window.addEventListener('keydown', onGlobalKeyDown)
    return () => window.removeEventListener('keydown', onGlobalKeyDown)
  }, [activeSection])

  const handleSelectSection = useCallback((section: NavSection) => {
    startTransition(() => {
      setActiveSection(section)
      setEventsOpen(false)
    })
  }, [])

  const handleSubmitTask = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!newTask.trim() || !authenticated) return
    setLastError(null)
    if (thinkingTimerRef.current) window.clearTimeout(thinkingTimerRef.current)
    if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
    emitCoreEvent({ type: 'command.received', source: 'task', taskType })
    setWsVisualizerOverride(taskType === 'research' || taskType === 'document' ? 'RETRIEVING' : 'ACTIVATING')

    try {
      const token = await getStoredToken()
      const task = await createTaskData(newTask.trim(), taskType, token, authStatus.backendUrl)
      setTasks((prev) => [task, ...prev])
      setSelectedTaskId(task.id)
      setNewTask('')
      fetchSystem()
      fetchModelInfo()

      // Advance awakening beat to thinking, then settle to IDLE if task sits queued
      thinkingTimerRef.current = window.setTimeout(() => {
        setWsVisualizerOverride((cur) => (cur === 'ACTIVATING' ? 'THINKING' : cur))
        thinkingTimerRef.current = window.setTimeout(() => {
          setWsVisualizerOverride((cur) => (cur === 'THINKING' || cur === 'RETRIEVING' ? null : cur))
        }, 2000)
      }, 650)
    } catch (err) {
      emitCoreEvent({ type: 'task.event', eventType: 'task.failed' })
      setWsVisualizerOverride('ERROR')
      setLastError(err instanceof Error ? err.message : 'Failed to submit task')
    }
  }

  const handleVoiceTranscribe = async (wav: Blob): Promise<string> => {
    emitCoreEvent({ type: 'retrieval.activity', active: true, source: 'voice' })
    setWsVisualizerOverride('RETRIEVING')
    try {
      const response = await apiClient.request('/voice/transcriptions?language=en', {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'audio/wav' },
        body: wav,
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(data.detail || 'Local transcription failed')
      emitCoreEvent({ type: 'retrieval.activity', active: false, source: 'voice' })
      setWsVisualizerOverride((cur) => (cur === 'RETRIEVING' ? null : cur))
      return String(data.text || '')
    } catch (err) {
      emitCoreEvent({ type: 'retrieval.activity', active: false, source: 'voice' })
      setWsVisualizerOverride('ERROR')
      throw err
    }
  }

  const handleVoiceSend = async (transcript: string): Promise<void> => {
    if (!authenticated) return
    setLastError(null)
    if (thinkingTimerRef.current) window.clearTimeout(thinkingTimerRef.current)
    if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
    emitCoreEvent({ type: 'command.received', source: 'voice', taskType: 'query' })
    setWsVisualizerOverride('ACTIVATING')
    try {
      const token = await getStoredToken()
      const task = await createTaskData(transcript, 'query', token, authStatus.backendUrl)
      setTasks((prev) => [task, ...prev]); setSelectedTaskId(task.id)
      fetchSystem(); fetchModelInfo()
      thinkingTimerRef.current = window.setTimeout(() => {
        setWsVisualizerOverride((cur) => (cur === 'ACTIVATING' ? 'THINKING' : cur))
        thinkingTimerRef.current = window.setTimeout(() => {
          setWsVisualizerOverride((cur) => (cur === 'THINKING' ? null : cur))
        }, 2000)
      }, 650)
    } catch (err) {
      emitCoreEvent({ type: 'task.event', eventType: 'task.failed' })
      setWsVisualizerOverride('ERROR')
      setLastError(err instanceof Error ? err.message : 'Failed to submit voice task')
      throw err
    }
  }

  const stopConversation = () => {
    conversationRunRef.current += 1
    conversationAbortRef.current?.abort()
    conversationAbortRef.current = null
    const pendingTaskId = activeChatTaskIdRef.current
    activeChatTaskIdRef.current = null
    if (pendingTaskId) {
      void getStoredToken()
        .then((tok) => cancelTaskData(pendingTaskId, tok, authStatus.backendUrl))
        .catch(() => undefined)
    }
    if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
    for (const source of activeSpeechSourcesRef.current) {
      try { source.stop() } catch {}
    }
    activeSpeechSourcesRef.current.clear()
    nextSpeechStartRef.current = 0
    speechSynthesisRef.current = Promise.resolve()
    setAssistantSpeaking(false)
    setConversationStreaming(false)
    setWsVisualizerOverride(null)
  }

  const queueSpeech = (text: string, run: number) => {
    if (!ttsAvailable || !text.trim()) return
    speechSynthesisRef.current = speechSynthesisRef.current.then(async () => {
      const blob = await handleSynthesizeSpeech(text)
      if (run !== conversationRunRef.current) return
      const context = audioContextRef.current ?? new AudioContext()
      audioContextRef.current = context
      if (context.state === 'suspended') await context.resume()
      const audio = await context.decodeAudioData(await blob.arrayBuffer())
      if (run !== conversationRunRef.current) return

      // The small scheduling floor prevents a source from being placed in the
      // past; subsequent chunks begin exactly where the previous buffer ends.
      const startAt = Math.max(context.currentTime + 0.015, nextSpeechStartRef.current)
      const source = context.createBufferSource()
      source.buffer = audio
      source.connect(context.destination)
      activeSpeechSourcesRef.current.add(source)
      setAssistantSpeaking(true)
      source.onended = () => {
        activeSpeechSourcesRef.current.delete(source)
        if (activeSpeechSourcesRef.current.size === 0) setAssistantSpeaking(false)
      }
      source.start(startAt)
      nextSpeechStartRef.current = startAt + audio.duration
    }).catch(() => undefined)
  }

  const onlineModels = useMemo(() => {
    if (!isOnlineIntelligenceActive || !providerConfig?.providers) return []
    const grokFirst = [...providerConfig.providers].sort((a, b) =>
      a.id === 'grok' ? -1 : b.id === 'grok' ? 1 : 0,
    )
    const seen = new Set<string>()
    const out: string[] = []
    for (const p of grokFirst) {
      if (p.id === 'ollama' || !p.models?.length) continue
      for (const m of p.models) {
        if (m && !seen.has(m)) {
          seen.add(m)
          out.push(m)
        }
      }
    }
    return out
  }, [isOnlineIntelligenceActive, providerConfig])

  const localConversationModels = useMemo(
    () =>
      catalogModels
        .filter((m) => {
          const isLocalProv =
            m.is_local === true || ['ollama', 'sensenova', 'llamacpp', 'bonsai_local'].includes(m.provider)
          if (!isLocalProv || m.enabled === false) {
            return false
          }
          const caps = m.capabilities || []
          return caps.includes('text_generation') || caps.includes('vision')
        })
        .map((m) => ({ name: m.name, capabilities: m.capabilities || [] })),
    [catalogModels],
  )

  useEffect(() => {
    if (conversationModel === 'auto') return
    const isSelectedOnline = onlineModels.includes(conversationModel)
    const isSelectedLocal = localConversationModels.some((m) => m.name === conversationModel)
      || conversationModel === 'qwen3.5-9b:latest'
      || conversationModel === 'devstral-small-2:latest'
      || conversationModel === 'SenseNova-Loop-9B'
      || conversationModel === 'bonsai-2.5-27b'
    if (!isOnlineIntelligenceActive && isSelectedOnline) {
      setConversationModel('auto')
    } else if (modes?.mode === 'online' && isOnlineIntelligenceActive && isSelectedLocal && !isSelectedOnline) {
      const preferredOnlineModel =
        (modelInfo && modelInfo.eligible && !modelInfo.is_local && modelInfo.model) ||
        providerConfig?.active_model
      setConversationModel(preferredOnlineModel || 'auto')
    }
  }, [
    isOnlineIntelligenceActive,
    modes?.mode,
    providerConfig?.active_model,
    modelInfo,
    conversationModel,
    onlineModels,
    localConversationModels,
  ])

  const handleConversation = async (
    message: string,
    speak: boolean,
    attachments: ConversationAttachment[] = [],
    taskHint = 'auto',
  ): Promise<void> => {
    stopConversation()
    const run = conversationRunRef.current
    const history = conversation.slice(-20).map((turn) => ({
      role: turn.role,
      content: turn.extractedText
        ? `${turn.content}\n\n[Extracted Text from Attached Image]\n${turn.extractedText}`
        : turn.content,
    }))
    const controller = new AbortController()
    conversationAbortRef.current = controller
    const displayContent =
      message || (attachments.length > 0 ? `Attached ${attachments.map((att) => att.name).join(', ')}` : '')
    setConversation((prior) => [
      ...prior,
      { role: 'user', content: displayContent, attachments },
      { role: 'assistant', content: '' },
    ])
    setConversationStreaming(true)
    emitCoreEvent({ type: 'command.received', source: 'conversation' })
    emitCoreEvent({ type: 'conversation.stream', phase: 'start' })
    setWsVisualizerOverride('ACTIVATING')
    let sentenceBuffer = ''
    let completedCleanly = false
    let failed = false
    try {
      const payloadAttachments = attachments.map((att) => ({
        name: att.name,
        mime_type: att.mimeType,
        kind: att.kind,
        ...(att.base64 ? { data_base64: att.base64 } : {}),
        ...(att.textContent ? { text_content: att.textContent } : {}),
      }))
      const selectedOnlineProvider =
        conversationModel !== 'auto' && isOnlineIntelligenceActive
          ? (
              providerConfig?.providers.find(
                (p) => p.id !== 'ollama' && (p.models || []).includes(conversationModel),
              )?.id ?? (onlineModels.includes(conversationModel) ? 'grok' : undefined)
            )
          : undefined
      const response = await apiClient.stream('/conversation/stream', {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
        signal: controller.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message,
          model: conversationModel,
          voice_mode: speak,
          ...(conversationIdRef.current ? { conversation_id: conversationIdRef.current } : {}),
          ...(selectedOnlineProvider ? { provider: selectedOnlineProvider } : {}),
          ...(taskHint && taskHint !== 'auto' ? { task_hint: taskHint } : {}),
          ...(payloadAttachments.length > 0 ? { attachments: payloadAttachments } : {}),
          history,
        }),
      })
      if (!response.ok || !response.body) throw new Error(`Conversation failed (${response.status})`)
      const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = ''
      for (;;) {
        const next = await reader.read(); if (next.done) break
        buffer += decoder.decode(next.value, { stream: true })
        const events = buffer.split('\n\n'); buffer = events.pop() || ''
        for (const raw of events) {
          if (!raw.startsWith('data: ')) continue
          const event = JSON.parse(raw.slice(6))
          if (event.type === 'error') throw new Error(event.detail)
          if (event.type === 'route') {
            if (typeof event.conversation_id === 'string' && event.conversation_id.trim()) {
              conversationIdRef.current = event.conversation_id
              setConversationId(event.conversation_id)
            }
            const extractedText = event.extracted_image_text ? String(event.extracted_image_text) : ''
            setConversation((prior) =>
              prior.map((turn, index) => {
                if (extractedText && index === prior.length - 2 && turn.role === 'user') {
                  return { ...turn, extractedText }
                }
                if (index === prior.length - 1 && turn.role === 'assistant') {
                  return {
                    ...turn,
                    routedModel: String(event.model || ''),
                    routedProvider: String(event.provider || ''),
                    routeReason: String(event.reason || ''),
                    ...(event.provider === 'my_gpu' ? { statusText: 'Starting GPU…' } : {}),
                  }
                }
                return turn
              }),
            )
            continue
          }
          if (event.type === 'status') {
            const statusText = String(event.text || '')
            setConversation((prior) =>
              prior.map((turn, index) =>
                index === prior.length - 1 && turn.role === 'assistant'
                  ? { ...turn, statusText }
                  : turn,
              ),
            )
            continue
          }
          if (event.type === 'task_started') {
            const startedTaskId = String(event.task_id || '')
            if (startedTaskId) {
              activeChatTaskIdRef.current = startedTaskId
              setSelectedTaskId(startedTaskId)
              void fetchTasks()
            }
            setWsVisualizerOverride('EXECUTING')
            emitCoreEvent({
              type: 'task.event',
              eventType: 'task.started',
              taskType: typeof event.task_type === 'string' ? event.task_type : undefined,
            })
            setConversation((prior) =>
              prior.map((turn, index) =>
                index === prior.length - 1 && turn.role === 'assistant'
                  ? {
                      ...turn,
                      execution: {
                        taskId: startedTaskId,
                        taskType: typeof event.task_type === 'string' ? event.task_type : undefined,
                        status: String(event.status || 'running'),
                        operatingMode: typeof event.operating_mode === 'string' ? event.operating_mode : undefined,
                        startedAt: Date.now(),
                        elapsedSeconds: 0,
                        steps: [],
                      },
                    }
                  : turn,
              ),
            )
            continue
          }
          if (event.type === 'task_progress') {
            const stage = String(event.stage || 'PROGRESS').toUpperCase()
            const progTaskId = String(event.task_id || '')
            if (stage === 'UNDERSTAND' || stage === 'RECALL' || stage === 'PLAN' || stage === 'REPLAN') {
              setWsVisualizerOverride('THINKING')
            } else if (stage === 'SYNTHESIZE') {
              setWsVisualizerOverride('RESPONDING')
            } else if (stage === 'FAILED' || stage === 'ERROR') {
              setWsVisualizerOverride('ERROR')
            } else if (stage === 'COMPLETED') {
              setWsVisualizerOverride('COMPLETED')
            } else {
              setWsVisualizerOverride('EXECUTING')
            }
            if (event.waiting_for_approval && progTaskId) {
              void fetchApprovalsForTask(progTaskId)
            }
            const nextStep: LiveExecutionStep = {
              id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
              stage,
              stepId: event.step_id ? String(event.step_id) : undefined,
              toolId: event.tool_id ? String(event.tool_id) : undefined,
              toolTarget: event.tool_target ? String(event.tool_target) : undefined,
              summary: String(event.summary || ''),
              resultSummary: event.tool_result_summary ? String(event.tool_result_summary) : undefined,
              verificationOutcome: event.verification_outcome ? String(event.verification_outcome) : undefined,
              waitingForApproval: Boolean(event.waiting_for_approval),
              elapsedSeconds: typeof event.elapsed_seconds === 'number' ? event.elapsed_seconds : undefined,
              timestamp: String(event.timestamp || new Date().toISOString()),
            }
            setConversation((prior) =>
              prior.map((turn, index) => {
                if (index !== prior.length - 1 || turn.role !== 'assistant') return turn
                const existing = turn.execution ?? {
                  taskId: progTaskId,
                  status: 'running',
                  startedAt: Date.now(),
                  steps: [],
                }
                const last = existing.steps[existing.steps.length - 1]
                const isDup =
                  last &&
                  last.stage === nextStep.stage &&
                  last.stepId === nextStep.stepId &&
                  last.summary === nextStep.summary
                const nextStatus = event.waiting_for_approval
                  ? 'waiting_approval'
                  : stage === 'VERIFYING'
                    ? 'verifying'
                    : stage === 'FAILED'
                      ? 'failed'
                      : existing.status === 'queued'
                        ? 'running'
                        : existing.status
                return {
                  ...turn,
                  execution: {
                    ...existing,
                    status: nextStatus,
                    elapsedSeconds:
                      typeof event.elapsed_seconds === 'number'
                        ? event.elapsed_seconds
                        : existing.elapsedSeconds,
                    steps: isDup ? existing.steps : [...existing.steps, nextStep],
                  },
                }
              }),
            )
            continue
          }
          if (event.type === 'task_heartbeat') {
            setConversation((prior) =>
              prior.map((turn, index) => {
                if (index !== prior.length - 1 || turn.role !== 'assistant' || !turn.execution) return turn
                return {
                  ...turn,
                  execution: {
                    ...turn.execution,
                    elapsedSeconds:
                      typeof event.elapsed_seconds === 'number'
                        ? event.elapsed_seconds
                        : turn.execution.elapsedSeconds,
                  },
                }
              }),
            )
            continue
          }
          if (event.type === 'task_completed') {
            activeChatTaskIdRef.current = null
            const termStatus = String(event.status || 'completed')
            void fetchTasks()
            void fetchSystem()
            setConversation((prior) =>
              prior.map((turn, index) => {
                if (index !== prior.length - 1 || turn.role !== 'assistant' || !turn.execution) return turn
                return {
                  ...turn,
                  execution: {
                    ...turn.execution,
                    status: termStatus,
                    completedAt: Date.now(),
                    elapsedSeconds:
                      typeof event.elapsed_seconds === 'number'
                        ? event.elapsed_seconds
                        : turn.execution.elapsedSeconds,
                  },
                }
              }),
            )
            continue
          }
          if (event.type === 'memory_edit') {
            setMemorySyncNonce((n) => n + 1)
            emitCoreEvent({ type: 'subsystem.pulse', sector: 'telemetry' })
            continue
          }
          if (event.type !== 'delta') continue
          const delta = String(event.text || '')
          setConversation((prior) => prior.map((turn, index) => index === prior.length - 1 && turn.role === 'assistant' ? { ...turn, content: turn.content + delta, statusText: undefined } : turn))
          const now = performance.now()
          if (now - lastDeltaEmitRef.current > 90) {
            lastDeltaEmitRef.current = now
            emitCoreEvent({ type: 'conversation.stream', phase: 'delta' })
          }
          setWsVisualizerOverride((cur) => (cur === 'SPEAKING' ? cur : 'RESPONDING'))
          sentenceBuffer += delta
          let isFirst = true
          while (speak) {
            const speechChunk = takeSpeechChunk(sentenceBuffer, false, isFirst)
            if (!speechChunk) break
            queueSpeech(speechChunk.text, run)
            sentenceBuffer = speechChunk.remaining
            isFirst = false
            emitCoreEvent({ type: 'conversation.stream', phase: 'speaking' })
            setWsVisualizerOverride('SPEAKING')
          }
        }
      }
      while (speak) {
        const finalSpeechChunk = takeSpeechChunk(sentenceBuffer, true)
        if (!finalSpeechChunk) break
        queueSpeech(finalSpeechChunk.text, run)
        sentenceBuffer = finalSpeechChunk.remaining
      }
      if (!controller.signal.aborted) {
        completedCleanly = true
        emitCoreEvent({ type: 'conversation.stream', phase: 'done' })
        setWsVisualizerOverride('COMPLETED')
        void fetchModelInfo()
        if (settleTimerRef.current) window.clearTimeout(settleTimerRef.current)
        settleTimerRef.current = window.setTimeout(() => {
          setWsVisualizerOverride((cur) => (cur === 'COMPLETED' ? null : cur))
        }, 1100)
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        failed = true
        emitCoreEvent({ type: 'conversation.stream', phase: 'error' })
        setWsVisualizerOverride('ERROR')
        setLastError(err instanceof Error ? err.message : 'Conversation failed')
      }
    } finally {
      activeChatTaskIdRef.current = null
      if (conversationAbortRef.current === controller) {
        conversationAbortRef.current = null
        setConversationStreaming(false)
        if (!completedCleanly && !failed) {
          setWsVisualizerOverride(null)
        }
      }
    }
  }

  const handleSynthesizeSpeech = async (text: string): Promise<Blob> => {
    const response = await apiClient.stream('/voice/speech', {
      baseUrl: authStatus.backendUrl,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    })
    if (!response.ok) {
      const data = await response.json().catch(() => ({}))
      throw new Error(data.detail || 'Local speech synthesis failed')
    }
    return response.blob()
  }

  const handleModeChange = async (mode: Mode) => {
    if (!authenticated) return
    if (lockPowerDownTimerRef.current) {
      window.clearTimeout(lockPowerDownTimerRef.current)
      lockPowerDownTimerRef.current = null
    }
    setLockPoweringDown(false)

    const isLocked = modes?.offline_lock === 'locked'
    if (mode === 'online' && !isLocked && !providerConfig?.online_ready) {
      setOnlineModalError(null)
      setOnlineModalOpen(true)
      return
    }

    // Optimistic state update removes round-trip delay when switching modes
    setModes((prev) => ({
      mode,
      offline_lock: prev?.offline_lock ?? 'unlocked',
      autonomy_mode: prev?.autonomy_mode ?? 'restricted',
    }))
    setStatus((prev) => (prev ? { ...prev, mode } : prev))
    if (mode === 'local') {
      setModelInfo((prev) =>
        prev
          ? {
              ...prev,
              is_local: true,
              provider: status?.mode_routing?.local?.provider || 'ollama',
              model: status?.mode_routing?.local?.model || (prev.is_local ? prev.model : ''),
            }
          : prev,
      )
    } else if (mode === 'online' && !isLocked && providerConfig?.online_ready) {
      setModelInfo((prev) => ({
        eligible: true,
        provider: providerConfig.active_provider || 'grok',
        selected_provider: providerConfig.active_provider || 'grok',
        model: status?.mode_routing?.online?.model || providerConfig.active_model || 'grok-3-mini',
        is_local: false,
        reason: prev?.reason || 'Cloud execution prioritized in ONLINE mode',
      }))
    } else if (mode === 'auto' && !isLocked && providerConfig?.online_ready && !routingPrefs.prefer_local) {
      setModelInfo((prev) => ({
        eligible: true,
        provider: providerConfig.active_provider || 'grok',
        selected_provider: providerConfig.active_provider || 'grok',
        model: status?.mode_routing?.auto?.model || providerConfig.active_model || 'grok-3-mini',
        is_local: false,
        reason: prev?.reason || 'Balanced cloud route',
      }))
    }
    emitCoreEvent({ type: 'subsystem.pulse', sector: 'mode' })

    try {
      const response = await apiClient.request('/system/modes', {
        baseUrl: authStatus.backendUrl,
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
      })
      if (!response.ok) throw new Error('Failed to change mode')
      const data = await response.json().catch(() => null)
      if (data?.mode) {
        setModes((prev) => ({
          mode: data.mode,
          offline_lock: data.offline_lock ?? 'unlocked',
          autonomy_mode: data.autonomy_mode ?? prev?.autonomy_mode ?? 'restricted',
        }))
      }

      fetchSystem()
      fetchProviderConfig()
      fetchModelInfo()
      refreshSecurityStatus()
    } catch {}
  }

  const handleAutonomyModeChange = async (autonomyMode: AutonomyMode) => {
    if (!authenticated) return
    setModes((prev) => ({
      mode: prev?.mode ?? 'local',
      offline_lock: prev?.offline_lock ?? 'unlocked',
      autonomy_mode: autonomyMode,
    }))
    setStatus((prev) => (prev ? { ...prev, autonomy_mode: autonomyMode } : prev))
    emitCoreEvent({ type: 'subsystem.pulse', sector: 'security' })

    try {
      const response = await apiClient.request('/system/modes', {
        baseUrl: authStatus.backendUrl,
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ autonomy_mode: autonomyMode }),
      })
      if (!response.ok) throw new Error('Failed to change autonomy mode')
      const data = await response.json().catch(() => null)
      if (data?.autonomy_mode) {
        setModes((prev) => ({
          mode: data.mode ?? prev?.mode ?? 'local',
          offline_lock: data.offline_lock ?? prev?.offline_lock ?? 'unlocked',
          autonomy_mode: data.autonomy_mode,
        }))
      }
      fetchSystem()
      refreshSecurityStatus()
    } catch {}
  }

  const handleConnectOnlineProvider = async (
    providerId: string,
    apiKey: string,
    preferredModel?: string,
    appendKey = false,
    baseUrl?: string,
  ) => {
    setOnlineConnecting(true)
    setOnlineModalError(null)
    try {
      const token = await getStoredToken()
      const response = await apiClient.request('/models/providers/config', {
        baseUrl: authStatus.backendUrl,
        token,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: providerId,
          api_key: apiKey,
          ...(baseUrl ? { base_url: baseUrl } : {}),
          activate_online: true,
          preferred_model: preferredModel || null,
          append_key: appendKey,
        }),
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) {
        setOnlineModalError(data.detail || data.error || `Failed to connect provider (${response.status})`)
        return
      }
      setProviderConfig(data)
      if (data.mode) {
        setModes((prev) => ({
          mode: data.mode,
          offline_lock: data.offline_lock || 'unlocked',
          autonomy_mode: data.autonomy_mode ?? prev?.autonomy_mode ?? 'restricted',
        }))
      }
      setOnlineConnecting(false)
      if (!appendKey) {
        setOnlineModalOpen(false)
      }
      emitCoreEvent({ type: 'subsystem.pulse', sector: 'mode' })
      void loadDashboardData(token || undefined, authStatus.backendUrl)
    } catch (err) {
      setOnlineModalError(err instanceof Error ? err.message : 'Unable to reach Sunday backend')
    } finally {
      setOnlineConnecting(false)
    }
  }

  const handleActivateExistingOnline = async (
    providerId: string,
    preferredModel?: string,
    keyId?: string,
  ) => {
    setOnlineConnecting(true)
    setOnlineModalError(null)
    try {
      const token = await getStoredToken()
      const primaryResp = await apiClient.request(`/models/providers/config/${providerId}/primary`, {
        baseUrl: authStatus.backendUrl,
        token,
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...(preferredModel ? { preferred_model: preferredModel } : {}),
          ...(keyId ? { key_id: keyId } : {}),
          activate_online: true,
        }),
      })
      const primaryData = await primaryResp.json().catch(() => ({}))
      if (primaryResp.ok) {
        setProviderConfig(primaryData)
        if (primaryData.mode) {
          setModes((prev) => ({
            mode: primaryData.mode,
            offline_lock: primaryData.offline_lock || prev?.offline_lock || 'unlocked',
            autonomy_mode: primaryData.autonomy_mode ?? prev?.autonomy_mode ?? 'restricted',
          }))
        }
        if (primaryData.active_provider && primaryData.active_model) {
          setModelInfo({
            eligible: true,
            provider: primaryData.active_provider,
            selected_provider: primaryData.active_provider,
            model: primaryData.active_model,
            is_local: false,
            reason: `Primary provider ${primaryData.active_provider} active`,
          })
          setStatus((prev) =>
            prev
              ? {
                  ...prev,
                  mode: primaryData.mode || prev.mode,
                  active_provider: primaryData.active_provider,
                  active_model: primaryData.active_model,
                }
              : prev,
          )
        }
      } else {
        await apiClient.request('/models/routing/preferences', {
          baseUrl: authStatus.backendUrl,
          token,
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            preferred_provider: providerId,
            ...(preferredModel ? { preferred_model: preferredModel } : {}),
            prefer_local: false,
            allow_cloud_fallback: true,
          }),
        })
        const response = await apiClient.request('/system/modes', {
          baseUrl: authStatus.backendUrl,
          token,
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ mode: 'online' }),
        })
        if (!response.ok) {
          const errData = await response.json().catch(() => ({}))
          setOnlineModalError(errData.detail || errData.error || 'Failed to activate Online mode')
          return
        }
      }
      setOnlineConnecting(false)
      if (!keyId) {
        setOnlineModalOpen(false)
      }
      emitCoreEvent({ type: 'subsystem.pulse', sector: 'mode' })
      void loadDashboardData(token || undefined, authStatus.backendUrl)
    } catch (err) {
      setOnlineModalError(err instanceof Error ? err.message : 'Failed to activate Online mode')
    } finally {
      setOnlineConnecting(false)
    }
  }

  const handleRemoveOnlineProvider = async (providerId: string, keyId?: string) => {
    setOnlineRemoving(true)
    setOnlineModalError(null)
    try {
      const token = await getStoredToken()
      const suffix = keyId ? `?key_id=${encodeURIComponent(keyId)}` : ''
      const response = await apiClient.request(`/models/providers/config/${providerId}${suffix}`, {
        baseUrl: authStatus.backendUrl,
        token,
        method: 'DELETE',
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) {
        setOnlineModalError(data.detail || 'Failed to remove provider credential')
        return
      }
      setProviderConfig(data)
      if (data.mode) {
        setModes((prev) => ({
          mode: data.mode,
          offline_lock: data.offline_lock || 'unlocked',
          autonomy_mode: data.autonomy_mode ?? prev?.autonomy_mode ?? 'restricted',
        }))
      }
      setOnlineRemoving(false)
      emitCoreEvent({ type: 'subsystem.pulse', sector: 'mode' })
      void loadDashboardData(token || undefined, authStatus.backendUrl)
    } catch (err) {
      setOnlineModalError(err instanceof Error ? err.message : 'Unable to remove provider credential')
    } finally {
      setOnlineRemoving(false)
    }
  }

  const updateOfflineLock = async (lock: OfflineLock) => {
    if (!authenticated) return
    if (lockPowerDownTimerRef.current) {
      window.clearTimeout(lockPowerDownTimerRef.current)
      lockPowerDownTimerRef.current = null
    }
    const preLockMode = modes?.mode ?? status?.mode ?? 'local'
    const shouldPowerDownThenSwitchLocal =
      lock === 'locked' && (preLockMode === 'online' || preLockMode === 'auto')

    setLockPoweringDown(shouldPowerDownThenSwitchLocal)
    setModes((prev) => ({
      mode: prev?.mode ?? preLockMode,
      offline_lock: lock,
      autonomy_mode: prev?.autonomy_mode ?? 'restricted',
    }))
    setStatus((prev) => (prev ? { ...prev, offline_lock: lock } : prev))
    if (!shouldPowerDownThenSwitchLocal) {
      emitCoreEvent({ type: 'subsystem.pulse', sector: 'security' })
    }

    if (shouldPowerDownThenSwitchLocal) {
      lockPowerDownTimerRef.current = window.setTimeout(async () => {
        lockPowerDownTimerRef.current = null
        setLockPoweringDown(false)
        setModes((prev) => ({
          mode: 'local',
          offline_lock: 'locked',
          autonomy_mode: prev?.autonomy_mode ?? 'restricted',
        }))
        setStatus((prev) => (prev ? { ...prev, mode: 'local', offline_lock: 'locked' } : prev))
        setModelInfo((prev) => (prev ? { ...prev, is_local: true, provider: 'ollama' } : prev))
        emitCoreEvent({ type: 'subsystem.pulse', sector: 'mode' })
        try {
          await apiClient.request('/system/modes', {
            baseUrl: authStatus.backendUrl,
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode: 'local' }),
          })
          fetchSystem()
          fetchProviderConfig()
          fetchModelInfo()
        } catch {}
      }, 1100)
    }

    try {
      const response = await apiClient.request('/system/modes', {
        baseUrl: authStatus.backendUrl,
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ offline_lock: lock }),
      })
      if (!response.ok) throw new Error('Failed to update offline lock')
      fetchSystem()
      fetchProviderConfig()
      fetchModelInfo()
      refreshSecurityStatus()
    } catch {
      if (lockPowerDownTimerRef.current) {
        window.clearTimeout(lockPowerDownTimerRef.current)
        lockPowerDownTimerRef.current = null
      }
      setLockPoweringDown(false)
    }
  }

  const toggleRoutingPref = async (key: keyof RoutingPreferences) => {
    if (!authenticated) return
    const curVal = routingPrefs[key]
    if (typeof curVal !== 'boolean') return
    try {
      const updated = {
        ...routingPrefs,
        [key]: !curVal,
      }
      const response = await apiClient.request('/models/routing/preferences', {
        baseUrl: authStatus.backendUrl,
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(updated),
      })
      if (response.ok) {
        setRoutingPrefs(updated)
        emitCoreEvent({ type: 'subsystem.pulse', sector: 'routing' })
        fetchModelInfo()
      }
    } catch {}
  }

  const handleToggleCatalogModel = async (modelId: string, enabled: boolean) => {
    if (!authenticated) return
    try {
      const response = await apiClient.request('/models/catalog/toggle', {
        baseUrl: authStatus.backendUrl,
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model_id: modelId, enabled }),
      })
      if (response.ok) {
        const data = await response.json()
        if (Array.isArray(data.models)) {
          setCatalogModels(data.models)
        }
        const toggledName = data.model?.name || modelId
        if (!enabled && (conversationModel === modelId || conversationModel === toggledName)) {
          setConversationModel('auto')
        }
        fetchModelInfo()
      }
    } catch {}
  }

  const handleRunPreview = async (prompt: string, category?: string) => {
    if (!authenticated) return
    setPreviewLoading(true)
    try {
      const res = await apiClient.request('/models/routing/preview', {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt, ...(category ? { category } : {}) }),
      })
      if (res.ok) {
        const data = await res.json()
        setPreviewResult({
          eligible: Boolean(data.eligible),
          provider: data.selected_provider || '',
          model: data.selected_model || '',
          is_local: Boolean(data.is_local),
          reason: data.reason || data.error || '',
          error: data.error,
        })
        emitCoreEvent({
          type: 'routing.decision',
          isLocal: Boolean(data.is_local),
          eligible: Boolean(data.eligible),
        })
        fetchModelInfo()
      }
    } catch {} finally {
      setPreviewLoading(false)
    }
  }

  const handleRefreshHealth = async () => {
    if (!authenticated) return
    setHealthRefreshing(true)
    emitCoreEvent({ type: 'retrieval.activity', active: true, source: 'health' })
    try {
      const res = await apiClient.request('/models/health?force_refresh=true', {
        baseUrl: authStatus.backendUrl,
      })
      if (res.ok) {
        setModelHealth(await res.json())
        const [modelsRes, previewRes] = await Promise.all([
          apiClient.request('/models', { baseUrl: authStatus.backendUrl }).catch(() => null),
          apiClient.request('/models/routing/preview?prompt=general%20query', {
            baseUrl: authStatus.backendUrl,
          }).catch(() => null),
        ])
        if (modelsRes?.ok) {
          const modelsData = await modelsRes.json()
          if (Array.isArray(modelsData.provider_details)) {
            setProviders(modelsData.provider_details)
          }
          if (Array.isArray(modelsData.models)) {
            setCatalogModels(modelsData.models)
          }
        }
        if (previewRes?.ok) {
          const previewData = await previewRes.json()
          setModelInfo({
            eligible: Boolean(previewData.eligible),
            provider: previewData.selected_provider || '',
            model: previewData.selected_model || '',
            is_local: Boolean(previewData.is_local),
            reason: previewData.reason || previewData.error || '',
            error: previewData.error,
          })
          setPreviewResult(null)
        }
      }
    } catch {} finally {
      emitCoreEvent({ type: 'retrieval.activity', active: false, source: 'health' })
      setHealthRefreshing(false)
    }
  }

  const handleCancelTask = async (id: string) => {
    if (!authenticated) return
    setLastError(null)
    setTasks((prev) => prev.map((t) => (t.id === id ? { ...t, status: 'cancelled', cancelled: true } : t)))
    try {
      const token = await getStoredToken()
      await cancelTaskData(id, token, authStatus.backendUrl)
      await Promise.all([fetchTasks(), fetchSystem()])
    } catch (err) {
      setLastError(err instanceof Error ? err.message : 'Failed to cancel task')
      void fetchTasks()
    }
  }

  const handleDeleteTask = async (id: string) => {
    if (!authenticated) return
    setTasks((prev) => prev.filter((t) => t.id !== id))
    if (selectedTaskId === id) setSelectedTaskId(null)
    try {
      await apiClient.deleteJson(`/tasks/${id}`, { baseUrl: authStatus.backendUrl })
      await Promise.all([fetchTasks(), fetchSystem()])
    } catch (err) {
      setLastError(err instanceof Error ? err.message : 'Failed to delete task log')
      void fetchTasks()
    }
  }

  const handleClearPastLogs = async () => {
    if (!authenticated || clearingPastLogs) return
    setClearingPastLogs(true)
    setLastError(null)
    try {
      const res = await apiClient.deleteJson<{ deleted?: number; deleted_ids?: string[] }>('/tasks/past-logs', {
        baseUrl: authStatus.backendUrl,
      })
      const deletedSet = new Set(res?.deleted_ids ?? [])
      setTasks((prev) =>
        prev.filter((t) => (deletedSet.size > 0 ? !deletedSet.has(t.id) : !isPastLogTask(t))),
      )
      setSelectedTaskId((cur) => {
        if (!cur) return cur
        if (deletedSet.size > 0) return deletedSet.has(cur) ? null : cur
        const match = tasks.find((t) => t.id === cur)
        return match && isPastLogTask(match) ? null : cur
      })
      await Promise.all([fetchTasks(), fetchSystem()])
    } catch (err) {
      setLastError(err instanceof Error ? err.message : 'Failed to clear past logs')
    } finally {
      setClearingPastLogs(false)
    }
  }

  const handlePauseTask = async (id: string) => {
    if (!authenticated) return
    setLastError(null)
    try {
      await apiClient.request(`/tasks/${id}/pause`, {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
      })
      fetchTasks()
      fetchSystem()
    } catch {}
  }

  const handleResumeTask = async (id: string) => {
    if (!authenticated) return
    setLastError(null)
    try {
      await apiClient.request(`/tasks/${id}/resume`, {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
      })
      fetchTasks()
      fetchSystem()
    } catch {}
  }

  const handleApproveProposal = async (taskId: string, approvalId: string) => {
    if (!authenticated) return
    setBusyApprovalId(approvalId)
    try {
      const res = await apiClient.request(`/tasks/${taskId}/approvals/${approvalId}/approve`, {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_id: isTauriEnvironment() ? 'tauri-desktop' : 'web' }),
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({}))
        setLastError(err.error || `Failed to approve proposal (${res.status})`)
      } else {
        await Promise.all([fetchTasks(), fetchSystem(), fetchApprovalsForTask(taskId)])
      }
    } catch (err) {
      setLastError(err instanceof Error ? err.message : 'Failed to approve proposal')
    } finally {
      setBusyApprovalId(null)
    }
  }

  const handleRejectProposal = async (taskId: string, approvalId: string, reason = 'Rejected by operator') => {
    if (!authenticated) return
    setBusyApprovalId(approvalId)
    try {
      const res = await apiClient.request(`/tasks/${taskId}/approvals/${approvalId}/reject`, {
        baseUrl: authStatus.backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason }),
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({}))
        setLastError(err.error || `Failed to reject proposal (${res.status})`)
      } else {
        await Promise.all([fetchTasks(), fetchSystem(), fetchApprovalsForTask(taskId)])
      }
    } catch (err) {
      setLastError(err instanceof Error ? err.message : 'Failed to reject proposal')
    } finally {
      setBusyApprovalId(null)
    }
  }

  const userDisplayName = getUserDisplayName(authStatus.tokenName)

  const wakeOrb = isTauriEnvironment() ? null : (
    <WakeWordOrb
      authenticated={authenticated}
      backendUrl={authStatus.backendUrl}
      enabled={alwaysOn}
      onSynthesizeSpeech={handleSynthesizeSpeech}
      onModeSwitched={(m) => void handleModeChange(m)}
      onRequireAuth={() => {
        if (!authenticatedRef.current) {
          setShowAuthPage(true)
        }
      }}
    />
  )

  if (bootingBackend && !authenticated && !showAuthPage) {
    return (
      <>
        <div className="min-h-screen bg-background text-foreground flex flex-col items-center justify-center gap-4">
          <SundayBrandMark size={40} />
          <div className="text-[13.5px] text-muted-foreground">Starting Sunday Core &amp; PC Worker…</div>
        </div>
        {wakeOrb}
      </>
    )
  }

  if (showAuthPage) {
    return (
      <>
        <AuthPage
          backendUrl={authStatus.backendUrl}
          backendOnline={backendOnline}
          userName={userDisplayName}
          onAuthenticated={handleAuthenticated}
          onLocalAuthenticated={handleLocalAuthenticated}
        />
        {wakeOrb}
      </>
    )
  }

  const statusSubtitle = !connected
    ? 'Awaiting connection to Sunday loopback backend'
    : effectiveVisualizer === 'EXECUTING'
    ? `Executing ${status?.tasks.running || 1} task${(status?.tasks.running || 1) > 1 ? 's' : ''}`
    : effectiveVisualizer === 'THINKING'
    ? 'Planning and routing your request'
    : effectiveVisualizer === 'ERROR'
    ? 'Attention needed — inspect recent task or system status'
    : modes?.offline_lock === 'locked'
    ? 'Offline Lock active — local-only mode enforced'
    : `Core ready in ${modes?.mode || 'local'} mode`

  const sectionTitle =
    activeSection === 'dashboard'
      ? 'Dashboard'
      : activeSection === 'tasks'
        ? 'Tasks'
        : activeSection === 'live'
          ? 'Live View'
          : activeSection === 'memory'
            ? 'Memory'
            : activeSection === 'models'
              ? 'Models & Routing'
              : activeSection === 'orb'
                ? 'Voice & Orb'
                  : 'System & Security'

  return (
    <div
      className="bg-background min-h-screen flex flex-col md:flex-row text-foreground"
      data-intelligence-mode={visualizerIntelligenceMode}
    >

      {/* Desktop Rail Sidebar */}
      <div className="hidden md:flex">
        <Sidebar
          activeSection={activeSection}
          onSelectSection={handleSelectSection}
          collapsed={sidebarCollapsed}
          onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
          connected={connected}
          authenticated={authenticated}
          intelligenceMode={visualizerIntelligenceMode}
          activeProvider={
            (modelInfo?.eligible && !modelInfo.is_local ? modelInfo.selected_provider : null) ||
            providerConfig?.active_provider ||
            null
          }
          mode={modes?.mode ?? status?.mode ?? null}
          offlineLock={modes?.offline_lock ?? status?.offline_lock ?? null}
          runningTasks={status?.tasks.running ?? 0}
        />
      </div>

      {/* Main OS Viewport */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Persistent Offline Lock Banner */}
        {modes?.offline_lock === 'locked' && (
          <div className="bg-accent/[0.08] border-b border-accent/25 px-4 sm:px-7 py-2.5 text-[13px] text-foreground flex items-center justify-between gap-3 z-30">
            <div className="flex items-center gap-2.5 min-w-0">
              <span className="size-1.5 rounded-full bg-accent shrink-0" />
              <span className="truncate">
                <strong className="font-medium text-accent">OFFLINE LOCK ACTIVE</strong> — External
                cloud requests are blocked (
                {securityStatus?.enforcement_level === 'os_level'
                  ? 'OS Firewall + App'
                  : 'Application-level'}
                ).
              </span>
            </div>
            <Button variant="secondary" size="sm" onClick={() => setShowUnlockModal(true)}>
              Unlock...
            </Button>
          </div>
        )}

        {/* Connect Online Intelligence Modal */}
        <OnlineProviderModal
          open={onlineModalOpen}
          offlineLocked={modes?.offline_lock === 'locked'}
          providerConfig={providerConfig}
          connecting={onlineConnecting}
          removing={onlineRemoving}
          error={onlineModalError}
          onClose={() => {
            setOnlineModalOpen(false)
            setOnlineModalError(null)
          }}
          onConnect={handleConnectOnlineProvider}
          onActivateExisting={handleActivateExistingOnline}
          onRemoveKey={handleRemoveOnlineProvider}
        />

        {/* Unlock Confirmation Dialog */}
        <AlertDialog open={showUnlockModal} onOpenChange={setShowUnlockModal}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle className="text-accent">Disable OFFLINE LOCK?</AlertDialogTitle>
              <AlertDialogDescription>
                Disabling Offline Lock will re-enable external network connectivity according to
                your active mode ({modes?.mode.toUpperCase()}). Application-level enforcement only
                unless elevated Windows Firewall rules are active.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <Button variant="secondary" onClick={() => setShowUnlockModal(false)}>
                Cancel
              </Button>
              <Button
                variant="default"
                onClick={async () => {
                  setShowUnlockModal(false)
                  await updateOfflineLock('unlocked')
                }}
              >
                Confirm Disable
              </Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>

        {/* Flush Top Command Header */}
        <header className="border-b border-border bg-background px-4 sm:px-7 py-3 relative z-20">
          <div className="max-w-[1440px] w-full mx-auto flex flex-col gap-2.5">
            <div className="flex items-center justify-between gap-4">
              <div className="flex items-center gap-3 min-w-0">
                <div className="md:hidden">
                  <SundayBrandMark size={24} tone={visualizerIntelligenceMode} />
                </div>
                <div className="min-w-0">
                  <div className="flex items-center gap-2.5">
                    <h1 className="text-[16px] font-medium text-foreground truncate">
                      {sectionTitle}
                    </h1>
                    <span className="hidden md:inline-flex h-6 items-center gap-1.5 whitespace-nowrap rounded-md border border-border bg-card px-2 text-[11.5px] font-mono text-muted-foreground">
                      <span
                        className={cn(
                          'size-1.5 rounded-full',
                          isAbliteratedActive
                            ? 'bg-red-500'
                            : visualizerIntelligenceMode === 'online'
                              ? 'bg-online'
                              : 'bg-accent',
                        )}
                      />
                      <span>
                        {`${(modes?.mode || 'local').charAt(0).toUpperCase()}${(modes?.mode || 'local').slice(1)}`}
                      </span>
                    </span>
                    <span className="hidden lg:inline text-white/20" aria-hidden="true">·</span>
                    <span className="hidden lg:inline text-[12px] text-muted-foreground truncate">
                      {userDisplayName}
                    </span>
                  </div>
                  <p className="text-[12px] text-muted-foreground mt-0.5 truncate">
                    {statusSubtitle}
                  </p>
                </div>
              </div>

              {/* Right Header Utility Controls */}
              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  role="switch"
                  aria-checked={alwaysOn}
                  aria-label="Toggle Always-On wake mode"
                  disabled={!authenticated || alwaysOnBusy}
                  onClick={() => void handleToggleAlwaysOn(!alwaysOn)}
                  title={
                    alwaysOn
                      ? 'Always-On is ON (click to disable wake word, orb, and background listening)'
                      : 'Always-On is OFF (click to enable wake word and background listening)'
                  }
                  className={cn(
                    'inline-flex items-center gap-2 h-8 px-2.5 rounded-lg border text-[12.5px] font-medium leading-none transition-[background-color,border-color,color] duration-150 ease-sunday disabled:opacity-40 cursor-pointer',
                    alwaysOn
                      ? 'border-white/[0.12] bg-secondary text-foreground hover:bg-[#2a2a2d]'
                      : 'border-border bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  <span
                    className={cn(
                      'size-1.5 rounded-full shrink-0',
                      alwaysOn ? 'bg-positive' : 'bg-muted-foreground/50',
                    )}
                  />
                  <span className="hidden sm:inline leading-none">Always-On</span>
                  <span className="text-[11.5px] font-mono text-muted-foreground leading-none">
                    {alwaysOn ? 'On' : 'Off'}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => setCommandPaletteOpen(true)}
                  className="hidden sm:inline-flex items-center justify-between gap-3 h-8 min-w-[168px] px-2.5 rounded-lg border border-border bg-secondary hover:bg-[#2a2a2d] hover:border-white/[0.16] text-[12.5px] text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                  aria-label="Open command palette"
                  title="Global Command Palette (Ctrl+K)"
                >
                  <span className="inline-flex items-center gap-2">
                    <Command size={14} strokeWidth={1.5} className="text-muted-foreground" />
                    <span>Commands</span>
                  </span>
                  <Kbd>⌘K</Kbd>
                </button>
                {searchOpen ? (
                  <div className="flex items-center gap-1.5 px-3 h-8 rounded-lg border border-white/[0.18] bg-sidebar animate-fade-in">
                    <Search size={14} strokeWidth={1.5} className="text-muted-foreground" />
                    <input
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Filter tasks..."
                      aria-label="Filter tasks"
                      className="w-28 sm:w-44 bg-transparent text-[13px] text-foreground placeholder:text-muted-foreground outline-none"
                      autoFocus
                    />
                    <button
                      type="button"
                      onClick={() => {
                        setSearchOpen(false)
                        setSearchQuery('')
                      }}
                      className="text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                      aria-label="Clear search filter"
                    >
                      <X size={14} strokeWidth={1.5} />
                    </button>
                  </div>
                ) : (
                  <Button
                    variant="secondary"
                    size="icon"
                    onClick={() => setSearchOpen(true)}
                    aria-label="Filter tasks"
                    title="Filter tasks"
                  >
                    <Search size={16} strokeWidth={1.5} />
                  </Button>
                )}

                {/* Live Event Notifications Popover */}
                <Popover open={eventsOpen} onOpenChange={setEventsOpen}>
                  <PopoverTrigger
                    render={
                      <Button
                        variant="secondary"
                        size="icon"
                        className="relative"
                        aria-label="Toggle live events drawer"
                        title="WebSocket events"
                      >
                        <Bell size={16} strokeWidth={1.5} />
                        {wsEvents.length > 0 && (
                          <span className="absolute top-1.5 right-1.5 size-1.5 rounded-full bg-accent" />
                        )}
                      </Button>
                    }
                  />
                  <PopoverContent align="end" className="w-80 p-4">
                    <div className="flex items-center justify-between gap-2 mb-3">
                      <span className="text-[13px] font-medium text-foreground tabular-nums">
                        Live WebSocket Events ({wsEvents.length})
                      </span>
                      <div className="flex items-center gap-1.5">
                        {wsEvents.length > 0 && (
                          <Button
                            variant="outline"
                            size="sm"
                            className="h-6 px-2 text-[11.5px]"
                            onClick={() => setWsEvents([])}
                          >
                            Clear
                          </Button>
                        )}
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          onClick={() => setEventsOpen(false)}
                          aria-label="Close events"
                        >
                          <X size={14} strokeWidth={1.5} />
                        </Button>
                      </div>
                    </div>
                    <div className="max-h-56 overflow-y-auto flex flex-col gap-1.5">
                      {wsEvents.slice(0, 10).map((ev) => (
                        <div
                          key={ev.id}
                          className="p-2.5 rounded-lg border border-border bg-sidebar text-[12px] font-mono"
                        >
                          <div className="flex justify-between text-accent">
                            <span>{ev.type}</span>
                            <span className="text-muted-foreground tabular-nums">
                              {parseUtcDate(ev.timestamp).toLocaleTimeString()}
                            </span>
                          </div>
                          {ev.task_id && (
                            <div className="text-muted-foreground truncate mt-0.5">
                              task: {ev.task_id}
                            </div>
                          )}
                        </div>
                      ))}
                      {wsEvents.length === 0 && (
                        <p className="text-[12.5px] text-muted-foreground">
                          No events emitted in this session yet.
                        </p>
                      )}
                    </div>
                  </PopoverContent>
                </Popover>

                <Button
                  variant="secondary"
                  size="sm"
                  onClick={handleLogout}
                  title="Logout and clear session token"
                >
                  <LogOut size={15} strokeWidth={1.5} />
                  <span className="hidden sm:inline">Logout</span>
                </Button>
              </div>
            </div>

            {/* Mobile Section Navigation (< md) */}
            <nav
              className="flex md:hidden items-center gap-1.5 overflow-x-auto pb-1"
              aria-label="Mobile Navigation"
            >
              {[
                { id: 'dashboard' as const, label: 'Dashboard', icon: LayoutDashboard },
                { id: 'tasks' as const, label: 'Tasks', icon: ListChecks },
                { id: 'live' as const, label: 'Live View', icon: Monitor },
                { id: 'memory' as const, label: 'Memory', icon: Share2 },
                { id: 'models' as const, label: 'Models', icon: Cpu },
                { id: 'orb' as const, label: 'Orb', icon: Radio },
                { id: 'security' as const, label: 'Security', icon: ShieldCheck },
              ].map((item) => {
                const Icon = item.icon
                const active = activeSection === item.id
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => handleSelectSection(item.id)}
                    className={cn(
                      'px-3 h-8 rounded-lg text-[12.5px] font-medium flex items-center gap-1.5 border shrink-0 transition-colors cursor-pointer',
                      active
                        ? 'border-white/[0.16] bg-secondary text-foreground'
                        : 'border-border bg-transparent text-muted-foreground hover:text-foreground',
                    )}
                  >
                    <Icon size={15} strokeWidth={1.5} />
                    <span>{item.label}</span>
                  </button>
                )
              })}
            </nav>
          </div>
        </header>

        {/* Active Section Body */}
        <main className="flex-1 px-4 sm:px-7 py-6 max-w-[1440px] w-full mx-auto">
          <div ref={mainSectionRef} className="flex flex-col gap-6">
            <div
              className={activeSection === 'dashboard' ? 'block' : 'hidden'}
              aria-hidden={activeSection !== 'dashboard'}
            >
              {visualizerVersion === 'v2' ? (
                <NeuralBrainVisualizerV2
                  active={activeSection === 'dashboard'}
                  visualizer={effectiveVisualizer}
                  intelligenceMode={coreIntelligenceMode}
                  abliterated={isAbliteratedActive}
                  providerConfig={providerConfig}
                  coreEvent={coreEvent}
                  connected={connected}
                  authenticated={authenticated}
                  status={status}
                  modes={modes}
                  tasks={tasks}
                  modelInfo={modelInfo}
                  modelHealth={modelHealth}
                  routingPrefs={routingPrefs}
                  securityStatus={securityStatus}
                  wsEventCount={wsEvents.length}
                  visualizerVersion={visualizerVersion}
                  onToggleVisualizerVersion={toggleVisualizerVersion}
                  onNavigate={handleSelectSection}
                  onModeChange={handleModeChange}
                  onAutonomyModeChange={handleAutonomyModeChange}
                  onOpenProviderModal={() => {
                    setOnlineModalError(null)
                    setOnlineModalOpen(true)
                  }}
                  onRequestLockToggle={() => {
                    if (modes?.offline_lock === 'locked') {
                      setShowUnlockModal(true)
                    } else {
                      updateOfflineLock('locked')
                    }
                  }}
                  onFocusCommand={() => {
                    notifyUserPresence('focus')
                    commandInputRef.current?.focus()
                    commandInputRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
                  }}
                  onScrollToActivity={() => {
                    activitySectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                  }}
                />
              ) : (
                <NeuralBrainVisualizer
                  active={activeSection === 'dashboard'}
                  visualizer={effectiveVisualizer}
                  intelligenceMode={coreIntelligenceMode}
                  abliterated={isAbliteratedActive}
                  providerConfig={providerConfig}
                  coreEvent={coreEvent}
                  connected={connected}
                  authenticated={authenticated}
                  status={status}
                  modes={modes}
                  tasks={tasks}
                  modelInfo={modelInfo}
                  modelHealth={modelHealth}
                  routingPrefs={routingPrefs}
                  securityStatus={securityStatus}
                  wsEventCount={wsEvents.length}
                  onNavigate={handleSelectSection}
                  onModeChange={handleModeChange}
                  onAutonomyModeChange={handleAutonomyModeChange}
                  onOpenProviderModal={() => {
                    setOnlineModalError(null)
                    setOnlineModalOpen(true)
                  }}
                  onRequestLockToggle={() => {
                    if (modes?.offline_lock === 'locked') {
                      setShowUnlockModal(true)
                    } else {
                      updateOfflineLock('locked')
                    }
                  }}
                  onFocusCommand={() => {
                    notifyUserPresence('focus')
                    commandInputRef.current?.focus()
                    commandInputRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
                  }}
                  onScrollToActivity={() => {
                    activitySectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                  }}
                />
              )}
            </div>

          {activeSection === 'dashboard' && (
            <>
              <ConversationPanel
                enabled={authenticated}
                voiceAvailable={voiceAvailable}
                operatingMode={modes?.mode ?? 'local'}
                autonomyMode={modes?.autonomy_mode ?? 'restricted'}
                offlineLocked={modes?.offline_lock === 'locked'}
                intelligenceMode={isOnlineIntelligenceActive ? 'online' : 'local'}
                localModels={localConversationModels}
                onlineModels={onlineModels}
                tasks={tasks}
                wsEvents={wsEvents}
                selectedTaskId={selectedTaskId}
                onAutonomyModeChange={handleAutonomyModeChange}
                onModeChange={handleModeChange}
                onClearConversation={() => {
                  setConversation([])
                  conversationIdRef.current = null
                  setConversationId(null)
                }}
                onClearEvents={() => setWsEvents([])}
                onToggleEvents={() => setEventsOpen((o) => !o)}
                onNavigate={handleSelectSection}
                onTranscribe={handleVoiceTranscribe}
                onSend={handleConversation}
                onStop={stopConversation}
                onSelectTask={(tid) => {
                  setSelectedTaskId(tid)
                  activitySectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                }}
                model={conversationModel}
                onModelChange={setConversationModel}
                turns={conversation}
                streaming={conversationStreaming}
                speaking={assistantSpeaking}
              />
              <TasksWorkspace
                mode="compact"
                authenticated={authenticated}
                tasks={tasks}
                wsEvents={wsEvents}
                selectedTaskId={selectedTaskId}
                onSelectTask={setSelectedTaskId}
                onClearSelection={() => setSelectedTaskId(null)}
                newTask={newTask}
                onNewTaskChange={(val) => {
                  setNewTask(val)
                  if (val.trim().length > 0) notifyUserPresence('typing')
                }}
                taskType={taskType}
                onTaskTypeChange={setTaskType}
                onSubmitTask={handleSubmitTask}
                onPauseTask={handlePauseTask}
                onResumeTask={handleResumeTask}
                onCancelTask={handleCancelTask}
                onDeleteTask={handleDeleteTask}
                onClearPastLogs={handleClearPastLogs}
                clearingPastLogs={clearingPastLogs}
                approvals={taskApprovals}
                busyApprovalId={busyApprovalId}
                onApproveProposal={handleApproveProposal}
                onRejectProposal={handleRejectProposal}
                visualizer={effectiveVisualizer}
                lastError={lastError}
                searchQuery={searchQuery}
                commandInputRef={commandInputRef}
                activitySectionRef={activitySectionRef}
                ttsAvailable={ttsAvailable}
                onSynthesizeSpeech={handleSynthesizeSpeech}
              />
            </>
          )}

          {activeSection === 'tasks' && (
            <>
            <ConversationPanel
              enabled={authenticated}
              voiceAvailable={voiceAvailable}
              operatingMode={modes?.mode ?? 'local'}
              autonomyMode={modes?.autonomy_mode ?? 'restricted'}
              offlineLocked={modes?.offline_lock === 'locked'}
              intelligenceMode={isOnlineIntelligenceActive ? 'online' : 'local'}
              localModels={localConversationModels}
              onlineModels={onlineModels}
              tasks={tasks}
              wsEvents={wsEvents}
              selectedTaskId={selectedTaskId}
              onAutonomyModeChange={handleAutonomyModeChange}
              onModeChange={handleModeChange}
              onClearConversation={() => setConversation([])}
              onClearEvents={() => setWsEvents([])}
              onToggleEvents={() => setEventsOpen((o) => !o)}
              onNavigate={handleSelectSection}
              onTranscribe={handleVoiceTranscribe}
              onSend={handleConversation}
              onStop={stopConversation}
              onSelectTask={(tid) => {
                setSelectedTaskId(tid)
                activitySectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
              }}
              model={conversationModel}
              onModelChange={setConversationModel}
              turns={conversation}
              streaming={conversationStreaming}
              speaking={assistantSpeaking}
            />
            <TasksWorkspace
              mode="full"
              authenticated={authenticated}
              backendUrl={authStatus.backendUrl}
              tasks={tasks}
              wsEvents={wsEvents}
              selectedTaskId={selectedTaskId}
              onSelectTask={setSelectedTaskId}
              onClearSelection={() => setSelectedTaskId(null)}
              newTask={newTask}
              onNewTaskChange={setNewTask}
              taskType={taskType}
              onTaskTypeChange={setTaskType}
              onSubmitTask={handleSubmitTask}
              onPauseTask={handlePauseTask}
              onResumeTask={handleResumeTask}
              onCancelTask={handleCancelTask}
              onDeleteTask={handleDeleteTask}
              onClearPastLogs={handleClearPastLogs}
              clearingPastLogs={clearingPastLogs}
              approvals={taskApprovals}
              busyApprovalId={busyApprovalId}
              onApproveProposal={handleApproveProposal}
              onRejectProposal={handleRejectProposal}
              visualizer={effectiveVisualizer}
              lastError={lastError}
              searchQuery={searchQuery}
              commandInputRef={commandInputRef}
              activitySectionRef={activitySectionRef}
              ttsAvailable={ttsAvailable}
              onSynthesizeSpeech={handleSynthesizeSpeech}
            />
            </>
          )}

          {activeSection === 'memory' && (
            <MemoryGraphPanel
              authenticated={authenticated}
              backendUrl={authStatus.backendUrl}
              userName={userDisplayName}
              syncNonce={memorySyncNonce}
            />
          )}

          {activeSection === 'models' && (
            <ModelsRoutingPanel
              authenticated={authenticated}
              backendUrl={authStatus.backendUrl}
              intelligenceMode={visualizerIntelligenceMode}
              providerConfig={providerConfig}
              modelInfo={modelInfo}
              routingPrefs={routingPrefs}
              providers={providers}
              catalogModels={catalogModels}
              modelHealth={modelHealth}
              routingHistory={routingHistory}
              previewResult={previewResult}
              previewLoading={previewLoading}
              healthRefreshing={healthRefreshing}
              onTogglePref={toggleRoutingPref}
              onToggleCatalogModel={handleToggleCatalogModel}
              onRefreshHealth={handleRefreshHealth}
              onRunPreview={handleRunPreview}
              onOpenProviderModal={() => {
                setOnlineModalError(null)
                setOnlineModalOpen(true)
              }}
              onConnectOnlineProvider={handleConnectOnlineProvider}
              onActivateOnlineProvider={handleActivateExistingOnline}
              onRemoveOnlineProvider={handleRemoveOnlineProvider}
              onlineBusy={onlineConnecting || onlineRemoving}
              onlineError={onlineModalError}
            />
          )}

          {activeSection === 'orb' && (
            <OrbSettingsPanel
              authenticated={authenticated}
              backendUrl={authStatus.backendUrl}
              alwaysOn={alwaysOn}
              alwaysOnBusy={alwaysOnBusy}
              onToggleAlwaysOn={(next) => void handleToggleAlwaysOn(next)}
              holdToTalk={holdToTalk}
              holdToTalkBusy={holdToTalkBusy}
              onToggleHoldToTalk={(next) => void handleToggleHoldToTalk(next)}
            />
          )}

          {activeSection === 'live' && (
            <RemoteStreamPanel
              authenticated={authenticated}
              backendUrl={authStatus.backendUrl}
              pairedDevices={pairedDevices}
              onRefreshDevices={refreshSecurityStatus}
            />
          )}

          {activeSection === 'security' && (
            <SystemSecurityPanel
              authenticated={authenticated}
              connected={connected}
              backendUrl={authStatus.backendUrl}
              intelligenceMode={visualizerIntelligenceMode}
              providerConfig={providerConfig}
              status={status}
              modes={modes}
              securityStatus={securityStatus}
              pairedDevices={pairedDevices}
              systemCapabilities={systemCapabilities}
              capabilitySummary={capabilitySummary}
              refreshingSecurity={refreshingSecurity}
              lastDevicesRefreshedAt={lastDevicesRefreshedAt}
              devicesError={devicesError}
              activePairingChallenge={activePairingChallenge}
              rotatedCredential={rotatedCredential}
              onModeChange={handleModeChange}
              onAutonomyModeChange={handleAutonomyModeChange}
              onOpenProviderModal={() => {
                setOnlineModalError(null)
                setOnlineModalOpen(true)
              }}
              onRequestLock={() => updateOfflineLock('locked')}
              onRequestUnlock={() => setShowUnlockModal(true)}
              onRefreshSecurity={refreshSecurityStatus}
              alwaysOn={alwaysOn}
              alwaysOnBusy={alwaysOnBusy}
              onToggleAlwaysOn={(next) => void handleToggleAlwaysOn(next)}
              holdToTalk={holdToTalk}
              holdToTalkBusy={holdToTalkBusy}
              onToggleHoldToTalk={(next) => void handleToggleHoldToTalk(next)}
              onCreatePairingChallenge={handleCreatePairingChallenge}
              onRevokeDevice={handleRevokeDevice}
              onRotateDeviceCredential={handleRotateDeviceCredential}
              onLogout={handleLogout}
            />
          )}
          </div>
        </main>
      </div>
      <CommandPalette
        open={commandPaletteOpen}
        onClose={() => setCommandPaletteOpen(false)}
        onNavigate={handleSelectSection}
        onFocusCommand={() => {
          handleSelectSection('dashboard')
          setTimeout(() => commandInputRef.current?.focus(), 40)
        }}
        onToggleAlwaysOn={() => void handleToggleAlwaysOn(!alwaysOn)}
        alwaysOn={alwaysOn}
        offlineLocked={modes?.offline_lock === 'locked'}
        onToggleOfflineLock={() => {
          if (modes?.offline_lock === 'locked') {
            setShowUnlockModal(true)
          } else {
            updateOfflineLock('locked')
          }
        }}
        onRefreshHealth={() => void handleRefreshHealth()}
        onOpenOnlineModal={() => {
          setOnlineModalError(null)
          setOnlineModalOpen(true)
        }}
        visualizerVersion={visualizerVersion}
        onToggleVisualizerVersion={toggleVisualizerVersion}
      />
      {wakeOrb}
    </div>
  )
}

export default App
