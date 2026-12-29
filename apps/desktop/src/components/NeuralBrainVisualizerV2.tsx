import { memo, useMemo, useState, type ReactNode } from 'react'
import {
  Activity,
  ArrowRight,
  ChevronRight,
  Cpu,
  GitBranch,
  Layers,
  Lock,
  LockOpen,
  Minus,
  Pause,
  Play,
  Plus,
  Radio,
  RotateCcw,
  Shield,
  Sparkles,
  Terminal,
} from 'lucide-react'
import { NeuralCore, type CoreState } from './NeuralCore'
import type { NeuralBrainVisualizerProps } from './NeuralBrainVisualizer'
import {
  isPriorSessionTask,
  type AutonomyMode,
  Mode,
} from '../types'

type SubsystemKey = 'tasks' | 'model' | 'routing' | 'mode' | 'security' | 'telemetry'
type StageView = 'core' | 'pipeline'

export interface NeuralBrainVisualizerV2Props extends NeuralBrainVisualizerProps {
  visualizerVersion?: 'v1' | 'v2'
  onToggleVisualizerVersion?: () => void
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

export const NeuralBrainVisualizerV2 = memo(function NeuralBrainVisualizerV2({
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
  visualizerVersion = 'v2',
  onToggleVisualizerVersion,
}: NeuralBrainVisualizerV2Props) {
  const [hoveredKey, setHoveredKey] = useState<SubsystemKey | null>(null)
  const [selectedKey, setSelectedKey] = useState<SubsystemKey>('tasks')
  const [subsystemFilter, setSubsystemFilter] = useState<'all' | 'active'>('all')
  const [stageView, setStageView] = useState<StageView>('core')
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
        : 'bg-[#f5a623]'
      : onlinePoweredDown
      ? 'bg-sky-400/45'
      : headline.tone === 'muted'
      ? 'bg-white/30'
      : intelligenceMode === 'online'
      ? 'bg-sky-400/90'
      : 'bg-[#4cc38a]'

  const trigger = (key: SubsystemKey) => {
    setSelectedKey(key)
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
  const focusedKey = hoveredKey ?? selectedKey

  const cardProps = (key: SubsystemKey) => ({
    'data-active': focusedKey === key ? 'true' : 'false',
    onMouseEnter: () => setHoveredKey(key),
    onMouseLeave: () => setHoveredKey(null),
    onFocus: () => setHoveredKey(key),
    onBlur: () => setHoveredKey(null),
  })

  const modeOrder: Mode[] = ['local', 'online', 'auto']
  const modeIdx = modes?.mode ? modeOrder.indexOf(modes.mode) : -1
  const isSky =
    intelligenceMode === 'online' ||
    (intelligenceMode === 'auto' &&
      !locked &&
      Boolean(providerConfig?.online_ready) &&
      (modelInfo?.eligible ? !modelInfo.is_local : !routingPrefs?.prefer_local))
  const modeThumbTone =
    modeIdx > 0 && isSky ? (onlinePoweredDown ? 'sky-dim' : 'sky') : 'neutral'
  const autonomyIdx = (modes?.autonomy_mode ?? 'restricted') === 'full_autonomy' ? 1 : 0
  const zoomPct = Math.round(zoom * 100)

  const IconWrap = ({ k, children }: { k: SubsystemKey; children: ReactNode }) => (
    <span
      className={`size-7 rounded-lg flex items-center justify-center border transition-colors duration-200 shrink-0 ${
        focusedKey === k
          ? intelligenceMode === 'online'
            ? 'border-sky-400/35 bg-sky-500/15 text-sky-300'
            : 'border-[#f5a623]/35 bg-[#f5a623]/15 text-[#f5a623]'
          : 'border-white/[0.08] bg-white/[0.04] text-muted-foreground group-hover:text-foreground'
      }`}
    >
      {children}
    </span>
  )

  const focusedSummary = useMemo(() => {
    switch (focusedKey) {
      case 'tasks':
        return {
          title: 'Task Orchestrator',
          detail: latestTask ? `Latest: ${latestTask.user_request}` : 'Queue idle — ready to dispatch tasks.',
          action: 'Focus Input',
        }
      case 'model':
        return {
          title: 'Model Gateway',
          detail: modelInfo
            ? modelInfo.eligible
              ? `${modelInfo.provider} / ${modelInfo.model}`
              : 'No eligible model selected'
            : 'Awaiting route telemetry',
          action: 'Open Models',
        }
      case 'routing':
        return {
          title: 'Routing Policy',
          detail: modelInfo?.reason || `Prefer local: ${routingPrefs.prefer_local ? 'On' : 'Off'}`,
          action: 'Inspect Policy',
        }
      case 'mode':
        return {
          title: 'Operating Mode',
          detail: `${modes?.mode ? MODE_LABEL[modes.mode] : 'Syncing'} · ${modes?.autonomy_mode === 'full_autonomy' ? 'Full Autonomy' : 'Restricted'}`,
          action: 'Governance',
        }
      case 'security':
        return {
          title: 'Offline Lock Guard',
          detail: locked ? 'Cloud egress blocked on this workstation.' : 'Unlocked for configured providers.',
          action: locked ? 'Disable Lock' : 'Enable Lock',
        }
      case 'telemetry':
        return {
          title: 'Event Telemetry',
          detail: `${wsEventCount} live event${wsEventCount === 1 ? '' : 's'} received on /events.`,
          action: 'View Stream',
        }
    }
  }, [focusedKey, latestTask, modelInfo, routingPrefs.prefer_local, modes, locked, wsEventCount])

  const showRow = (key: SubsystemKey) => {
    if (subsystemFilter === 'all') return true
    if (key === 'tasks') return runningCount > 0 || queuedCount > 0
    if (key === 'model') return Boolean(modelInfo?.eligible)
    if (key === 'security') return locked
    if (key === 'telemetry') return connected && wsEventCount > 0
    return true
  }

  const pipelineNodes: Array<{
    key: SubsystemKey
    step: string
    title: string
    value: string
    active: boolean
    icon: ReactNode
  }> = [
    {
      key: 'tasks',
      step: '01',
      title: 'Input',
      value: latestTask ? latestTask.task_type : 'Ready',
      active: visualizer === 'LISTENING' || visualizer === 'ACTIVATING',
      icon: <Terminal size={14} strokeWidth={1.5} />,
    },
    {
      key: 'security',
      step: '02',
      title: 'Guard & Mode',
      value: locked ? 'Locked Local' : modes?.mode ? MODE_LABEL[modes.mode] : 'Sync',
      active: locked || visualizer === 'THINKING',
      icon: <Shield size={14} strokeWidth={1.5} />,
    },
    {
      key: 'model',
      step: '03',
      title: 'Gateway',
      value: modelInfo?.eligible ? modelInfo.model : 'Standby',
      active: visualizer === 'THINKING' || visualizer === 'RESPONDING' || visualizer === 'RETRIEVING',
      icon: <Cpu size={14} strokeWidth={1.5} />,
    },
    {
      key: 'tasks',
      step: '04',
      title: 'Orchestrator',
      value: tasksValue,
      active: visualizer === 'EXECUTING' || runningCount > 0,
      icon: <Activity size={14} strokeWidth={1.5} />,
    },
    {
      key: 'telemetry',
      step: '05',
      title: 'Telemetry',
      value: `${wsEventCount} events`,
      active: connected && (wsEventCount > 0 || visualizer === 'COMPLETED'),
      icon: <Radio size={14} strokeWidth={1.5} />,
    },
  ]

  const cardCls =
    'group text-left rounded-xl border border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.06] hover:border-white/[0.15] p-3 transition-[background-color,border-color,transform] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring cursor-pointer sunday-press'

  return (
    <section
      className="sunday-hero relative overflow-hidden rounded-2xl"
      aria-label="Sunday Neural Thinking Visualizer"
      data-visualizer-state={visualizer}
      data-core-state={coreState}
      data-intelligence-mode={intelligenceMode}
      data-abliterated={abliterated ? 'true' : 'false'}
      data-visualizer-version="v2"
    >
      {/* Top Studio Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5 border-b border-white/[0.08] bg-black/30">
        <div className="flex items-center gap-3 min-w-0">
          {active && (
            <div
              className="obsidian-glass inline-flex h-7 items-center gap-2 whitespace-nowrap rounded-lg px-2.5 text-[12px] text-foreground/80"
              data-testid="visualizer-status-pill"
              aria-live="polite"
            >
              <span
                className={`sunday-live-dot ${dotClass} transition-colors duration-300`}
                data-live={statusLive ? 'true' : 'false'}
              />
              <span className="shrink-0 font-medium text-foreground">{headline.title}</span>
              <span className="h-3 w-px shrink-0 bg-white/[0.12]" aria-hidden="true" />
              <span className="shrink-0 text-foreground/75">
                {modes?.mode ? MODE_LABEL[modes.mode] : 'Syncing'}
              </span>
              {isSky && activeOnlineProviderId && (
                <>
                  <span className="shrink-0 text-white/25" aria-hidden="true">·</span>
                  <span className="shrink-0 font-mono text-[11.5px] text-muted-foreground">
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
          )}
          <span className="hidden sm:inline text-[13px] text-muted-foreground truncate sunday-fade-swap" key={headline.detail}>
            {headline.detail}
          </span>
        </div>

        <div className="flex items-center gap-2">
          {/* Stage View Switcher */}
          <div className="inline-flex rounded-xl border border-white/[0.1] bg-black/45 p-0.5 text-[11.5px]" role="tablist" aria-label="Visualizer stage mode">
            <button
              type="button"
              role="tab"
              aria-selected={stageView === 'core'}
              onClick={() => setStageView('core')}
              className={`px-2.5 py-1 rounded-lg tracking-[-0.012em] transition-colors cursor-pointer inline-flex items-center gap-1.5 ${
                stageView === 'core' ? 'sunday-btn-secondary !border-white/[0.18] text-foreground' : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              <Sparkles size={12} strokeWidth={1.5} className={stageView === 'core' ? 'text-[#f5a623]' : ''} />
              <span className="kokonut-slide-text" data-label="3D Core"><span>3D Core</span></span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={stageView === 'pipeline'}
              onClick={() => setStageView('pipeline')}
              className={`px-2.5 py-1 rounded-lg tracking-[-0.012em] transition-colors cursor-pointer inline-flex items-center gap-1.5 ${
                stageView === 'pipeline' ? 'sunday-btn-secondary !border-white/[0.18] text-foreground' : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              <Layers size={12} strokeWidth={1.5} className={stageView === 'pipeline' ? 'text-sky-300' : ''} />
              <span className="kokonut-slide-text" data-label="Live Pipeline"><span>Live Pipeline</span></span>
            </button>
          </div>

          {/* Connection Pill */}
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium border ${
              connected
                ? 'bg-[#4cc38a]/10 text-[#4cc38a] border-[#4cc38a]/25'
                : 'bg-[#e5484d]/10 text-[#e5484d] border-[#e5484d]/25'
            }`}
          >
            <span
              className={`sunday-live-dot ${connected ? 'bg-[#4cc38a]' : 'bg-[#e5484d]'}`}
              data-live={connected ? 'true' : 'false'}
            />
            {connected ? 'Live' : 'Offline'}
          </span>

          {/* V2 / V1 Instant Toggle */}
          {onToggleVisualizerVersion && (
            <button
              type="button"
              onClick={onToggleVisualizerVersion}
              className="sunday-btn-secondary px-2.5 h-7 rounded-full text-[11px] font-mono cursor-pointer inline-flex items-center gap-1"
              title="Switch between Obsidian Visualizer V2 and Classic V1"
            >
              <span className="kokonut-shimmer-text font-semibold">{visualizerVersion.toUpperCase()}</span>
            </button>
          )}
        </div>
      </div>

      {/* Main Split Stage + System Control Deck */}
      <div className="grid lg:grid-cols-[minmax(0,1fr)_400px] xl:grid-cols-[minmax(0,1fr)_430px]">
        {/* Left Stage */}
        <div
          className="relative w-full h-[380px] sm:h-[440px] lg:h-[500px] overflow-hidden focus-visible:outline-none"
          style={{
            background: showAbliterated
              ? intelligenceMode === 'auto'
                ? 'radial-gradient(68% 68% at 45% 44%, rgba(239, 68, 68, 0.15), transparent 58%), radial-gradient(62% 62% at 64% 50%, rgba(56, 189, 248, 0.09), transparent 60%), radial-gradient(60% 60% at 32% 52%, rgba(245, 166, 35, 0.06), rgba(5, 5, 7, 0.92) 74%)'
                : intelligenceMode === 'online'
                ? 'radial-gradient(68% 68% at 44% 44%, rgba(239, 68, 68, 0.16), transparent 58%), radial-gradient(62% 62% at 64% 50%, rgba(56, 189, 248, 0.09), rgba(5, 5, 7, 0.92) 74%)'
                : 'radial-gradient(65% 65% at 50% 45%, rgba(239, 68, 68, 0.15), rgba(5, 5, 7, 0.92) 72%)'
              : isSky
              ? 'radial-gradient(65% 65% at 50% 45%, rgba(56, 189, 248, 0.12), rgba(5, 5, 7, 0.92) 72%)'
              : intelligenceMode === 'auto'
              ? 'radial-gradient(65% 65% at 38% 42%, rgba(245, 166, 35, 0.10), transparent 55%), radial-gradient(65% 65% at 62% 48%, rgba(56, 189, 248, 0.11), rgba(5, 5, 7, 0.92) 72%)'
              : 'radial-gradient(65% 65% at 50% 45%, rgba(245, 166, 35, 0.09), rgba(5, 5, 7, 0.92) 72%)',
          }}
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === ' ') {
              e.preventDefault()
              setPaused((p) => !p)
            } else if (e.key === '+' || e.key === '=') {
              setZoom((z) => Math.min(1.35, +(z + 0.1).toFixed(2)))
            } else if (e.key === '-' || e.key === '_') {
              setZoom((z) => Math.max(0.75, +(z - 0.1).toFixed(2)))
            } else if (e.key === '0') {
              setZoom(1)
              setResetSignal((n) => n + 1)
            }
          }}
        >
          {stageView === 'core' ? (
            <>
              <NeuralCore
                state={coreState}
                intelligenceMode={intelligenceMode}
                abliterated={abliterated}
                eventSignal={onlinePoweredDown ? null : coreEvent}
                variant="hero"
                anchors={ANCHORS}
                highlight={hoveredKey ?? selectedKey}
                onAnchorClick={(k) => trigger(k as SubsystemKey)}
                onAnchorHover={(k) => setHoveredKey(k as SubsystemKey | null)}
                paused={paused || !active}
                zoom={zoom}
                resetSignal={resetSignal}
                className="w-full h-full"
                ariaLabel="Interactive Sunday spherical holographic core V2. Drag to rotate; Space pauses motion; +/-/0 adjusts zoom."
              />

              {/* Top-left floating studio HUD chips */}
              {active && (
                <div className="pointer-events-none absolute left-5 top-5 flex flex-wrap gap-2">
                  <div className="obsidian-glass rounded-xl px-3 py-1.5 text-[11px] font-mono">
                    <span className="text-muted-foreground mr-1.5">ROUTE</span>
                    <span className={showAbliterated ? 'text-red-400' : isSky ? 'text-sky-300' : 'text-[#f5a623]'}>
                      {modelInfo?.eligible ? modelInfo.model : 'standby'}
                    </span>
                  </div>
                  <div className="obsidian-glass rounded-xl px-3 py-1.5 text-[11px] font-mono">
                    <span className="text-muted-foreground mr-1.5">QUEUE</span>
                    <span className="text-foreground">{tasksValue}</span>
                  </div>
                </div>
              )}

              {/* Bottom Camera Toolbar */}
              <div
                className="obsidian-glass absolute bottom-4 left-5 flex items-center gap-0.5 rounded-full p-1"
                role="toolbar"
                aria-label="Visualizer camera controls"
              >
                <button
                  type="button"
                  onClick={() => setPaused((p) => !p)}
                  className="sunday-icon-btn sunday-press"
                  aria-label={paused ? 'Resume neural activity' : 'Pause neural activity'}
                  aria-pressed={paused}
                  title={paused ? 'Resume (Space)' : 'Pause (Space)'}
                >
                  {paused ? <Play size={13} strokeWidth={1.5} /> : <Pause size={13} strokeWidth={1.5} />}
                </button>
                <span className="mx-1 h-4 w-px bg-white/[0.1]" aria-hidden="true" />
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.max(0.75, +(z - 0.1).toFixed(2)))}
                  disabled={zoom <= 0.75}
                  className="sunday-icon-btn sunday-press"
                  aria-label="Zoom out visualizer"
                  title="Zoom out (-)"
                >
                  <Minus size={13} strokeWidth={1.5} />
                </button>
                <span
                  className="w-10 select-none text-center font-mono text-[11px] tabular-nums text-muted-foreground"
                  aria-hidden="true"
                >
                  {zoomPct}%
                </span>
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.min(1.35, +(z + 0.1).toFixed(2)))}
                  disabled={zoom >= 1.35}
                  className="sunday-icon-btn sunday-press"
                  aria-label="Zoom in visualizer"
                  title="Zoom in (+)"
                >
                  <Plus size={13} strokeWidth={1.5} />
                </button>
                <span className="mx-1 h-4 w-px bg-white/[0.1]" aria-hidden="true" />
                <button
                  type="button"
                  onClick={() => {
                    setZoom(1)
                    setResetSignal((n) => n + 1)
                  }}
                  className="sunday-icon-btn sunday-press"
                  aria-label="Reset visualizer camera"
                  title="Reset view (0)"
                >
                  <RotateCcw size={13} strokeWidth={1.5} />
                </button>
              </div>

              <div className="pointer-events-none absolute bottom-5 right-5 hidden items-center gap-1.5 text-[11px] text-muted-foreground sm:flex">
                <span className="sunday-kbd">Drag</span> orbit
                <span className="mx-1 text-white/20">·</span>
                <span className="sunday-kbd">Space</span> pause
              </div>
            </>
          ) : (
            <div className="h-full w-full p-6 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono uppercase tracking-[0.14em] text-muted-foreground">
                  Cognitive Execution Pipeline
                </div>
                <h3 className="mt-1 text-[20px] font-semibold tracking-[-0.02em] text-foreground">
                  {headline.title} — {modes?.mode ? MODE_LABEL[modes.mode] : 'Syncing'} Signal Flow
                </h3>
                <p className="mt-1 text-[12.5px] text-muted-foreground">{headline.detail}</p>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-5 gap-2.5 my-auto">
                {pipelineNodes.map((node, idx) => (
                  <div key={`${node.step}-${node.title}`} className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => setSelectedKey(node.key)}
                      className={`w-full rounded-xl border p-3 text-left transition-all cursor-pointer sunday-press ${
                        node.active || focusedKey === node.key
                          ? isSky
                            ? 'border-sky-400/40 bg-sky-500/10 shadow-[0_0_24px_rgba(56,189,248,0.12)]'
                            : 'border-[#f5a623]/40 bg-[#f5a623]/10 shadow-[0_0_24px_rgba(245,166,35,0.12)]'
                          : 'border-white/[0.09] bg-white/[0.03] hover:bg-white/[0.06]'
                      }`}
                    >
                      <div className="flex items-center justify-between text-[10px] font-mono text-muted-foreground">
                        <span>{node.step}</span>
                        {node.icon}
                      </div>
                      <div className="mt-2 text-[12.5px] font-medium text-foreground truncate">{node.title}</div>
                      <div className="mt-0.5 text-[11px] font-mono text-muted-foreground truncate">{node.value}</div>
                    </button>
                    {idx < pipelineNodes.length - 1 && (
                      <ArrowRight size={13} className="hidden sm:block shrink-0 text-white/25" />
                    )}
                  </div>
                ))}
              </div>

              <div className="flex items-center justify-between text-[11.5px] text-muted-foreground border-t border-white/[0.08] pt-3">
                <span>Click any pipeline node to inspect subsystem action below.</span>
                <span className="font-mono text-foreground">{wsEventCount} live events</span>
              </div>
            </div>
          )}
        </div>

        {/* Right Control Deck */}
        <aside className="relative border-t border-white/[0.08] lg:border-t-0 lg:border-l bg-black/35 flex flex-col">
          <div className="px-4 py-3 border-b border-white/[0.08] flex items-center justify-between gap-2">
            <h2 className="text-[13.5px] font-semibold tracking-[-0.01em] text-foreground">Control Deck</h2>
            <div className="inline-flex rounded-lg border border-white/[0.09] bg-black/50 p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => setSubsystemFilter('all')}
                className={`px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                  subsystemFilter === 'all' ? 'bg-white/[0.1] text-foreground font-medium' : 'text-muted-foreground'
                }`}
              >
                All
              </button>
              <button
                type="button"
                onClick={() => setSubsystemFilter('active')}
                className={`px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                  subsystemFilter === 'active' ? 'bg-white/[0.1] text-foreground font-medium' : 'text-muted-foreground'
                }`}
              >
                Active
              </button>
            </div>
          </div>

          <div className="p-4 space-y-3.5 flex-1 overflow-y-auto">
            {/* Mode & Autonomy Glass Module */}
            <div className="rounded-xl border border-white/[0.09] bg-white/[0.025] p-3.5 space-y-3" {...cardProps('mode')}>
              <div className="flex items-center justify-between">
                <button
                  type="button"
                  onClick={() => trigger('mode')}
                  className="text-[12.5px] font-medium text-foreground hover:underline focus-visible:outline-none cursor-pointer"
                >
                  Operating Mode
                </button>
                {onOpenProviderModal && (
                  <button
                    type="button"
                    onClick={onOpenProviderModal}
                    disabled={!authenticated}
                    className="text-[11px] font-medium text-[#f5a623] hover:underline disabled:opacity-40 cursor-pointer"
                  >
                    {providerConfig?.online_ready ? 'Provider' : 'Connect'}
                  </button>
                )}
              </div>

              <div className="sunday-seg grid grid-cols-3" role="group" aria-label="Operating mode">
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
                  const activeMode = modes?.mode === m
                  return (
                    <button
                      key={m}
                      type="button"
                      onClick={() => onModeChange(m)}
                      disabled={!authenticated}
                      aria-pressed={activeMode}
                      className={`rounded-md py-1.5 text-[12px] transition-colors duration-150 disabled:opacity-40 cursor-pointer ${
                        activeMode
                          ? isSky
                            ? 'bg-sky-500/20 text-sky-200 font-medium'
                            : 'text-foreground font-medium'
                          : 'text-muted-foreground hover:text-foreground'
                      }`}
                    >
                      {MODE_LABEL[m]}
                    </button>
                  )
                })}
              </div>

              {onAutonomyModeChange && (
                <div className="pt-2.5 border-t border-white/[0.07]">
                  <div className="flex items-center justify-between text-[11px] mb-1.5">
                    <span className="text-foreground/85 font-medium">Autonomy Mode</span>
                    <span className="text-muted-foreground">
                      {(modes?.autonomy_mode ?? 'restricted') === 'full_autonomy'
                        ? modes?.mode === 'auto'
                          ? 'Whole PC · Chat + Team'
                          : 'Whole PC · Chat Tasks'
                        : 'Workspace · Orchestrator'}
                    </span>
                  </div>
                  <div className="sunday-seg grid grid-cols-2" role="group" aria-label="Autonomy mode">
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
                          className={`rounded-md py-1.5 text-[11.5px] transition-colors duration-150 disabled:opacity-40 cursor-pointer ${
                            activeAutonomy
                              ? item.id === 'full_autonomy'
                                ? 'text-[#4cc38a] font-medium'
                                : 'text-foreground font-medium'
                              : 'text-muted-foreground hover:text-foreground'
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

            {/* 2-Column Subsystem Telemetry Grid */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              {showRow('tasks') && (
                <button type="button" className={cardCls} onClick={() => trigger('tasks')} {...cardProps('tasks')}>
                  <div className="flex items-center justify-between gap-2">
                    <IconWrap k="tasks"><Activity size={14} strokeWidth={1.5} /></IconWrap>
                    <span className="font-mono text-[11px] tabular-nums text-muted-foreground">{tasksValue}</span>
                  </div>
                  <div className="mt-2.5 text-[12.5px] font-medium text-foreground">Task Orchestrator</div>
                  <div className="mt-0.5 truncate text-[11px] text-muted-foreground">
                    {latestTask ? latestTask.user_request : 'No tasks yet'}
                  </div>
                </button>
              )}

              {showRow('model') && (
                <button type="button" className={cardCls} onClick={() => trigger('model')} {...cardProps('model')}>
                  <div className="flex items-center justify-between gap-2">
                    <IconWrap k="model"><Cpu size={14} strokeWidth={1.5} /></IconWrap>
                    <span className="inline-flex items-center gap-1 text-[11px] font-mono text-muted-foreground">
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          providerHealthy === false ? 'bg-[#e5484d]' : providerHealthy ? 'bg-[#4cc38a]' : 'bg-white/30'
                        }`}
                      />
                      {modelInfo ? (modelInfo.is_local ? 'Local' : 'Cloud') : 'Wait'}
                    </span>
                  </div>
                  <div className="mt-2.5 text-[12.5px] font-medium text-foreground">Model Gateway</div>
                  <div className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground">
                    {modelInfo ? (modelInfo.eligible ? `${modelInfo.provider} / ${modelInfo.model}` : 'No eligible model') : 'Awaiting route'}
                  </div>
                </button>
              )}

              {showRow('routing') && (
                <button type="button" className={cardCls} onClick={() => trigger('routing')} {...cardProps('routing')}>
                  <div className="flex items-center justify-between gap-2">
                    <IconWrap k="routing"><GitBranch size={14} strokeWidth={1.5} /></IconWrap>
                    <span className="text-[11px] font-mono text-muted-foreground">
                      {routingPrefs.prefer_local ? 'Local 1st' : 'Balanced'}
                    </span>
                  </div>
                  <div className="mt-2.5 text-[12.5px] font-medium text-foreground">Routing Policy</div>
                  <div className="mt-0.5 truncate text-[11px] text-muted-foreground">
                    {modelInfo?.reason || `Fallback ${routingPrefs.allow_cloud_fallback ? 'on' : 'off'}`}
                  </div>
                </button>
              )}

              {showRow('telemetry') && (
                <button type="button" className={cardCls} onClick={() => trigger('telemetry')} {...cardProps('telemetry')}>
                  <div className="flex items-center justify-between gap-2">
                    <IconWrap k="telemetry"><Radio size={14} strokeWidth={1.5} className="rotate-90" /></IconWrap>
                    <span className="font-mono text-[11px] text-muted-foreground">{wsEventCount} ev</span>
                  </div>
                  <div className="mt-2.5 text-[12.5px] font-medium text-foreground">Event Telemetry</div>
                  <div className="mt-0.5 truncate text-[11px] text-muted-foreground">
                    {connected ? 'Streaming /events' : 'Stream offline'}
                  </div>
                </button>
              )}
            </div>

            {/* Full-Width Offline Lock Guard Card */}
            {showRow('security') && (
              <button
                type="button"
                className="group w-full text-left rounded-xl border border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.06] hover:border-white/[0.15] px-3.5 py-3 flex items-center gap-3 transition-colors disabled:opacity-50 cursor-pointer sunday-press"
                onClick={() => trigger('security')}
                disabled={!authenticated}
                {...cardProps('security')}
              >
                <IconWrap k="security">
                  {locked ? <Lock size={14} strokeWidth={1.5} /> : <LockOpen size={14} strokeWidth={1.5} />}
                </IconWrap>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-3">
                    <span className="text-[12.5px] font-medium text-foreground">Offline Lock Guard</span>
                    <span className="sunday-switch" data-on={locked ? 'true' : 'false'} aria-hidden="true" />
                  </div>
                  <div className="mt-0.5 truncate text-[11px] text-muted-foreground">
                    {locked
                      ? `On · ${securityStatus?.enforcement_level === 'os_level' ? 'firewall + app' : 'app-level'}`
                      : 'Off · cloud allowed by active mode'}
                  </div>
                </div>
              </button>
            )}
          </div>

          {/* Focused Subsystem Inspector Footer */}
          <div className="mt-auto px-4 py-3 border-t border-white/[0.08] bg-black/45 flex items-center justify-between gap-3">
            <div className="min-w-0">
              <div className="text-[11px] font-medium text-[#f5a623]">{focusedSummary.title}</div>
              <div className="text-[11.5px] text-muted-foreground truncate">{focusedSummary.detail}</div>
            </div>
            <button
              type="button"
              onClick={() => trigger(focusedKey)}
              className="sunday-btn-secondary px-3 py-1.5 rounded-xl text-[11px] shrink-0 cursor-pointer inline-flex items-center gap-1"
            >
              <span className="kokonut-slide-text" data-label={focusedSummary.action}>
                <span>{focusedSummary.action}</span>
              </span>
              <ChevronRight size={12} strokeWidth={1.5} />
            </button>
          </div>
        </aside>
      </div>
    </section>
  )
})
