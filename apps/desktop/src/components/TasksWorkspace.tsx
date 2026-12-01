import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  ArrowUpRight,
  CheckCircle2,
  Circle,
  Pause,
  Play,
  Trash2,
  X,
  XCircle,
} from 'lucide-react'
import { isPastLogTask, isPriorSessionTask, parseUtcDate, type ProposalApproval, type Task, type TaskType, type VisualizerState, type WsEventEntry } from '../types'
import { ApprovalsTray } from './ApprovalsTray'
import { MarkdownContent } from './MarkdownContent'
import { SpeechControls } from './SpeechControls'
import { CodingOrchestratorPanel } from './CodingOrchestratorPanel'

interface TasksWorkspaceProps {
  mode: 'compact' | 'full'
  authenticated: boolean
  backendUrl?: string
  tasks: Task[]
  wsEvents: WsEventEntry[]
  selectedTaskId: string | null
  onSelectTask: (id: string) => void
  onClearSelection?: () => void
  newTask: string
  onNewTaskChange: (val: string) => void
  taskType: TaskType
  onTaskTypeChange: (tt: TaskType) => void
  onSubmitTask: (e: React.FormEvent) => void
  onPauseTask: (id: string) => void
  onResumeTask: (id: string) => void
  onCancelTask: (id: string) => void
  onDeleteTask?: (id: string) => void | Promise<void>
  onClearPastLogs?: () => void | Promise<void>
  clearingPastLogs?: boolean
  approvals?: ProposalApproval[]
  busyApprovalId?: string | null
  onApproveProposal?: (taskId: string, approvalId: string) => void | Promise<void>
  onRejectProposal?: (taskId: string, approvalId: string, reason?: string) => void | Promise<void>
  visualizer: VisualizerState
  lastError: string | null
  searchQuery: string
  commandInputRef?: React.RefObject<HTMLInputElement>
  activitySectionRef?: React.RefObject<HTMLElement>
  ttsAvailable: boolean
  onSynthesizeSpeech: (text: string) => Promise<Blob>
}

const TASK_TYPES: TaskType[] = ['query', 'research', 'automation', 'document', 'system']

function getLifecycleStages(status: string) {
  const s = status.toLowerCase()
  const ordered = ['created', 'planning', 'queued', 'running', 'verifying', 'completed']
  const idx = ordered.indexOf(s)

  return [
    {
      id: 'created',
      label: 'Task submitted & validated',
      state: 'done' as 'done' | 'active' | 'pending' | 'error',
    },
    {
      id: 'planning',
      label: 'Deterministic plan & policy authorization',
      state: (s === 'waiting_approval'
        ? 'active'
        : s === 'failed' && idx < 0
        ? 'error'
        : idx >= 2 || s === 'completed'
        ? 'done'
        : s === 'planning'
        ? 'active'
        : 'done') as 'done' | 'active' | 'pending' | 'error',
    },
    {
      id: 'execution',
      label:
        s === 'paused'
          ? 'Worker execution paused'
          : s === 'interrupted'
          ? 'Execution interrupted (awaiting resume)'
          : s === 'cancelled'
          ? 'Task cancelled before completion'
          : 'Worker execution in progress',
      state: (s === 'running'
        ? 'active'
        : s === 'paused' || s === 'interrupted'
        ? 'active'
        : s === 'failed'
        ? 'error'
        : s === 'cancelled'
        ? 'pending'
        : s === 'verifying' || s === 'completed'
        ? 'done'
        : 'pending') as 'done' | 'active' | 'pending' | 'error',
    },
    {
      id: 'verify',
      label: 'Verification & state persistence',
      state: (s === 'verifying'
        ? 'active'
        : s === 'completed'
        ? 'done'
        : s === 'failed'
        ? 'error'
        : 'pending') as 'done' | 'active' | 'pending' | 'error',
    },
  ]
}

