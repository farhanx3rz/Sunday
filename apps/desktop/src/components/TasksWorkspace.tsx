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
import { cn } from '../lib/utils'
import {
  isPastLogTask,
  isPriorSessionTask,
  parseUtcDate,
  type ProposalApproval,
  type Task,
  type TaskType,
  type VisualizerState,
  type WsEventEntry,
} from '../types'
import { ApprovalsTray } from './ApprovalsTray'
import { CodingOrchestratorPanel } from './CodingOrchestratorPanel'
import { MarkdownContent } from './MarkdownContent'
import { SpeechControls } from './SpeechControls'
import { Alert } from './ui/alert'
import { Badge, type BadgeVariant } from './ui/badge'
import { Button } from './ui/button'
import { Empty } from './ui/empty'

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
      state: (s === 'waiting_approval' || s === 'planning'
        ? 'active'
        : s === 'created'
          ? 'pending'
          : idx >= 2 || s === 'completed'
            ? 'done'
            : s === 'failed'
              ? 'done'
              : 'pending') as 'done' | 'active' | 'pending' | 'error',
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
      state: (s === 'running' || s === 'paused' || s === 'interrupted'
        ? 'active'
        : s === 'failed'
          ? 'error'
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
          : 'pending') as 'done' | 'active' | 'pending' | 'error',
    },
  ]
}

function statusBadgeVariant(status: string): BadgeVariant {
  switch (status) {
    case 'completed':
      return 'positive'
    case 'running':
    case 'verifying':
    case 'paused':
    case 'waiting_approval':
    case 'interrupted':
      return 'warning'
    case 'queued':
    case 'planning':
      return 'online'
    case 'failed':
      return 'destructive'
    default:
      return 'outline'
  }
}

