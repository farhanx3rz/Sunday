import React, { useEffect, useRef, useState } from 'react'

export interface AnimatedPenStrokeProps {
  d: string
  stroke: string
  strokeWidth?: number
  fill?: string
  durationMs?: number
  delayMs?: number
  strokeDasharray?: string
  strokeLinecap?: 'butt' | 'round' | 'square'
  strokeLinejoin?: 'miter' | 'round' | 'bevel'
  filter?: string
  showPenTip?: boolean
  penColor?: string
  dataTestId?: string
}

function easeOutCubic(t: number): number {
  const inv = 1 - t
  return 1 - inv * inv * inv
}

export const AnimatedPenStroke: React.FC<AnimatedPenStrokeProps> = ({
  d,
  stroke,
  strokeWidth = 2.6,
  fill = 'none',
  durationMs = 560,
  delayMs = 0,
  strokeDasharray,
  strokeLinecap = 'round',
  strokeLinejoin = 'round',
  filter,
  showPenTip = true,
  penColor = '#2B7FFF',
  dataTestId,
}) => {
  const pathRef = useRef<SVGPathElement | null>(null)
  const [tipPos, setTipPos] = useState<[number, number] | null>(null)
  const [tipOpacity, setTipOpacity] = useState<number>(0)
  const isJsdom = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)

  useEffect(() => {
    if (!showPenTip || isJsdom) return
    const pathEl = pathRef.current
    if (!pathEl || typeof pathEl.getTotalLength !== 'function' || typeof pathEl.getPointAtLength !== 'function') {
      return
    }
    let totalLen = 0
    try {
      totalLen = pathEl.getTotalLength()
    } catch {
      return
    }
    if (!Number.isFinite(totalLen) || totalLen <= 1) return

    let rafId = 0
    let stopped = false
    const mountedAt = performance.now()

    const step = (now: number) => {
      if (stopped) return
      const elapsed = now - mountedAt
      if (elapsed < delayMs) {
        rafId = window.requestAnimationFrame(step)
        return
      }
      const rawT = Math.min(1, (elapsed - delayMs) / Math.max(120, durationMs))
      const eased = easeOutCubic(rawT)
      try {
        const pt = pathEl.getPointAtLength(eased * totalLen)
        setTipPos([pt.x, pt.y])
        setTipOpacity(rawT > 0.85 ? Math.max(0, (1 - rawT) / 0.15) : 1)
      } catch {
        setTipPos(null)
        return
      }
      if (rawT < 1) {
        rafId = window.requestAnimationFrame(step)
      } else {
        setTipPos(null)
        setTipOpacity(0)
      }
    }

    rafId = window.requestAnimationFrame(step)
    return () => {
      stopped = true
      if (rafId) window.cancelAnimationFrame(rafId)
      setTipPos(null)
    }
  }, [d, delayMs, durationMs, isJsdom, showPenTip])

  const useDashReveal = !strokeDasharray
  const style: React.CSSProperties = useDashReveal
    ? {
        strokeDasharray: '1',
        strokeDashoffset: '1',
        animation: `clickyStrokeDraw ${durationMs}ms cubic-bezier(0.22, 1, 0.36, 1) ${delayMs}ms forwards`,
      }
    : {
        opacity: 0,
        animation: `clickyElemFadeIn ${durationMs}ms cubic-bezier(0.22, 1, 0.36, 1) ${delayMs}ms forwards`,
      }

  return (
    <g>
      <path
        ref={pathRef}
        data-testid={dataTestId}
        d={d}
        pathLength={useDashReveal ? 1 : undefined}
        fill={fill}
        stroke={stroke}
        strokeWidth={strokeWidth}
        strokeDasharray={strokeDasharray}
        strokeLinecap={strokeLinecap}
        strokeLinejoin={strokeLinejoin}
        filter={filter}
        style={style}
      />
      {tipPos && tipOpacity > 0.02 && (
        <g data-testid="animated-pen-tip" transform={`translate(${tipPos[0].toFixed(1)}, ${tipPos[1].toFixed(1)})`} opacity={tipOpacity}>
          <circle cx={0} cy={0} r={9} fill="#38BDF8" opacity={0.35} />
          <circle cx={0} cy={0} r={5} fill={penColor} opacity={0.85} />
          <circle cx={0} cy={0} r={2.2} fill="#FFFFFF" />
        </g>
      )}
    </g>
  )
}
