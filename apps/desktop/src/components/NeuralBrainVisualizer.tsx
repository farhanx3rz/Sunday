import { memo, useMemo, useState, type ReactNode } from 'react'
import {
  Activity,
  ChevronRight,
  Cpu,
  GitBranch,
  Lock,
  LockOpen,
  Minus,
  Pause,
  Play,
  Plus,
  Radio,
  RotateCcw,
} from 'lucide-react'
import { NeuralCore, type CoreState } from './NeuralCore'
import type { HoloActivityEvent, IntelligenceMode } from './holocore/HoloCoreController'
import {
  isPriorSessionTask,
  type AutonomyMode,
  Mode,
  ModelHealthResponse,
  ModelRoutingInfo,
  NavSection,
  OfflineLock,
  OfflineLockSecurityStatus,
  ProviderConfigStatus,
  RoutingPreferences,
  SystemStatus,
  Task,
  VisualizerState,
} from '../types'

type SubsystemKey = 'tasks' | 'model' | 'routing' | 'mode' | 'security' | 'telemetry'

export interface NeuralBrainVisualizerProps {
  active?: boolean
  visualizer: VisualizerState
  intelligenceMode?: IntelligenceMode
  abliterated?: boolean
  providerConfig?: ProviderConfigStatus | null
  coreEvent?: HoloActivityEvent | null
  connected: boolean
  authenticated: boolean
  status: SystemStatus | null
  modes: { mode: Mode; offline_lock: OfflineLock; autonomy_mode?: AutonomyMode } | null
  tasks: Task[]
  modelInfo: ModelRoutingInfo | null
  modelHealth: ModelHealthResponse | null
  routingPrefs: RoutingPreferences
  securityStatus: OfflineLockSecurityStatus | null
  wsEventCount: number
  onNavigate: (section: NavSection) => void
  onModeChange: (mode: Mode) => void
  onAutonomyModeChange?: (autonomyMode: AutonomyMode) => void
  onOpenProviderModal?: () => void
  onRequestLockToggle: () => void
  onFocusCommand: () => void
  onScrollToActivity: () => void
}

const ANCHORS: Array<{ key: SubsystemKey; label: string }> = [
  { key: 'tasks', label: 'Task Orchestrator' },
  { key: 'model', label: 'Model Gateway' },
  { key: 'routing', label: 'Routing Policy' },
  { key: 'mode', label: 'Operating Mode' },
  { key: 'security', label: 'Offline Lock Guard' },
  { key: 'telemetry', label: 'Event Telemetry' },
]

const MODE_LABEL: Record<Mode, string> = { local: 'Local', online: 'Online', auto: 'Auto' }

const PROVIDER_BADGE_LABEL: Record<string, string> = {
  grok: 'Grok',
  xai: 'Grok',
  deepseek: 'DeepSeek',
  gemini: 'Gemini',
  nvidia: 'NVIDIA',
  my_gpu: 'My GPU',
}

function formatProviderBadge(id?: string | null): string {
  if (!id) return 'Online'
  return PROVIDER_BADGE_LABEL[id.trim().toLowerCase()] || id
}

