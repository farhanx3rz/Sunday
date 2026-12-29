/**
 * HoloCoreController — event-driven state & animation parameter controller
 * for Sunday's 3D holographic intelligence core.
 *
 * Preserves the exact idle hologram geometry and rendering parameters while
 * translating real application events into smooth, layer-specific modulation
 * (core illumination, independent shell/gimbal/orbital velocities, directional
 * spoke & circuit pulse densities, radial energy waves, and restrained warning
 * grading).
 *
 * A separate continuous "life" layer (see LifeSignals) adds breathing, a
 * heartbeat-driven circulation, attention, concentration, searching, drive,
 * response cadence, completion release, error arrhythmia, dormancy and a
 * physical spring. Its tempo is selected by the real operational state and its
 * envelopes fire only on real application events — it never invents activity.
 */

export type IntelligenceMode = 'local' | 'online' | 'auto'

export function isAbliteratedModel(model?: string | null): boolean {
  if (!model) return false
  return /abliterat/i.test(model)
}

export type CoreAvailability = 'full' | 'partial' | 'dead'

export type HoloOperationalState =
  | 'idle'
  | 'activating'
  | 'thinking'
  | 'retrieving'
  | 'executing'
  | 'responding'
  | 'completed'
  | 'error'
  | 'offline'
  | 'standby'
  | 'connecting'
  | 'connected'
  | 'failed'

export type SubsystemSectorKey = 'tasks' | 'model' | 'routing' | 'mode' | 'security' | 'telemetry'

export type HoloActivityEvent =
  | { id?: number; type: 'command.received'; source?: 'task' | 'conversation' | 'voice'; taskType?: string }
  | { id?: number; type: 'task.event'; eventType: string; taskType?: string; runningCount?: number }
  | { id?: number; type: 'conversation.stream'; phase: 'start' | 'delta' | 'speaking' | 'done' | 'error' }
  | { id?: number; type: 'retrieval.activity'; active: boolean; source?: 'research' | 'health' | 'voice' }
  | { id?: number; type: 'routing.decision'; isLocal?: boolean; eligible?: boolean }
  | { id?: number; type: 'subsystem.pulse'; sector: SubsystemSectorKey }
  /** Real user presence near the core (pointer approach, typing a command, focusing the input). */
  | { id?: number; type: 'user.presence'; kind: 'pointer' | 'typing' | 'focus' | 'hover' }

/**
 * Continuous "life" signals layered on top of the operational LayerTargets.
 *
 * These never represent fabricated telemetry: every term is either a resting
 * biological-style rhythm (breath / heartbeat) whose tempo is chosen by the
 * real operational state, or an envelope triggered by a real application event
 * (command received, stream deltas, completion, failure, user presence).
 */
export interface LifeSignals {
  /** 0..1 dashboard awakening progress (ignition sequence on mount). */
  wake: number
  /** Continuous breathing phase in radians (sample with breathAt(phase - lag)). */
  breathPhase: number
  /** Composite breath value at the nucleus, roughly -1..1. */
  breath: number
  /** Breathing amplitude 0..~1.1 (deep when calm, shallow when concentrating). */
  breathDepth: number
  /** Nucleus "lub-dub" heartbeat envelope, 0..~1.6. */
  heartbeat: number
  /** Seconds since the last heartbeat (drives the outward circulatory wave). */
  beatAge: number
  /** Strength of the last heartbeat. */
  beatStrength: number
  /** Circulatory surge 0..1 — energy pushed through circuits by each beat. */
  surge: number
  /** 0..1 attention to the user (pointer approach, typing, hover). */
  awareness: number
  /** 0..1 inward concentration while thinking. */
  focus: number
  /** 0..1 retrieval searchlight strength. */
  search: number
  /** Searchlight azimuth (radians). */
  searchAngle: number
  /** 0..1 coordinated energetic drive while executing. */
  drive: number
  /** 0..1 smoothed response cadence from real streaming deltas / speech. */
  voice: number
  /** 0..1 completion energy release. */
  release: number
  /** 0..1 error arrhythmia / disruption. */
  disrupt: number
  /** 0..1 offline dormancy. */
  dormancy: number
  /** Physical spring displacement (+ swell / − contraction). */
  spring: number
  /** Restrained tremor amplitude (errors only). */
  tremor: number
}

interface LifeProfile {
  breathPeriod: number
  breathDepth: number
  beatInterval: number
  beatStrength: number
  focus: number
  search: number
  drive: number
}

