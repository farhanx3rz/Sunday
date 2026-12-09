import React, { useCallback, useEffect, useState } from 'react'
import { BarChart3, Bookmark, Eye, Mic, Plus, Radio, RefreshCw, Square, Trash2, Zap } from 'lucide-react'
import { LOCAL_FALLBACK_URL, isLoopbackUrl } from '../lib/backendFallback'
import { cn } from '../lib/utils'
import { apiClient } from '../services/apiClient'
import { Bar } from './charts/bar'
import { BarChart } from './charts/bar-chart'
import { BarXAxis } from './charts/bar-x-axis'
import { Grid } from './charts/grid'
import { ChartTooltip } from './charts/tooltip/chart-tooltip'
import { Alert } from './ui/alert'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Input } from './ui/input'
import { Switch } from './ui/switch'

type OrbPosition = 'bottom_right' | 'bottom_left' | 'top_right' | 'top_left'
type OrbTheme = 'sunday_orb' | 'jarvis_hud' | 'talking_dot' | 'notch_bar' | 'typing_cursor'

interface VoiceIOOption {
  id: string
  label: string
  description?: string
  local?: boolean
  available?: boolean
}

interface VoiceIOProvidersPayload {
  themes: VoiceIOOption[]
  wake: VoiceIOOption[]
  stt: VoiceIOOption[]
  tts: VoiceIOOption[]
}

interface OrbWakeConfig {
  enabled: boolean
  always_on: boolean
  hold_to_talk: boolean
  autostart_windows: boolean
  orb_position: OrbPosition
  orb_theme?: OrbTheme
  stt_engine?: string
  tts_engine?: string
  wake_engine?: string
  idle_timeout_seconds: number
  wake_monitor_running: boolean
  live_partials_enabled: boolean
  live_fast_enabled: boolean
  speculative_enabled: boolean
  screen_prewarm_enabled: boolean
  learned_shortcuts_enabled: boolean
  point_ring_enabled: boolean
}

interface LearnedShortcutItem {
  key: string
  trigger: string
  commands: string[]
  summary: string
  user_defined: boolean
  used: string
}

interface WatchJobItem {
  id: string
  target_phrase: string
  window_title: string
  follow_up: string
  poll_interval_s: number
}

interface VoiceAskMetric {
  label: string
  transcript: string
  action: string
  route_type: 'fast' | 'shortcut' | 'speculative' | 'llm'
  total_ms: number
  stt_ms: number
  route_ms: number
  fast_ms: number
  speculative_ms: number
  llm_ms: number
}

interface VoiceMetricsPayload {
  asks: VoiceAskMetric[]
  total_asks: number
  median_ms: number
  instant_pct: number
  speculative_hits: number
}

interface OrbSettingsPanelProps {
  authenticated: boolean
  backendUrl: string
  alwaysOn: boolean
  alwaysOnBusy: boolean
  onToggleAlwaysOn: (enabled: boolean) => void
  holdToTalk: boolean
  holdToTalkBusy: boolean
  onToggleHoldToTalk: (enabled: boolean) => void
}

const DEFAULT_CFG: OrbWakeConfig = {
  enabled: true,
  always_on: true,
  hold_to_talk: false,
  autostart_windows: true,
  orb_position: 'bottom_right',
  orb_theme: 'sunday_orb',
  stt_engine: 'faster_whisper',
  tts_engine: 'kokoro_local',
  wake_engine: 'host_vad_whisper',
  idle_timeout_seconds: 5,
  wake_monitor_running: false,
  live_partials_enabled: true,
  live_fast_enabled: true,
  speculative_enabled: true,
  screen_prewarm_enabled: true,
  learned_shortcuts_enabled: true,
  point_ring_enabled: true,
}

const POSITIONS: Array<{ id: OrbPosition; label: string }> = [
  { id: 'bottom_right', label: 'Bottom Right' },
  { id: 'bottom_left', label: 'Bottom Left' },
  { id: 'top_right', label: 'Top Right' },
  { id: 'top_left', label: 'Top Left' },
]