function statusPillClass(status: string): string {
  switch (status) {
    case 'completed':
      return 'border-emerald-400/25 bg-emerald-400/10 text-emerald-300'
    case 'running':
    case 'verifying':
      return 'border-gold-300/35 bg-gold-400/10 text-gold-200'
    case 'queued':
    case 'planning':
      return 'border-sky-400/25 bg-sky-400/10 text-sky-200'
    case 'paused':
    case 'waiting_approval':
    case 'interrupted':
      return 'border-amber-400/30 bg-amber-400/10 text-amber-200'
    case 'failed':
      return 'border-[#ff6b5a]/35 bg-[#ff6b5a]/10 text-[#ff9b8e]'
    default:
      return 'border-white/[0.08] bg-white/[0.03] text-white/50'
  }
}

export const TasksWorkspace: React.FC<TasksWorkspaceProps> = React.memo(({
  mode,
  authenticated,
  backendUrl = 'http://127.0.0.1:8000',
  tasks,
  wsEvents,
  selectedTaskId,
  onSelectTask,
  onClearSelection,
  newTask,
  onNewTaskChange,
  taskType,
  onTaskTypeChange,
  onSubmitTask,
  onPauseTask,
  onResumeTask,
  onCancelTask,
  onDeleteTask,
  onClearPastLogs,
  clearingPastLogs = false,
  approvals = [],
  busyApprovalId = null,
  onApproveProposal,
  onRejectProposal,
  visualizer,
  lastError,
  searchQuery,
  commandInputRef,
  activitySectionRef,
  ttsAvailable,
  onSynthesizeSpeech,
}) => {
  const [activityView, setActivityView] = useState<'all' | 'active' | 'past_logs'>('all')
  const [visibleLimit, setVisibleLimit] = useState(40)

  useEffect(() => {
    setVisibleLimit(40)
  }, [activityView, searchQuery])

  const filteredTasks = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return tasks
    return tasks.filter(
      (t) =>
        t.user_request.toLowerCase().includes(q) ||
        t.status.toLowerCase().includes(q) ||
        t.task_type.toLowerCase().includes(q),
    )
  }, [tasks, searchQuery])

  const currentSessionTasks = useMemo(
    () => filteredTasks.filter((t) => !isPriorSessionTask(t)),
    [filteredTasks],
  )
  const pastLogTasks = useMemo(
    () => filteredTasks.filter((t) => isPastLogTask(t)),
    [filteredTasks],
  )
  const activeTasks = useMemo(
    () => filteredTasks.filter((t) => !isPastLogTask(t)),
    [filteredTasks],
  )
  const pastLogsCount = useMemo(
    () => tasks.filter((t) => isPastLogTask(t)).length,
    [tasks],
  )
  const visibleTasks = useMemo(() => {
    if (activityView === 'active') {
      return activeTasks
    }
    if (activityView === 'past_logs') {
      return pastLogTasks
    }
    return currentSessionTasks
  }, [activeTasks, pastLogTasks, currentSessionTasks, activityView])

  const currentTask = useMemo(() => {
    if (selectedTaskId) {
      const found = filteredTasks.find((t) => t.id === selectedTaskId) || tasks.find((t) => t.id === selectedTaskId)
      if (found) return found
    }
    return currentSessionTasks[0] ?? null
  }, [filteredTasks, tasks, currentSessionTasks, selectedTaskId])

  const currentSessionAll = useMemo(() => tasks.filter((t) => !isPriorSessionTask(t)), [tasks])
  const runningOrQueued = currentSessionAll.filter((t) =>
    ['created', 'planning', 'queued', 'running', 'verifying', 'waiting_approval'].includes(t.status.toLowerCase()),
  ).length
  const completedCount = currentSessionAll.filter((t) => t.status.toLowerCase() === 'completed').length

  const headerSummary =
    runningOrQueued > 0
      ? `${runningOrQueued} active`
      : currentSessionAll.length > 0
      ? `${completedCount} of ${currentSessionAll.length} completed`
      : visualizer === 'THINKING'
      ? 'Dispatching…'
      : 'Idle'

  const effectiveLimit = mode === 'compact' && activityView !== 'past_logs' ? 8 : visibleLimit
  const renderedTasks = visibleTasks.slice(0, effectiveLimit)
  const remainingTasks = Math.max(0, visibleTasks.length - renderedTasks.length)

  const activeStageIndex = currentTask
    ? (() => {
        const stages = getLifecycleStages(currentTask.status)
        const activeIdx = stages.findIndex((s) => s.state === 'active' || s.state === 'error')
        if (activeIdx >= 0) return activeIdx
        return stages.every((s) => s.state === 'done') ? stages.length - 1 : 0
      })()
    : 0

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
      {/* Left Column: Current Task & Command Orchestrator */}
      <section
        className={`obsidian-card rounded-2xl flex flex-col overflow-hidden ${
          mode === 'full' ? 'lg:col-span-6' : 'lg:col-span-5'
        }`}
      >
        <div className="px-5 py-3.5 border-b border-white/[0.08] bg-black/30 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-foreground">
                Current Task &amp; Command
              </h3>
              <span className="inline-flex items-center px-2 py-0.5 rounded-md border border-border bg-secondary text-[11px] font-medium text-muted-foreground">
                Orchestrator
              </span>
            </div>
            <p className="text-[12px] text-muted-foreground mt-0.5">
              Dispatch tasks and track execution stages
            </p>
          </div>
          {currentTask && (
            <div className="flex items-center gap-1.5 shrink-0">
              {isPriorSessionTask(currentTask) && (
                <span className="px-2 py-0.5 rounded-md border border-border bg-secondary text-[10.5px] font-mono text-muted-foreground">
                  Past Session
                </span>
              )}
              <span className={`px-2 py-0.5 rounded-md border text-[11px] font-mono ${statusPillClass(currentTask.status)}`}>
                {currentTask.status}
              </span>
              {isPriorSessionTask(currentTask) && onClearSelection && (
                <button
                  type="button"
                  onClick={onClearSelection}
                  title="Dismiss past session task"
                  aria-label="Dismiss past session task"
                  className="p-1 rounded-md border border-border text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors cursor-pointer"
                >
                  <X size={12} strokeWidth={1.5} />
                </button>
              )}
            </div>
          )}
        </div>

        <div className="p-5 space-y-4 flex-1 flex flex-col">
          {/* Watermelon Recessed Command Composer */}
          <form onSubmit={onSubmitTask} className="space-y-3">
            <div className="flex gap-2">
              <div className="flex-1 flex items-center gap-2 rounded-xl border border-white/[0.11] bg-black/50 px-3 h-10 focus-within:border-white/[0.28] focus-within:shadow-[0_0_20px_-8px_rgba(245,166,35,0.35)] transition-all">
                <span className="font-mono text-[12px] text-[#f5a623] select-none" aria-hidden="true">›_</span>
                <input
                  ref={commandInputRef}
                  className="flex-1 bg-transparent text-[13px] text-foreground placeholder:text-muted-foreground focus:outline-none"
                  placeholder="Issue a command to Sunday..."
                  value={newTask}
                  onChange={(e) => onNewTaskChange(e.target.value)}
                  disabled={!authenticated}
                />
              </div>
              <button
                type="submit"
                disabled={!newTask.trim() || !authenticated}
                className="sunday-btn-primary h-10 px-4 rounded-xl text-[12.5px] inline-flex items-center gap-1.5 disabled:opacity-40 shrink-0 cursor-pointer"
              >
                <span className="kokonut-slide-text" data-label="Execute"><span>Execute</span></span>
                <ArrowUpRight size={14} strokeWidth={1.75} />
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2" role="group" aria-label="Task type">
              <div className="inline-flex flex-wrap items-center gap-1 p-1 rounded-xl bg-black/45 border border-white/[0.09]">
                {TASK_TYPES.map((tt) => (
                  <button
                    key={tt}
                    type="button"
                    onClick={() => onTaskTypeChange(tt)}
                    aria-pressed={taskType === tt}
                    className={`sunday-press px-2.5 py-1 rounded-lg text-[11.5px] capitalize transition-colors cursor-pointer ${
                      taskType === tt
                        ? 'bg-white/[0.1] text-foreground border border-white/[0.14] font-medium'
                        : 'text-muted-foreground hover:text-foreground border border-transparent'
                    }`}
                  >
                    {tt}
                  </button>
                ))}
              </div>
            </div>

            {lastError && (
              <div className="flex items-center gap-2 px-3 py-2 rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/10 text-[12px] text-[#e5484d]">
                <AlertCircle size={14} strokeWidth={1.5} className="shrink-0" />
                <span>{lastError}</span>
              </div>
            )}
          </form>

          {/* Active / Selected Task Inspector */}
          {currentTask ? (
            <div className="rounded-xl border border-white/[0.09] bg-black/35 p-4 space-y-4 flex-1 shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[13.5px] font-medium text-foreground leading-snug break-words">
                    {currentTask.user_request}
                  </div>
                  <div className="text-[11.5px] text-muted-foreground mt-1 tabular-nums">
                    {currentTask.task_type} · {parseUtcDate(currentTask.created_at).toLocaleTimeString()}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  {currentTask.status === 'running' && (
                    <button
                      type="button"
                      onClick={() => onPauseTask(currentTask.id)}
                      disabled={!authenticated}
                      className="sunday-icon-btn border border-border bg-secondary/70"
                      title="Pause task"
                      aria-label="Pause task"
                    >
                      <Pause size={13} strokeWidth={1.5} />
                    </button>
                  )}
                  {(currentTask.status === 'paused' || currentTask.status === 'interrupted') && (
                    <button
                      type="button"
                      onClick={() => onResumeTask(currentTask.id)}
                      disabled={!authenticated}
                      className="sunday-icon-btn border border-[#4cc38a]/30 bg-[#4cc38a]/10 !text-[#4cc38a]"
                      title="Resume task"
                      aria-label="Resume task"
                    >
                      <Play size={13} strokeWidth={1.5} />
                    </button>
                  )}
                  {['created', 'planning', 'waiting_approval', 'queued', 'running', 'paused'].includes(currentTask.status) && (
                    <button
                      type="button"
                      onClick={() => onCancelTask(currentTask.id)}
                      disabled={!authenticated}
                      className="px-2.5 py-1 rounded-md border border-border bg-secondary/50 text-[11.5px] text-muted-foreground hover:text-[#e5484d] hover:border-[#e5484d]/30 transition-colors cursor-pointer"
                    >
                      Cancel
                    </button>
                  )}
                  {onDeleteTask && !['running', 'verifying'].includes(currentTask.status.toLowerCase()) && (
                    <button
                      type="button"
                      onClick={() => void onDeleteTask(currentTask.id)}
                      disabled={!authenticated}
                      title="Delete log"
                      aria-label="Delete task log"
                      className="p-1.5 rounded-md border border-border bg-secondary/50 text-muted-foreground hover:text-[#e5484d] hover:border-[#e5484d]/30 transition-colors cursor-pointer"
                    >
                      <Trash2 size={12} strokeWidth={1.5} />
                    </button>
                  )}
                </div>
              </div>

              {/* 4-Step Horizontal Stepper + Stage List */}
              <div className="space-y-3 pt-3 border-t border-border">
                <div className="grid grid-cols-4 gap-1.5" aria-hidden="true">
                  {getLifecycleStages(currentTask.status).map((stage, i) => (
                    <div key={stage.id} className="space-y-1">
                      <div
                        className={`h-1 rounded-full transition-colors ${
                          stage.state === 'done'
                            ? 'bg-[#4cc38a]'
                            : stage.state === 'active'
                            ? 'bg-[#f5a623]'
                            : stage.state === 'error'
                            ? 'bg-[#e5484d]'
                            : i <= activeStageIndex
                            ? 'bg-muted-foreground/40'
                            : 'bg-secondary'
                        }`}
                      />
                    </div>
                  ))}
                </div>
                <div className="space-y-2">
                  {getLifecycleStages(currentTask.status).map((stage) => (
                    <div key={stage.id} className="flex items-center gap-2.5 text-[12px]">
                      {stage.state === 'done' ? (
                        <CheckCircle2 size={14} strokeWidth={1.5} className="text-[#4cc38a] shrink-0" />
                      ) : stage.state === 'active' ? (
                        <span className="size-3.5 rounded-full border-2 border-[#f5a623] bg-[#f5a623]/25 shadow-[0_0_10px_rgba(245,166,35,0.45)] shrink-0" />
                      ) : stage.state === 'error' ? (
                        <XCircle size={14} strokeWidth={1.5} className="text-[#e5484d] shrink-0" />
                      ) : (
                        <Circle size={14} strokeWidth={1.5} className="text-muted-foreground/35 shrink-0" />
                      )}
                      <span
                        className={
                          stage.state === 'done'
                            ? 'text-foreground/85'
                            : stage.state === 'active'
                            ? 'text-[#f5a623] font-medium'
                            : stage.state === 'error'
                            ? 'text-[#e5484d]'
                            : 'text-muted-foreground/60'
                        }
                      >
                        {stage.label}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              {currentTask.result && (
                <div className="p-3.5 rounded-lg border border-[#4cc38a]/25 bg-[#4cc38a]/[0.05] flex flex-col gap-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[11.5px] font-mono text-[#4cc38a]">
                      Result
                    </span>
                    <SpeechControls text={currentTask.result} enabled={ttsAvailable} onSynthesize={onSynthesizeSpeech} />
                  </div>
                  <MarkdownContent content={currentTask.result} className="text-[13px]" />
                </div>
              )}
              {currentTask.error && (
                <div className="p-3 rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/[0.08] text-[12px] text-[#e5484d] font-mono">
                  Error: {currentTask.error}
                </div>
              )}
              {onApproveProposal && onRejectProposal && (
                <ApprovalsTray
                  approvals={approvals.filter((a) => a.task_id === currentTask.id)}
                  authenticated={authenticated}
                  busyApprovalId={busyApprovalId}
                  onApprove={onApproveProposal}
                  onReject={onRejectProposal}
                />
              )}
            </div>
          ) : (
            <div className="rounded-lg border border-dashed border-border bg-background/40 py-10 px-4 text-center flex-1 flex items-center justify-center">
              <p className="text-[12.5px] text-muted-foreground">
                No active command in this session. Issue a command above to begin.
              </p>
            </div>
          )}
        </div>
      </section>

      {/* Right Column: Live Activity & Real WebSocket Event Stream */}
      <section
        ref={activitySectionRef}
        className={`obsidian-card rounded-2xl flex flex-col overflow-hidden ${
          mode === 'full' ? 'lg:col-span-6' : 'lg:col-span-7'
        }`}
      >
        <div className="px-5 py-3.5 border-b border-white/[0.08] bg-black/30 flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-foreground">Live Activity</h3>
              <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md border border-border bg-secondary text-[11px] tabular-nums text-muted-foreground">
                <span
                  className={`size-1.5 rounded-full ${
                    runningOrQueued > 0 ? 'bg-[#f5a623]' : 'bg-[#4cc38a]'
                  }`}
                />
                {headerSummary}
              </span>
            </div>
            <p className="text-[12px] text-muted-foreground mt-0.5">Task execution queue &amp; live telemetry</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-lg border border-border bg-background p-0.5 text-[11.5px]">
              {(
                [
                  ['all', 'All'],
                  ['active', 'Active'],
                  ['past_logs', `Past Logs (${pastLogsCount})`],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setActivityView(key)}
                  className={`px-2.5 py-1 rounded-md transition-colors cursor-pointer ${
                    activityView === key
                      ? 'bg-secondary text-foreground font-medium'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            {onClearPastLogs && pastLogsCount > 0 && (
              <button
                type="button"
                onClick={() => void onClearPastLogs()}
                disabled={!authenticated || clearingPastLogs}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-border bg-secondary/50 text-[11.5px] text-muted-foreground hover:text-[#e5484d] hover:border-[#e5484d]/30 transition-colors cursor-pointer disabled:opacity-35"
              >
                <Trash2 size={11} strokeWidth={1.5} /> {clearingPastLogs ? 'Clearing…' : 'Clear Past Logs'}
              </button>
            )}
          </div>
        </div>

        <div className="p-5 flex-1 flex flex-col gap-4">
          <div className={`${mode === 'full' ? 'max-h-[420px]' : 'max-h-[300px]'} overflow-y-auto space-y-1.5 pr-1 flex-1`}>
            {renderedTasks.map((t) => {
              const isSelected = currentTask?.id === t.id
              const canDelete = Boolean(onDeleteTask) && !['running', 'verifying'].includes(t.status.toLowerCase())
              const st = t.status.toLowerCase()
              const barColor =
                st === 'completed'
                  ? 'bg-[#4cc38a]'
                  : st === 'failed'
                  ? 'bg-[#e5484d]'
                  : ['running', 'verifying', 'waiting_approval'].includes(st)
                  ? 'bg-[#f5a623]'
                  : 'bg-muted-foreground/40'
              return (
                <div
                  key={t.id}
                  onClick={() => onSelectTask(t.id)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') onSelectTask(t.id)
                  }}
                  className={`relative pl-4 pr-3.5 py-2.5 rounded-lg border transition-colors cursor-pointer ${
                    isSelected
                      ? 'border-[rgba(237,237,237,0.18)] bg-secondary/75'
                      : 'border-border bg-background/50 hover:bg-secondary/40'
                  }`}
                >
                  <span className={`absolute left-1.5 top-2.5 bottom-2.5 w-[2.5px] rounded-full ${barColor}`} aria-hidden="true" />
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5 min-w-0">
                      <span className="text-[11.5px] font-mono tabular-nums text-muted-foreground shrink-0">
                        {parseUtcDate(t.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                      </span>
                      <span className="text-[13px] font-medium text-foreground truncate">{t.user_request}</span>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <span className={`px-2 py-0.5 rounded-md border text-[11px] font-mono ${statusPillClass(t.status)}`}>
                        {t.status}
                      </span>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation()
                          onCancelTask(t.id)
                        }}
                        disabled={!['queued', 'running', 'paused', 'waiting_approval'].includes(t.status) || !authenticated}
                        className="text-[11.5px] text-muted-foreground hover:text-foreground disabled:opacity-25 transition-colors cursor-pointer"
                      >
                        Cancel
                      </button>
                      {canDelete && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation()
                            void onDeleteTask?.(t.id)
                          }}
                          disabled={!authenticated}
                          title="Delete task log"
                          aria-label="Delete task log"
                          className="p-1 rounded text-muted-foreground hover:text-[#e5484d] transition-colors cursor-pointer"
                        >
                          <Trash2 size={12} strokeWidth={1.5} />
                        </button>
                      )}
                    </div>
                  </div>
                  {(t.result || t.error) && (
                    <div className={`mt-1.5 text-[11.5px] font-mono truncate ${t.error ? 'text-[#e5484d]' : 'text-muted-foreground'}`}>
                      {t.error ? `Error: ${t.error}` : `Result: ${t.result}`}
                    </div>
                  )}
                </div>
              )
            })}

            {remainingTasks > 0 && (
              <button
                type="button"
                onClick={() => setVisibleLimit((n) => n + 40)}
                className="w-full py-2 rounded-lg border border-border bg-secondary/40 hover:bg-secondary text-[12px] text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              >
                Show more ({remainingTasks} remaining)
              </button>
            )}

            {visibleTasks.length === 0 && (
              <div className="rounded-lg border border-dashed border-border bg-background/40 py-10 px-4 text-center text-[12.5px] text-muted-foreground">
                {searchQuery.trim()
                  ? 'No tasks match your filter.'
                  : activityView === 'past_logs'
                  ? 'No past task logs yet.'
                  : activityView === 'active'
                  ? 'No active tasks in this session.'
                  : 'No tasks in this session yet. Submit a command to get started.'}
              </div>
            )}
          </div>

          {wsEvents.length > 0 && (
            <div className="pt-3 border-t border-border">
              <div className="flex items-center justify-between mb-2">
                <span className="text-[12px] font-medium text-muted-foreground">
                  WebSocket Event Trace ({wsEvents.length})
                </span>
              </div>
              <div className="rounded-md border border-border bg-background/50 divide-y divide-border overflow-hidden">
                {wsEvents.slice(0, 6).map((ev) => (
                  <div
                    key={ev.id}
                    className="px-3 py-2 flex items-center justify-between gap-3 text-[12px] font-mono"
                  >
                    <span className="text-[#f5a623] truncate">{ev.type}</span>
                    <span className="text-muted-foreground truncate">
                      {ev.task_id ? `task ${ev.task_id.slice(0, 8)}` : 'system'}
                    </span>
                    <span className="text-muted-foreground/75 tabular-nums shrink-0">
                      {parseUtcDate(ev.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </section>
      {mode === 'full' && (
        <CodingOrchestratorPanel backendUrl={backendUrl} authenticated={authenticated} />
      )}
    </div>
  )
})