export const LIFE_PROFILES: Record<HoloOperationalState, LifeProfile> = {
  idle: { breathPeriod: 5.8, breathDepth: 1.0, beatInterval: 1.7, beatStrength: 0.36, focus: 0, search: 0, drive: 0 },
  standby: { breathPeriod: 7.0, breathDepth: 0.8, beatInterval: 2.2, beatStrength: 0.26, focus: 0, search: 0, drive: 0 },
  activating: { breathPeriod: 3.4, breathDepth: 0.7, beatInterval: 0.95, beatStrength: 0.78, focus: 0.35, search: 0, drive: 0.2 },
  thinking: { breathPeriod: 3.8, breathDepth: 0.5, beatInterval: 1.05, beatStrength: 0.55, focus: 1.0, search: 0, drive: 0 },
  retrieving: { breathPeriod: 4.2, breathDepth: 0.55, beatInterval: 1.15, beatStrength: 0.55, focus: 0.45, search: 1.0, drive: 0 },
  executing: { breathPeriod: 3.0, breathDepth: 0.62, beatInterval: 0.8, beatStrength: 0.8, focus: 0.25, search: 0, drive: 1.0 },
  responding: { breathPeriod: 3.6, breathDepth: 0.8, beatInterval: 0.95, beatStrength: 0.6, focus: 0.2, search: 0, drive: 0.3 },
  completed: { breathPeriod: 4.8, breathDepth: 1.1, beatInterval: 1.3, beatStrength: 0.7, focus: 0, search: 0, drive: 0 },
  error: { breathPeriod: 4.4, breathDepth: 0.45, beatInterval: 1.35, beatStrength: 0.45, focus: 0, search: 0, drive: 0 },
  offline: { breathPeriod: 9.5, breathDepth: 0.42, beatInterval: 4.8, beatStrength: 0.14, focus: 0, search: 0, drive: 0 },
  connecting: { breathPeriod: 3.8, breathDepth: 0.7, beatInterval: 1.1, beatStrength: 0.55, focus: 0.3, search: 0.6, drive: 0 },
  connected: { breathPeriod: 4.8, breathDepth: 0.9, beatInterval: 1.3, beatStrength: 0.62, focus: 0, search: 0, drive: 0 },
  failed: { breathPeriod: 5.0, breathDepth: 0.42, beatInterval: 1.6, beatStrength: 0.38, focus: 0, search: 0, drive: 0 },
}

/**
 * Organic, non-repeating breath curve. Incommensurate harmonics mean no two
 * breaths are identical, while the dominant period stays the requested one.
 */
export function breathAt(phase: number): number {
  return (
    Math.sin(phase) * (0.82 + 0.18 * Math.sin(phase * 0.371 + 1.1)) +
    0.12 * Math.sin(phase * 2.13 + 0.4) +
    0.05 * Math.sin(phase * 3.71 + 2.2)
  )
}

const WAKE_DURATION = 2.9
const WAKE_DURATION_REDUCED = 0.6

function smootherstep(t: number): number {
  const x = Math.max(0, Math.min(1, t))
  return x * x * x * (x * (x * 6 - 15) + 10)
}

function gauss(x: number, mu: number, sigma: number): number {
  const d = (x - mu) / sigma
  return Math.exp(-d * d)
}