const DEFAULT_IO_PROVIDERS: VoiceIOProvidersPayload = {
  themes: [
    { id: 'sunday_orb', label: 'Sunday Orb', description: 'Machined hardware pill' },
    { id: 'jarvis_hud', label: 'Jarvis HUD', description: 'Concentric rotating reticle' },
    { id: 'talking_dot', label: 'Talking Dot', description: 'Minimal reactive dot' },
    { id: 'notch_bar', label: 'Notch Bar', description: 'Top-center expanding bar' },
    { id: 'typing_cursor', label: 'Typing Cursor', description: 'Monospace live cursor' },
  ],
  wake: [
    { id: 'host_vad_whisper', label: 'Host VAD + Whisper', local: true, available: true },
    { id: 'vosk_offline', label: 'Vosk Offline', local: true, available: true },
    { id: 'push_to_talk', label: 'Push-to-Talk (Alt+S)', local: true, available: true },
    { id: 'web_speech', label: 'Web Speech API', local: false, available: true },
  ],
  stt: [
    { id: 'faster_whisper', label: 'Faster-Whisper (Local)', local: true, available: true },
    { id: 'vosk_local', label: 'Vosk WASM / Local', local: true, available: true },
    { id: 'openai_whisper', label: 'OpenAI Whisper API', local: false, available: false },
    { id: 'web_speech', label: 'Web Speech STT', local: false, available: true },
  ],
  tts: [
    { id: 'kokoro_local', label: 'Kokoro Neural TTS (Local)', local: true, available: true },
    { id: 'elevenlabs', label: 'ElevenLabs Streaming', local: false, available: false },
    { id: 'os_system', label: 'OS System Voice', local: true, available: true },
    { id: 'openai_realtime', label: 'OpenAI Realtime Voice', local: false, available: false },
  ],
}

const TIMEOUT_OPTIONS = [3, 5, 10, 15]

function SwitchRow({
  title,
  description,
  checked,
  disabled,
  ariaLabel,
  tone = 'amber',
  onToggle,
}: {
  title: string
  description: string
  checked: boolean
  disabled?: boolean
  ariaLabel: string
  tone?: 'amber' | 'sky'
  onToggle: () => void
}) {
  return (
    <div className="flex items-center justify-between gap-3 rounded-lg border border-border bg-background px-4 py-3 text-[12.5px]">
      <div className="min-w-0">
        <div className="text-foreground font-medium">{title}</div>
        <div className="text-[12px] text-muted-foreground">{description}</div>
      </div>
      <Switch
        checked={checked}
        disabled={disabled}
        aria-label={ariaLabel}
        tone={tone}
        onCheckedChange={() => onToggle()}
      />
    </div>
  )
}

