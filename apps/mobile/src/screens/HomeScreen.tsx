import React, { useState } from 'react'
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  ChevronRight,
  Cpu,
  Database,
  Layers,
  Lock,
  MessageSquare,
  Monitor,
  Plus,
  ShieldCheck,
} from 'lucide-react'
import { ApiError, apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import { isPastLogTask, parseUtcDate, type MobileSubView, type MobileTab, type Mode } from '../api/types'
import { CoreSphere, type CoreAvailability, type CoreVisualState } from '../components/CoreSphere'
import { isAbliteratedModel } from '../components/holocore/HoloCoreController'
import { triggerHaptic } from '../lib/nativeBridge'
import { useSundayStore } from '../state/store'

interface HomeScreenProps {
  visible?: boolean
  onNavigateTab: (tab: MobileTab) => void
  onOpenSubView: (view: MobileSubView) => void
  onNewTaskClick: () => void
}

function deriveCoreState(
  connectionState: string,
  tasks: Array<{ status: string }>,
  pendingApprovalsCount: number,
  offlineLock: string,
  mode: Mode,
  voice: { listening: boolean; speaking: boolean; thinking: boolean },
  currentStage: string | null = null,
): CoreVisualState {
  if (
    connectionState === 'offline' ||
    connectionState === 'disconnected' ||
    connectionState === 'reconnecting' ||
    connectionState === 'unauthorized'
  ) {
    return 'offline'
  }
  if (offlineLock === 'locked' && mode === 'online') {
    return 'offline'
  }
  if (voice.speaking) return 'speaking'
  if (voice.listening) return 'listening'
  if (pendingApprovalsCount > 0 || tasks.some((t) => t.status.toLowerCase() === 'waiting_approval')) {
    return 'waiting_approval'
  }
  if (
    tasks.some((t) => ['running', 'verifying'].includes(t.status.toLowerCase())) ||
    currentStage === 'ACT' ||
    currentStage === 'VERIFY'
  ) {
    return 'executing'
  }
  if (tasks.some((t) => ['queued', 'planning'].includes(t.status.toLowerCase())) || currentStage === 'PLAN') {
    return 'planning'
  }
  if (voice.thinking || currentStage === 'THINK' || currentStage === 'STREAM') return 'thinking'
  return 'idle'
}

function stateBadgeLabel(state: CoreVisualState): string {
  switch (state) {
    case 'executing':
      return 'Executing'
    case 'planning':
    case 'thinking':
      return 'Thinking'
    case 'listening':
      return 'Listening'
    case 'speaking':
      return 'Speaking'
    case 'waiting_approval':
      return 'Approval'
    case 'error':
      return 'Attention'
    case 'offline':
      return 'Offline'
    default:
      return 'Ready'
  }
}

function progressForState(state: CoreVisualState): number {
  switch (state) {
    case 'offline':
      return 0
    case 'listening':
      return 45
    case 'waiting_approval':
      return 35
    case 'planning':
    case 'thinking':
      return 58
    case 'executing':
      return 72
    case 'speaking':
      return 88
    default:
      return 100
  }
}

export const HomeScreen: React.FC<HomeScreenProps> = ({
  visible = true,
  onNavigateTab,
  onOpenSubView,
  onNewTaskClick,
}) => {
  const { connectionState } = useSession()
  const {
    systemStatus,
    tasks,
    devices,
    pendingApprovals,
    currentOperation,
    currentStage,
    recentOperations,
    listening,
    speaking,
    thinking,
    coreEvent,
    patchSystemStatus,
    queueOfflineMode,
    emitCoreSignal,
  } = useSundayStore()

  const [optimisticMode, setOptimisticMode] = useState<Mode | null>(null)
  const [modeError, setModeError] = useState<string | null>(null)
  const [modeNotice, setModeNotice] = useState<string | null>(null)

  const currentSessionTasks = tasks.filter((t) => !isPastLogTask(t))
  const mode: Mode = optimisticMode ?? systemStatus?.mode ?? 'local'
  const offlineLock = systemStatus?.offline_lock ?? 'unlocked'
  const activeProvider = systemStatus?.active_provider
  const localProviders = new Set(['ollama', 'sensenova', 'llamacpp', 'bonsai_local'])
  const localProviderLabel =
    activeProvider && localProviders.has(activeProvider.toLowerCase())
      ? activeProvider
      : 'PC Local (Ollama)'
  const onlineProviderLabel =
    activeProvider && !localProviders.has(activeProvider.toLowerCase())
      ? activeProvider
      : 'Frontier API'
  const runningCount =
    systemStatus?.tasks?.running ?? currentSessionTasks.filter((t) => t.status === 'running').length

  const onlineDevices = devices.filter((d) => !d.revoked && d.online)
  const activeDeviceCount = devices.filter((d) => !d.revoked).length
  const pcOnline = onlineDevices.length > 0
  const pcStatusLabel =
    activeDeviceCount === 0 ? 'Unpaired' : pcOnline ? 'Online' : 'Offline'

  const onlineReady = Boolean(systemStatus?.online_ready)
  const coreAvailability: CoreAvailability =
    mode === 'local' && !pcOnline
      ? 'dead'
      : mode === 'online' && !onlineReady
        ? 'dead'
        : mode === 'auto' && !pcOnline && !onlineReady
          ? 'dead'
          : mode === 'auto' && (!pcOnline || !onlineReady)
            ? 'partial'
            : 'full'

  const coreState = deriveCoreState(
    connectionState,
    currentSessionTasks,
    pendingApprovals.length,
    offlineLock,
    mode,
    { listening, speaking, thinking },
    currentStage,
  )

  const activeModel = systemStatus?.active_model ?? systemStatus?.mode_routing?.[mode]?.model ?? null
  const isAbliterated =
    coreState !== 'offline' &&
    coreAvailability !== 'dead' &&
    !(offlineLock === 'locked' && mode === 'online') &&
    isAbliteratedModel(activeModel)

  const handleModeChange = async (nextMode: Mode) => {
    if (nextMode === mode) return
    const previousMode = systemStatus?.mode ?? 'local'
    const previousProvider = systemStatus?.active_provider
    const previousModel = systemStatus?.active_model
    const targetRoute = systemStatus?.mode_routing?.[nextMode]
    const defaultOfflineProvider = nextMode === 'local' ? 'ollama' : nextMode === 'online' ? 'grok' : 'auto'
    setOptimisticMode(nextMode)
    triggerHaptic('light')
    patchSystemStatus({
      mode: nextMode,
      active_provider: targetRoute?.provider ?? defaultOfflineProvider,
      ...(targetRoute?.model ? { active_model: targetRoute.model } : {}),
    })
    emitCoreSignal({ type: 'subsystem.pulse', sector: 'mode' })
    setModeError(null)
    setModeNotice(null)

    try {
      const res = await apiClient.putJson<{
        mode?: Mode
        active_provider?: string
        active_model?: string
        mode_routing?: NonNullable<typeof systemStatus>['mode_routing']
      }>('/system/modes', { mode: nextMode })
      queueOfflineMode(null)
      patchSystemStatus({
        mode: res.mode ?? nextMode,
        active_provider: res.active_provider ?? targetRoute?.provider ?? previousProvider,
        active_model: res.active_model ?? targetRoute?.model ?? previousModel,
        mode_routing: res.mode_routing ?? systemStatus?.mode_routing,
      })
    } catch (err) {
      if (!(err instanceof ApiError)) {
        queueOfflineMode(nextMode)
        setModeNotice(`Switched to ${nextMode.toUpperCase()} — will sync when Sunday Core reconnects.`)
      } else {
        patchSystemStatus({
          mode: previousMode,
          active_provider: previousProvider,
          active_model: previousModel,
        })
        setModeError(err.message || 'Unable to switch operating mode.')
      }
    } finally {
      setOptimisticMode(null)
    }
  }

  const modeHeadline =
    coreState === 'offline'
      ? offlineLock === 'locked' && mode === 'online'
        ? 'Offline Lock active — cloud intelligence paused.'
        : 'Waiting for Sunday Core connection.'
      : currentOperation
        ? currentOperation
        : coreState === 'executing'
          ? `Executing ${runningCount || 1} active operation${runningCount > 1 ? 's' : ''}.`
          : coreState === 'speaking'
            ? 'Speaking response.'
            : coreState === 'listening'
              ? 'Listening to voice input.'
              : coreState === 'waiting_approval'
                ? 'Approval required to proceed.'
                : mode === 'local' && !pcOnline
                  ? 'PC offline — local models unavailable.'
                  : mode === 'auto' && !pcOnline
                    ? 'PC offline — auto running online-only.'
                    : 'Waiting for your next command'

  const activeProviderDisplay =
    mode === 'local'
      ? localProviderLabel
      : mode === 'online'
        ? systemStatus?.online_ready
          ? onlineProviderLabel
          : 'No API Key'
        : activeProvider || 'Auto Routing'

  const autonomyLabel = systemStatus?.autonomy_mode === 'full_autonomy' ? 'Full Autonomy' : 'Restricted'
  const hudProgress = progressForState(coreState)
  const latestTask = currentSessionTasks[0]
  const activeDevice = onlineDevices[0] ?? devices.find((d) => !d.revoked)

  const breadcrumbs =
    recentOperations.length > 0
      ? recentOperations.slice(0, 3).map((op) => op.label).reverse()
      : [`${mode}.route`, activeProviderDisplay, stateBadgeLabel(coreState).toLowerCase()]

  return (
    <div className="flex flex-col gap-4 pb-2 select-none">
      {/* Intelligence State & Network Tier */}
      <section className="flex flex-col gap-2">
        <div
          role="group"
          aria-label="Operating mode"
          className="rounded-2xl border border-border bg-card flex items-center justify-between gap-1.5 p-1.5"
        >
          <div className="flex items-center gap-1 min-w-0">
            {(
              [
                { id: 'local', label: 'Local' },
                { id: 'online', label: 'Online' },
                { id: 'auto', label: 'Auto' },
              ] as const
            ).map((item) => {
              const active = mode === item.id
              const activeCls = 'bg-secondary text-foreground border-[rgba(237,237,237,0.18)]'
              const dotCls = item.id === 'online' ? 'bg-sky-400' : 'bg-[#4cc38a]'
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => void handleModeChange(item.id)}
                  aria-pressed={active}
                  className={`px-2.5 min-h-[44px] py-2 rounded-lg border font-mono text-[11.5px] font-medium whitespace-nowrap sunday-press flex items-center gap-1.5 ${
                    active
                      ? activeCls
                      : 'bg-transparent text-muted-foreground border-transparent hover:text-foreground'
                  }`}
                >
                  {active && <span className={`size-1.5 rounded-full shrink-0 ${dotCls}`} />}
                  <span>{item.label}</span>
                </button>
              )
            })}
          </div>

          <div className="flex items-center gap-1.5 pr-1.5 shrink-0">
            <div className="flex items-center gap-1">
              <span
                className={`size-1.5 rounded-full shrink-0 ${coreState === 'offline'
                  ? 'bg-muted-foreground'
                  : coreState === 'error'
                    ? 'bg-[#e5484d]'
                    : 'bg-[#4cc38a]'
                  }`}
              />
              <span
                className={`font-mono text-[10.5px] font-medium whitespace-nowrap ${coreState === 'offline' ? 'text-muted-foreground' : 'text-[#4cc38a]'
                  }`}
              >
                {stateBadgeLabel(coreState)}
              </span>
            </div>
            {offlineLock === 'locked' && (
              <span className="inline-flex items-center gap-0.5 font-mono text-[10.5px] text-[#f5a623] whitespace-nowrap">
                <Lock size={11} strokeWidth={1.5} /> Lock
              </span>
            )}
          </div>
        </div>

        {/* Telemetry Capsule */}
        <div className="rounded-2xl border border-border bg-card flex items-center justify-between gap-2 px-3.5 py-2.5 font-mono text-[11px] text-muted-foreground">
          <div className="flex items-center gap-1.5 truncate min-w-0 flex-1">
            <Cpu size={14} strokeWidth={1.5} className="text-[#f5a623] shrink-0" />
            <span className="truncate text-foreground">
              {activeProviderDisplay}
              {systemStatus?.active_model ? ` (${systemStatus.active_model})` : ''}
            </span>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <span className="truncate max-w-[96px]">{pcOnline ? `${onlineDevices[0]?.name || 'PC'} Online` : pcStatusLabel}</span>
            <span className="size-1 rounded-full bg-border shrink-0" />
            <span className="text-[#4cc38a] font-medium whitespace-nowrap">{autonomyLabel}</span>
          </div>
        </div>
      </section>

      {modeError && <div className="text-[12px] text-[#f28b8f] px-1">{modeError}</div>}
      {modeNotice && <div className="text-[12px] text-sky-400 px-1">{modeNotice}</div>}

      {/* Machined Instrument Core Visualizer Stage */}
      <section className="rounded-2xl border border-border bg-card relative w-full overflow-hidden flex flex-col items-center justify-between p-3">
        {/* Live Execution HUD */}
        <div className="relative z-10 w-full flex flex-col gap-1.5 p-3 rounded-xl bg-background border border-border">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <span
                className={`size-2 rounded-full shrink-0 ${
                  coreState === 'offline' ? 'bg-muted-foreground' : isAbliterated ? 'bg-red-500' : 'bg-[#f5a623]'
                }`}
              />
              <span
                key={modeHeadline}
                className="sunday-fade-swap font-mono text-[11.5px] text-foreground font-medium truncate"
              >
                {currentOperation || modeHeadline}
              </span>
            </div>
            <span
              className={`font-mono text-[11px] font-medium shrink-0 ${
                isAbliterated ? 'text-red-400' : 'text-[#f5a623]'
              }`}
            >
              {currentStage || stateBadgeLabel(coreState)}
            </span>
          </div>

          <div className="w-full h-1 bg-secondary rounded-full overflow-hidden">
            <div
              className={`h-full rounded-full transition-[width] duration-300 ease-sunday ${
                isAbliterated ? 'bg-red-500' : 'bg-[#f5a623]'
              }`}
              style={{ width: `${hudProgress}%` }}
            />
          </div>

          <div className="flex items-center gap-1 font-mono text-[10.5px] text-muted-foreground truncate">
            {breadcrumbs.map((crumb, idx) => (
              <React.Fragment key={`${crumb}-${idx}`}>
                {idx > 0 && <ChevronRight size={11} strokeWidth={1.5} className="shrink-0 text-muted-foreground" />}
                <span
                  className={
                    idx === breadcrumbs.length - 1
                      ? `${isAbliterated ? 'text-red-400' : 'text-[#f5a623]'} truncate`
                      : 'truncate'
                  }
                >
                  {crumb}
                </span>
              </React.Fragment>
            ))}
          </div>
        </div>

        {/* Protected 3D Visualizer Component — DO NOT MODIFY CoreSphere or holocore/ */}
        <div className="relative w-full -my-2">
          <CoreSphere
            mode={mode}
            state={coreState}
            offlineLock={offlineLock}
            availability={coreAvailability}
            abliterated={isAbliterated}
            visible={visible}
            eventSignal={coreEvent}
          />
        </div>

        {/* Bottom State Pill */}
        <div className="relative z-10 flex items-center gap-2 px-3 py-1 rounded-lg bg-card border border-border max-w-full">
          <span
            className={`size-2 rounded-full shrink-0 ${
              coreState === 'offline' ? 'bg-muted-foreground' : isAbliterated ? 'bg-red-500' : 'bg-[#f5a623]'
            }`}
          />
          <span className="font-mono text-[11px] text-foreground truncate">
            {stateBadgeLabel(coreState)} — {modeHeadline}
          </span>
        </div>
      </section>

      {/* Quick Action Command Strip */}
      <section className="grid grid-cols-4 gap-2">
        <button
          type="button"
          onClick={onNewTaskClick}
          className="rounded-2xl border border-border bg-card sunday-press flex flex-col items-center justify-center gap-1.5 p-2.5 min-h-[68px] text-foreground hover:bg-secondary transition-colors"
        >
          <div className="size-9 rounded-xl bg-primary text-primary-foreground flex items-center justify-center">
            <Plus size={18} strokeWidth={1.75} />
          </div>
          <span className="font-mono text-[11px] text-foreground font-medium">
            New task
          </span>
        </button>

        <button
          type="button"
          onClick={() => onNavigateTab('sunday')}
          className="rounded-2xl border border-border bg-card sunday-press flex flex-col items-center justify-center gap-1.5 p-2.5 min-h-[68px] text-foreground hover:bg-secondary transition-colors"
        >
          <div className="size-9 rounded-xl bg-secondary border border-border text-foreground flex items-center justify-center">
            <MessageSquare size={17} strokeWidth={1.5} />
          </div>
          <span className="font-mono text-[11px] text-foreground">Chat</span>
        </button>

        <button
          type="button"
          onClick={() => onOpenSubView('approvals')}
          className="rounded-2xl border border-border bg-card sunday-press flex flex-col items-center justify-center gap-1.5 p-2.5 min-h-[68px] text-foreground hover:bg-secondary transition-colors relative"
        >
          <div className="size-9 rounded-xl bg-secondary border border-border text-foreground flex items-center justify-center relative">
            <ShieldCheck
              size={17}
              strokeWidth={1.5}
              className={pendingApprovals.length > 0 ? 'text-accent' : 'text-foreground'}
            />
            {pendingApprovals.length > 0 && (
              <span className="absolute -top-1 -right-1 size-4 rounded-md bg-accent text-accent-foreground font-mono text-[10px] tabular-nums flex items-center justify-center font-semibold">
                {pendingApprovals.length}
              </span>
            )}
          </div>
          <span className="font-mono text-[11px] text-foreground">Approvals</span>
        </button>

        <button
          type="button"
          onClick={() => onOpenSubView('memory')}
          className="rounded-2xl border border-border bg-card sunday-press flex flex-col items-center justify-center gap-1.5 p-2.5 min-h-[68px] text-foreground hover:bg-secondary transition-colors"
        >
          <div className="size-9 rounded-xl bg-secondary border border-border text-foreground flex items-center justify-center">
            <Database size={17} strokeWidth={1.5} />
          </div>
          <span className="font-mono text-[11px] text-foreground">Memory</span>
        </button>
      </section>

      {/* Metric Tile Pair */}
      <section className="grid grid-cols-2 gap-2.5">
        <button
          type="button"
          onClick={() => onNavigateTab('tasks')}
          className="rounded-2xl border border-border bg-card sunday-press flex flex-col justify-between p-3.5 hover:bg-secondary transition-colors text-left"
        >
          <div className="flex items-start justify-between w-full">
            <div className="size-8 rounded-xl bg-accent/12 border border-accent/25 flex items-center justify-center text-accent">
              <Layers size={16} strokeWidth={1.5} />
            </div>
            <ArrowUpRight size={15} strokeWidth={1.5} className="text-muted-foreground" />
          </div>
          <div className="flex flex-col gap-0.5 mt-3 min-w-0 w-full">
            <div className="flex items-baseline gap-1.5">
              <span className="text-[20px] text-foreground font-medium tabular-nums">
                {runningCount}
              </span>
              <span className="font-mono text-[11px] text-accent">
                running
              </span>
            </div>
            <p className="text-[12px] text-muted-foreground truncate">
              {latestTask?.user_request || 'All queues idle'}
            </p>
          </div>
        </button>

        <button
          type="button"
          onClick={() => onNavigateTab('devices')}
          className="rounded-2xl border border-border bg-card sunday-press flex flex-col justify-between p-3.5 hover:bg-secondary transition-colors text-left"
        >
          <div className="flex items-start justify-between w-full gap-1">
            <div className="size-8 rounded-xl bg-online/12 border border-online/25 flex items-center justify-center text-online">
              <Monitor size={16} strokeWidth={1.5} />
            </div>
            <div className="flex items-center gap-1 bg-background px-2 py-0.5 rounded-full border border-border shrink-0 whitespace-nowrap">
              <span
                className={`size-1.5 rounded-full ${pcOnline ? 'bg-positive' : 'bg-accent'
                  }`}
              />
              <span
                className={`font-mono text-[10.5px] font-medium ${pcOnline ? 'text-positive' : 'text-accent'
                  }`}
              >
                {pcStatusLabel}
              </span>
            </div>
          </div>
          <div className="flex flex-col gap-0.5 mt-3 min-w-0 w-full">
            <span className="font-display text-[17px] text-foreground font-medium truncate">
              {activeDevice?.name || 'Workstation'}
            </span>
            <p className="text-[12px] text-muted-foreground truncate">
              {activeDevice?.os_version || (pcOnline ? 'PC Bridge Active' : 'No paired PC online')}
            </p>
          </div>
        </button>
      </section>

      {/* Synthesized Runtime Context Card */}
      <section className="rounded-2xl border border-border bg-card p-3.5 flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2 text-muted-foreground font-mono text-[11px]">
          <span className="truncate min-w-0">Synthesized runtime context</span>
          <span className="text-accent shrink-0 whitespace-nowrap">Mode: {mode}</span>
        </div>
        <p className="text-[13px] text-secondary-foreground leading-snug line-clamp-2">
          {latestTask?.result
            ? latestTask.result
            : `${autonomyLabel} policy active with Offline Lock ${offlineLock}. Routing via ${activeProviderDisplay}.`}
        </p>
      </section>

      {/* Recent Activity Realtime Timeline */}
      <section className="flex flex-col gap-2">
        <div className="flex items-center justify-between px-0.5">
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center gap-1.5 text-[15px] text-foreground font-medium tracking-tight">
              <Activity size={14} className="text-accent" />
              Activity
            </span>
            <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-card border border-border text-muted-foreground">
              Live
            </span>
          </div>
          <button
            type="button"
            onClick={() => onNavigateTab('tasks')}
            className="flex items-center gap-0.5 text-accent hover:text-foreground transition-colors font-mono text-[11px] font-medium min-h-[44px] px-2.5 rounded-xl sunday-press"
          >
            <span>View all</span>
            <ArrowRight size={13} />
          </button>
        </div>

        {currentSessionTasks.length === 0 ? (
          <div className="rounded-2xl border border-border bg-card px-3.5 py-3 flex items-center justify-between text-[12px] text-muted-foreground">
            <span>No recent activity</span>
            <span className="font-mono text-[10px] text-muted-foreground">Tasks appear here</span>
          </div>
        ) : (
          <div className="flex flex-col gap-1.5">
            {currentSessionTasks.slice(0, 4).map((t, index) => {
              const st = t.status.toLowerCase()
              const dotClass =
                st === 'completed'
                  ? 'bg-positive'
                  : st === 'failed' || st === 'cancelled'
                    ? 'bg-destructive'
                    : st === 'waiting_approval'
                      ? 'bg-accent'
                      : 'bg-online'
              const badgeTextClass =
                st === 'completed'
                  ? 'text-positive'
                  : st === 'failed' || st === 'cancelled'
                    ? 'text-destructive'
                    : st === 'waiting_approval'
                      ? 'text-accent'
                      : 'text-online'
              const timeStr = parseUtcDate(t.updated_at).toLocaleTimeString([], {
                hour: '2-digit',
                minute: '2-digit',
              })

              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => onNavigateTab('tasks')}
                  className="rounded-2xl border border-border bg-card sunday-press flex items-start gap-2.5 p-3 hover:bg-secondary transition-colors text-left"
                >
                  <div className="flex flex-col items-center shrink-0 mt-1">
                    <span className={`w-2 h-2 rounded-full ${dotClass}`} />
                    {index < Math.min(currentSessionTasks.length, 4) - 1 && (
                      <span className="w-px h-5 bg-border mt-1" />
                    )}
                  </div>
                  <div className="flex-1 min-w-0 flex flex-col gap-0.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[10.5px] text-muted-foreground truncate">
                        {timeStr} · {t.task_type}
                      </span>
                      <span
                        className={`font-mono text-[10px] px-1.5 py-0.5 rounded bg-secondary shrink-0 uppercase ${badgeTextClass}`}
                      >
                        {t.status}
                      </span>
                    </div>
                    <p className="text-[12.5px] text-foreground font-medium truncate">
                      {t.user_request}
                    </p>
                  </div>
                </button>
              )
            })}
          </div>
        )}
      </section>
    </div>
  )
}
