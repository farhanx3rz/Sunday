import { describe, expect, it } from 'vitest'
import {
  HoloCoreController,
  IDLE_TARGETS,
  STATE_TARGETS,
  breathAt,
  isAbliteratedModel,
} from '../components/holocore/HoloCoreController'

function advance(
  ctrl: HoloCoreController,
  seconds: number,
  stepSec = 1 / 60,
  startSec = 0,
  paused = false,
  reducedMotion = false,
) {
  const steps = Math.max(1, Math.round(seconds / stepSec))
  let t = startSec
  for (let i = 0; i < steps; i++) {
    t += stepSec
    ctrl.step(stepSec, t, paused, reducedMotion)
  }
  return t
}

describe('HoloCoreController', () => {
  it('maintains idle baseline targets and zero radial wave energy at rest', () => {
    const ctrl = new HoloCoreController()
    expect(ctrl.effectiveState).toBe('idle')
    expect(ctrl.current).toEqual(IDLE_TARGETS)
    expect(ctrl.waveIntensity).toBe(0)
    expect(ctrl.waveRadius).toBe(0)

    advance(ctrl, 2.0)

    expect(ctrl.effectiveState).toBe('idle')
    expect(ctrl.current.energy).toBeCloseTo(1.0, 4)
    expect(ctrl.current.core).toBeCloseTo(1.0, 4)
    expect(ctrl.current.outerPulses).toBeCloseTo(0.42, 4)
    expect(ctrl.current.innerPulses).toBeCloseTo(0.42, 4)
    expect(ctrl.current.spokePulses).toBeCloseTo(0.42, 4)
    expect(ctrl.current.ringPulses).toBeCloseTo(0.42, 4)
    expect(ctrl.waveIntensity).toBe(0)
  })

  it('propagates activation wave on command.received and settles into target phase', () => {
    const ctrl = new HoloCoreController()
    ctrl.dispatch({ type: 'command.received', source: 'task', taskType: 'query' })
    expect(ctrl.effectiveState).toBe('activating')
    expect(ctrl.activeSector).toBe(0) // tasks sector

    ctrl.step(0.12, 0.12, false, false)
    const r1 = ctrl.waveRadius
    const w1 = ctrl.waveIntensity
    expect(w1).toBeGreaterThan(0.1)
    expect(r1).toBeGreaterThan(0.04)

    ctrl.step(0.24, 0.36, false, false)
    expect(ctrl.waveRadius).toBeGreaterThan(r1)

    // After ~0.7s activation phase transitions smoothly into thinking
    advance(ctrl, 0.75, 1 / 60, 0.36)
    expect(ctrl.effectiveState).toBe('thinking')
    expect(ctrl.waveIntensity).toBe(0)

    // Conversation commands transition activating -> responding
    ctrl.setBaseState('idle')
    ctrl.dispatch({ type: 'command.received', source: 'conversation' })
    expect(ctrl.effectiveState).toBe('activating')
    expect(ctrl.activeSector).toBe(1) // model sector
    advance(ctrl, 0.8)
    expect(ctrl.effectiveState).toBe('responding')

    // Research tasks transition activating -> retrieving
    ctrl.setBaseState('idle')
    ctrl.dispatch({ type: 'command.received', source: 'task', taskType: 'research' })
    advance(ctrl, 0.8)
    expect(ctrl.effectiveState).toBe('retrieving')
  })

  it('differentiates layer behaviors across thinking, retrieving, executing, responding, completed, and error', () => {
    // Thinking: inner neural & spoke pulse density > outer pulse density, inward/reversing spoke bias
    const thinkCtrl = new HoloCoreController()
    thinkCtrl.setBaseState('thinking')
    advance(thinkCtrl, 2.0)
    expect(thinkCtrl.current.innerPulses).toBeGreaterThan(thinkCtrl.current.outerPulses)
    expect(thinkCtrl.current.spokeDir).toBeLessThan(0)

    // Retrieving: inward spoke flow (spokeDir < 0) and high scan sweep
    const retCtrl = new HoloCoreController()
    retCtrl.setBaseState('retrieving')
    advance(retCtrl, 1.5)
    expect(retCtrl.current.spokeDir).toBeLessThan(0)
    expect(retCtrl.current.scan).toBeGreaterThan(STATE_TARGETS.responding.scan)

    // Executing: peak core & flow speed, full outer pulse saturation
    const execCtrl = new HoloCoreController()
    execCtrl.setBaseState('executing')
    advance(execCtrl, 2.0)
    expect(execCtrl.current.core).toBeGreaterThan(thinkCtrl.current.core)
    expect(execCtrl.current.flowSpeed).toBeGreaterThan(thinkCtrl.current.flowSpeed)
    expect(execCtrl.current.outerPulses).toBeGreaterThan(0.9)
    expect(execCtrl.current.spokeDir).toBeGreaterThan(0)

    // Responding: token deltas boost core & platform luminance cleanly
    const respCtrl = new HoloCoreController()
    respCtrl.setBaseState('responding')
    advance(respCtrl, 1.2)
    const baselineCore = respCtrl.current.core
    respCtrl.dispatch({ type: 'conversation.stream', phase: 'delta' })
    respCtrl.dispatch({ type: 'conversation.stream', phase: 'delta' })
    advance(respCtrl, 0.15, 1 / 60, 1.2)
    expect(respCtrl.current.core).toBeGreaterThan(baselineCore)

    // Completed: outward completion wave then return to idle
    const doneCtrl = new HoloCoreController()
    doneCtrl.setBaseState('executing')
    advance(doneCtrl, 0.8)
    doneCtrl.dispatch({ type: 'task.event', eventType: 'task.completed' })
    expect(doneCtrl.effectiveState).toBe('completed')
    doneCtrl.step(0.25, 1.05, false, false)
    expect(doneCtrl.waveIntensity).toBeGreaterThan(0.1)
    advance(doneCtrl, 1.5, 1 / 60, 1.05)
    doneCtrl.setBaseState('idle')
    expect(doneCtrl.effectiveState).toBe('idle')

    // Error: restrained amber-red warning grade (danger <= 0.6) without harsh hyper-speed
    const errCtrl = new HoloCoreController()
    errCtrl.setBaseState('error')
    advance(errCtrl, 2.0)
    expect(errCtrl.current.danger).toBeGreaterThan(0.3)
    expect(errCtrl.current.danger).toBeLessThanOrEqual(0.6)
    expect(errCtrl.current.energy).toBeLessThan(1.0)
    expect(errCtrl.current.flowSpeed).toBeLessThan(IDLE_TARGETS.flowSpeed)
  })

  it('handles mid-flight interruptions smoothly without NaN or jumps and freezes timers when paused', () => {
    const ctrl = new HoloCoreController()
    ctrl.dispatch({ type: 'command.received', source: 'task', taskType: 'query' })
    let t = advance(ctrl, 0.35)
    const beforeEnergy = ctrl.current.energy

    // Interrupt mid-activation with a conversation stream, then interrupt with task completion, then a new command
    ctrl.dispatch({ type: 'command.received', source: 'conversation' })
    expect(ctrl.effectiveState).toBe('activating')
    t = advance(ctrl, 0.05, 1 / 60, t)
    expect(Math.abs(ctrl.current.energy - beforeEnergy)).toBeLessThan(0.2)

    ctrl.dispatch({ type: 'task.event', eventType: 'task.completed' })
    expect(ctrl.effectiveState).toBe('completed')
    t = advance(ctrl, 0.25, 1 / 60, t)

    ctrl.dispatch({ type: 'command.received', source: 'task', taskType: 'automation' })
    expect(ctrl.effectiveState).toBe('activating')

    const frozenWave = ctrl.waveRadius
    const frozenIntensity = ctrl.waveIntensity
    const frozenSector = ctrl.activeSector

    // While paused, timers and wave envelopes do not advance and values remain finite
    advance(ctrl, 1.0, 1 / 60, t, true)
    expect(ctrl.effectiveState).toBe('activating')
    expect(ctrl.waveRadius).toBe(frozenWave)
    expect(ctrl.waveIntensity).toBe(frozenIntensity)
    expect(ctrl.activeSector).toBe(frozenSector)
    for (const val of Object.values(ctrl.current)) {
      expect(Number.isFinite(val)).toBe(true)
    }
  })

  it('smoothly transitions Dual Intelligence mode between local amber (0) and online blue (1) with radial pulse and restores idle baseline', () => {
    const ctrl = new HoloCoreController()
    expect(ctrl.getIntelligenceMode()).toBe('local')
    expect(ctrl.theme).toBe(0)

    let t = 0
    ctrl.setIntelligenceMode('online')
    expect(ctrl.getIntelligenceMode()).toBe('online')
    expect(ctrl.activeSector).toBe(3)
    expect(ctrl.scanBoost).toBeGreaterThanOrEqual(0.55)
    expect(ctrl.modePulseBoost).toBeGreaterThan(0.25)
    t += 0.22
    ctrl.step(0.22, t, false, false)
    expect(ctrl.waveIntensity).toBeGreaterThan(0.4)

    // Converge into Online Blue steady state
    t = advance(ctrl, 3.0, 1 / 60, t)
    expect(ctrl.theme).toBe(1)
    expect(ctrl.current.energy).toBeGreaterThan(IDLE_TARGETS.energy)
    expect(ctrl.current.core).toBeGreaterThan(IDLE_TARGETS.core)
    expect(ctrl.current.flowSpeed).toBeGreaterThan(IDLE_TARGETS.flowSpeed)

    // Switch back to Local Amber and confirm exact restoration of IDLE_TARGETS
    ctrl.setIntelligenceMode('local')
    expect(ctrl.getIntelligenceMode()).toBe('local')
    expect(ctrl.activeSector).toBe(3)
    t += 0.22
    ctrl.step(0.22, t, false, false)
    expect(ctrl.waveIntensity).toBeGreaterThan(0.4)

    advance(ctrl, 4.0, 1 / 60, t)
    expect(ctrl.theme).toBe(0)
    expect(ctrl.current.energy).toBeCloseTo(IDLE_TARGETS.energy, 3)
    expect(ctrl.current.flowSpeed).toBeCloseTo(IDLE_TARGETS.flowSpeed, 3)
    expect(ctrl.current.core).toBeCloseTo(IDLE_TARGETS.core, 3)
  })

  it('uses the same dormant profile offline in online mode as in local mode (theme stays 1)', () => {
    const ctrl = new HoloCoreController()
    ctrl.setIntelligenceMode('online')
    let t = advance(ctrl, 2.5)
    expect(ctrl.theme).toBe(1)

    ctrl.setBaseState('offline')
    ctrl.dispatch({ type: 'command.received', source: 'task' })
    expect(ctrl.effectiveState).toBe('offline')
    expect(ctrl.waveIntensity).toBe(0)

    advance(ctrl, 3.0, 1 / 60, t)

    const local = new HoloCoreController()
    let lt = advance(local, 2.5)
    local.setBaseState('offline')
    local.dispatch({ type: 'command.received', source: 'task' })
    advance(local, 3.0, 1 / 60, lt)

    expect(ctrl.theme).toBe(1)
    expect(ctrl.current.energy).toBeCloseTo(local.current.energy, 2)
    expect(ctrl.current.core).toBeCloseTo(local.current.core, 2)
    expect(ctrl.current.warmth).toBeCloseTo(local.current.warmth, 2)
    expect(ctrl.current.platform).toBeCloseTo(local.current.platform, 2)
  })

  it('evolves continuous life signals: gradual awakening, non-repeating breath, heartbeat circulation, user awareness, spring anticipation, and dormancy', () => {
    const ctrl = new HoloCoreController()
    expect(ctrl.life.wake).toBe(0)

    // Gradual awakening over the first ~3 seconds
    let t = advance(ctrl, 0.8)
    expect(ctrl.life.wake).toBeGreaterThan(0.05)
    expect(ctrl.life.wake).toBeLessThan(0.6)
    t = advance(ctrl, 2.5, 1 / 60, t)
    expect(ctrl.life.wake).toBeCloseTo(1, 3)

    // Breathing is continuous and non-identical across successive periods
    const b0 = breathAt(0.5)
    const b1 = breathAt(0.5 + Math.PI * 2)
    expect(Math.abs(b0 - b1)).toBeGreaterThan(0.005)

    // Heartbeat fires periodically and drives circulatory surge
    expect(ctrl.life.beatAge).toBeLessThan(2.5)
    expect(ctrl.life.beatStrength).toBeGreaterThan(0.1)

    // User presence / pointer notice raises awareness smoothly
    ctrl.dispatch({ type: 'user.presence', kind: 'typing' })
    t = advance(ctrl, 0.25, 1 / 60, t)
    expect(ctrl.life.awareness).toBeGreaterThan(0.15)

    // Command acknowledgement produces anticipatory contraction then spring swell
    ctrl.dispatch({ type: 'command.received', source: 'task', taskType: 'query' })
    ctrl.step(0.04, t + 0.04, false, false)
    expect(ctrl.life.spring).toBeLessThan(0) // initial contraction
    t = advance(ctrl, 0.28, 1 / 60, t + 0.04)
    expect(ctrl.life.spring).toBeGreaterThan(0) // rebound swell

    // Thinking state builds inward focus; Retrieving builds searchlight
    ctrl.setBaseState('thinking')
    t = advance(ctrl, 1.2, 1 / 60, t)
    expect(ctrl.life.focus).toBeGreaterThan(0.6)

    ctrl.setBaseState('retrieving')
    const ang0 = ctrl.life.searchAngle
    t = advance(ctrl, 1.0, 1 / 60, t)
    expect(ctrl.life.search).toBeGreaterThan(0.6)
    expect(ctrl.life.searchAngle).toBeGreaterThan(ang0)

    // Completion triggers release envelope; Offline winds into dormancy
    ctrl.dispatch({ type: 'task.event', eventType: 'task.completed' })
    expect(ctrl.life.release).toBeGreaterThan(0.5)

    ctrl.setBaseState('offline')
    t = advance(ctrl, 3.0, 1 / 60, t)
    expect(ctrl.life.dormancy).toBeGreaterThan(0.75)
  })

  it('detects abliterated models and smoothly blends abliterated state across online and auto modes', () => {
    expect(isAbliteratedModel('brutal-ai/qwen3.8-27b-abliterated:q4km')).toBe(true)
    expect(isAbliteratedModel('huihui_ai/Qwen3-Abliterated')).toBe(true)
    expect(isAbliteratedModel('qwen3.5-9b:latest')).toBe(false)
    expect(isAbliteratedModel(null)).toBe(false)
    expect(isAbliteratedModel(undefined)).toBe(false)

    const ctrl = new HoloCoreController()
    expect(ctrl.getAbliterated()).toBe(false)
    expect(ctrl.abliterated).toBe(0)

    ctrl.setIntelligenceMode('online')
    ctrl.setAbliterated(true)
    expect(ctrl.getAbliterated()).toBe(true)
    expect(ctrl.activeSector).toBe(1)

    let t = 0.22
    ctrl.step(0.22, t, false, false)
    expect(ctrl.waveIntensity).toBeGreaterThan(0.4)

    t = advance(ctrl, 3.0, 1 / 60, t)
    expect(ctrl.theme).toBe(1)
    expect(ctrl.autoMix).toBe(0)
    expect(ctrl.abliterated).toBe(1)

    ctrl.setIntelligenceMode('auto')
    t = advance(ctrl, 3.0, 1 / 60, t)
    expect(ctrl.theme).toBe(0.5)
    expect(ctrl.autoMix).toBe(1)
    expect(ctrl.abliterated).toBe(1)

    ctrl.setAbliterated(false)
    expect(ctrl.getAbliterated()).toBe(false)
    advance(ctrl, 3.0, 1 / 60, t)
    expect(ctrl.abliterated).toBe(0)
  })
})