export const TasksWorkspace: React.FC<TasksWorkspaceProps> = React.memo(
  ({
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
    const pastLogsCount = useMemo(() => tasks.filter((t) => isPastLogTask(t)).length, [tasks])

    const visibleTasks = useMemo(() => {
      if (activityView === 'active') return activeTasks
      if (activityView === 'past_logs') return pastLogTasks
      return currentSessionTasks
    }, [activeTasks, pastLogTasks, currentSessionTasks, activityView])

    const currentTask = useMemo(() => {
      if (selectedTaskId) {
        const found =
          filteredTasks.find((t) => t.id === selectedTaskId) ||
          tasks.find((t) => t.id === selectedTaskId)
        if (found) return found
      }
      return currentSessionTasks[0] ?? null
    }, [filteredTasks, tasks, currentSessionTasks, selectedTaskId])

    const currentSessionAll = useMemo(() => tasks.filter((t) => !isPriorSessionTask(t)), [tasks])
    const runningOrQueued = currentSessionAll.filter((t) =>
      ['created', 'planning', 'queued', 'running', 'verifying', 'waiting_approval'].includes(
        t.status.toLowerCase(),
      ),
    ).length
    const completedCount = currentSessionAll.filter(
      (t) => t.status.toLowerCase() === 'completed',
    ).length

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

    const lifecycleStages = useMemo(
      () => (currentTask ? getLifecycleStages(currentTask.status) : []),
      [currentTask],
    )

    const activeStageIndex = useMemo(() => {
      if (!lifecycleStages.length) return 0
      const activeIdx = lifecycleStages.findIndex(
        (s) => s.state === 'active' || s.state === 'error',
      )
      if (activeIdx >= 0) return activeIdx
      return lifecycleStages.every((s) => s.state === 'done') ? lifecycleStages.length - 1 : 0
    }, [lifecycleStages])

    return (
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Left Column: Current Task & Command */}
        <section
          className={cn(
            'rounded-xl border border-border bg-card flex flex-col overflow-hidden',
            mode === 'full' ? 'lg:col-span-6' : 'lg:col-span-5',
          )}
        >
          <div className="px-5 py-3.5 border-b border-border bg-sidebar flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h3 className="text-[15px] font-medium text-foreground">
                  Current Task &amp; Command
                </h3>
                <Badge variant="secondary">Orchestrator</Badge>
              </div>
              <p className="text-[12px] text-muted-foreground mt-0.5">
                Dispatch tasks and track execution stages
              </p>
            </div>
            {currentTask && (
              <div className="flex items-center gap-1.5 shrink-0">
                {isPriorSessionTask(currentTask) && <Badge variant="outline">Past Session</Badge>}
                <Badge variant={statusBadgeVariant(currentTask.status)} className="font-mono">
                  {currentTask.status}
                </Badge>
                {isPriorSessionTask(currentTask) && onClearSelection && (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={onClearSelection}
                    title="Dismiss past session task"
                    aria-label="Dismiss past session task"
                  >
                    <X size={14} strokeWidth={1.5} />
                  </Button>
                )}
              </div>
            )}
          </div>

          <div className="p-5 flex flex-col gap-4 flex-1">
            <form onSubmit={onSubmitTask} className="flex flex-col gap-3">
              <div className="flex gap-2">
                <div className="flex-1 flex items-center gap-2 rounded-lg border border-border bg-sidebar px-3 h-9 focus-within:border-white/[0.28] transition-colors">
                  <span className="font-mono text-[12px] text-accent select-none" aria-hidden="true">
                    ›_
                  </span>
                  <input
                    ref={commandInputRef}
                    className="flex-1 bg-transparent text-[13px] text-foreground placeholder:text-muted-foreground focus:outline-none"
                    placeholder="Issue a command to Sunday..."
                    aria-label="Issue a command to Sunday"
                    value={newTask}
                    onChange={(e) => onNewTaskChange(e.target.value)}
                    disabled={!authenticated}
                  />
                </div>
                <Button type="submit" disabled={!newTask.trim() || !authenticated}>
                  <span>Execute</span>
                  <ArrowUpRight size={16} strokeWidth={1.5} />
                </Button>
              </div>

              <div
                className="flex flex-wrap items-center justify-between gap-2"
                role="group"
                aria-label="Task type"
              >
                <div className="inline-flex flex-wrap items-center gap-1 p-1 rounded-lg bg-sidebar border border-border">
                  {TASK_TYPES.map((tt) => (
                    <button
                      key={tt}
                      type="button"
                      onClick={() => onTaskTypeChange(tt)}
                      aria-pressed={taskType === tt}
                      className={cn(
                        'px-2.5 py-1 rounded-md text-[12px] capitalize transition-colors cursor-pointer',
                        taskType === tt
                          ? 'bg-secondary text-foreground border border-white/[0.12] font-medium'
                          : 'text-muted-foreground hover:text-foreground border border-transparent',
                      )}
                    >
                      {tt}
                    </button>
                  ))}
                </div>
              </div>

              {lastError && (
                <Alert variant="destructive">
                  <AlertCircle size={16} strokeWidth={1.5} className="shrink-0 mt-0.5" />
                  <span>{lastError}</span>
                </Alert>
              )}
            </form>

            {currentTask ? (
              <div className="rounded-xl border border-border bg-sidebar p-4 flex flex-col gap-4 flex-1">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-[13.5px] font-medium text-foreground leading-snug break-words">
                      {currentTask.user_request}
                    </div>
                    <div className="text-[12px] text-muted-foreground mt-1 tabular-nums">
                      {currentTask.task_type} ·{' '}
                      {parseUtcDate(currentTask.created_at).toLocaleTimeString()}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {currentTask.status === 'running' && (
                      <Button
                        variant="secondary"
                        size="icon"
                        onClick={() => onPauseTask(currentTask.id)}
                        disabled={!authenticated}
                        title="Pause task"
                        aria-label="Pause task"
                      >
                        <Pause size={15} strokeWidth={1.5} />
                      </Button>
                    )}
                    {(currentTask.status === 'paused' || currentTask.status === 'interrupted') && (
                      <Button
                        variant="secondary"
                        size="icon"
                        onClick={() => onResumeTask(currentTask.id)}
                        disabled={!authenticated}
                        title="Resume task"
                        aria-label="Resume task"
                        className="border-positive/30 text-positive"
                      >
                        <Play size={15} strokeWidth={1.5} />
                      </Button>
                    )}
                    {[
                      'created',
                      'planning',
                      'waiting_approval',
                      'queued',
                      'running',
                      'paused',
                    ].includes(currentTask.status) && (
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => onCancelTask(currentTask.id)}
                        disabled={!authenticated}
                        className="h-8 px-2.5 text-[12px]"
                      >
                        Cancel
                      </Button>
                    )}
                    {onDeleteTask &&
                      !['running', 'verifying'].includes(currentTask.status.toLowerCase()) && (
                        <Button
                          variant="ghost"
                          size="icon"
                          onClick={() => void onDeleteTask(currentTask.id)}
                          disabled={!authenticated}
                          title="Delete log"
                          aria-label="Delete task log"
                        >
                          <Trash2 size={15} strokeWidth={1.5} />
                        </Button>
                      )}
                  </div>
                </div>

                {/* 4-Step Lifecycle Stepper */}
                <div className="flex flex-col gap-3 pt-3 border-t border-border">
                  <div className="grid grid-cols-4 gap-1.5" aria-hidden="true">
                    {lifecycleStages.map((stage, i) => (
                      <div
                        key={stage.id}
                        className={cn(
                          'h-1 rounded-full transition-colors',
                          stage.state === 'done'
                            ? 'bg-positive'
                            : stage.state === 'active'
                              ? 'bg-accent'
                              : stage.state === 'error'
                                ? 'bg-destructive'
                                : i <= activeStageIndex
                                  ? 'bg-muted-foreground/40'
                                  : 'bg-secondary',
                        )}
                      />
                    ))}
                  </div>
                  <div className="flex flex-col gap-2">
                    {lifecycleStages.map((stage) => (
                      <div key={stage.id} className="flex items-center gap-2.5 text-[12.5px]">
                        {stage.state === 'done' ? (
                          <CheckCircle2
                            size={16}
                            strokeWidth={1.5}
                            className="text-positive shrink-0"
                          />
                        ) : stage.state === 'active' ? (
                          <span className="size-4 flex items-center justify-center shrink-0">
                            <span className="size-2.5 rounded-full border-2 border-accent bg-accent/25" />
                          </span>
                        ) : stage.state === 'error' ? (
                          <XCircle
                            size={16}
                            strokeWidth={1.5}
                            className="text-destructive shrink-0"
                          />
                        ) : (
                          <Circle
                            size={16}
                            strokeWidth={1.5}
                            className="text-muted-foreground/40 shrink-0"
                          />
                        )}
                        <span
                          className={
                            stage.state === 'done'
                              ? 'text-foreground'
                              : stage.state === 'active'
                                ? 'text-accent font-medium'
                                : stage.state === 'error'
                                  ? 'text-destructive'
                                  : 'text-muted-foreground'
                          }
                        >
                          {stage.label}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>

                {currentTask.result && (
                  <div
                    className={cn(
                      'p-3.5 rounded-lg border flex flex-col gap-2',
                      currentTask.status.toLowerCase() === 'completed'
                        ? 'border-positive/25 bg-positive/[0.05]'
                        : 'border-border bg-card',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={cn(
                          'text-[12px] font-mono',
                          currentTask.status.toLowerCase() === 'completed'
                            ? 'text-positive'
                            : 'text-muted-foreground',
                        )}
                      >
                        Result
                      </span>
                      <SpeechControls
                        text={currentTask.result}
                        enabled={ttsAvailable}
                        onSynthesize={onSynthesizeSpeech}
                      />
                    </div>
                    <MarkdownContent content={currentTask.result} className="text-[13px]" />
                  </div>
                )}

                {currentTask.error && (
                  <Alert variant="destructive" className="font-mono text-[12px]">
                    Error: {currentTask.error}
                  </Alert>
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
              <Empty
                title="No active command in this session"
                description="Issue a command above to begin."
                className="flex-1 bg-sidebar"
              />
            )}
          </div>
        </section>

        {/* Right Column: Live Activity */}
        <section
          ref={activitySectionRef}
          className={cn(
            'rounded-xl border border-border bg-card flex flex-col overflow-hidden',
            mode === 'full' ? 'lg:col-span-6' : 'lg:col-span-7',
          )}
        >
          <div className="px-5 py-3.5 border-b border-border bg-sidebar flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h3 className="text-[15px] font-medium text-foreground">Live Activity</h3>
                <Badge variant="secondary" className="tabular-nums">
                  <span
                    className={cn(
                      'size-1.5 rounded-full',
                      runningOrQueued > 0 ? 'bg-accent' : 'bg-positive',
                    )}
                  />
                  <span>{headerSummary}</span>
                </Badge>
              </div>
              <p className="text-[12px] text-muted-foreground mt-0.5">
                Task execution queue &amp; live telemetry
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div
                role="group"
                aria-label="Activity filter"
                className="inline-flex rounded-lg border border-border bg-background p-0.5 text-[12px]"
              >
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
                    aria-pressed={activityView === key}
                    onClick={() => setActivityView(key)}
                    className={cn(
                      'px-2.5 py-1 rounded-md transition-colors cursor-pointer',
                      activityView === key
                        ? 'bg-secondary text-foreground font-medium'
                        : 'text-muted-foreground hover:text-foreground',
                    )}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {onClearPastLogs && pastLogsCount > 0 && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => void onClearPastLogs()}
                  disabled={!authenticated || clearingPastLogs}
                  className="h-8 px-2.5 text-[12px]"
                >
                  <Trash2 size={14} strokeWidth={1.5} />
                  <span>{clearingPastLogs ? 'Clearing…' : 'Clear Past Logs'}</span>
                </Button>
              )}
            </div>
          </div>

          <div className="p-5 flex-1 flex flex-col gap-4">
            <ul
              className={cn(
                'overflow-y-auto flex flex-col gap-2 pr-1 flex-1 list-none m-0 p-0',
                mode === 'full' ? 'max-h-[420px]' : 'max-h-[300px]',
              )}
            >
              {renderedTasks.map((t) => {
                const isSelected = currentTask?.id === t.id
                const st = t.status.toLowerCase()
                const isCancellable = [
                  'queued',
                  'running',
                  'paused',
                  'waiting_approval',
                ].includes(st)
                const canDelete =
                  Boolean(onDeleteTask) && !['running', 'verifying'].includes(st)
                const barColor =
                  st === 'completed'
                    ? 'bg-positive'
                    : st === 'failed'
                      ? 'bg-destructive'
                      : ['running', 'verifying', 'waiting_approval'].includes(st)
                        ? 'bg-accent'
                        : 'bg-muted-foreground/40'

                return (
                  <li
                    key={t.id}
                    className={cn(
                      'relative flex items-center justify-between gap-2 rounded-lg border pl-4 pr-3 py-2.5 transition-colors',
                      isSelected
                        ? 'border-white/[0.18] bg-secondary'
                        : 'border-border bg-sidebar hover:bg-secondary/50',
                    )}
                  >
                    <span
                      className={cn('absolute left-1.5 top-2.5 bottom-2.5 w-[2px] rounded-full', barColor)}
                      aria-hidden="true"
                    />
                    <button
                      type="button"
                      onClick={() => onSelectTask(t.id)}
                      className="flex-1 min-w-0 text-left cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        <span className="text-[12px] font-mono tabular-nums text-muted-foreground shrink-0">
                          {parseUtcDate(t.created_at).toLocaleTimeString([], {
                            hour: '2-digit',
                            minute: '2-digit',
                          })}
                        </span>
                        <span className="text-[13px] font-medium text-foreground truncate">
                          {t.user_request}
                        </span>
                      </div>
                      {(t.result || t.error) && (
                        <div
                          className={cn(
                            'mt-1 text-[12px] font-mono truncate',
                            t.error ? 'text-[#f28b8f]' : 'text-muted-foreground',
                          )}
                        >
                          {t.error ? `Error: ${t.error}` : `Result: ${t.result}`}
                        </div>
                      )}
                    </button>

                    <div className="flex items-center gap-1.5 shrink-0">
                      <Badge variant={statusBadgeVariant(t.status)} className="font-mono text-[11px]">
                        {t.status}
                      </Badge>
                      {isCancellable && (
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => onCancelTask(t.id)}
                          disabled={!authenticated}
                          className="h-7 px-2 text-[12px]"
                        >
                          Cancel
                        </Button>
                      )}
                      {canDelete && (
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          onClick={() => void onDeleteTask?.(t.id)}
                          disabled={!authenticated}
                          title="Delete task log"
                          aria-label="Delete task log"
                        >
                          <Trash2 size={14} strokeWidth={1.5} />
                        </Button>
                      )}
                    </div>
                  </li>
                )
              })}

              {remainingTasks > 0 && (
                <li>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => setVisibleLimit((n) => n + 40)}
                    className="w-full"
                  >
                    Show more ({remainingTasks} remaining)
                  </Button>
                </li>
              )}

              {visibleTasks.length === 0 && (
                <li>
                  <Empty
                    title={
                      searchQuery.trim()
                        ? 'No tasks match your filter.'
                        : activityView === 'past_logs'
                          ? 'No past task logs yet.'
                          : activityView === 'active'
                            ? 'No active tasks in this session.'
                            : 'No tasks in this session yet. Submit a command to get started.'
                    }
                    className="py-8 bg-sidebar"
                  />
                </li>
              )}
            </ul>

            {wsEvents.length > 0 && (
              <div className="pt-3 border-t border-border">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-[12px] font-medium text-muted-foreground">
                    WebSocket Event Trace ({wsEvents.length})
                  </span>
                </div>
                <div className="rounded-lg border border-border bg-sidebar divide-y divide-border overflow-hidden">
                  {wsEvents.slice(0, 6).map((ev) => (
                    <div
                      key={ev.id}
                      className="px-3 py-2 flex items-center justify-between gap-3 text-[12px] font-mono"
                    >
                      <span className="text-accent truncate">{ev.type}</span>
                      <span className="text-muted-foreground truncate">
                        {ev.task_id ? `task ${ev.task_id.slice(0, 8)}` : 'system'}
                      </span>
                      <span className="text-muted-foreground tabular-nums shrink-0">
                        {parseUtcDate(ev.timestamp).toLocaleTimeString([], {
                          hour: '2-digit',
                          minute: '2-digit',
                          second: '2-digit',
                        })}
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
  },
)
