import React, { useCallback, useEffect, useRef, useState } from 'react'
import { pushBackHandler } from '../../lib/backStack'
import { animateSpring } from '../../lib/spring'
import { Portal } from './portal'

export interface BottomSheetProps {
  open: boolean
  onClose: () => void
  ariaLabel: string
  role?: 'dialog' | 'menu'
  portal?: boolean
  zIndexClass?: string
  panelClassName?: string
  children: React.ReactNode
}

const DEFAULT_SHEET_HEIGHT = 360

function findScrollableAncestor(
  target: HTMLElement | null,
  boundary: HTMLElement | null,
): HTMLElement | null {
  let node = target
  while (node && node !== boundary) {
    if (node.classList.contains('overflow-y-auto') && node.scrollHeight > node.clientHeight) {
      return node
    }
    node = node.parentElement
  }
  return null
}

export const BottomSheet: React.FC<BottomSheetProps> = ({
  open,
  onClose,
  ariaLabel,
  role = 'dialog',
  portal = true,
  zIndexClass = 'z-[70]',
  panelClassName = '',
  children,
}) => {
  const [rendered, setRendered] = useState(open)
  const panelRef = useRef<HTMLDivElement | null>(null)
  const backdropRef = useRef<HTMLDivElement | null>(null)
  const openRef = useRef(open)
  openRef.current = open

  const currentYRef = useRef<number>(open ? 0 : DEFAULT_SHEET_HEIGHT)
  const springCancelRef = useRef<(() => void) | null>(null)
  const rafRef = useRef<number | null>(null)
  const reducedTimerRef = useRef<number | null>(null)
  const skipNextPropAnimRef = useRef(false)

  const dragRef = useRef<{
    active: boolean
    pointerId: number
    startY: number
    startX: number
    startOffsetY: number
    locked: 'y' | 'scroll' | null
    height: number
    scrollableEl: HTMLElement | null
    samples: Array<{ y: number; t: number }>
  } | null>(null)

  const prefersReducedMotion = () =>
    typeof window !== 'undefined' &&
    window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches

  const getPanelHeight = () =>
    panelRef.current?.getBoundingClientRect().height || DEFAULT_SHEET_HEIGHT

  const applyPosition = useCallback((y: number, height: number) => {
    currentYRef.current = y
    if (panelRef.current) {
      panelRef.current.style.transition = 'none'
      panelRef.current.style.transform = `translateY(${y}px)`
    }
    if (backdropRef.current) {
      const progress = Math.max(0, Math.min(1, 1 - y / height))
      backdropRef.current.style.transition = 'none'
      backdropRef.current.style.opacity = String(progress)
    }
  }, [])

  const stopSpring = useCallback(() => {
    springCancelRef.current?.()
    springCancelRef.current = null
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
    if (reducedTimerRef.current !== null) {
      window.clearTimeout(reducedTimerRef.current)
      reducedTimerRef.current = null
    }
  }, [])

  const settleSheet = useCallback(
    (targetOpen: boolean, velocityPxPerSec = 0) => {
      stopSpring()
      const height = getPanelHeight()
      const targetY = targetOpen ? 0 : height
      const reduced = prefersReducedMotion()

      if (reduced) {
        applyPosition(0, height)
        if (backdropRef.current) {
          backdropRef.current.style.transition = 'opacity 150ms ease-out'
          backdropRef.current.style.opacity = targetOpen ? '1' : '0'
        }
        if (panelRef.current) {
          panelRef.current.style.transition = 'opacity 150ms ease-out'
          panelRef.current.style.opacity = targetOpen ? '1' : '0'
        }
        if (!targetOpen) {
          reducedTimerRef.current = window.setTimeout(() => {
            reducedTimerRef.current = null
            if (!openRef.current) setRendered(false)
          }, 150)
        }
        return
      }

      if (panelRef.current) panelRef.current.style.opacity = '1'
      const fromY = currentYRef.current
      springCancelRef.current = animateSpring({
        from: fromY,
        to: targetY,
        velocity: velocityPxPerSec,
        stiffness: 520,
        damping: 40,
        onUpdate: (val) => applyPosition(val, height),
        onComplete: () => {
          springCancelRef.current = null
          if (!targetOpen && !openRef.current) {
            setRendered(false)
          }
        },
      })
    },
    [applyPosition, stopSpring],
  )

  useEffect(() => {
    if (skipNextPropAnimRef.current) {
      skipNextPropAnimRef.current = false
      return
    }

    if (open) {
      setRendered(true)
      stopSpring()
      rafRef.current = window.requestAnimationFrame(() => {
        rafRef.current = null
        const height = getPanelHeight()
        if (currentYRef.current <= 0 || currentYRef.current > height) {
          currentYRef.current = height
        }
        applyPosition(currentYRef.current, height)
        settleSheet(true, 0)
      })
    } else if (rendered) {
      settleSheet(false, 0)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  useEffect(() => {
    return () => {
      stopSpring()
    }
  }, [stopSpring])

  useEffect(() => {
    if (!open) return
    const removeBack = pushBackHandler(() => {
      onClose()
      return true
    })
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        e.stopImmediatePropagation()
        onClose()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      removeBack()
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [open, onClose])

  const recordSample = (samples: Array<{ y: number; t: number }>, y: number) => {
    const now = performance.now()
    samples.push({ y, t: now })
    while (samples.length > 5 && now - samples[0].t > 90) {
      samples.shift()
    }
  }

  const computeVelocity = (samples: Array<{ y: number; t: number }>): number => {
    if (samples.length < 2) return 0
    const first = samples[0]
    const last = samples[samples.length - 1]
    const dt = (last.t - first.t) / 1000
    if (dt <= 0.001) return 0
    return (last.y - first.y) / dt
  }

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!open || dragRef.current?.active) return
    const target = e.target as HTMLElement | null
    if (target?.closest('input, textarea, select')) return
    stopSpring()
    const height = getPanelHeight()
    dragRef.current = {
      active: true,
      pointerId: e.pointerId,
      startY: e.clientY,
      startX: e.clientX,
      startOffsetY: currentYRef.current,
      locked: null,
      height,
      scrollableEl: findScrollableAncestor(target, panelRef.current),
      samples: [{ y: e.clientY, t: performance.now() }],
    }
  }

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || !d.active || d.pointerId !== e.pointerId) return
    const dy = e.clientY - d.startY
    const dx = e.clientX - d.startX

    if (!d.locked) {
      if (Math.abs(dy) < 6 && Math.abs(dx) < 6) return
      if (Math.abs(dx) > Math.abs(dy) * 1.1) {
        d.locked = 'scroll'
        d.active = false
        return
      }
      if (d.scrollableEl && (dy < 0 || d.scrollableEl.scrollTop > 0)) {
        d.locked = 'scroll'
        d.active = false
        return
      }
      d.locked = 'y'
      try {
        panelRef.current?.setPointerCapture(e.pointerId)
      } catch {
        // ignore if unsupported in jsdom
      }
    }

    if (d.locked !== 'y') return
    recordSample(d.samples, e.clientY)
    const rawY = d.startOffsetY + dy
    const ty = rawY < 0 ? rawY * 0.14 : Math.min(d.height, rawY)
    applyPosition(ty, d.height)
  }

  const handlePointerEnd = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || d.pointerId !== e.pointerId) return
    const wasDraggingY = d.locked === 'y'
    const velocity = computeVelocity(d.samples)
    const ty = currentYRef.current
    const height = d.height
    dragRef.current = null
    try {
      if (panelRef.current?.hasPointerCapture(e.pointerId)) {
        panelRef.current.releasePointerCapture(e.pointerId)
      }
    } catch {
      // ignore
    }

    if (!wasDraggingY) return

    if (ty >= height * 0.32 || velocity > 420) {
      skipNextPropAnimRef.current = true
      settleSheet(false, velocity)
      onClose()
    } else {
      settleSheet(true, velocity)
    }
  }

  if (!rendered) return null

  const rootClass = portal
    ? `fixed inset-0 ${zIndexClass} flex items-end justify-center ${
        open ? 'pointer-events-auto' : 'pointer-events-none'
      }`
    : `absolute inset-0 ${zIndexClass} flex items-end ${
        open ? 'pointer-events-auto' : 'pointer-events-none'
      }`

  const content = (
    <div
      role={role}
      aria-modal={role === 'dialog' && open ? true : undefined}
      aria-hidden={!open ? true : undefined}
      aria-label={ariaLabel}
      className={rootClass}
    >
      <div
        ref={backdropRef}
        aria-hidden="true"
        onClick={onClose}
        className="absolute inset-0 bg-black/60 backdrop-blur-[2px]"
      />

      <div
        ref={panelRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerEnd}
        onPointerCancel={handlePointerEnd}
        className={`relative w-full max-w-md rounded-t-3xl border-t border-white/[0.1] bg-card px-4 pt-3 pb-safe shadow-2xl max-h-[82dvh] flex flex-col will-change-transform ${panelClassName}`.trim()}
      >
        <div
          aria-hidden="true"
          style={{ touchAction: 'pan-x' }}
          className="mx-auto mb-2.5 h-1 w-10 rounded-full bg-white/[0.18] shrink-0"
        />
        {children}
      </div>
    </div>
  )

  return portal ? <Portal>{content}</Portal> : content
}
