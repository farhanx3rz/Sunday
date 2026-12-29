export interface SpringOptions {
  from: number
  to: number
  velocity?: number
  stiffness?: number
  damping?: number
  mass?: number
  precision?: number
  onUpdate: (value: number) => void
  onComplete?: () => void
}

/**
 * Lightweight, interruptible rAF spring solver seeded with release velocity.
 * Returns a cancel function so any gesture or state change can take over mid-flight.
 */
export function animateSpring({
  from,
  to,
  velocity = 0,
  stiffness = 520,
  damping = 40,
  mass = 1,
  precision = 1.5,
  onUpdate,
  onComplete,
}: SpringOptions): () => void {
  if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
    onUpdate(to)
    onComplete?.()
    return () => {}
  }

  let x = from
  let v = velocity
  let cancelled = false
  let rafId = 0
  const startTime = performance.now()
  let lastTime = startTime

  const step = (now: number) => {
    if (cancelled) return
    const cur = performance.now()
    const dt = Math.max(0.001, Math.min((now - lastTime) / 1000, 0.032))
    lastTime = now

    const subSteps = 2
    const subDt = dt / subSteps
    for (let i = 0; i < subSteps; i += 1) {
      const force = -stiffness * (x - to) - damping * v
      const accel = force / mass
      v += accel * subDt
      x += v * subDt
    }

    const settled =
      (Math.abs(to - x) <= precision && Math.abs(v) <= 24) ||
      now - startTime >= 500 ||
      cur - startTime >= 500

    if (settled) {
      onUpdate(to)
      onComplete?.()
      return
    }

    onUpdate(x)
    rafId = window.requestAnimationFrame(step)
  }

  rafId = window.requestAnimationFrame(step)

  return () => {
    cancelled = true
    if (rafId) {
      window.cancelAnimationFrame(rafId)
    }
  }
}
