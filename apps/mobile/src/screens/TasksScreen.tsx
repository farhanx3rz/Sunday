import React, { useEffect, useState } from 'react'
import {
  ChevronDown,
  ChevronUp,
  Code2,
  Lock,
  Monitor,
  Pause,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Square,
  Terminal,
  Trash2,
  XCircle,
} from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { isPastLogTask, isPriorSessionTask, parseUtcDate, type Task } from '../api/types'
import { useSundayStore } from '../state/store'

type TaskFilter = 'active' | 'waiting_approval' | 'past_logs'

const ACTIVE_STATUSES = ['running', 'verifying', 'queued', 'planning', 'paused']

interface TaskPlanDetails {
  steps: Array<Record<string, unknown>>
  invocations: Array<Record<string, unknown>>
  loading?: boolean
  error?: string | null
}

interface TasksScreenProps {
  onOpenApprovals: () => void
}

export const TasksScreen: React.FC<TasksScreenProps> = ({ onOpenApprovals }) => {
  const { tasks, devices, pendingApprovals, systemStatus, currentOperation, reconcile, loading } =
    useSundayStore()
  const [filter, setFilter] = useState<TaskFilter>('active')
  const [prompt, setPrompt] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null)
  const [detailsMap, setDetailsMap] = useState<Record<string, TaskPlanDetails>>({})
  const [clearingLogs, setClearingLogs] = useState(false)
  const [busyActionId, setBusyActionId] = useState<string | null>(null)
  const [visibleLimit, setVisibleLimit] = useState(40)

  useEffect(() => {
    setVisibleLimit(40)
  }, [filter])

  const onlinePc = devices.find((d) => !d.revoked && d.online)
  const autonomy = systemStatus?.autonomy_mode ?? 'restricted'
  const offlineLocked = systemStatus?.offline_lock === 'locked'

  const activeTasks = tasks.filter(
    (t) => !isPriorSessionTask(t) && ACTIVE_STATUSES.includes(t.status.toLowerCase()),
  )
  const approvalTasks = tasks.filter(
    (t) => !isPriorSessionTask(t) && t.status.toLowerCase() === 'waiting_approval',
  )
  const pastLogTasks = tasks.filter((t) => isPastLogTask(t))

  const filteredTasks =
    filter === 'active'
      ? activeTasks
      : filter === 'waiting_approval'
        ? approvalTasks
        : pastLogTasks

  const activeTask = filter === 'past_logs' ? undefined : filteredTasks[0]
  const showActiveCard = Boolean(activeTask)
  const listTasks =
    showActiveCard && activeTask ? filteredTasks.filter((t) => t.id !== activeTask.id) : filteredTasks
  const visibleListTasks = listTasks.slice(0, visibleLimit)
  const remainingTasks = Math.max(0, listTasks.length - visibleListTasks.length)

  const activeCount = activeTasks.length
  const approvalCount = pendingApprovals.length > 0 ? pendingApprovals.length : approvalTasks.length
  const pastLogsCount = pastLogTasks.length
  const completedCount = pastLogTasks.filter((t) => t.status.toLowerCase() === 'completed').length

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = prompt.trim()
    if (!clean || submitting) return
    setSubmitting(true)
    setError(null)
    try {
      await apiClient.postJson<Task>('/tasks', {
        user_request: clean,
        task_type: 'unknown',
        auto_execute: true,
        source: 'mobile',
      })
      setPrompt('')
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to submit task.')
    } finally {
      setSubmitting(false)
    }
  }

  const handleAction = async (taskId: string, action: 'cancel' | 'pause' | 'resume') => {
    if (busyActionId === taskId) return
    setBusyActionId(taskId)
    setError(null)
    try {
      await apiClient.postJson(`/tasks/${taskId}/${action}`, {})
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to ${action} task.`)
    } finally {
      setBusyActionId(null)
    }
  }

  const handleDeleteTask = async (taskId: string) => {
    if (busyActionId === taskId) return
    setBusyActionId(taskId)
    setError(null)
    try {
      await apiClient.deleteJson(`/tasks/${taskId}`)
      if (expandedTaskId === taskId) setExpandedTaskId(null)
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to delete task log.')
    } finally {
      setBusyActionId(null)
    }
  }

  const handleClearPastLogs = async () => {
    if (clearingLogs) return
    setClearingLogs(true)
    setError(null)
    try {
      await apiClient.deleteJson('/tasks/past-logs')
      setExpandedTaskId(null)
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to clear past logs.')
    } finally {
      setClearingLogs(false)
    }
  }

  const toggleInspect = async (taskId: string) => {
    if (expandedTaskId === taskId) {
      setExpandedTaskId(null)
      return
    }
    setExpandedTaskId(taskId)
    setDetailsMap((prev) => ({
      ...prev,
      [taskId]: {
        steps: prev[taskId]?.steps ?? [],
        invocations: prev[taskId]?.invocations ?? [],
        loading: true,
        error: null,
      },
    }))
    try {
      const [planRes, stepsRes] = await Promise.all([
        apiClient.getJson<{ steps?: Array<Record<string, unknown>> }>(`/tasks/${taskId}/plan`),
        apiClient.getJson<{ invocations?: Array<Record<string, unknown>> }>(`/tasks/${taskId}/steps`),
      ])
      setDetailsMap((prev) => ({
        ...prev,
        [taskId]: {
          steps: planRes.steps ?? [],
          invocations: stepsRes.invocations ?? [],
          loading: false,
          error: null,
        },
      }))
    } catch (err) {
      setDetailsMap((prev) => ({
        ...prev,
        [taskId]: {
          steps: prev[taskId]?.steps ?? [],
          invocations: prev[taskId]?.invocations ?? [],
          loading: false,
          error: err instanceof Error ? err.message : 'Unable to fetch execution steps.',
        },
      }))
    }
  }

  return (
    <div className="space-y-4 pb-6 overflow-x-hidden">
      {/* Top Command & Metrics Header */}
      <div className="flex flex-col gap-1">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-[#f5a623]" />
            <span className="font-mono text-[11.5px] text-[#f5a623] font-medium">
              Automation engine
            </span>
          </div>
          <div className="flex items-center gap-1.5 px-2.5 py-0.5 rounded-md bg-card border border-border">
            <Lock size={11} strokeWidth={1.5} className="text-[#4cc38a]" />
            <span className="font-mono text-[10.5px] text-secondary-foreground">
              {autonomy === 'full_autonomy' ? 'Full Autonomy' : 'Sandboxed Runtime'}
            </span>
          </div>
        </div>

        <div className="flex items-center justify-between gap-2">
          <div>
            <h1 className="font-display text-[22px] text-foreground font-medium tracking-[-0.015em]">
              Active Tasks
            </h1>
            <span className="font-mono text-[11px] text-muted-foreground">
              Node: {(onlinePc?.name || 'Sunday-Core')}
              {onlinePc ? ' · Online' : ' · Core only'}
            </span>
          </div>
          <button
            type="button"
            onClick={() => void reconcile()}
            aria-label="Refresh tasks"
            className="size-11 rounded-xl border border-border bg-card flex items-center justify-center text-muted-foreground hover:text-foreground transition-colors sunday-press shrink-0"
          >
            <RefreshCw size={16} strokeWidth={1.5} className={loading ? 'animate-spin motion-reduce:animate-none' : ''} />
          </button>
        </div>
      </div>

      {pendingApprovals.length > 0 && (
          <button
            type="button"
            onClick={onOpenApprovals}
            className="w-full rounded-xl border border-[#f5a623]/30 bg-[#f5a623]/10 px-4 py-3 flex items-center justify-between gap-2 text-[13px] text-[#f5a623] font-medium"
          >
            <span className="flex items-center gap-2 min-w-0">
              <ShieldAlert size={16} strokeWidth={1.5} className="shrink-0" />
              <span className="truncate">{pendingApprovals.length} pending approval{pendingApprovals.length > 1 ? 's' : ''} waiting</span>
            </span>
            <span className="font-mono text-[11.5px] shrink-0 whitespace-nowrap">Review</span>
          </button>
      )}

      {/* New Workflow / Task Composer */}
      <form onSubmit={handleSubmit} className="flex gap-2">
        <div className="border border-border bg-card flex-1 min-w-0 flex items-center rounded-xl px-3 min-h-[44px] focus-within:border-white/[0.25] transition-colors">
          <span className="font-mono text-[12px] text-accent mr-2 select-none">›_</span>
          <input
            type="text"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="Dispatch task to Sunday Core or PC..."
            aria-label="Dispatch task"
            className="flex-1 min-w-0 min-h-[44px] bg-transparent text-[16px] text-foreground placeholder:text-muted-foreground focus:outline-none"
          />
        </div>
        <button
          type="submit"
          disabled={submitting || !prompt.trim()}
          aria-label="Create task"
          className="sunday-btn-primary min-h-[44px] px-4 rounded-xl text-[13px] flex items-center gap-1.5 disabled:opacity-40 shrink-0"
        >
          <Plus size={15} strokeWidth={1.75} />
          <span>Run</span>
        </button>
      </form>

      {error && <div className="text-xs text-destructive">{error}</div>}

      {/* Filter Pills Bar */}
      <div className="grid grid-cols-3 gap-1.5 py-0.5">
        {(
          [
            ['active', `Active (${activeCount})`],
            ['waiting_approval', `Approvals (${approvalCount})`],
            ['past_logs', `Past Logs (${pastLogsCount})`],
          ] as Array<[TaskFilter, string]>
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setFilter(key)}
            className={`min-h-[44px] px-2 py-1.5 rounded-xl font-mono text-[11px] tabular-nums transition-colors flex items-center justify-center gap-1 border truncate sunday-press ${
              filter === key
                ? 'bg-secondary border-white/[0.18] text-accent font-medium'
                : 'bg-card border-border text-muted-foreground hover:text-foreground'
            }`}
          >
            {key === 'active' && <span className="size-1.5 rounded-full bg-accent shrink-0" />}
            <span className="truncate">{label}</span>
          </button>
        ))}
      </div>

      {/* Primary Active Execution Card */}
      {showActiveCard && activeTask && (
        <div className="border border-border bg-card flex flex-col rounded-2xl overflow-hidden">
          <div className="flex flex-col p-3.5 bg-sidebar gap-2.5 border-b border-border">
            <div className="flex items-start justify-between gap-2">
              <div className="flex flex-col gap-1 min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md bg-background border border-border text-[#f5a623] font-mono text-[11px] font-medium capitalize">
                    <span className="size-1.5 rounded-full bg-[#f5a623]" />
                    {activeTask.status}
                  </span>
                  <span className="font-mono text-[11px] text-sky-400 flex items-center gap-1">
                    <Monitor size={12} strokeWidth={1.5} />
                    {onlinePc?.name || 'Sunday Core'}
                  </span>
                </div>
                <h3 className="font-display text-[15.5px] text-foreground font-medium truncate pt-0.5">
                  {activeTask.user_request}
                </h3>
              </div>
              <span className="font-mono text-[11px] text-muted-foreground bg-background border border-border px-2 py-1 rounded-md shrink-0 tabular-nums">
                {parseUtcDate(activeTask.updated_at).toLocaleTimeString([], {
                  hour: '2-digit',
                  minute: '2-digit',
                })}
              </span>
            </div>

            <div className="w-full h-1.5 rounded-full bg-background overflow-hidden">
              <div
                className="h-full bg-[#f5a623] rounded-full transition-[width] duration-300 ease-sunday"
                style={{
                  width:
                    activeTask.status.toLowerCase() === 'verifying'
                      ? '85%'
                      : activeTask.status.toLowerCase() === 'running'
                        ? '60%'
                        : '30%',
                }}
              />
            </div>
          </div>

          {/* Live Execution Console Log */}
          <div className="p-3 bg-background flex flex-col gap-1.5 font-mono text-[11px]">
            <div className="flex items-center justify-between text-muted-foreground pb-0.5">
              <span className="flex items-center gap-1.5">
                <Terminal size={12} strokeWidth={1.5} className="text-[#4cc38a]" />
                Engine stream
              </span>
              <span className="text-[#4cc38a] text-[10.5px]">
                Sandbox: {offlineLocked ? 'Air-gap' : 'Isolated'}
              </span>
            </div>
            <div className="flex flex-col gap-1 text-secondary-foreground">
              <div className="flex items-center gap-1.5">
                <span className="text-[#f5a623]">›</span>
                <span className="truncate">
                  {currentOperation || `Task ${activeTask.id.slice(0, 8)} (${activeTask.task_type})`}
                </span>
              </div>
              {activeTask.result && (
                <div className="flex items-center gap-1.5 text-sky-400">
                  <span className="text-[#f5a623]">›</span>
                  <span className="truncate">{activeTask.result}</span>
                </div>
              )}
              {activeTask.error && (
                <div className="flex items-center gap-1.5 text-[#f28b8f]">
                  <span className="text-[#f28b8f]">›</span>
                  <span className="truncate">{activeTask.error}</span>
                </div>
              )}
            </div>
          </div>

          <div className="grid grid-cols-3 gap-2 p-3 border-t border-border">
            {activeTask.status.toLowerCase() === 'waiting_approval' ? (
              <button
                type="button"
                onClick={onOpenApprovals}
                className="min-h-[44px] py-2 rounded-xl bg-accent/12 border border-accent/30 hover:bg-accent/20 text-accent font-mono text-[11.5px] flex items-center justify-center gap-1 sunday-press transition-colors"
              >
                <ShieldAlert size={14} strokeWidth={1.5} /> Review
              </button>
            ) : activeTask.status.toLowerCase() === 'paused' ? (
              <button
                type="button"
                disabled={busyActionId === activeTask.id}
                onClick={() => void handleAction(activeTask.id, 'resume')}
                className="min-h-[44px] py-2 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-online font-mono text-[11.5px] flex items-center justify-center gap-1 sunday-press transition-colors disabled:opacity-40"
              >
                <Play size={14} strokeWidth={1.5} /> Resume
              </button>
            ) : (
              <button
                type="button"
                disabled={activeTask.status.toLowerCase() !== 'running' || busyActionId === activeTask.id}
                title={activeTask.status.toLowerCase() === 'running' ? 'Pause running task' : 'Only running tasks can be paused'}
                onClick={() => void handleAction(activeTask.id, 'pause')}
                className="min-h-[44px] py-2 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground font-mono text-[11.5px] flex items-center justify-center gap-1 sunday-press transition-colors disabled:opacity-40 disabled:pointer-events-none"
              >
                <Pause size={14} strokeWidth={1.5} /> Pause
              </button>
            )}
            <button
              type="button"
              onClick={() => void toggleInspect(activeTask.id)}
              aria-expanded={expandedTaskId === activeTask.id}
              className={`min-h-[44px] py-2 rounded-xl font-mono text-[11.5px] border flex items-center justify-center gap-1 sunday-press transition-colors ${
                expandedTaskId === activeTask.id
                  ? 'bg-secondary text-accent border-accent/35'
                  : 'bg-secondary hover:bg-[#2a2a2d] border-border text-foreground'
              }`}
            >
              <Code2 size={14} strokeWidth={1.5} /> Inspect
            </button>
            <button
              type="button"
              disabled={busyActionId === activeTask.id}
              onClick={() => void handleAction(activeTask.id, 'cancel')}
              className="min-h-[44px] py-2 rounded-xl bg-destructive/15 border border-destructive/30 hover:bg-destructive/25 text-destructive-foreground font-mono text-[11.5px] flex items-center justify-center gap-1 sunday-press transition-colors disabled:opacity-40"
            >
              <XCircle size={14} strokeWidth={1.5} /> Stop
            </button>
          </div>

          {expandedTaskId === activeTask.id && (
            <div className="mx-3 mb-3 rounded-lg border border-[#292d33] bg-[#0d0e10] p-3 space-y-2 text-[11px]">
              <div className="flex items-center justify-between gap-2 font-mono text-[10px] text-[#94a3b8]">
                <span>ID: {activeTask.id.slice(0, 8)} · {activeTask.status.toUpperCase()}</span>
                <span>{parseUtcDate(activeTask.created_at).toLocaleString()}</span>
              </div>
              <div className="font-mono font-semibold text-[#e3e2e5]">
                Execution Steps ({detailsMap[activeTask.id]?.steps?.length ?? 0})
              </div>
              {detailsMap[activeTask.id]?.loading ? (
                <div className="text-[#94a3b8]">Loading execution details…</div>
              ) : detailsMap[activeTask.id]?.error ? (
                <div className="text-[#ffb4ab]">{detailsMap[activeTask.id]?.error}</div>
              ) : detailsMap[activeTask.id]?.steps && detailsMap[activeTask.id].steps.length > 0 ? (
                <ul className="space-y-1 text-[#c1c7d2]">
                  {detailsMap[activeTask.id].steps.map((s, idx) => (
                    <li key={idx} className="break-words">
                      • {String(s.description || s.tool_id || s.action || JSON.stringify(s))}
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="text-[#94a3b8]">No plan steps recorded yet.</div>
              )}
              {detailsMap[activeTask.id]?.invocations && detailsMap[activeTask.id].invocations.length > 0 && (
                <>
                  <div className="font-mono font-semibold text-[#e3e2e5] pt-1">
                    Tool Invocations ({detailsMap[activeTask.id].invocations.length})
                  </div>
                  <ul className="space-y-1 text-[#94a3b8]">
                    {detailsMap[activeTask.id].invocations.map((inv, idx) => (
                      <li key={idx} className="font-mono text-[10.5px] break-words">
                        {String(inv.tool_id || 'tool')} — {String(inv.status || 'ok')}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
        </div>
      )}

      {/* Automation Sandbox Safety Banner */}
      <div className="flex items-center gap-3 p-3.5 rounded-2xl bg-card border border-border">
        <div className="w-9 h-9 rounded-xl bg-secondary border border-border flex items-center justify-center shrink-0 text-accent">
          <ShieldCheck size={18} />
        </div>
        <div className="flex flex-col min-w-0">
          <span className="text-[12.5px] text-foreground font-medium truncate">
            {offlineLocked ? 'Offline Safety Shield Active' : 'Permission Broker Guardrails Active'}
          </span>
          <span className="font-mono text-[10px] text-muted-foreground truncate">
            {autonomy === 'full_autonomy'
              ? 'Autonomous execution policy active across paired PC workspace'
              : 'Restricted mode: sensitive host actions require cryptographic approval'}
          </span>
        </div>
      </div>

      {/* Task Queue & History Section */}
      <div className="flex flex-col gap-2 pt-1">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="font-display text-[17px] text-foreground font-medium tracking-tight">
              {filter === 'past_logs' ? 'Past Logs' : filter === 'waiting_approval' ? 'Pending Approvals' : 'Active Queue'}
            </span>
            <span className="px-2 py-0.5 rounded-full bg-secondary border border-border text-secondary-foreground font-mono text-[10px] tabular-nums">
              {filter === 'past_logs' ? `${completedCount} Done` : `${filteredTasks.length} Shown`}
            </span>
          </div>
          {filter === 'past_logs' && pastLogsCount > 0 && (
            <button
              type="button"
              disabled={clearingLogs}
              onClick={() => void handleClearPastLogs()}
              className="min-h-[44px] px-3 rounded-xl border border-border bg-card hover:bg-destructive/20 text-destructive-foreground font-mono text-[11px] inline-flex items-center gap-1.5 transition-colors disabled:opacity-45 sunday-press"
            >
              <Trash2 size={13} /> {clearingLogs ? 'Clearing…' : 'Clear Logs'}
            </button>
          )}
        </div>

        {!showActiveCard && listTasks.length === 0 ? (
          <div className="rounded-2xl border border-border bg-card p-6 text-center text-xs text-muted-foreground">
            No tasks matching this filter.
          </div>
        ) : listTasks.length === 0 ? null : (
          <div className="space-y-2.5">
            {visibleListTasks.map((t) => {
              const st = t.status.toLowerCase()
              const isExpanded = expandedTaskId === t.id
              const details = detailsMap[t.id]
              const canPause = st === 'running' && !isPriorSessionTask(t)
              const canResume = (st === 'paused' || st === 'interrupted') && !isPriorSessionTask(t)
              const canCancel =
                !isPriorSessionTask(t) &&
                ['created', 'queued', 'planning', 'running', 'paused', 'waiting_approval'].includes(st)
              const targetDevice = (t.metadata?.device_id as string | undefined) || null

              return (
                <div
                  key={t.id}
                  className="flex flex-col p-3.5 rounded-2xl bg-card border border-border space-y-2.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-[14px] font-medium text-[#e3e2e5] break-words">
                        {t.user_request}
                      </div>
                      <div className="font-mono text-[10px] text-[#94a3b8] mt-0.5">
                        {t.task_type} · {parseUtcDate(t.created_at).toLocaleString()}
                        {targetDevice ? ` · Device ${targetDevice.slice(0, 8)}` : ''}
                      </div>
                    </div>
                    <span
                      className={`shrink-0 rounded-md px-2 py-0.5 font-mono text-[10.5px] font-medium capitalize border ${
                        st === 'completed'
                          ? 'bg-[#4cc38a]/12 border-[#4cc38a]/25 text-[#4cc38a]'
                          : st === 'failed' || st === 'cancelled'
                            ? 'bg-[#e5484d]/12 border-[#e5484d]/25 text-[#f28b8f]'
                            : st === 'waiting_approval'
                              ? 'bg-[#f5a623]/12 border-[#f5a623]/25 text-[#f5a623]'
                              : 'bg-sky-400/12 border-sky-400/25 text-sky-400'
                      }`}
                    >
                      {t.status}
                    </span>
                  </div>

                  {t.result && (
                    <div className="rounded-lg border border-[#292d33] bg-[#0d0e10] p-2.5 text-xs text-[#e3e2e5]/90 whitespace-pre-wrap break-words max-h-32 overflow-y-auto">
                      {t.result}
                    </div>
                  )}

                  {t.error && (
                    <div className="rounded-lg border border-[#ffb4ab]/30 bg-[#93000a]/30 p-2.5 text-xs text-[#ffdad6]">
                      {t.error}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    {canPause && (
                      <button
                        type="button"
                        onClick={() => void handleAction(t.id, 'pause')}
                        className="min-h-[44px] px-3 rounded-xl border border-border bg-secondary text-[11px] font-mono text-foreground inline-flex items-center gap-1 sunday-press"
                      >
                        <Pause size={12} /> Pause
                      </button>
                    )}
                    {canResume && (
                      <button
                        type="button"
                        onClick={() => void handleAction(t.id, 'resume')}
                        className="min-h-[44px] px-3 rounded-xl border border-online/40 bg-online/15 text-[11px] font-mono text-online inline-flex items-center gap-1 sunday-press"
                      >
                        <Play size={12} /> Resume
                      </button>
                    )}
                    {canCancel && (
                      <button
                        type="button"
                        onClick={() => void handleAction(t.id, 'cancel')}
                        className="min-h-[44px] px-3 rounded-xl bg-destructive/20 border border-destructive/35 text-[11px] font-mono text-destructive-foreground inline-flex items-center gap-1 sunday-press"
                      >
                        <Square size={12} /> Cancel
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => void toggleInspect(t.id)}
                      className="ml-auto min-h-[44px] px-3 rounded-xl border border-border bg-secondary text-[11px] font-mono text-secondary-foreground inline-flex items-center gap-1 sunday-press"
                    >
                      <span>Plan &amp; Steps</span>
                      {isExpanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                    </button>
                    {!['running', 'verifying'].includes(st) && (
                      <button
                        type="button"
                        onClick={() => void handleDeleteTask(t.id)}
                        aria-label="Delete task log"
                        className="min-h-[44px] px-3 rounded-xl border border-border bg-background hover:bg-destructive/20 text-[11px] font-mono text-destructive-foreground inline-flex items-center gap-1 sunday-press"
                      >
                        <Trash2 size={12} /> Delete
                      </button>
                    )}
                  </div>

                  {isExpanded && (
                    <div className="rounded-lg border border-[#292d33] bg-[#0d0e10] p-3 space-y-2 text-[11px]">
                      <div className="flex items-center justify-between gap-2 font-mono text-[10px] text-[#94a3b8]">
                        <span>ID: {t.id.slice(0, 8)} · {t.status.toUpperCase()}</span>
                        <span>Updated: {parseUtcDate(t.updated_at).toLocaleTimeString()}</span>
                      </div>
                      <div className="font-mono font-semibold text-[#e3e2e5]">
                        Execution Steps ({details?.steps?.length ?? 0})
                      </div>
                      {details?.loading ? (
                        <div className="text-[#94a3b8]">Loading execution details…</div>
                      ) : details?.error ? (
                        <div className="text-[#ffb4ab]">{details.error}</div>
                      ) : details?.steps && details.steps.length > 0 ? (
                        <ul className="space-y-1 text-[#c1c7d2]">
                          {details.steps.map((s, idx) => (
                            <li key={idx}>
                              • {String(s.description || s.tool_id || s.action || JSON.stringify(s))}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <div className="text-[#94a3b8]">No plan steps recorded.</div>
                      )}
                      {details?.invocations && details.invocations.length > 0 && (
                        <>
                          <div className="font-mono font-semibold text-[#e3e2e5] pt-1">
                            Tool Invocations ({details.invocations.length})
                          </div>
                          <ul className="space-y-1 text-[#94a3b8]">
                            {details.invocations.map((inv, idx) => (
                              <li key={idx} className="font-mono text-[10.5px]">
                                {String(inv.tool_id || 'tool')} — {String(inv.status || 'ok')}
                              </li>
                            ))}
                          </ul>
                        </>
                      )}
                    </div>
                  )}
                </div>
              )
            })}
            {remainingTasks > 0 && (
              <button
                type="button"
                onClick={() => setVisibleLimit((n) => n + 40)}
                className="w-full min-h-[44px] py-2.5 rounded-xl border border-border bg-card hover:bg-secondary text-xs font-mono text-secondary-foreground sunday-press"
              >
                Show more ({remainingTasks} remaining)
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
