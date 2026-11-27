import { type DependencyList, type RefObject, useEffect, useRef, useState } from 'react'
import { animate, createTimeline, spring, stagger } from 'animejs'

type AnimationInstance = ReturnType<typeof animate>
type TimelineInstance = ReturnType<typeof createTimeline>

export function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return true
  }
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return false
  }
}

function isJsdomEnv(): boolean {
  return typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent || '')
}

export function safeAnimate(
  targets: Parameters<typeof animate>[0],
  params: Parameters<typeof animate>[1],
): AnimationInstance | null {
  if (prefersReducedMotion() || isJsdomEnv()) return null
  try {
    return animate(targets, params)
  } catch {
    return null
  }
}

export function safeTimeline(params?: Parameters<typeof createTimeline>[0]): TimelineInstance | null {
  if (prefersReducedMotion() || isJsdomEnv()) return null
  try {
    return createTimeline(params)
  } catch {
    return null
  }
}

export function pulseElement(el: HTMLElement | null): void {
  if (!el) return
  safeAnimate(el, {
    scale: [1, 1.06, 1],
    duration: 260,
    ease: 'outQuad',
  })
}

export function useSpringEntrance(
  targetRef: RefObject<HTMLElement | null>,
  active: boolean,
  opts?: { fromScale?: number; fromY?: number; duration?: number; bounce?: number },
): void {
  useEffect(() => {
    if (!active || !targetRef.current) return
    const fromScale = opts?.fromScale ?? 0.94
    const fromY = opts?.fromY ?? 10
    const duration = opts?.duration ?? 420
    const bounce = opts?.bounce ?? 0.25
    const anim = safeAnimate(targetRef.current, {
      opacity: [0, 1],
      scale: [fromScale, 1],
      translateY: [fromY, 0],
      duration,
      ease: spring({ bounce, duration }),
    })
    return () => {
      try {
        anim?.cancel()
      } catch {}
    }
  }, [active, targetRef, opts?.fromScale, opts?.fromY, opts?.duration, opts?.bounce])
}

export function useStaggerReveal(
  containerRef: RefObject<HTMLElement | null>,
  selector: string,
  deps: DependencyList,
  opts?: { fromY?: number; fromX?: number; fromScale?: number; staggerMs?: number; duration?: number },
): void {
  useEffect(() => {
    const root = containerRef.current
    if (!root) return
    const items = root.querySelectorAll(selector)
    if (!items || items.length === 0) return
    const anim = safeAnimate(items, {
      opacity: [0, 1],
      translateY: [opts?.fromY ?? 12, 0],
      translateX: [opts?.fromX ?? 0, 0],
      scale: [opts?.fromScale ?? 0.985, 1],
      delay: stagger(opts?.staggerMs ?? 42),
      duration: opts?.duration ?? 440,
      ease: 'outExpo',
    })
    return () => {
      try {
        anim?.cancel()
      } catch {}
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
}

export function useAnimatedNumber(targetValue: number, duration = 480, decimals = 0): number {
  const [display, setDisplay] = useState<number>(targetValue)
  const currentRef = useRef<number>(targetValue)

  useEffect(() => {
    if (!Number.isFinite(targetValue)) return
    if (prefersReducedMotion() || isJsdomEnv()) {
      currentRef.current = targetValue
      setDisplay(targetValue)
      return
    }
    const stateObj = { value: currentRef.current }
    const factor = 10 ** decimals
    const anim = safeAnimate(stateObj, {
      value: targetValue,
      duration,
      ease: 'outExpo',
      onUpdate: () => {
        const rounded = Math.round(stateObj.value * factor) / factor
        currentRef.current = rounded
        setDisplay(rounded)
      },
      onComplete: () => {
        currentRef.current = targetValue
        setDisplay(targetValue)
      },
    })
    if (!anim) {
      currentRef.current = targetValue
      setDisplay(targetValue)
    }
    return () => {
      try {
        anim?.cancel()
      } catch {}
    }
  }, [targetValue, duration, decimals])

  return display
}