function mulberry32(seed: number) {
  let s = seed >>> 0
  return () => {
    s = (s + 0x6d2b79f5) >>> 0
    let t = s
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export interface LayerTargets {
  energy: number
  core: number
  warmth: number
  danger: number
  flowSpeed: number
  outerPulses: number
  innerPulses: number
  spokePulses: number
  ringPulses: number
  spokeDir: number
  nucSpin: number
  innerSpin: number
  shellSpin: number
  outerSpin: number
  scan: number
  platform: number
}

const SECTOR_INDEX: Record<SubsystemSectorKey, number> = {
  tasks: 0,
  model: 1,
  routing: 2,
  mode: 3,
  security: 4,
  telemetry: 5,
}

export const IDLE_TARGETS: LayerTargets = {
  energy: 1.0,
  core: 1.0,
  warmth: 1.0,
  danger: 0.0,
  flowSpeed: 0.55,
  outerPulses: 0.42,
  innerPulses: 0.42,
  spokePulses: 0.42,
  ringPulses: 0.42,
  spokeDir: 1.0,
  nucSpin: 1.0,
  innerSpin: 1.0,
  shellSpin: 1.0,
  outerSpin: 1.0,
  scan: 0.35,
  platform: 1.0,
}

export const STATE_TARGETS: Record<HoloOperationalState, LayerTargets> = {
  idle: { ...IDLE_TARGETS },
  standby: {
    energy: 0.84,
    core: 0.82,
    warmth: 0.92,
    danger: 0.0,
    flowSpeed: 0.48,
    outerPulses: 0.28,
    innerPulses: 0.30,
    spokePulses: 0.28,
    ringPulses: 0.28,
    spokeDir: 1.0,
    nucSpin: 0.82,
    innerSpin: 0.80,
    shellSpin: 0.82,
    outerSpin: 0.85,
    scan: 0.20,
    platform: 0.85,
  },
  activating: {
    energy: 1.14,
    core: 1.38,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 1.25,
    outerPulses: 0.72,
    innerPulses: 0.78,
    spokePulses: 0.88,
    ringPulses: 0.85,
    spokeDir: 1.0,
    nucSpin: 1.75,
    innerSpin: 1.55,
    shellSpin: 1.22,
    outerSpin: 1.15,
    scan: 0.92,
    platform: 1.32,
  },
  thinking: {
    energy: 1.08,
    core: 1.24,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 1.05,
    outerPulses: 0.68,
    innerPulses: 0.86,
    spokePulses: 0.90,
    ringPulses: 0.65,
    spokeDir: -0.65,
    nucSpin: 1.65,
    innerSpin: 1.72,
    shellSpin: 1.25,
    outerSpin: 1.12,
    scan: 0.88,
    platform: 1.10,
  },
  retrieving: {
    energy: 1.06,
    core: 1.16,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 1.22,
    outerPulses: 0.82,
    innerPulses: 0.78,
    spokePulses: 0.96,
    ringPulses: 0.76,
    spokeDir: -1.0,
    nucSpin: 1.35,
    innerSpin: 1.45,
    shellSpin: 1.18,
    outerSpin: 1.30,
    scan: 0.95,
    platform: 1.12,
  },
  executing: {
    energy: 1.16,
    core: 1.42,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 1.55,
    outerPulses: 1.0,
    innerPulses: 0.95,
    spokePulses: 0.95,
    ringPulses: 0.92,
    spokeDir: 1.0,
    nucSpin: 1.85,
    innerSpin: 1.80,
    shellSpin: 1.55,
    outerSpin: 1.42,
    scan: 0.58,
    platform: 1.22,
  },
  responding: {
    energy: 1.08,
    core: 1.26,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 0.96,
    outerPulses: 0.56,
    innerPulses: 0.74,
    spokePulses: 0.82,
    ringPulses: 0.60,
    spokeDir: 1.0,
    nucSpin: 1.35,
    innerSpin: 1.28,
    shellSpin: 1.15,
    outerSpin: 1.08,
    scan: 0.28,
    platform: 1.12,
  },
  completed: {
    energy: 1.12,
    core: 1.32,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 0.92,
    outerPulses: 0.86,
    innerPulses: 0.72,
    spokePulses: 0.76,
    ringPulses: 0.94,
    spokeDir: 1.0,
    nucSpin: 1.40,
    innerSpin: 1.22,
    shellSpin: 1.10,
    outerSpin: 1.32,
    scan: 0.45,
    platform: 1.28,
  },
  error: {
    energy: 0.92,
    core: 0.86,
    warmth: 0.95,
    danger: 0.58,
    flowSpeed: 0.42,
    outerPulses: 0.24,
    innerPulses: 0.30,
    spokePulses: 0.22,
    ringPulses: 0.20,
    spokeDir: 1.0,
    nucSpin: 0.65,
    innerSpin: 0.58,
    shellSpin: 0.55,
    outerSpin: 0.62,
    scan: 0.0,
    platform: 0.90,
  },
  offline: {
    energy: 0.52,
    core: 0.45,
    warmth: 0.25,
    danger: 0.0,
    flowSpeed: 0.28,
    outerPulses: 0.07,
    innerPulses: 0.07,
    spokePulses: 0.07,
    ringPulses: 0.07,
    spokeDir: 1.0,
    nucSpin: 0.4,
    innerSpin: 0.4,
    shellSpin: 0.4,
    outerSpin: 0.4,
    scan: 0.0,
    platform: 0.65,
  },
  connecting: {
    energy: 1.0,
    core: 1.12,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 1.05,
    outerPulses: 0.62,
    innerPulses: 0.68,
    spokePulses: 0.68,
    ringPulses: 0.65,
    spokeDir: -0.6,
    nucSpin: 1.45,
    innerSpin: 1.40,
    shellSpin: 1.25,
    outerSpin: 1.20,
    scan: 0.92,
    platform: 1.15,
  },
  connected: {
    energy: 1.1,
    core: 1.28,
    warmth: 1.0,
    danger: 0.0,
    flowSpeed: 1.1,
    outerPulses: 0.72,
    innerPulses: 0.74,
    spokePulses: 0.72,
    ringPulses: 0.78,
    spokeDir: 1.0,
    nucSpin: 1.35,
    innerSpin: 1.30,
    shellSpin: 1.20,
    outerSpin: 1.20,
    scan: 0.50,
    platform: 1.22,
  },
  failed: {
    energy: 0.80,
    core: 0.74,
    warmth: 0.90,
    danger: 0.52,
    flowSpeed: 0.36,
    outerPulses: 0.14,
    innerPulses: 0.18,
    spokePulses: 0.14,
    ringPulses: 0.14,
    spokeDir: 1.0,
    nucSpin: 0.5,
    innerSpin: 0.48,
    shellSpin: 0.45,
    outerSpin: 0.52,
    scan: 0.0,
    platform: 0.82,
  },
}

export const ONLINE_POWERED_DOWN_PROFILE: LayerTargets = {
  energy: 0.18,
  core: 0.08,
  warmth: 0.25,
  danger: 0.0,
  flowSpeed: 0.004,
  outerPulses: 0.0,
  innerPulses: 0.0,
  spokePulses: 0.0,
  ringPulses: 0.0,
  spokeDir: 1.0,
  nucSpin: 0.015,
  innerSpin: 0.015,
  shellSpin: 0.01,
  outerSpin: 0.01,
  scan: 0.0,
  platform: 0.12,
}

function easeOutCubic(t: number): number {
  const u = 1 - Math.max(0, Math.min(1, t))
  return 1 - u * u * u
}

export class HoloCoreController {
  current: LayerTargets = { ...IDLE_TARGETS }
  theme = 0
  autoMix = 0
  abliterated = 0
  waveRadius = 0
  waveIntensity = 0
  activeSector = -1

  private intelligenceMode: IntelligenceMode = 'local'
  private availability: CoreAvailability = 'full'
  private isAbliterated = false
  private modePulseBoost = 0
  private baseState: HoloOperationalState = 'idle'
  private transientState: HoloOperationalState | null = null
  private transientTimer = 0
  private transientFollowUp: HoloOperationalState | null = null

  private waveActive = false
  private waveProgress = 0
  private waveDuration = 0.85
  private wavePeak = 0

  private deltaBoost = 0
  private errorShock = 0
  private sectorTimer = 0
  private retrievalWaveCooldown = 0
  private scanBoost = 0

  // --- life layer -----------------------------------------------------------
  life: LifeSignals = {
    wake: 0,
    breathPhase: 0,
    breath: 0,
    breathDepth: LIFE_PROFILES.idle.breathDepth,
    heartbeat: 0,
    beatAge: 10,
    beatStrength: 0,
    surge: 0,
    awareness: 0,
    focus: 0,
    search: 0,
    searchAngle: 0.6,
    drive: 0,
    voice: 0,
    release: 0,
    disrupt: 0,
    dormancy: 0,
    spring: 0,
    tremor: 0,
  }
  private rand = mulberry32(0x5d0a7)
  private lifeProfile: LifeProfile = { ...LIFE_PROFILES.idle }
  private wakeTime = 0
  private beatClock = 0
  private nextBeatIn = 0.9
  private awarenessTarget = 0
  private glanceCooldown = 0
  private voiceTarget = 0
  private springVel = 0
  private pendingKick = 0
  private pendingKickTimer = 0

  get effectiveState(): HoloOperationalState {
    if (this.baseState === 'offline') return 'offline'
    return this.transientState ?? this.baseState
  }

  getIntelligenceMode(): IntelligenceMode {
    return this.intelligenceMode
  }

  setAvailability(avail: CoreAvailability) {
    this.availability = avail
  }

  getAbliterated(): boolean {
    return this.isAbliterated
  }

  setAbliterated(active: boolean) {
    if (active === this.isAbliterated) return
    this.isAbliterated = active
    if (this.baseState !== 'offline') {
      this.pulseSector('model')
      this.modePulseBoost = Math.max(this.modePulseBoost, 0.30)
      this.scanBoost = Math.max(this.scanBoost, 0.50)
      this.triggerWave(0.64, 1.0)
      this.kick(0.75)
    }
  }

  /** Transitions cleanly between Local Amber and Online Electric-Blue intelligence. */
  setIntelligenceMode(mode: IntelligenceMode) {
    if (mode === this.intelligenceMode) return
    this.intelligenceMode = mode
    if (this.baseState !== 'offline') {
      this.pulseSector('mode')
      this.modePulseBoost = 0.34
      this.scanBoost = Math.max(this.scanBoost, 0.55)
      this.triggerWave(0.68, 1.05)
      this.kick(0.9)
    }
  }

  /**
   * Real user presence near the core (pointer approach, hovering a subsystem,
   * typing a command). Produces a subtle, rate-limited awareness response.
   */
  notice(strength = 0.6) {
    if (this.baseState === 'offline') return
    const wasCalm = this.life.awareness < 0.18
    this.awarenessTarget = Math.min(1, Math.max(this.awarenessTarget, strength))
    if (wasCalm && strength >= 0.45 && this.glanceCooldown <= 0) {
      this.glanceCooldown = 3.5
      this.kick(0.45)
      this.nextBeatIn = Math.min(this.nextBeatIn, this.beatClock + 0.12)
    }
  }

  /** Updates the steady operational state driven by React application state. */
  setBaseState(next: HoloOperationalState) {
    if (next === this.baseState) return
    const prev = this.baseState
    this.baseState = next

    if (next === 'error' || next === 'failed') {
      this.transientState = null
      this.transientFollowUp = null
      this.errorShock = 1.0
      this.disturb()
      return
    }

    if (prev === 'error' || prev === 'failed') {
      this.errorShock = 0
    }

    // Reviving from dormancy: a gentle first heartbeat and an outward breath.
    if (prev === 'offline') {
      this.kick(0.8)
      this.nextBeatIn = Math.min(this.nextBeatIn, this.beatClock + 0.25)
      this.triggerWave(0.38, 1.15)
    }

    // Immediate transitions from idle -> active work trigger a smooth wake-up beat
    // unless a command.received event already kicked off the activation envelope.
    if (next === 'activating') {
      this.enterTransient('activating', 0.68, 'thinking')
      this.triggerWave(0.52, 0.72)
      this.acknowledge()
      return
    }

    if (next === 'completed') {
      this.enterTransient('completed', 1.35, 'idle')
      this.triggerWave(0.65, 1.35)
      this.celebrate()
      return
    }

    if (next === 'retrieving') {
      this.transientState = null
      this.scanBoost = Math.max(this.scanBoost, 0.45)
      this.triggerWave(0.42, 0.9)
      return
    }

    if (next === 'executing' && prev === 'idle') {
      this.enterTransient('activating', 0.45, 'executing')
      this.triggerWave(0.50, 0.65)
      this.acknowledge(0.8)
      return
    }

    // Returning to idle from active processing lets any completion wave finish naturally.
    if (next === 'idle' && (prev === 'thinking' || prev === 'executing' || prev === 'responding')) {
      if (this.transientState === 'completed') return
    }

    if (next === 'offline') {
      this.transientState = null
      this.transientTimer = 0
      this.transientFollowUp = null
      this.waveActive = false
      this.waveProgress = 0
      this.waveIntensity = 0
      this.waveRadius = 0
      this.deltaBoost = 0
      this.modePulseBoost = 0
      this.scanBoost = 0
      // Dormancy: no pending acknowledgements or attention; tempo winds down gradually in stepLife.
      this.pendingKick = 0
      this.pendingKickTimer = 0
      this.awarenessTarget = 0
      this.voiceTarget = 0
    }
  }

  /** Receives discrete real events from Sunday WS, SSE, Voice, or ModelGateway. */
  dispatch(ev: HoloActivityEvent) {
    if (this.baseState === 'offline') return
    switch (ev.type) {
      case 'command.received': {
        const follow: HoloOperationalState =
          ev.source === 'conversation'
            ? 'responding'
            : ev.taskType === 'research' || ev.taskType === 'document'
            ? 'retrieving'
            : 'thinking'
        this.pulseSector(ev.source === 'conversation' ? 'model' : 'tasks')
        // Smooth interruption handling: don't snap or restart wave violently if mid-activation.
        if (this.transientState === 'activating') {
          this.transientFollowUp = follow
          this.transientTimer = Math.max(this.transientTimer, 0.42)
          this.acknowledge(0.45)
        } else {
          this.enterTransient('activating', 0.68, follow)
          this.triggerWave(0.52, 0.72)
          this.acknowledge()
        }
        break
      }

      case 'task.event': {
        this.pulseSector('tasks')
        const et = ev.eventType
        if (et === 'task.created') {
          if (this.effectiveState === 'idle' || this.effectiveState === 'standby' || this.effectiveState === 'completed') {
            const follow: HoloOperationalState =
              ev.taskType === 'research' || ev.taskType === 'document' ? 'retrieving' : 'thinking'
            this.enterTransient('activating', 0.62, follow)
            this.triggerWave(0.48, 0.7)
            this.acknowledge(0.8)
          }
        } else if (et === 'task.planned' || et === 'task.queued' || et === 'task.approval_requested') {
          const nextState: HoloOperationalState =
            ev.taskType === 'research' || ev.taskType === 'document' ? 'retrieving' : 'thinking'
          if (this.transientState === 'activating') {
            this.transientFollowUp = nextState
          } else {
            this.transientState = nextState
            this.transientTimer = 0
            this.transientFollowUp = null
          }
        } else if (et === 'task.started' || et === 'task.progress' || et === 'task.verifying' || et === 'task.resumed') {
          this.transientState = 'executing'
          this.transientTimer = 0
          this.transientFollowUp = null
          if (et === 'task.verifying') {
            this.triggerWave(0.32, 0.65)
          }
        } else if (et === 'task.completed') {
          this.enterTransient('completed', 1.35, this.baseState === 'executing' ? 'executing' : 'idle')
          this.triggerWave(0.65, 1.35)
          this.celebrate()
        } else if (et === 'task.failed') {
          this.transientState = null
          this.errorShock = 1.0
          this.disturb()
        } else if (et === 'task.cancelled' || et === 'task.paused') {
          this.transientState = null
          this.transientFollowUp = null
          this.kick(-0.35)
        }
        break
      }

      case 'conversation.stream': {
        if (ev.phase === 'start') {
          this.pulseSector('model')
          if (this.transientState !== 'activating') {
            this.enterTransient('activating', 0.55, 'responding')
            this.triggerWave(0.46, 0.65)
            this.acknowledge(0.7)
          } else {
            this.transientFollowUp = 'responding'
          }
        } else if (ev.phase === 'delta') {
          if (this.transientState === 'activating' && this.transientTimer > 0.2) {
            this.transientFollowUp = 'responding'
          } else {
            this.transientState = 'responding'
            this.transientTimer = 0
          }
          this.deltaBoost = Math.min(0.28, this.deltaBoost + 0.085)
          // Cadence accumulates gently and is low-passed; individual tokens never flash.
          this.voiceTarget = Math.min(1, this.voiceTarget + 0.12)
        } else if (ev.phase === 'speaking') {
          this.transientState = 'responding'
          this.transientTimer = 0
          this.deltaBoost = Math.min(0.26, this.deltaBoost + 0.06)
          this.voiceTarget = Math.min(1, this.voiceTarget + 0.2)
        } else if (ev.phase === 'done') {
          this.deltaBoost = 0
          this.enterTransient('completed', 0.95, 'idle')
          this.triggerWave(0.42, 0.95)
          this.celebrate(0.7)
        } else if (ev.phase === 'error') {
          this.deltaBoost = 0
          this.transientState = null
          this.errorShock = 1.0
          this.disturb()
        }
        break
      }

      case 'retrieval.activity': {
        this.pulseSector(ev.source === 'health' ? 'model' : 'telemetry')
        if (ev.active) {
          this.transientState = 'retrieving'
          this.transientTimer = 0
          this.scanBoost = 0.4
          this.triggerWave(0.44, 0.85)
          this.kick(0.35)
        } else if (this.transientState === 'retrieving') {
          this.transientState = null
        }
        break
      }

      case 'routing.decision': {
        this.pulseSector('routing')
        this.triggerWave(ev.eligible === false ? 0.25 : 0.40, 0.78)
        break
      }

      case 'subsystem.pulse': {
        this.pulseSector(ev.sector)
        if (ev.sector === 'mode' || ev.sector === 'security') {
          this.triggerWave(0.32, 0.70)
        }
        break
      }

      case 'user.presence': {
        this.notice(ev.kind === 'typing' ? 0.55 : ev.kind === 'focus' ? 0.6 : ev.kind === 'hover' ? 0.5 : 0.4)
        break
      }
    }
  }

  /** Advances timers, blends layer targets smoothly, and steps wave envelopes. */
  step(dt: number, nowSec: number, paused: boolean, reducedMotion: boolean): LayerTargets {
    const activeState = this.effectiveState
    const rawTarget = STATE_TARGETS[activeState] ?? IDLE_TARGETS

    // Update transient phase timers only while not paused.
    if (!paused) {
      if (this.transientState && this.transientTimer > 0) {
        this.transientTimer -= dt
        if (this.transientTimer <= 0) {
          const follow = this.transientFollowUp
          this.transientState = follow && follow !== this.baseState ? follow : null
          this.transientFollowUp = null
          this.transientTimer = 0
        }
      }

      if (activeState === 'retrieving') {
        this.retrievalWaveCooldown -= dt
        if (this.retrievalWaveCooldown <= 0) {
          this.retrievalWaveCooldown = 1.45
          if (!this.waveActive) this.triggerWave(0.36, 0.95)
        }
      } else {
        this.retrievalWaveCooldown = 0
      }

      if (this.waveActive) {
        this.waveProgress += dt / Math.max(0.25, this.waveDuration)
        if (this.waveProgress >= 1) {
          this.waveActive = false
          this.waveProgress = 0
          this.waveIntensity = 0
          this.waveRadius = 0
        } else {
          this.waveRadius = 0.04 + easeOutCubic(this.waveProgress) * 1.38
          this.waveIntensity = Math.sin(Math.PI * this.waveProgress) * this.wavePeak * (reducedMotion ? 0.55 : 1)
        }
      }

      this.deltaBoost *= Math.exp(-dt * 5.5)
      this.scanBoost *= Math.exp(-dt * 2.5)
      this.errorShock *= Math.exp(-dt * 1.4)
      this.modePulseBoost *= Math.exp(-dt * 2.6)
      if (this.modePulseBoost < 1e-4) this.modePulseBoost = 0

      if (this.sectorTimer > 0) {
        this.sectorTimer -= dt
        if (this.sectorTimer <= 0) {
          this.sectorTimer = 0
          this.activeSector = -1
        }
      }
    }

    const isDead = this.availability === 'dead'
    const isPartial = this.availability === 'partial'

    const targetTheme =
      isPartial && this.intelligenceMode === 'auto'
        ? 1.0
        : this.intelligenceMode === 'online'
        ? 1.0
        : this.intelligenceMode === 'auto'
        ? 0.5
        : 0.0
    const targetAutoMix =
      isPartial && this.intelligenceMode === 'auto'
        ? 0.25
        : this.intelligenceMode === 'auto'
        ? 1.0
        : 0.0
    const themeBlend = 1 - Math.exp(-dt * 9.0)
    this.theme += (targetTheme - this.theme) * themeBlend
    if (Math.abs(targetTheme - this.theme) < 0.0005) {
      this.theme = targetTheme
    }
    this.autoMix += (targetAutoMix - this.autoMix) * themeBlend
    if (Math.abs(targetAutoMix - this.autoMix) < 0.0005) {
      this.autoMix = targetAutoMix
    }
    const targetAbliterated = this.isAbliterated ? 1.0 : 0.0
    this.abliterated += (targetAbliterated - this.abliterated) * themeBlend
    if (Math.abs(targetAbliterated - this.abliterated) < 0.0005) {
      this.abliterated = targetAbliterated
    }

    // Smoothly blend current parameters toward target using critically damped rates.
    const fastBlend = 1 - Math.exp(-dt * 5.2)
    const gentleBlend = 1 - Math.exp(-dt * 2.2)

    // Online offline uses the same dormant profile as Local offline (only the hue differs),
    // instead of the near-invisible ONLINE_POWERED_DOWN_PROFILE.
    const isOnlinePoweredDown = false as boolean
    const isOnlineProfile =
      !isDead &&
      (this.intelligenceMode === 'online' || this.intelligenceMode === 'auto') &&
      activeState !== 'offline' &&
      activeState !== 'error' &&
      activeState !== 'failed'

    const pulseScale = isDead ? 1.0 : isPartial ? 0.5 : 1.0
    const effectiveRaw: LayerTargets = isDead
      ? {
          ...STATE_TARGETS.offline,
          energy: 0.72,
          core: 0.68,
          warmth: 0.40,
          flowSpeed: 0.15,
          outerPulses: 0.02,
          innerPulses: 0.02,
          spokePulses: 0.02,
          ringPulses: 0.02,
          nucSpin: 0.08,
          innerSpin: 0.08,
          shellSpin: 0.08,
          outerSpin: 0.08,
          platform: 0.85,
        }
      : rawTarget

    const energyTargetBase = isOnlinePoweredDown
      ? ONLINE_POWERED_DOWN_PROFILE.energy
      : isPartial
      ? effectiveRaw.energy * 0.65
      : isOnlineProfile
      ? effectiveRaw.energy * 1.05
      : effectiveRaw.energy
    const coreTargetBase = isOnlinePoweredDown
      ? ONLINE_POWERED_DOWN_PROFILE.core
      : isOnlineProfile
      ? effectiveRaw.core * 1.08
      : effectiveRaw.core
    const warmthTarget = isOnlinePoweredDown ? ONLINE_POWERED_DOWN_PROFILE.warmth : effectiveRaw.warmth
    const flowTarget = isOnlinePoweredDown
      ? ONLINE_POWERED_DOWN_PROFILE.flowSpeed
      : isOnlineProfile
      ? effectiveRaw.flowSpeed * 1.15 * (isPartial ? 0.75 : 1.0)
      : effectiveRaw.flowSpeed
    const outerPulseTarget =
      (isOnlinePoweredDown
        ? ONLINE_POWERED_DOWN_PROFILE.outerPulses
        : isOnlineProfile
        ? Math.min(1.0, effectiveRaw.outerPulses * 1.14 + 0.04)
        : effectiveRaw.outerPulses) * pulseScale
    const innerPulseTarget =
      (isOnlinePoweredDown
        ? ONLINE_POWERED_DOWN_PROFILE.innerPulses
        : isOnlineProfile
        ? Math.min(1.0, effectiveRaw.innerPulses * 1.16 + 0.05)
        : effectiveRaw.innerPulses) * pulseScale
    const spokePulseTarget =
      (isOnlinePoweredDown
        ? ONLINE_POWERED_DOWN_PROFILE.spokePulses
        : isOnlineProfile
        ? Math.min(1.0, effectiveRaw.spokePulses * 1.16 + 0.05)
        : effectiveRaw.spokePulses) * pulseScale
    const ringPulseTarget =
      (isOnlinePoweredDown
        ? ONLINE_POWERED_DOWN_PROFILE.ringPulses
        : isOnlineProfile
        ? Math.min(1.0, effectiveRaw.ringPulses * 1.15 + 0.05)
        : effectiveRaw.ringPulses) * pulseScale
    const spinMult = isDead ? 1.0 : isOnlineProfile ? (activeState === 'idle' ? 1.06 : 1.12) : 1.0
    const nucSpinTarget = isOnlinePoweredDown ? ONLINE_POWERED_DOWN_PROFILE.nucSpin : effectiveRaw.nucSpin * spinMult
    const innerSpinTarget = isOnlinePoweredDown ? ONLINE_POWERED_DOWN_PROFILE.innerSpin : effectiveRaw.innerSpin * spinMult
    const shellSpinTarget = isOnlinePoweredDown ? ONLINE_POWERED_DOWN_PROFILE.shellSpin : effectiveRaw.shellSpin * spinMult
    const outerSpinTarget = isOnlinePoweredDown ? ONLINE_POWERED_DOWN_PROFILE.outerSpin : effectiveRaw.outerSpin * spinMult
    const platformTargetBase = isOnlinePoweredDown
      ? ONLINE_POWERED_DOWN_PROFILE.platform
      : isOnlineProfile
      ? effectiveRaw.platform * 1.08
      : effectiveRaw.platform

    // Compose organic micro-modulation for active states without breaking idle calm.
    const respOsc = activeState === 'responding' && !paused ? 0.05 * Math.sin(nowSec * 3.4) + this.deltaBoost : 0
    const thinkOsc = activeState === 'thinking' && !paused ? 0.05 * Math.sin(nowSec * 2.4) : 0
    const execOsc = activeState === 'executing' && !paused ? 0.04 * Math.sin(nowSec * 4.1) : 0
    const errFlicker =
      (activeState === 'error' || activeState === 'failed') && !paused
        ? -0.08 * Math.max(0, Math.sin(nowSec * 14.0)) * this.errorShock
        : 0

    const effectiveModeBoost = activeState === 'offline' || isDead ? 0 : this.modePulseBoost
    const effectiveScanBoost = activeState === 'offline' || isDead ? 0 : this.scanBoost

    const minCore = isOnlinePoweredDown ? 0.05 : 0.35
    const targetCore = Math.max(minCore, coreTargetBase + effectiveModeBoost + respOsc + thinkOsc + execOsc + errFlicker)
    const targetDanger =
      rawTarget.danger > 0 ? rawTarget.danger * (0.68 + 0.32 * this.errorShock) : 0
    const targetScan = isDead ? 0 : rawTarget.scan + effectiveScanBoost

    const blend = (key: keyof LayerTargets, nextVal: number, rate: number) => {
      this.current[key] += (nextVal - this.current[key]) * rate
    }

    blend('energy', energyTargetBase + effectiveModeBoost * 0.18 + respOsc * 0.25, gentleBlend)
    blend('core', targetCore, fastBlend)
    blend('warmth', warmthTarget, gentleBlend)
    blend('danger', targetDanger, fastBlend)
    blend('flowSpeed', flowTarget, gentleBlend)
    blend('outerPulses', outerPulseTarget, fastBlend)
    blend('innerPulses', innerPulseTarget, fastBlend)
    blend('spokePulses', spokePulseTarget, fastBlend)
    blend('ringPulses', ringPulseTarget, fastBlend)
    blend('spokeDir', rawTarget.spokeDir, fastBlend)
    blend('nucSpin', nucSpinTarget, gentleBlend)
    blend('innerSpin', innerSpinTarget, gentleBlend)
    blend('shellSpin', shellSpinTarget, gentleBlend)
    blend('outerSpin', outerSpinTarget, gentleBlend)
    blend('scan', targetScan, fastBlend)
    blend('platform', platformTargetBase + (activeState === 'offline' ? 0 : this.deltaBoost * 0.25 + effectiveModeBoost * 0.2), fastBlend)

    this.stepLife(dt, paused, reducedMotion, activeState)

    return this.current
  }

  /**
   * Advances the continuous life layer: awakening, breathing, heartbeat,
   * circulation, attention, concentration, searching, drive, cadence,
   * release, disruption, dormancy and the physical spring.
   * Frozen while paused so the pause control fully halts organic motion.
   */
  private stepLife(dt: number, paused: boolean, reduced: boolean, state: HoloOperationalState) {
    if (paused || !(dt > 0)) return
    const L = this.life
    const m = reduced ? 0.35 : 1
    const ease = (cur: number, tgt: number, up: number, down: number) =>
      cur + (tgt - cur) * (1 - Math.exp(-dt * (tgt > cur ? up : down)))

    // Awakening: ignition from nucleus outward when the dashboard opens.
    this.wakeTime += dt
    L.wake = smootherstep(this.wakeTime / (reduced ? WAKE_DURATION_REDUCED : WAKE_DURATION))

    const effectiveLifeState: HoloOperationalState = this.availability === 'dead' ? 'offline' : state
    const lifeScale = this.availability === 'partial' ? 0.5 : 1.0

    // Tempo glides between states (no phase jumps, no snapping).
    const prof = LIFE_PROFILES[effectiveLifeState] ?? LIFE_PROFILES.idle
    const lp = this.lifeProfile
    const kt = 1 - Math.exp(-dt * 1.3)
    lp.breathPeriod += (prof.breathPeriod - lp.breathPeriod) * kt
    lp.breathDepth += (prof.breathDepth * lifeScale - lp.breathDepth) * kt
    lp.beatInterval += (prof.beatInterval - lp.beatInterval) * kt
    lp.beatStrength += (prof.beatStrength * lifeScale - lp.beatStrength) * kt

    L.focus = ease(L.focus, prof.focus, 2.4, 1.3)
    L.search = ease(L.search, prof.search, 2.8, 1.5)
    L.drive = ease(L.drive, prof.drive, 2.6, 1.2)
    L.dormancy = ease(L.dormancy, effectiveLifeState === 'offline' ? 1 : 0, 0.55, 1.1)

    // Breathing.
    L.breathPhase += (dt * Math.PI * 2) / Math.max(1.2, lp.breathPeriod)
    if (L.breathPhase > 1e5) L.breathPhase -= Math.PI * 2 * 15000
    L.breath = breathAt(L.breathPhase)
    L.breathDepth = lp.breathDepth * m

    // Disruption (errors): irregular rhythm that recovers on its own.
    const errState = state === 'error' || state === 'failed'
    L.disrupt = ease(L.disrupt, Math.max(this.errorShock, errState ? 0.32 : 0), 6, 0.9)
    L.tremor = L.disrupt * (errState ? 1 : 0.4) * m

    // Heartbeat: "lub-dub" envelope with natural interval variance.
    this.beatClock += dt
    if (this.beatClock >= this.nextBeatIn) {
      this.beatClock = 0
      const irregular = 0.08 + L.disrupt * 0.85
      const skipped = L.disrupt > 0.25 && this.rand() < 0.3 * L.disrupt
      L.beatAge = 0
      L.beatStrength =
        lp.beatStrength * (0.86 + 0.28 * this.rand()) * (skipped ? 0.2 : 1) * (0.2 + 0.8 * L.wake)
      this.nextBeatIn = Math.max(0.45, lp.beatInterval * (1 + (this.rand() - 0.5) * irregular))
    }
    L.beatAge = Math.min(30, L.beatAge + dt)
    L.heartbeat = L.beatStrength * (gauss(L.beatAge, 0.05, 0.05) + 0.55 * gauss(L.beatAge, 0.29, 0.065))
    L.surge = L.beatStrength * Math.exp(-L.beatAge * 3.2)

    // Attention to the user.
    this.glanceCooldown = Math.max(0, this.glanceCooldown - dt)
    if (state === 'offline') this.awarenessTarget = 0
    this.awarenessTarget *= Math.exp(-dt * 0.75)
    L.awareness = ease(L.awareness, this.awarenessTarget, 5, 1.6)

    // Response cadence (low-passed real streaming activity).
    this.voiceTarget *= Math.exp(-dt * 2.0)
    const voiceGoal = state === 'responding' ? Math.min(1, 0.25 + this.voiceTarget) : this.voiceTarget * 0.5
    L.voice = ease(L.voice, voiceGoal, 5, 1.8)

    // Completion release decays into a graceful settle.
    L.release *= Math.exp(-dt * 1.05)
    if (L.release < 1e-4) L.release = 0

    // Retrieval searchlight: purposeful sweeps with brief dwells.
    const dwell = Math.sin(this.wakeTime * 0.63)
    L.searchAngle += dt * (0.35 + 1.1 * L.search) * (0.45 + 0.55 * dwell * dwell)

    // Physical spring (underdamped → anticipation, overshoot and settle).
    if (this.pendingKickTimer > 0) {
      this.pendingKickTimer -= dt
      if (this.pendingKickTimer <= 0) {
        this.springVel += this.pendingKick
        this.pendingKick = 0
        this.pendingKickTimer = 0
      }
    }
    const K = 58
    const C = 6.4
    let rem = dt
    while (rem > 1e-6) {
      const h = Math.min(rem, 1 / 120)
      this.springVel += (-K * L.spring - C * this.springVel) * h
      L.spring += this.springVel * h
      rem -= h
    }
    if (L.spring > 1.5) L.spring = 1.5
    if (L.spring < -1.5) L.spring = -1.5
  }

  /** Command acknowledgement: brief anticipatory contraction, then release. */
  private acknowledge(scale = 1) {
    const v = 0.9 + this.rand() * 0.25
    this.kick(-0.85 * scale * v)
    this.pendingKick = Math.max(this.pendingKick, 2.1 * scale * v)
    this.pendingKickTimer = 0.13
    this.awarenessTarget = Math.max(this.awarenessTarget, 0.7 * scale)
    this.nextBeatIn = Math.min(this.nextBeatIn, this.beatClock + 0.16)
  }

  /** Completion: satisfying energy release, then graceful settling. */
  private celebrate(scale = 1) {
    const v = 0.9 + this.rand() * 0.25
    this.life.release = Math.min(1, Math.max(this.life.release, scale * v))
    this.kick(2.4 * scale * v)
    this.nextBeatIn = Math.min(this.nextBeatIn, this.beatClock + 0.05)
  }

  /** Failure: restrained jolt and a disrupted rhythm. */
  private disturb() {
    this.kick(-1.1)
    this.life.disrupt = Math.max(this.life.disrupt, 0.85)
    this.voiceTarget = 0
  }

  private kick(v: number) {
    this.springVel += v
  }

  private enterTransient(state: HoloOperationalState, durationSec: number, followUp: HoloOperationalState) {
    this.transientState = state
    this.transientTimer = durationSec
    this.transientFollowUp = followUp
  }

  private triggerWave(peak: number, durationSec: number) {
    this.waveActive = true
    this.waveProgress = 0
    this.waveDuration = durationSec
    // Subtle controlled variation so repeated interactions never look identical.
    this.wavePeak = peak * (1 + this.rand() * 0.1)
    this.waveRadius = 0.04
    this.waveIntensity = 0
  }

  private pulseSector(sector: SubsystemSectorKey) {
    this.activeSector = SECTOR_INDEX[sector]
    this.sectorTimer = 1.65
  }
}