export const NeuralBrainVisualizer = memo(function NeuralBrainVisualizer({
  active = true,
  visualizer,
  intelligenceMode = 'local',
  abliterated = false,
  providerConfig = null,
  coreEvent = null,
  connected,
  authenticated,
  status,
  modes,
  tasks,
  modelInfo,
  modelHealth,
  routingPrefs,
  securityStatus,
  wsEventCount,
  onNavigate,
  onModeChange,
  onAutonomyModeChange,
  onOpenProviderModal,
  onRequestLockToggle,
  onFocusCommand,
  onScrollToActivity,
}: NeuralBrainVisualizerProps) {
  const [hoveredKey, setHoveredKey] = useState<SubsystemKey | null>(null)
  const [paused, setPaused] = useState(false)
  const [zoom, setZoom] = useState(1)
  const [resetSignal, setResetSignal] = useState(0)

  const currentSessionTasks = useMemo(() => tasks.filter((t) => !isPriorSessionTask(t)), [tasks])
  const runningCount = status?.tasks.running ?? 0
  const totalTasks = currentSessionTasks.length
  const queuedCount = useMemo(() => {
    if (tasks.length > 0) {
      return currentSessionTasks.filter((t) =>
        ['queued', 'created', 'planning'].includes(t.status.toLowerCase()),
      ).length
    }
    return (
      (status?.tasks.by_status?.queued ?? 0) +
      (status?.tasks.by_status?.created ?? 0) +
      (status?.tasks.by_status?.planning ?? 0)
    )
  }, [tasks.length, currentSessionTasks, status])
  const latestTask = currentSessionTasks[0] ?? null
  const locked = modes?.offline_lock === 'locked'
  const onlinePoweredDown = locked && intelligenceMode === 'online'
  const showAbliterated = Boolean(abliterated && connected && !onlinePoweredDown)
  const activeOnlineProviderId =
    (modelInfo?.eligible && !modelInfo.is_local ? modelInfo.selected_provider || modelInfo.provider : null) ||
    providerConfig?.active_provider ||
    null

  // Headline copy is derived strictly from real state.
  const headline = useMemo(() => {
    if (!connected) {
      return { title: 'Not connected', detail: 'Waiting for the Sunday backend to respond.', tone: 'muted' as const }
    }
    if (onlinePoweredDown) {
      return {
        title: 'Powered down',
        detail: 'Offline Lock is active. Online intelligence is powered down.',
        tone: 'muted' as const,
      }
    }
    if (visualizer === 'ERROR') {
      return { title: 'Attention', detail: 'The last task reported an error.', tone: 'danger' as const }
    }
    if (visualizer === 'EXECUTING' || runningCount > 0) {
      const n = runningCount || 1
      return { title: 'Executing', detail: `${n} task${n === 1 ? '' : 's'} running now.`, tone: 'active' as const }
    }
    if (visualizer === 'RETRIEVING') {
      return { title: 'Gathering', detail: 'Gathering context from active sources.', tone: 'active' as const }
    }
    if (visualizer === 'RESPONDING' || visualizer === 'SPEAKING') {
      return { title: 'Responding', detail: 'Streaming response from local ModelGateway.', tone: 'active' as const }
    }
    if (visualizer === 'ACTIVATING') {
      return { title: 'Awakening', detail: 'Command acknowledged and routing.', tone: 'active' as const }
    }
    if (visualizer === 'COMPLETED') {
      return { title: 'Complete', detail: 'Operation finished. Returning to standby.', tone: 'calm' as const }
    }
    if (visualizer === 'THINKING' || visualizer === 'LISTENING') {
      return { title: 'Thinking', detail: 'Planning and routing your request.', tone: 'active' as const }
    }
    if (locked) {
      return { title: 'Ready', detail: 'Offline lock is on. Everything stays on this machine.', tone: 'calm' as const }
    }
    return { title: 'Ready', detail: 'Idle and waiting for your next command.', tone: 'calm' as const }
  }, [visualizer, runningCount, connected, locked, onlinePoweredDown])

  const coreState: CoreState =
    !connected || onlinePoweredDown
      ? 'offline'
      : visualizer === 'ERROR'
      ? 'error'
      : visualizer === 'EXECUTING' || runningCount > 0
      ? 'executing'
      : visualizer === 'RETRIEVING'
      ? 'retrieving'
      : visualizer === 'RESPONDING' || visualizer === 'SPEAKING'
      ? 'responding'
      : visualizer === 'ACTIVATING'
      ? 'activating'
      : visualizer === 'COMPLETED'
      ? 'completed'
      : visualizer === 'THINKING' || visualizer === 'LISTENING'
      ? 'thinking'
      : 'idle'

  const dotClass =
    headline.tone === 'danger'
      ? 'bg-[#e5484d]'
      : showAbliterated
      ? headline.tone === 'muted'
        ? 'bg-white/30'
        : 'bg-red-500'
      : headline.tone === 'active'
      ? intelligenceMode === 'online'
        ? 'bg-sky-400'
        : 'bg-gold-300'
      : onlinePoweredDown
      ? 'bg-sky-400/45'
      : headline.tone === 'muted'
      ? 'bg-white/30'
      : intelligenceMode === 'online'
      ? 'bg-sky-400/90'
      : 'bg-emerald-400/90'

  const trigger = (key: SubsystemKey) => {
    switch (key) {
      case 'tasks':
        onFocusCommand()
        break
      case 'model':
      case 'routing':
        onNavigate('models')
        break
      case 'mode':
        onNavigate('security')
        break
      case 'security':
        onRequestLockToggle()
        break
      case 'telemetry':
        onScrollToActivity()
        break
    }
  }

  const tasksValue = runningCount > 0 ? `${runningCount} running` : queuedCount > 0 ? `${queuedCount} queued` : `${totalTasks} total`
  const providerHealthy = modelHealth?.healthy
  const statusLive = headline.tone === 'active'

  const rowBase =
    'sunday-row group w-full text-left flex items-start gap-3.5 px-5 py-4 transition-colors duration-200 hover:bg-white/[0.025] focus-visible:bg-white/[0.035] focus-visible:outline-none'

  const rowProps = (key: SubsystemKey) => ({
    'data-active': hoveredKey === key ? 'true' : 'false',
    onMouseEnter: () => setHoveredKey(key),
    onMouseLeave: () => setHoveredKey(null),
    onFocus: () => setHoveredKey(key),
    onBlur: () => setHoveredKey(null),
  })

  const Chevron = () => (
    <ChevronRight
      size={14}
      aria-hidden="true"
      className="sunday-row-chevron mt-0.5 shrink-0 text-white/30 group-hover:text-gold-200/80"
    />
  )

  const modeOrder: Mode[] = ['local', 'online', 'auto']
  const modeIdx = modes?.mode ? modeOrder.indexOf(modes.mode) : -1
  const modeThumbTone =
    modeIdx > 0 && intelligenceMode === 'online' ? (onlinePoweredDown ? 'sky-dim' : 'sky') : 'neutral'
  const autonomyIdx = (modes?.autonomy_mode ?? 'restricted') === 'full_autonomy' ? 1 : 0
  const zoomPct = Math.round(zoom * 100)

  const Icon = ({ k, children }: { k: SubsystemKey; children: ReactNode }) => (
    <span
      className={`mt-0.5 shrink-0 transition-colors duration-300 ${
        hoveredKey === k ? 'text-gold-300' : 'text-white/35 group-hover:text-white/60'
      }`}
    >
      {children}
    </span>
  )

  return (
    <section
      className="sunday-hero relative overflow-hidden rounded-[22px]"
      aria-label="Sunday Neural Thinking Visualizer"
      data-visualizer-state={visualizer}
      data-core-state={coreState}
      data-intelligence-mode={intelligenceMode}
      data-abliterated={abliterated ? 'true' : 'false'}
    >
      <div className="grid lg:grid-cols-[minmax(0,1fr)_340px] xl:grid-cols-[minmax(0,1fr)_368px]">
        {/* Stage */}
        <div className="relative w-full h-[420px] sm:h-[500px] lg:h-[580px] overflow-hidden">
          <NeuralCore
            state={coreState}
            intelligenceMode={intelligenceMode}
            abliterated={abliterated}
            eventSignal={onlinePoweredDown ? null : coreEvent}
            variant="hero"
            anchors={ANCHORS}
            highlight={hoveredKey}
            onAnchorClick={(k) => trigger(k as SubsystemKey)}
            onAnchorHover={(k) => setHoveredKey(k as SubsystemKey | null)}
            paused={paused || !active}
            zoom={zoom}
            resetSignal={resetSignal}
            className="w-full h-full"
            ariaLabel="Interactive Sunday spherical holographic core. Drag to rotate; hover the marked sectors to see the module they represent."
          />

          {/* State headline */}
          {active && (
          <div className="pointer-events-none absolute left-6 top-6 sm:left-8 sm:top-7 max-w-[calc(100%-3rem)]">
            <div
              className="sunday-glass inline-flex h-7 items-center gap-2 whitespace-nowrap rounded-lg px-2.5 text-[12px] text-white/70"
              data-testid="visualizer-status-pill"
              aria-live="polite"
            >
              <span className={`sunday-live-dot ${dotClass} transition-colors duration-500`} data-live={statusLive ? 'true' : 'false'} />
              <span className="shrink-0 font-medium text-white/90">{headline.title}</span>
              <span className="h-3 w-px shrink-0 bg-white/[0.12]" aria-hidden="true" />
              <span className="shrink-0 text-white/70">
                {modes?.mode ? MODE_LABEL[modes.mode] : 'Syncing'}
              </span>
              {intelligenceMode === 'online' && activeOnlineProviderId && (
                <>
                  <span className="shrink-0 text-white/25" aria-hidden="true">·</span>
                  <span className="shrink-0 font-mono text-[11.5px] text-white/55">
                    {formatProviderBadge(activeOnlineProviderId)}
                  </span>
                </>
              )}
              {showAbliterated && (
                <>
                  <span className="shrink-0 text-white/25" aria-hidden="true">·</span>
                  <span className="shrink-0 font-mono text-[11.5px] text-red-400/90">
                    Abliterated
                  </span>
                </>
              )}
            </div>
            <p
              className="mt-3 max-w-[19rem] text-[20px] sm:text-[23px] leading-[1.2] font-medium tracking-[-0.02em] text-white/95 sunday-fade-swap [text-shadow:0_2px_18px_rgba(0,0,0,0.65)]"
              key={headline.detail}
            >
              {headline.detail}
            </p>
          </div>
          )}

          {/* Camera controls */}
          <div
            className="sunday-glass absolute bottom-5 left-6 sm:left-8 flex items-center gap-0.5 rounded-full p-1"
            role="toolbar"
            aria-label="Visualizer camera controls"
          >
            <button
              type="button"
              onClick={() => setPaused((p) => !p)}
              className="sunday-icon-btn"
              aria-label={paused ? 'Resume neural activity' : 'Pause neural activity'}
              aria-pressed={paused}
              title={paused ? 'Resume' : 'Pause'}
            >
              {paused ? <Play size={13} /> : <Pause size={13} />}
            </button>
            <span className="mx-1 h-4 w-px bg-white/10" aria-hidden="true" />
            <button
              type="button"
              onClick={() => setZoom((z) => Math.max(0.75, +(z - 0.1).toFixed(2)))}
              disabled={zoom <= 0.75}
              className="sunday-icon-btn"
              aria-label="Zoom out visualizer"
              title="Zoom out"
            >
              <Minus size={13} />
            </button>
            <span
              className="w-10 select-none text-center font-mono text-[11px] tabular-nums text-white/55"
              aria-hidden="true"
            >
              {zoomPct}%
            </span>
            <button
              type="button"
              onClick={() => setZoom((z) => Math.min(1.35, +(z + 0.1).toFixed(2)))}
              disabled={zoom >= 1.35}
              className="sunday-icon-btn"
              aria-label="Zoom in visualizer"
              title="Zoom in"
            >
              <Plus size={13} />
            </button>
            <span className="mx-1 h-4 w-px bg-white/10" aria-hidden="true" />
            <button
              type="button"
              onClick={() => {
                setZoom(1)
                setResetSignal((n) => n + 1)
              }}
              className="sunday-icon-btn"
              aria-label="Reset visualizer camera"
              title="Reset view"
            >
              <RotateCcw size={13} />
            </button>
          </div>

          {/* Interaction hint */}
          <div className="pointer-events-none absolute bottom-6 right-6 hidden items-center gap-1.5 text-[11px] text-white/35 sm:flex">
            <span className="sunday-kbd">Drag</span> rotate
            <span className="mx-1 text-white/15">·</span>
            <span className="sunday-kbd">Scroll</span> zoom
          </div>
        </div>

        {/* Operational panel */}
        <aside className="relative border-t border-white/[0.06] lg:border-t-0 lg:border-l bg-[#0b0a0f]/70 backdrop-blur-xl flex flex-col">
          <div className="px-5 pt-5 pb-3 flex items-center justify-between">
            <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-white">System</h2>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11.5px] font-medium ring-1 ${
                connected
                  ? 'bg-emerald-400/[0.08] text-emerald-200/90 ring-emerald-400/20'
                  : 'bg-[#ff6b5a]/10 text-[#ff8a7a] ring-[#ff6b5a]/25'
              }`}
            >
              <span
                className={`sunday-live-dot ${connected ? 'bg-emerald-400' : 'bg-[#ff6b5a]'}`}
                data-live={connected ? 'true' : 'false'}
              />
              {connected ? 'Live' : 'Offline'}
            </span>
          </div>

          <div className="divide-y divide-white/[0.05] border-t border-white/[0.05]">
            <button type="button" className={rowBase} onClick={() => trigger('tasks')} {...rowProps('tasks')}>
              <Icon k="tasks"><Activity size={16} /></Icon>
              <span className="min-w-0 flex-1">
                <span className="flex items-baseline justify-between gap-3">
                  <span className="text-[13.5px] font-medium text-white/90">Task Orchestrator</span>
                  <span className="text-[12px] tabular-nums text-white/50">{tasksValue}</span>
                </span>
                <span className="mt-0.5 block truncate text-[12.5px] text-white/40">
                  {latestTask ? latestTask.user_request : 'No tasks yet'}
                </span>
              </span>
              <Chevron />
            </button>

            <button type="button" className={rowBase} onClick={() => trigger('model')} {...rowProps('model')}>
              <Icon k="model"><Cpu size={16} /></Icon>
              <span className="min-w-0 flex-1">
                <span className="flex items-baseline justify-between gap-3">
                  <span className="text-[13.5px] font-medium text-white/90">Model Gateway</span>
                  {modelInfo && (
                    <span className="flex items-center gap-1.5 text-[12px] text-white/50">
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          providerHealthy === false ? 'bg-[#ff8a7a]' : providerHealthy ? 'bg-emerald-400/90' : 'bg-white/25'
                        }`}
                      />
                      {modelInfo.is_local ? 'Local' : 'Cloud'}
                    </span>
                  )}
                </span>
                <span className="mt-0.5 block truncate font-mono text-[12px] text-white/40">
                  {modelInfo ? (modelInfo.eligible ? `${modelInfo.provider} / ${modelInfo.model}` : 'No eligible model') : 'Awaiting route'}
                </span>
              </span>
              <Chevron />
            </button>

            <button type="button" className={rowBase} onClick={() => trigger('routing')} {...rowProps('routing')}>
              <Icon k="routing"><GitBranch size={16} /></Icon>
              <span className="min-w-0 flex-1">
                <span className="flex items-baseline justify-between gap-3">
                  <span className="text-[13.5px] font-medium text-white/90">Routing Policy</span>
                  <span className="text-[12px] text-white/50">{routingPrefs.prefer_local ? 'Local first' : 'Balanced'}</span>
                </span>
                <span className="mt-0.5 block truncate text-[12.5px] text-white/40">
                  {modelInfo?.reason || `Cloud fallback ${routingPrefs.allow_cloud_fallback ? 'allowed' : 'off'}`}
                </span>
              </span>
              <Chevron />
            </button>

            <div className="sunday-row px-5 py-4" {...rowProps('mode')}>
              <div className="flex items-start gap-3.5">
                <Icon k="mode"><Radio size={16} /></Icon>
                <div className="min-w-0 flex-1">
                  <button
                    type="button"
                    onClick={() => trigger('mode')}
                    className="text-[13.5px] font-medium text-white/90 hover:text-white focus-visible:outline-none focus-visible:underline"
                  >
                    Operating Mode
                  </button>
                  <div className="sunday-seg mt-2.5 grid grid-cols-3" role="group" aria-label="Operating mode">
                    <span
                      aria-hidden="true"
                      className="sunday-seg-thumb"
                      data-tone={modeThumbTone}
                      style={{
                        width: 'calc((100% - 6px) / 3)',
                        transform: `translateX(${Math.max(0, modeIdx) * 100}%)`,
                        opacity: modeIdx < 0 ? 0 : 1,
                      }}
                    />
                    {modeOrder.map((m) => {
                      const active = modes?.mode === m
                      const activeClass =
                        active && (m === 'online' || m === 'auto') && intelligenceMode === 'online'
                          ? onlinePoweredDown
                            ? 'bg-sky-500/12 text-sky-200/80'
                            : 'bg-sky-500/20 text-sky-100 font-medium'
                          : active
                          ? 'text-white font-medium'
                          : 'text-white/45 hover:text-white/85'
                      return (
                        <button
                          key={m}
                          type="button"
                          onClick={() => onModeChange(m)}
                          disabled={!authenticated}
                          aria-pressed={active}
                          className={`rounded-md py-1.5 text-[12.5px] transition-colors duration-200 disabled:opacity-40 ${activeClass}`}
                        >
                          {MODE_LABEL[m]}
                        </button>
                      )
                    })}
                  </div>
                  {onOpenProviderModal && (
                    <div className="mt-2 flex items-center justify-between gap-2 text-[11.5px]">
                      <span className="text-white/40 truncate">
                        {providerConfig?.online_ready
                          ? `Online: ${providerConfig.active_model || formatProviderBadge(providerConfig.active_provider)}`
                          : 'Online provider: unconfigured'}
                      </span>
                      <button
                        type="button"
                        onClick={onOpenProviderModal}
                        disabled={!authenticated}
                        className={`shrink-0 font-medium transition-colors disabled:opacity-40 ${
                          intelligenceMode === 'online'
                            ? 'text-sky-300 hover:text-sky-200'
                            : 'text-gold-200/80 hover:text-gold-200'
                        }`}
                      >
                        {providerConfig?.online_ready ? 'Provider' : 'Connect'}
                      </button>
                    </div>
                  )}
                  {onAutonomyModeChange && (
                    <div className="mt-3 pt-3 border-t border-white/[0.05]">
                      <div className="flex items-center justify-between text-[12px] mb-1.5">
                        <span className="text-white/75 font-medium">Autonomy Mode</span>
                        <span className="text-[11px] text-white/40">
                          {(modes?.autonomy_mode ?? 'restricted') === 'full_autonomy'
                            ? modes?.mode === 'auto'
                              ? 'Whole PC · Chat + Team'
                              : 'Whole PC · Chat Tasks'
                            : 'Workspace · Orchestrator Only'}
                        </span>
                      </div>
                      <div
                        className="sunday-seg grid grid-cols-2"
                        role="group"
                        aria-label="Autonomy mode"
                      >
                        <span
                          aria-hidden="true"
                          className="sunday-seg-thumb"
                          data-tone={autonomyIdx === 1 ? 'emerald' : 'neutral'}
                          style={{ width: 'calc((100% - 6px) / 2)', transform: `translateX(${autonomyIdx * 100}%)` }}
                        />
                        {([
                          { id: 'restricted' as AutonomyMode, label: 'Restricted' },
                          { id: 'full_autonomy' as AutonomyMode, label: 'Full Autonomy' },
                        ]).map((item) => {
                          const activeAutonomy = (modes?.autonomy_mode ?? 'restricted') === item.id
                          return (
                            <button
                              key={item.id}
                              type="button"
                              onClick={() => onAutonomyModeChange(item.id)}
                              disabled={!authenticated}
                              aria-pressed={activeAutonomy}
                              className={`rounded-md py-1.5 text-[12px] transition-colors duration-200 disabled:opacity-40 ${
                                activeAutonomy
                                  ? item.id === 'full_autonomy'
                                    ? 'text-emerald-100 font-medium'
                                    : 'text-white font-medium'
                                  : 'text-white/45 hover:text-white/85'
                              }`}
                            >
                              {item.label}
                            </button>
                          )
                        })}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            </div>

            <button
              type="button"
              className={`${rowBase} disabled:opacity-50`}
              onClick={() => trigger('security')}
              disabled={!authenticated}
              {...rowProps('security')}
            >
              <Icon k="security">{locked ? <Lock size={16} /> : <LockOpen size={16} />}</Icon>
              <span className="min-w-0 flex-1">
                <span className="flex items-center justify-between gap-3">
                  <span className="text-[13.5px] font-medium text-white/90">Offline Lock Guard</span>
                  <span className="sunday-switch" data-on={locked ? 'true' : 'false'} aria-hidden="true" />
                </span>
                <span className="mt-0.5 block truncate text-[12.5px] text-white/40">
                  {locked
                    ? `On · ${securityStatus?.enforcement_level === 'os_level' ? 'firewall + app' : 'app-level'} enforcement`
                    : 'Off · cloud allowed by mode'}
                </span>
              </span>
            </button>

            <button type="button" className={rowBase} onClick={() => trigger('telemetry')} {...rowProps('telemetry')}>
              <Icon k="telemetry"><Radio size={16} className="rotate-90" /></Icon>
              <span className="min-w-0 flex-1">
                <span className="flex items-baseline justify-between gap-3">
                  <span className="text-[13.5px] font-medium text-white/90">Event Telemetry</span>
                  <span
                    className={`inline-flex items-center gap-1.5 text-[12px] ${connected ? 'text-white/50' : 'text-[#ff8a7a]'}`}
                  >
                    <span
                      className={`sunday-live-dot ${connected ? 'bg-emerald-400/90' : 'bg-[#ff6b5a]'}`}
                      data-live={connected ? 'true' : 'false'}
                    />
                    {connected ? 'Streaming' : 'Down'}
                  </span>
                </span>
                <span className="mt-0.5 block truncate text-[12.5px] text-white/40">
                  {wsEventCount > 0 ? (
                    <>
                      <span key={wsEventCount} className="sunday-tick tabular-nums">
                        {wsEventCount}
                      </span>
                      {` event${wsEventCount === 1 ? '' : 's'} this session`}
                    </>
                  ) : (
                    'Listening on /events'
                  )}
                </span>
              </span>
              <Chevron />
            </button>
          </div>

          <p className="mt-auto px-5 py-4 text-[12px] leading-relaxed text-white/30 border-t border-white/[0.04]">
            Hover a module to see where it lives in the core. Click to open it.
          </p>
        </aside>
      </div>
    </section>
  )
})

export default NeuralBrainVisualizer