export const OrbSettingsPanel: React.FC<OrbSettingsPanelProps> = ({
  authenticated,
  backendUrl,
  alwaysOn,
  alwaysOnBusy,
  onToggleAlwaysOn,
  holdToTalk,
  holdToTalkBusy,
  onToggleHoldToTalk,
}) => {
  const [config, setConfig] = useState<OrbWakeConfig>(DEFAULT_CFG)
  const [shortcuts, setShortcuts] = useState<LearnedShortcutItem[]>([])
  const [watches, setWatches] = useState<WatchJobItem[]>([])
  const [metrics, setMetrics] = useState<VoiceMetricsPayload>({
    asks: [],
    total_asks: 0,
    median_ms: 0,
    instant_pct: 0,
    speculative_hits: 0,
  })
  const [sttEngine, setSttEngine] = useState<string>('Checking…')
  const [ioProviders, setIoProviders] = useState<VoiceIOProvidersPayload>(DEFAULT_IO_PROVIDERS)
  const [loading, setLoading] = useState(false)
  const [savingKey, setSavingKey] = useState<string | null>(null)
  const [triggerInput, setTriggerInput] = useState('')
  const [commandInput, setCommandInput] = useState('')
  const [statusMsg, setStatusMsg] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const requestVoice = useCallback(
    async (path: string, init?: { method?: string; headers?: Record<string, string>; body?: string }) => {
      if (!isLoopbackUrl(backendUrl)) {
        try {
          const localRes = await apiClient.request(path, {
            baseUrl: LOCAL_FALLBACK_URL,
            skipAuth: true,
            skipUnauthorizedHandler: true,
            ...init,
          })
          if (localRes.ok) {
            return localRes
          }
        } catch {
          // Fall through to remote backendUrl if local backend is not running.
        }
      }
      let res = await apiClient.request(path, {
        baseUrl: backendUrl,
        skipUnauthorizedHandler: true,
        ...init,
      })
      if (res.status === 401 && isLoopbackUrl(backendUrl)) {
        res = await apiClient.request(path, {
          baseUrl: backendUrl,
          skipAuth: true,
          skipUnauthorizedHandler: true,
          ...init,
        })
      }
      return res
    },
    [backendUrl],
  )

  const refreshAll = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    try {
      const [cfgRes, scRes, wtRes, stRes, mtRes, ioRes] = await Promise.all([
        requestVoice('/voice/wake-config'),
        requestVoice('/voice/shortcuts'),
        requestVoice('/voice/watches'),
        requestVoice('/voice/status'),
        requestVoice('/voice/metrics'),
        requestVoice('/voice/io-providers'),
      ])
      if (cfgRes.ok) {
        const d = (await cfgRes.json()) as Partial<OrbWakeConfig>
        setConfig((prev) => ({ ...prev, ...d }))
      }
      if (scRes.ok) {
        const d = (await scRes.json()) as { shortcuts?: LearnedShortcutItem[] }
        setShortcuts(Array.isArray(d.shortcuts) ? d.shortcuts : [])
      }
      if (wtRes.ok) {
        const d = (await wtRes.json()) as { watches?: WatchJobItem[] }
        setWatches(Array.isArray(d.watches) ? d.watches : [])
      }
      if (stRes.ok) {
        const d = (await stRes.json()) as { stt?: { available?: boolean; engine?: string } }
        setSttEngine(d.stt?.available ? d.stt.engine || 'Faster-Whisper' : 'Unavailable')
      }
      if (mtRes.ok) {
        const d = (await mtRes.json()) as Partial<VoiceMetricsPayload>
        setMetrics({
          asks: Array.isArray(d.asks) ? d.asks : [],
          total_asks: Number(d.total_asks || 0),
          median_ms: Number(d.median_ms || 0),
          instant_pct: Number(d.instant_pct || 0),
          speculative_hits: Number(d.speculative_hits || 0),
        })
      }
      if (ioRes.ok) {
        const d = (await ioRes.json()) as Partial<VoiceIOProvidersPayload>
        if (Array.isArray(d.themes) && Array.isArray(d.stt) && Array.isArray(d.tts) && Array.isArray(d.wake)) {
          setIoProviders({
            themes: d.themes,
            wake: d.wake,
            stt: d.stt,
            tts: d.tts,
          })
        }
      }
    } catch {
      // keep existing state on transient error
    } finally {
      setLoading(false)
    }
  }, [authenticated, requestVoice])

  useEffect(() => {
    void refreshAll()
  }, [refreshAll])

  const patchWakeConfig = async (patch: Partial<OrbWakeConfig>, keyLabel: string) => {
    if (!authenticated || savingKey) return
    const previous = config
    setSavingKey(keyLabel)
    setErrorMsg(null)
    setStatusMsg(null)
    setConfig((prev) => ({ ...prev, ...patch }))
    try {
      const res = await requestVoice('/voice/wake-config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      })
      if (res.ok) {
        const d = (await res.json()) as Partial<OrbWakeConfig>
        setConfig((prev) => ({ ...prev, ...d }))
        setStatusMsg('Orb setting saved.')
      } else {
        setConfig(previous)
        setErrorMsg(`Failed to update Orb setting (HTTP ${res.status}).`)
      }
    } catch {
      setConfig(previous)
      setErrorMsg('Failed to update Orb setting.')
    } finally {
      setSavingKey(null)
    }
  }

  const handleAddShortcut = async (e: React.FormEvent) => {
    e.preventDefault()
    const trig = triggerInput.trim()
    const cmd = commandInput.trim()
    if (!authenticated || !trig || !cmd) return
    setSavingKey('add-shortcut')
    setErrorMsg(null)
    setStatusMsg(null)
    try {
      const res = await requestVoice('/voice/shortcuts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ trigger: trig, command: cmd }),
      })
      if (res.ok) {
        const d = (await res.json()) as { saved?: boolean; shortcuts?: LearnedShortcutItem[] }
        if (Array.isArray(d.shortcuts)) setShortcuts(d.shortcuts)
        if (d.saved) {
          setTriggerInput('')
          setCommandInput('')
          setStatusMsg(`Saved macro "${trig}".`)
        } else {
          setErrorMsg('Shortcut rejected by safety filter (avoid delete/close/lock commands).')
        }
      } else {
        setErrorMsg(`Failed to add shortcut (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMsg('Failed to add shortcut.')
    } finally {
      setSavingKey(null)
    }
  }

  const handleDeleteShortcut = async (trigger: string) => {
    if (!authenticated) return
    setSavingKey(`del-${trigger}`)
    setErrorMsg(null)
    setStatusMsg(null)
    try {
      const res = await requestVoice('/voice/shortcuts/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ trigger }),
      })
      if (res.ok) {
        const d = (await res.json()) as { shortcuts?: LearnedShortcutItem[] }
        if (Array.isArray(d.shortcuts)) setShortcuts(d.shortcuts)
        setStatusMsg(`Removed shortcut "${trigger}".`)
      } else {
        setErrorMsg(`Failed to delete shortcut "${trigger}" (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMsg(`Failed to delete shortcut "${trigger}".`)
    } finally {
      setSavingKey(null)
    }
  }

  const handleStopAllWatches = async () => {
    if (!authenticated) return
    setSavingKey('stop-watches')
    setErrorMsg(null)
    try {
      const res = await requestVoice('/voice/watches/stop', {
        method: 'POST',
      })
      if (res.ok) {
        setWatches([])
        setStatusMsg('Stopped all 5-second OCR watches.')
      } else {
        setErrorMsg(`Failed to stop watches (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMsg('Failed to stop watches.')
    } finally {
      setSavingKey(null)
    }
  }

  const handleStopWatch = async (watchId: string) => {
    if (!authenticated) return
    setSavingKey(`stop-watch-${watchId}`)
    setErrorMsg(null)
    try {
      const res = await requestVoice('/voice/watches/stop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: watchId }),
      })
      if (res.ok) {
        setWatches((prev) => prev.filter((item) => item.id !== watchId))
        setStatusMsg('Stopped screen watch.')
      } else {
        setErrorMsg(`Failed to stop watch (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMsg('Failed to stop watch.')
    } finally {
      setSavingKey(null)
    }
  }

  const triggerWakeOrb = () => {
    window.dispatchEvent(new CustomEvent('sunday:wake-toggle'))
  }

  return (
    <div className="flex flex-col gap-5 max-w-5xl animate-fade-in">
      {/* Live Orb Status Banner */}
      <Card className="p-6">
        <div className="flex flex-wrap items-center justify-between gap-4 mb-5">
          <div>
            <h2 className="text-[16px] font-medium text-foreground flex items-center gap-2">
              <Radio size={16} strokeWidth={1.5} className="text-accent" />
              Sunday Orb Settings
            </h2>
            <p className="text-[12.5px] text-muted-foreground mt-0.5">
              Configure wake word, optional Hold-to-Talk, low-latency pipelines, learned voice shortcuts, and 5-second screen watches.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              onClick={triggerWakeOrb}
              disabled={!authenticated || !alwaysOn}
            >
              <Mic size={13} strokeWidth={1.5} />
              Wake Orb (Alt+S)
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => void refreshAll()}
              disabled={!authenticated || loading}
            >
              <RefreshCw size={13} strokeWidth={1.5} className={loading ? 'animate-spin' : ''} />
              Refresh
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-[12px]">
          <div className="rounded-lg border border-border bg-background px-3.5 py-2.5 flex items-center justify-between">
            <span className="text-muted-foreground">Orb Mode</span>
            <span className="font-mono text-accent">
              {!alwaysOn ? 'Disabled' : holdToTalk ? 'Wake + Hold Alt+S' : 'Wake Word (Default)'}
            </span>
          </div>
          <div className="rounded-lg border border-border bg-background px-3.5 py-2.5 flex items-center justify-between">
            <span className="text-muted-foreground">Host Mic Monitor</span>
            <span className={cn('font-mono', config.wake_monitor_running ? 'text-positive' : 'text-muted-foreground')}>
              {config.wake_monitor_running ? 'Running' : 'Standby'}
            </span>
          </div>
          <div className="rounded-lg border border-border bg-background px-3.5 py-2.5 flex items-center justify-between">
            <span className="text-muted-foreground">Local STT Engine</span>
            <span className="font-mono text-foreground truncate max-w-[160px]">{sttEngine}</span>
          </div>
        </div>

        {errorMsg && (
          <Alert variant="destructive" className="mt-3 text-[12px]">
            {errorMsg}
          </Alert>
        )}
        {statusMsg && !errorMsg && (
          <div className="mt-3 text-[12px] font-mono text-positive" role="status">
            {statusMsg}
          </div>
        )}
      </Card>

      {/* Recent Asks Latency & Fast-Path */}
      <Card className="p-6 flex flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-[14px] font-medium text-foreground flex items-center gap-2">
              <BarChart3 size={15} strokeWidth={1.5} className="text-positive" />
              Recent Asks Latency &amp; Fast-Path
            </h3>
            <p className="text-[12px] text-muted-foreground mt-0.5">
              Response time (ms) across your last {metrics.asks.length || 30} Orb asks, colored by routing tier.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-[11.5px] font-mono">
            <span className="inline-flex items-center gap-1.5 text-positive">
              <span className="size-2 rounded-sm bg-[#4cc38a]" />
              Zero-LLM
            </span>
            <span className="inline-flex items-center gap-1.5 text-online">
              <span className="size-2 rounded-sm bg-[#38bdf8]" />
              Speculative
            </span>
            <span className="inline-flex items-center gap-1.5 text-accent">
              <span className="size-2 rounded-sm bg-[#f5a623]" />
              Full LLM
            </span>
          </div>
        </div>

        <div className="grid grid-cols-3 gap-3 text-[12px]">
          <div className="rounded-lg border border-border bg-background px-3.5 py-2.5">
            <div className="text-muted-foreground text-[11px]">Median Latency</div>
            <div className="font-mono text-[15px] text-foreground mt-0.5 tabular-nums">
              {metrics.total_asks > 0 ? `${metrics.median_ms} ms` : '—'}
            </div>
          </div>
          <div className="rounded-lg border border-border bg-background px-3.5 py-2.5">
            <div className="text-muted-foreground text-[11px]">Zero-LLM Instant</div>
            <div className="font-mono text-[15px] text-positive mt-0.5 tabular-nums">
              {metrics.total_asks > 0 ? `${metrics.instant_pct}%` : '—'}
            </div>
          </div>
          <div className="rounded-lg border border-border bg-background px-3.5 py-2.5">
            <div className="text-muted-foreground text-[11px]">Speculative Hits</div>
            <div className="font-mono text-[15px] text-online mt-0.5 tabular-nums">
              {metrics.speculative_hits}
            </div>
          </div>
        </div>

        {metrics.asks.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border px-4 py-8 text-center text-[12px] text-muted-foreground">
            No Orb asks recorded yet in this session. Say <span className="font-mono text-foreground">&ldquo;Sunday…&rdquo;</span> or press <span className="font-mono text-foreground">Alt+S</span> to see live latency bars.
          </div>
        ) : (
          <div className="rounded-xl border border-border bg-background p-3" data-testid="orb-latency-chart">
            <BarChart
              data={metrics.asks as unknown as Record<string, unknown>[]}
              xDataKey="label"
              stacked
              aspectRatio="3 / 1"
              margin={{ top: 18, right: 16, bottom: 28, left: 16 }}
            >
              <Grid horizontal />
              <Bar dataKey="fast_ms" fill="#4cc38a" stroke="#4cc38a" lineCap={4} />
              <Bar dataKey="speculative_ms" fill="#38bdf8" stroke="#38bdf8" lineCap={4} />
              <Bar dataKey="llm_ms" fill="#f5a623" stroke="#f5a623" lineCap={4} />
              <BarXAxis />
              <ChartTooltip
                showDatePill={false}
                rows={(point) => {
                  const p = point as unknown as VoiceAskMetric
                  return [
                    {
                      color: p.route_type === 'llm' ? '#f5a623' : p.route_type === 'speculative' ? '#38bdf8' : '#4cc38a',
                      label: p.transcript || p.action,
                      value: `${p.total_ms} ms`,
                    },
                    { color: '#85858b', label: 'STT / Route', value: `${p.stt_ms} / ${p.route_ms} ms` },
                  ]
                }}
              />
            </BarChart>
          </div>
        )}
      </Card>

      {/* Activation, Hotkey & Placement */}
      <Card className="p-6 flex flex-col gap-3">
        <h3 className="text-[14px] font-medium text-foreground mb-1">Activation, Hotkey &amp; Placement</h3>

        <SwitchRow
          title="Always-On Wake &amp; Background Mode"
          description='Keep the local "Sunday" wake-word listener and floating Orb active in the background.'
          checked={alwaysOn}
          disabled={!authenticated || alwaysOnBusy}
          ariaLabel="Orb Settings Always-On toggle"
          onToggle={() => onToggleAlwaysOn(!alwaysOn)}
        />

        <SwitchRow
          title="Hold-to-Talk Hotkey (Alt+S)"
          description='Optional: hold Alt+S to talk and release to transcribe immediately. Wake word ("Sunday") remains active by default.'
          checked={holdToTalk}
          disabled={!authenticated || !alwaysOn || holdToTalkBusy}
          ariaLabel="Orb Settings Hold-to-Talk toggle"
          tone="sky"
          onToggle={() => onToggleHoldToTalk(!holdToTalk)}
        />

        <SwitchRow
          title="Launch Sunday with Windows"
          description="Automatically start the background tray and Orb listener when you sign into Windows."
          checked={config.autostart_windows}
          disabled={!authenticated || !alwaysOn || savingKey === 'autostart_windows'}
          ariaLabel="Toggle launch with Windows"
          onToggle={() => void patchWakeConfig({ autostart_windows: !config.autostart_windows }, 'autostart_windows')}
        />

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
          <div className="rounded-lg border border-border bg-background px-4 py-3">
            <div className="text-[12.5px] font-medium text-foreground">Idle Sleep Timeout</div>
            <div className="text-[12px] text-muted-foreground mb-2.5">How long the Orb stays awake after waking before returning to standby.</div>
            <div className="flex items-center gap-1.5">
              {TIMEOUT_OPTIONS.map((sec) => (
                <button
                  key={sec}
                  type="button"
                  disabled={!authenticated || savingKey === 'idle_timeout_seconds'}
                  onClick={() => void patchWakeConfig({ idle_timeout_seconds: sec }, 'idle_timeout_seconds')}
                  aria-pressed={config.idle_timeout_seconds === sec}
                  className={cn(
                    'px-2.5 py-1 rounded-md text-[12px] font-mono border transition-colors cursor-pointer disabled:opacity-40',
                    config.idle_timeout_seconds === sec
                      ? 'border-accent/45 bg-accent/15 text-accent font-medium'
                      : 'border-border bg-secondary text-muted-foreground hover:text-foreground',
                  )}
                >
                  {sec}s
                </button>
              ))}
            </div>
          </div>

          <div className="rounded-lg border border-border bg-background px-4 py-3">
            <div className="text-[12.5px] font-medium text-foreground">Orb Screen Corner</div>
            <div className="text-[12px] text-muted-foreground mb-2.5">Preferred corner for the in-app floating Orb visualizer.</div>
            <div className="flex flex-wrap items-center gap-1.5">
              {POSITIONS.map((pos) => (
                <button
                  key={pos.id}
                  type="button"
                  disabled={!authenticated || savingKey === 'orb_position'}
                  onClick={() => void patchWakeConfig({ orb_position: pos.id }, 'orb_position')}
                  aria-pressed={config.orb_position === pos.id}
                  className={cn(
                    'px-2.5 py-1 rounded-md text-[12px] font-mono border transition-colors cursor-pointer disabled:opacity-40',
                    config.orb_position === pos.id
                      ? 'border-accent/45 bg-accent/15 text-accent font-medium'
                      : 'border-border bg-secondary text-muted-foreground hover:text-foreground',
                  )}
                >
                  {pos.label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </Card>

      {/* Voice UI Themes & Pluggable Voice I/O */}
      <Card className="p-6 flex flex-col gap-4">
        <div>
          <h3 className="text-[14px] font-medium text-foreground">Voice UI Themes &amp; Pluggable Voice I/O</h3>
          <p className="text-[12px] text-muted-foreground mt-0.5">
            Switch the floating Orb style and mix-and-match local or cloud Wake, STT, and TTS engines.
          </p>
        </div>

        <div>
          <div className="text-[12px] font-medium text-secondary-foreground mb-2">Voice UI Theme</div>
          <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
            {ioProviders.themes.map((t) => {
              const active = (config.orb_theme || 'sunday_orb') === t.id
              return (
                <button
                  key={t.id}
                  type="button"
                  disabled={!authenticated || savingKey === 'orb_theme'}
                  onClick={() => void patchWakeConfig({ orb_theme: t.id as OrbTheme }, 'orb_theme')}
                  aria-pressed={active}
                  className={cn(
                    'text-left rounded-lg border px-3 py-2 transition-colors cursor-pointer disabled:opacity-40',
                    active
                      ? 'border-accent/45 bg-accent/12 text-foreground'
                      : 'border-border bg-background text-muted-foreground hover:text-foreground',
                  )}
                >
                  <div className="text-[12px] font-medium">{t.label}</div>
                  {t.description && <div className="text-[11px] text-muted-foreground mt-0.5 line-clamp-2">{t.description}</div>}
                </button>
              )
            })}
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {(
            [
              { key: 'wake_engine', title: 'Wake Detector', items: ioProviders.wake, cur: config.wake_engine || 'host_vad_whisper' },
              { key: 'stt_engine', title: 'Speech-to-Text (STT)', items: ioProviders.stt, cur: config.stt_engine || 'faster_whisper' },
              { key: 'tts_engine', title: 'Text-to-Speech (TTS)', items: ioProviders.tts, cur: config.tts_engine || 'kokoro_local' },
            ] as const
          ).map((group) => (
            <div key={group.key} className="rounded-lg border border-border bg-background p-3 flex flex-col gap-2">
              <div className="text-[12px] font-medium text-foreground">{group.title}</div>
              <div className="flex flex-col gap-1.5">
                {group.items.map((opt) => {
                  const isUnavailable = opt.available === false
                  const active = group.cur === opt.id
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      disabled={!authenticated || savingKey === group.key || isUnavailable}
                      onClick={() => void patchWakeConfig({ [group.key]: opt.id } as Partial<OrbWakeConfig>, group.key)}
                      aria-pressed={active}
                      title={isUnavailable ? 'Requires API key in Models & Routing' : undefined}
                      className={cn(
                        'w-full flex items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-left text-[11.5px] transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed',
                        active
                          ? 'border-positive/45 bg-positive/12 text-foreground font-medium'
                          : 'border-border bg-sidebar text-muted-foreground hover:text-foreground',
                      )}
                    >
                      <span className="truncate">{opt.label}</span>
                      <span className="font-mono text-[10px] shrink-0 text-muted-foreground">
                        {opt.local ? 'Local' : opt.available ? 'Cloud' : 'Key Req'}
                      </span>
                    </button>
                  )
                })}
              </div>
            </div>
          ))}
        </div>
      </Card>

      {/* Speed & Intelligence Pipeline */}
      <Card className="p-6 flex flex-col gap-3">
        <div className="flex items-center gap-2 mb-1">
          <Zap size={15} strokeWidth={1.5} className="text-accent" />
          <h3 className="text-[14px] font-medium text-foreground">Speed &amp; Intelligence Pipeline</h3>
        </div>

        <SwitchRow
          title="Live Partial Transcripts"
          description="Stream recognized words into the Orb every ~600 ms while you speak."
          checked={config.live_partials_enabled}
          disabled={!authenticated || savingKey === 'live_partials_enabled'}
          ariaLabel="Toggle live partial transcripts"
          tone="sky"
          onToggle={() =>
            void patchWakeConfig({ live_partials_enabled: !config.live_partials_enabled }, 'live_partials_enabled')
          }
        />

        <SwitchRow
          title="Mid-Sentence Instant Commands"
          description="Execute safe navigation/open actions as soon as a partial clause stabilizes, without waiting for silence."
          checked={config.live_fast_enabled}
          disabled={!authenticated || !config.live_partials_enabled || savingKey === 'live_fast_enabled'}
          ariaLabel="Toggle mid-sentence instant commands"
          tone="sky"
          onToggle={() => void patchWakeConfig({ live_fast_enabled: !config.live_fast_enabled }, 'live_fast_enabled')}
        />

        <SwitchRow
          title="Speculative Start-Ahead"
          description="Pre-generate read-only LLM responses during brief speech pauses and commit or cancel on final STT."
          checked={config.speculative_enabled}
          disabled={!authenticated || savingKey === 'speculative_enabled'}
          ariaLabel="Toggle speculative start-ahead"
          tone="sky"
          onToggle={() =>
            void patchWakeConfig({ speculative_enabled: !config.speculative_enabled }, 'speculative_enabled')
          }
        />

        <SwitchRow
          title="Pre-Warm Screen Context on Wake"
          description="Snapshot the active window and UI controls on wake/key-down so screen questions have zero capture lag."
          checked={config.screen_prewarm_enabled}
          disabled={!authenticated || savingKey === 'screen_prewarm_enabled'}
          ariaLabel="Toggle screen context pre-warming"
          tone="sky"
          onToggle={() =>
            void patchWakeConfig({ screen_prewarm_enabled: !config.screen_prewarm_enabled }, 'screen_prewarm_enabled')
          }
        />

        <SwitchRow
          title="Visual Point Ring ([point X Y])"
          description='When asking "show me where X is", highlight the target coordinate with a click-through ring without clicking.'
          checked={config.point_ring_enabled}
          disabled={!authenticated || savingKey === 'point_ring_enabled'}
          ariaLabel="Toggle visual point ring"
          tone="sky"
          onToggle={() =>
            void patchWakeConfig({ point_ring_enabled: !config.point_ring_enabled }, 'point_ring_enabled')
          }
        />
      </Card>

      {/* Learned Shortcuts & Voice Macros */}
      <Card className="p-6 flex flex-col gap-4">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Bookmark size={15} strokeWidth={1.5} className="text-positive" />
            <h3 className="text-[14px] font-medium text-foreground">Learned Shortcuts &amp; Voice Macros</h3>
          </div>
          <Badge variant="outline" className="font-mono">
            {shortcuts.length} saved
          </Badge>
        </div>

        <SwitchRow
          title="Auto-Learn &amp; Replay Safe Shortcuts"
          description="Cache successful non-destructive fast commands for zero-LLM replay (including word reordering and app swapping)."
          checked={config.learned_shortcuts_enabled}
          disabled={!authenticated || savingKey === 'learned_shortcuts_enabled'}
          ariaLabel="Toggle learned shortcuts"
          onToggle={() =>
            void patchWakeConfig(
              { learned_shortcuts_enabled: !config.learned_shortcuts_enabled },
              'learned_shortcuts_enabled',
            )
          }
        />

        <form onSubmit={(e) => void handleAddShortcut(e)} className="grid grid-cols-1 sm:grid-cols-[1fr_1fr_auto] gap-2">
          <Input
            type="text"
            value={triggerInput}
            onChange={(e) => setTriggerInput(e.target.value)}
            placeholder='When I say… (e.g. "focus mode")'
            aria-label="Shortcut trigger phrase"
          />
          <Input
            type="text"
            value={commandInput}
            onChange={(e) => setCommandInput(e.target.value)}
            placeholder='Run command… (e.g. "open vscode")'
            aria-label="Shortcut command"
          />
          <Button
            type="submit"
            variant="default"
            disabled={!authenticated || !triggerInput.trim() || !commandInput.trim() || savingKey === 'add-shortcut'}
          >
            <Plus size={14} strokeWidth={1.5} />
            Add Macro
          </Button>
        </form>

        {shortcuts.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border px-4 py-4 text-[12px] text-muted-foreground">
            No learned shortcuts yet. Say <span className="font-mono text-foreground">&ldquo;When I say focus mode, open VS Code&rdquo;</span> or add one above.
          </div>
        ) : (
          <div className="divide-y divide-border rounded-lg border border-border bg-background">
            {shortcuts.map((sc) => (
              <div key={sc.key} className="flex items-center justify-between gap-3 px-4 py-2.5 text-[12px]">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-medium text-foreground truncate">{sc.trigger}</span>
                    <Badge variant={sc.user_defined ? 'online' : 'positive'} className="font-mono text-[10px]">
                      {sc.user_defined ? 'Macro' : 'Auto'}
                    </Badge>
                  </div>
                  <div className="text-[11.5px] font-mono text-muted-foreground truncate mt-0.5">
                    → {sc.commands.join(' && ')}
                  </div>
                </div>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={() => void handleDeleteShortcut(sc.trigger)}
                  disabled={savingKey === `del-${sc.trigger}`}
                  aria-label={`Forget shortcut ${sc.trigger}`}
                  className="text-muted-foreground hover:text-destructive shrink-0"
                  title="Forget shortcut"
                >
                  <Trash2 size={14} strokeWidth={1.5} />
                </Button>
              </div>
            ))}
          </div>
        )}
      </Card>

      {/* Active 5-Second OCR Screen Watches */}
      <Card className="p-6 flex flex-col gap-3">
        <div className="flex items-center justify-between gap-3">
          <div>
            <h3 className="text-[14px] font-medium text-foreground flex items-center gap-2">
              <Eye size={15} strokeWidth={1.5} className="text-online" />
              Active 5-Second OCR Watches
            </h3>
            <p className="text-[12px] text-muted-foreground mt-0.5">
              Zero-LLM local screen watches started with &ldquo;watch this page until it says…&rdquo;.
            </p>
          </div>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void handleStopAllWatches()}
            disabled={!authenticated || watches.length === 0 || savingKey === 'stop-watches'}
          >
            <Square size={12} strokeWidth={1.5} />
            Stop All Watches
          </Button>
        </div>

        {watches.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border px-4 py-3 text-[12px] text-muted-foreground">
            No active screen watches.
          </div>
        ) : (
          <div className="divide-y divide-border rounded-lg border border-border bg-background">
            {watches.map((w) => (
              <div key={w.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-[12px]">
                <div className="min-w-0">
                  <div className="text-foreground font-medium truncate">Watching for &ldquo;{w.target_phrase}&rdquo;</div>
                  <div className="text-[11.5px] font-mono text-muted-foreground truncate">
                    {w.window_title || 'Active screen'} · every {w.poll_interval_s}s
                    {w.follow_up ? ` · then: ${w.follow_up}` : ''}
                  </div>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => void handleStopWatch(w.id)}
                  disabled={!authenticated || savingKey === `stop-watch-${w.id}`}
                  aria-label={`Stop watch for ${w.target_phrase}`}
                  className="text-muted-foreground hover:text-destructive shrink-0"
                >
                  <Square size={12} strokeWidth={1.5} />
                  Stop
                </Button>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  )
}
