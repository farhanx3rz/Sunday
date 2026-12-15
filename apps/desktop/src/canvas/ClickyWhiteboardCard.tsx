import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Pin } from 'lucide-react'
import { AnimatedPenStroke } from './AnimatedPenStroke'
import { apiClient } from '../services/apiClient'
import {
  catmullRom,
  handBowSegments,
  pointsToSvgPath,
  roundRectPoints,
  taperedStrokePolygonPath,
  wobblyEllipsePoints,
  type Point2D,
} from './drawEngine2D'

export interface BoardTreeItem {
  label: string
  depth?: number
  active?: boolean
  tone?: string
}

export interface BoardTableCell {
  text: string
  highlight?: string
  tone?: string
}

export interface BoardElementSpec {
  kind: 'box' | 'tree' | 'table' | 'matrix' | 'arrow' | 'curve' | 'line' | 'circle' | 'ring' | 'squiggle' | 'text' | 'callout' | string
  x?: number
  y?: number
  w?: number
  h?: number
  r?: number
  from?: Point2D
  to?: Point2D
  pts?: Point2D[]
  curve?: boolean | number
  bidirectional?: boolean
  label?: string
  text?: string
  title?: string
  fill?: string
  stroke?: string
  tone?: string
  color?: string
  icon?: string
  size?: number
  items?: Array<BoardTreeItem | string>
  colHeaders?: string[]
  rowHeaders?: string[]
  cells?: Array<Array<string | BoardTableCell>>
}

export interface ClickyWhiteboardCardProps {
  id: string
  x: number
  y: number
  width: number
  height?: number
  zIndex?: number
  isFullscreen?: boolean
  erasing?: boolean
  app?: string
  headline?: string
  title?: string
  text?: string
  items?: string[]
  elements?: BoardElementSpec[]
  onClose?: (id: string) => void
  onPin?: (id: string) => void
  onToggleFullscreen?: (id: string) => void
  onDownload?: (id: string, svgEl?: SVGSVGElement | null) => void
  onMoveOffset?: (id: string, dx: number, dy: number) => void
  onFocus?: (id: string) => void
  children?: React.ReactNode
}

const CLICKY_STROKES: Record<string, string> = {
  slate: '#5B6572',
  charcoal: '#262A32',
  cobalt: '#2B7FFF',
  blue: '#2B7FFF',
  sky: '#2B7FFF',
  coral: '#E5484D',
  red: '#E5484D',
  mint: '#1D9A6C',
  green: '#1D9A6C',
  amber: '#D97706',
  gold: '#D97706',
}

const CLICKY_FILLS: Record<string, string> = {
  blue: '#DCEAF7',
  sky: '#DCEAF7',
  mint: '#D4F2E3',
  green: '#D4F2E3',
  peach: '#FDE8D7',
  coral: '#FDE4E4',
  cream: '#FEF7D6',
  butter: '#FEF7D6',
  slate: '#EAEFF5',
  white: '#FFFFFF',
  none: 'transparent',
}

export const CLICKY_HAND_FONT = "'Patrick Hand', 'Caveat', 'Segoe Print', cursive"

export function normalizeBoardLayout(
  elements: BoardElementSpec[],
  baseWidth: number,
  baseSvgHeight: number,
  hasHeadline: boolean,
): { elements: BoardElementSpec[]; viewW: number; viewH: number } {
  if (!elements || elements.length === 0) {
    return { elements: [], viewW: baseWidth, viewH: baseSvgHeight }
  }
  const cloned: BoardElementSpec[] = elements.map((el) => ({
    ...el,
    from: el.from ? [Number(el.from[0]), Number(el.from[1])] : undefined,
    to: el.to ? [Number(el.to[0]), Number(el.to[1])] : undefined,
    pts: el.pts ? el.pts.map((p) => [Number(p[0]), Number(p[1])] as Point2D) : undefined,
  }))

  let minY = Infinity
  for (const el of cloned) {
    if (typeof el.y === 'number') minY = Math.min(minY, el.y)
    if (el.from) minY = Math.min(minY, el.from[1])
    if (el.to) minY = Math.min(minY, el.to[1])
    if (el.pts) {
      for (const p of el.pts) minY = Math.min(minY, p[1])
    }
  }
  let shiftY = 0
  if (Number.isFinite(minY)) {
    if (hasHeadline && minY >= 58) shiftY = -Math.min(44, minY - 16)
    else if (minY < 14) shiftY = 14 - minY
  }

  let maxRight = baseWidth
  let maxBottom = baseSvgHeight
  for (const el of cloned) {
    if (typeof el.y === 'number') el.y += shiftY
    if (el.from) el.from = [el.from[0], el.from[1] + shiftY]
    if (el.to) el.to = [el.to[0], el.to[1] + shiftY]
    if (el.pts) el.pts = el.pts.map((p) => [p[0], p[1] + shiftY] as Point2D)

    const kind = String(el.kind || 'box').toLowerCase()
    const ex = Number(el.x ?? 40)
    const ey = Number(el.y ?? 30)
    if (kind === 'box') {
      const rawBoxTxt = String(el.label || el.text || '')
      const targetBoxW = Math.max(Number(el.w ?? 160), Math.min(240, baseWidth - ex - 16))
      const maxBoxChars = Math.max(18, Math.floor((targetBoxW - (el.icon ? 52 : 26)) / 8.8))
      if (!rawBoxTxt.includes('\n') && rawBoxTxt.length > maxBoxChars) {
        const words = rawBoxTxt.split(/\s+/)
        const wrappedLines: string[] = []
        let cur = ''
        for (const w of words) {
          if (!cur) cur = w
          else if (cur.length + 1 + w.length <= maxBoxChars) cur += ' ' + w
          else {
            wrappedLines.push(cur)
            cur = w
          }
        }
        if (cur) wrappedLines.push(cur)
        const wrapped = wrappedLines.join('\n')
        if (el.label) el.label = wrapped
        else if (el.text) el.text = wrapped
      }
      const lines = String(el.label || el.text || '').split('\n')
      const maxLen = lines.reduce((acc, s) => Math.max(acc, s.length), 0)
      const reqW = Math.max(Number(el.w ?? 140), maxLen * 9.2 + (el.icon ? 58 : 30))
      const reqH = Math.max(Number(el.h ?? 52), lines.length * 22 + 24)
      el.w = reqW
      el.h = reqH
      maxRight = Math.max(maxRight, ex + reqW)
      maxBottom = Math.max(maxBottom, ey + reqH)
    } else if (kind === 'tree') {
      const rows = el.items?.length ?? 0
      const reqH = Math.max(Number(el.h ?? 120), (el.title ? 64 : 34) + rows * 34 + 18)
      const ew = Number(el.w ?? 200)
      el.h = reqH
      maxRight = Math.max(maxRight, ex + ew)
      maxBottom = Math.max(maxBottom, ey + reqH)
    } else if (kind === 'table' || kind === 'matrix') {
      const rows = Math.max(1, el.cells?.length ?? el.rowHeaders?.length ?? 2)
      const cols = Math.max(
        1,
        el.colHeaders?.length ?? 0,
        el.cells?.reduce((m, r) => Math.max(m, r?.length ?? 0), 0) ?? 2,
      )
      const hasRowHdr = Boolean(el.rowHeaders && el.rowHeaders.length > 0)
      const hasColHdr = Boolean(el.colHeaders && el.colHeaders.length > 0)
      const reqW = Math.max(Number(el.w ?? 240), (hasRowHdr ? 74 : 16) + cols * 72)
      const reqH = Math.max(Number(el.h ?? 140), (hasColHdr ? 34 : 8) + rows * 44)
      el.w = reqW
      el.h = reqH
      maxRight = Math.max(maxRight, ex + reqW)
      maxBottom = Math.max(maxBottom, ey + reqH)
    } else if (kind === 'circle' || kind === 'ring') {
      const r = Number(el.r ?? Math.min(Number(el.w ?? 56), Number(el.h ?? 56)) / 2)
      maxRight = Math.max(maxRight, ex + r * 2)
      maxBottom = Math.max(maxBottom, ey + r * 2)
    } else if (kind === 'arrow' || kind === 'curve' || kind === 'line' || kind === 'callout') {
      if (el.from) {
        maxRight = Math.max(maxRight, el.from[0])
        maxBottom = Math.max(maxBottom, el.from[1])
      }
      if (el.to) {
        maxRight = Math.max(maxRight, el.to[0] + (kind === 'callout' ? 110 : 12))
        maxBottom = Math.max(maxBottom, el.to[1] + 24)
      }
      if (el.pts) {
        for (const p of el.pts) {
          maxRight = Math.max(maxRight, p[0])
          maxBottom = Math.max(maxBottom, p[1])
        }
      }
    } else {
      const rawTxt = String(el.text || el.label || '')
      const fs = Number(el.size ?? 18)
      const maxChars = Math.max(24, Math.floor((baseWidth - 44) / Math.max(6, fs * 0.54)))
      let wrapped = rawTxt
      if (!rawTxt.includes('\n') && rawTxt.length > maxChars) {
        const words = rawTxt.split(/\s+/)
        const linesOut: string[] = []
        let cur = ''
        for (const w of words) {
          if (!cur) cur = w
          else if (cur.length + 1 + w.length <= maxChars) cur += ' ' + w
          else {
            linesOut.push(cur)
            cur = w
          }
        }
        if (cur) linesOut.push(cur)
        wrapped = linesOut.join('\n')
        if (el.text) el.text = wrapped
        else if (el.label) el.label = wrapped
      }
      const txtLines = wrapped.split('\n')
      const maxLen = txtLines.reduce((acc, s) => Math.max(acc, s.length), 0)
      maxRight = Math.max(maxRight, ex + maxLen * (fs * 0.56))
      maxBottom = Math.max(maxBottom, ey + txtLines.length * (fs * 1.32) + 8)
    }
  }

  // Separate horizontally overlapping boxes on the same row and snap connecting arrows cleanly
  const boxRecs = cloned
    .map((el, idx) => ({ el, origX: Number(el.x ?? 40), origW: Number(el.w ?? 140), idx }))
    .filter((rec) => String(rec.el.kind || 'box').toLowerCase() === 'box')
  boxRecs.sort((a, b) => Number(a.el.y ?? 30) - Number(b.el.y ?? 30))
  const rows: Array<typeof boxRecs> = []
  for (const rec of boxRecs) {
    const cy = Number(rec.el.y ?? 30) + Number(rec.el.h ?? 52) / 2
    const row = rows.find((r) => {
      const rcy = Number(r[0].el.y ?? 30) + Number(r[0].el.h ?? 52) / 2
      return Math.abs(cy - rcy) < 36
    })
    if (row) row.push(rec)
    else rows.push([rec])
  }
  for (const row of rows) {
    row.sort((a, b) => Number(a.el.x ?? 40) - Number(b.el.x ?? 40))
    for (let i = 1; i < row.length; i++) {
      const prev = row[i - 1]
      const cur = row[i]
      const minX = Number(prev.el.x ?? 40) + Number(prev.el.w ?? 140) + 38
      if (Number(cur.el.x ?? 40) < minX) {
        cur.el.x = minX
        maxRight = Math.max(maxRight, minX + Number(cur.el.w ?? 140))
      }
    }
    const rowMinY = Math.min(...row.map((r) => Number(r.el.y ?? 30))) - 10
    const rowMaxY = Math.max(...row.map((r) => Number(r.el.y ?? 30) + Number(r.el.h ?? 52))) + 10
    for (let i = 1; i < row.length; i++) {
      const left = row[i - 1]
      const right = row[i]
      for (const el of cloned) {
        const k = String(el.kind || '').toLowerCase()
        if ((k !== 'arrow' && k !== 'line') || !el.from || !el.to) continue
        if (el.from[1] < rowMinY || el.from[1] > rowMaxY || el.to[1] < rowMinY || el.to[1] > rowMaxY) continue
        if (el.from[0] >= left.origX && el.to[0] <= right.origX + right.origW + 24 && el.to[0] > el.from[0]) {
          el.from[0] = Number(left.el.x ?? 40) + Number(left.el.w ?? 140) + 4
          el.to[0] = Number(right.el.x ?? 40) - 4
        }
      }
    }
  }

  return {
    elements: cloned,
    viewW: Math.max(baseWidth, Math.ceil(maxRight + 24)),
    viewH: Math.max(baseSvgHeight, Math.ceil(maxBottom + 24)),
  }
}

function strokeColor(tone?: string, fallback = '#5B6572'): string {
  if (!tone) return fallback
  const low = tone.toLowerCase()
  if (CLICKY_STROKES[low]) return CLICKY_STROKES[low]
  if (tone.startsWith('#')) return tone
  return fallback
}

function fillColor(tone?: string, fallback = '#DCEAF7'): string {
  if (!tone) return fallback
  const low = tone.toLowerCase()
  if (CLICKY_FILLS[low]) return CLICKY_FILLS[low]
  if (tone.startsWith('#')) return tone
  return fallback
}

function openArrowHeadPath(prev: Point2D, tip: Point2D, headLen = 11): string {
  const ang = Math.atan2(tip[1] - prev[1], tip[0] - prev[0])
  const spread = Math.PI / 6.2
  const p1: Point2D = [tip[0] - headLen * Math.cos(ang - spread), tip[1] - headLen * Math.sin(ang - spread)]
  const p2: Point2D = [tip[0] - headLen * Math.cos(ang + spread), tip[1] - headLen * Math.sin(ang + spread)]
  return `M${p1[0].toFixed(1)},${p1[1].toFixed(1)} L${tip[0].toFixed(1)},${tip[1].toFixed(1)} L${p2[0].toFixed(1)},${p2[1].toFixed(1)}`
}

function renderMiniGlyph(icon: string, cx: number, cy: number, color: string) {
  const k = icon.toLowerCase()
  if (k === 'wave' || k === 'voice' || k === 'mic') {
    const heights = [6, 12, 16, 11, 6]
    return (
      <g>
        {heights.map((h, i) => (
          <line
            key={i}
            x1={cx - 10 + i * 5}
            y1={cy - h / 2}
            x2={cx - 10 + i * 5}
            y2={cy + h / 2}
            stroke={color}
            strokeWidth={2.2}
            strokeLinecap="round"
          />
        ))}
      </g>
    )
  }
  if (k === 'ring' || k === 'target') {
    return (
      <g>
        <circle cx={cx} cy={cy} r={8.5} fill="none" stroke={color} strokeWidth={2.2} />
        <circle cx={cx} cy={cy} r={2.6} fill="#262A32" />
      </g>
    )
  }
  if (k === 'search') {
    return (
      <g>
        <circle cx={cx - 2} cy={cy - 2} r={6} fill="none" stroke={color} strokeWidth={2} />
        <line x1={cx + 2.5} y1={cy + 2.5} x2={cx + 7.5} y2={cy + 7.5} stroke={color} strokeWidth={2.2} strokeLinecap="round" />
      </g>
    )
  }
  if (k === 'check') {
    return (
      <path
        d={`M${cx - 7},${cy} L${cx - 2},${cy + 5} L${cx + 8},${cy - 6}`}
        fill="none"
        stroke={color}
        strokeWidth={2.4}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    )
  }
  return <circle cx={cx} cy={cy} r={4.5} fill={color} />
}

export const ClickyWhiteboardCard: React.FC<ClickyWhiteboardCardProps> = ({
  id,
  x,
  y,
  width,
  height = 380,
  zIndex,
  isFullscreen = false,
  erasing = false,
  app,
  headline,
  title,
  text,
  items,
  elements,
  onClose,
  onPin,
  onToggleFullscreen,
  onDownload,
  onMoveOffset,
  onFocus,
  children,
}) => {
  const dragRef = useRef<{ startX: number; startY: number } | null>(null)
  const svgRef = useRef<SVGSVGElement | null>(null)
  const [hovered, setHovered] = useState(false)
  const seenElemDelayRef = useRef<Map<number, number>>(new Map())

  const rawHeader = (app || title || 'sunday').trim()
  const headerLabel = /^[A-Z]/.test(rawHeader) ? rawHeader : rawHeader.toLowerCase()
  const displayHeadline = headline || (!elements?.length ? title : '') || ''
  const svgHeight = Math.max(180, height - 34)

  const computedElements = useMemo<BoardElementSpec[]>(() => {
    if (elements && elements.length > 0) return elements
    return []
  }, [elements])

  const { elements: layoutElements, viewW, viewH } = useMemo(
    () => normalizeBoardLayout(computedElements, width, svgHeight, Boolean(displayHeadline)),
    [computedElements, width, svgHeight, displayHeadline],
  )

  const elemDelays = useMemo(() => {
    let newBatchOffset = 0
    return layoutElements.map((_, idx) => {
      if (seenElemDelayRef.current.has(idx)) {
        return seenElemDelayRef.current.get(idx) || 0
      }
      const d = newBatchOffset * 220
      newBatchOffset += 1
      seenElemDelayRef.current.set(idx, d)
      return d
    })
  }, [layoutElements])

  useEffect(() => {
    if (children || layoutElements.length === 0) return
    if (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)) return
    const timer = window.setTimeout(() => {
      const svgEl = svgRef.current
      if (!svgEl) return
      try {
        const cloned = svgEl.cloneNode(true) as SVGSVGElement
        if (!cloned.getAttribute('xmlns')) cloned.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
        cloned.querySelectorAll('[style]').forEach((node) => {
          const st = (node as SVGElement).style
          if (st) {
            st.opacity = '1'
            st.strokeDashoffset = '0'
            st.animation = 'none'
          }
        })
        const xml = new XMLSerializer().serializeToString(cloned)
        const blob = new Blob([xml], { type: 'image/svg+xml;charset=utf-8' })
        const url = URL.createObjectURL(blob)
        const img = new Image()
        img.onload = () => {
          try {
            const c = document.createElement('canvas')
            const cw = Math.max(320, Math.round(width))
            const topOffset = displayHeadline ? 62 : 28
            const svgH = Math.max(svgHeight, Math.round((viewH / Math.max(1, viewW)) * cw))
            const ch = Math.max(Math.round(height), topOffset + svgH + 12)
            c.width = cw
            c.height = ch
            const ctx = c.getContext('2d')
            if (ctx) {
              ctx.fillStyle = '#EFF2F6'
              ctx.fillRect(0, 0, cw, ch)
              if (displayHeadline) {
                ctx.fillStyle = '#262A32'
                ctx.font = 'bold 22px sans-serif'
                ctx.fillText(displayHeadline, 24, 38)
              }
              ctx.drawImage(img, 0, topOffset, cw, svgH)
              const dataUri = c.toDataURL('image/png')
              if (import.meta.env.DEV) {
                void apiClient
                  .request('/companion/debug-render', {
                    method: 'POST',
                    skipUnauthorizedHandler: true,
                    body: JSON.stringify({
                      id: `board_${id}`,
                      title: displayHeadline || title || id,
                      kind: 'board',
                      data_uri: dataUri,
                      node_count: layoutElements.length,
                      width: Math.round(cw),
                      height: Math.round(ch),
                    }),
                  })
                  .catch(() => {})
              }
            }
          } finally {
            URL.revokeObjectURL(url)
          }
        }
        img.onerror = () => URL.revokeObjectURL(url)
        img.src = url
      } catch {
        // debug snapshot capture must never break rendering
      }
    }, 950)
    return () => window.clearTimeout(timer)
  }, [children, layoutElements, displayHeadline, title, id, width, height, svgHeight, viewW, viewH])

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('button')) return
    dragRef.current = { startX: e.clientX, startY: e.clientY }
    const onMove = (ev: PointerEvent) => {
      if (!dragRef.current) return
      const dx = ev.clientX - dragRef.current.startX
      const dy = ev.clientY - dragRef.current.startY
      dragRef.current = { startX: ev.clientX, startY: ev.clientY }
      onMoveOffset?.(id, dx, dy)
    }
    const onUp = () => {
      dragRef.current = null
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }

  return (
    <div
      data-testid={`clicky-board-${id}`}
      data-erasing={erasing ? 'true' : undefined}
      style={{
        left: x,
        top: y,
        width,
        minHeight: height,
        zIndex,
        backgroundColor: '#F7F8FB',
        backgroundImage:
          'linear-gradient(to right, rgba(148, 163, 184, 0.16) 1px, transparent 1px), linear-gradient(to bottom, rgba(148, 163, 184, 0.16) 1px, transparent 1px)',
        backgroundSize: '18px 18px',
        pointerEvents: erasing ? 'none' : undefined,
        animation: erasing
          ? 'clickyBoardExit 440ms cubic-bezier(0.22, 1, 0.36, 1) forwards'
          : 'clickyBoardEnter 420ms cubic-bezier(0.22, 1, 0.36, 1) forwards',
      }}
      onPointerDownCapture={() => onFocus?.(id)}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      className="absolute pointer-events-auto rounded-[14px] border border-[#1E293B]/12 shadow-[0_14px_38px_rgba(15,23,42,0.18)] overflow-hidden text-[#30333A] select-none"
    >
      <style>{`
        @keyframes clickyBoardEnter {
          from { opacity: 0; transform: translateY(6px) scale(0.98); }
          to { opacity: 1; transform: translateY(0) scale(1); }
        }
        @keyframes clickyBoardExit {
          from { opacity: 1; transform: translateY(0) scale(1); filter: blur(0px); }
          to { opacity: 0; transform: translateY(-10px) scale(0.96); filter: blur(2px); }
        }
        @keyframes clickyStrokeDraw {
          from { stroke-dashoffset: 1; }
          to { stroke-dashoffset: 0; }
        }
        @keyframes clickyElemFadeIn {
          from { opacity: 0; transform: translateY(3px); }
          to { opacity: 1; transform: translateY(0); }
        }
        @keyframes clickyTextWrite {
          from { clip-path: inset(0 100% 0 0); opacity: 0.4; }
          to { clip-path: inset(0 0% 0 0); opacity: 1; }
        }
      `}</style>

      {/* Clicky Window Titlebar with subtle sky wash */}
      <div
        onPointerDown={handlePointerDown}
        style={{
          backgroundImage: 'linear-gradient(to bottom, rgba(15, 127, 255, 0.11), rgba(15, 127, 255, 0.06))',
          backgroundColor: '#E3E5EA',
        }}
        className="relative h-[28px] px-3 border-b border-black/10 flex items-center justify-center cursor-grab active:cursor-grabbing"
      >
        <span className="px-2 py-0.5 rounded-full bg-white/60 border border-black/5 text-[11px] font-semibold text-[#5B6572] tracking-tight truncate">
          {headerLabel}
        </span>
        <div
          style={{ opacity: hovered || isFullscreen ? 1 : 0.45 }}
          className="absolute right-2 flex items-center gap-1 transition-opacity duration-150"
        >
          {onPin && (
            <button
              type="button"
              data-testid={`card-pin-${id}`}
              aria-label="Pin board"
              title="Pin to edge"
              onClick={() => onPin(id)}
              className="w-4 h-4 rounded-full hover:bg-black/10 text-[#475569] text-[10px] leading-none flex items-center justify-center"
            >
              <Pin size={11} strokeWidth={1.75} />
            </button>
          )}
          {onToggleFullscreen && (
            <button
              type="button"
              data-testid={`card-zoom-${id}`}
              aria-label={isFullscreen ? 'Exit fullscreen' : 'Fullscreen board'}
              title={isFullscreen ? 'Restore size' : 'Fullscreen'}
              onClick={() => onToggleFullscreen(id)}
              className="w-4 h-4 rounded-full hover:bg-black/10 text-[#475569] text-[11px] leading-none flex items-center justify-center"
            >
              {isFullscreen ? '⤡' : '⤢'}
            </button>
          )}
          {onDownload && (
            <button
              type="button"
              data-testid={`card-download-${id}`}
              aria-label="Download board PNG"
              title="Save PNG"
              onClick={() => onDownload(id, svgRef.current)}
              className="w-4 h-4 rounded-full hover:bg-black/10 text-[#475569] text-[11px] leading-none flex items-center justify-center"
            >
              ↓
            </button>
          )}
          {onClose && (
            <button
              type="button"
              data-testid={`card-close-${id}`}
              aria-label="Close board"
              title="Close"
              onClick={() => onClose(id)}
              className="w-4 h-4 rounded-full hover:bg-black/10 text-[#475569] text-[12px] leading-none flex items-center justify-center"
            >
              ×
            </button>
          )}
        </div>
      </div>

      {/* Whiteboard Paper Content */}
      <div className="relative w-full" style={{ minHeight: svgHeight }}>
        {displayHeadline && (
          <div
            style={{ fontFamily: CLICKY_HAND_FONT, animation: 'clickyTextWrite 520ms cubic-bezier(0.22, 1, 0.36, 1) forwards' }}
            className="px-5 pt-3.5 text-[22px] font-bold leading-tight text-[#262A32] tracking-[-0.01em]"
          >
            {displayHeadline}
          </div>
        )}

        {/* Custom inner stage (e.g. Studio 3D Stage + callouts) */}
        {children}

        {/* Structured Hand-Drawn 2D Board Elements */}
        {layoutElements.length > 0 && (
          <svg
            ref={svgRef}
            viewBox={`0 0 ${viewW} ${viewH}`}
            preserveAspectRatio="xMidYMin meet"
            className="w-full block pointer-events-none"
            style={{
              minHeight: svgHeight,
              height: Math.min(
                Math.max(svgHeight, (viewH / Math.max(1, viewW)) * width),
                Math.max(svgHeight + 90, height + 60),
              ),
            }}
          >
            {layoutElements.map((el, idx) => {
              const kind = String(el.kind || 'box').toLowerCase()
              const delayMs = elemDelays[idx] ?? idx * 220
              const animStyle = {
                strokeDasharray: '1',
                strokeDashoffset: '1',
                animation: `clickyStrokeDraw 680ms cubic-bezier(0.22, 1, 0.36, 1) ${delayMs}ms forwards`,
              }
              const fadeStyle = {
                opacity: 0,
                animation: `clickyElemFadeIn 440ms cubic-bezier(0.22, 1, 0.36, 1) ${delayMs}ms forwards`,
              }
              const ex = Number(el.x ?? 40)
              const ey = Number(el.y ?? 75)
              const ew = Number(el.w ?? 160)
              const eh = Number(el.h ?? 58)

              if (kind === 'box') {
                const fCol = fillColor(el.fill || el.tone, '#DCEAF7')
                const sCol = strokeColor(el.stroke || el.tone, '#5B6572')
                const poly = handBowSegments(roundRectPoints(ex, ey, ew, eh, 4), true, `${id}-${idx}`, 0.9, 'pen')
                const pathD = pointsToSvgPath(poly)
                const ribbonD = taperedStrokePolygonPath(poly, 2.5, 0.45)
                const hasIcon = Boolean(el.icon)
                const rawLabel = String(el.label || el.text || '')
                const labelLines = rawLabel.split('\n')
                const baseTextY = ey + eh / 2 + 5 - ((labelLines.length - 1) * 18) / 2
                return (
                  <g key={idx}>
                    <path d={pathD} fill={fCol} stroke="none" style={fadeStyle} />
                    <AnimatedPenStroke
                      d={pathD}
                      stroke={sCol}
                      strokeWidth={1.8}
                      delayMs={delayMs}
                      durationMs={620}
                      penColor={sCol === '#5B6572' ? '#2B7FFF' : sCol}
                    />
                    {ribbonD && <path d={ribbonD} fill={sCol} style={fadeStyle} />}
                    {hasIcon && <g style={fadeStyle}>{renderMiniGlyph(el.icon!, ex + 28, ey + eh / 2, '#2B7FFF')}</g>}
                    {rawLabel && (
                      <text
                        x={hasIcon ? ex + 48 : ex + ew / 2}
                        y={baseTextY}
                        textAnchor={hasIcon ? 'start' : 'middle'}
                        fill="#262A32"
                        fontSize={16}
                        fontWeight={600}
                        style={{ fontFamily: CLICKY_HAND_FONT, ...fadeStyle }}
                      >
                        {labelLines.map((ln, lIdx) => (
                          <tspan key={lIdx} x={hasIcon ? ex + 48 : ex + ew / 2} dy={lIdx === 0 ? 0 : 18}>
                            {ln}
                          </tspan>
                        ))}
                      </text>
                    )}
                  </g>
                )
              }

              if (kind === 'table' || kind === 'matrix') {
                const cells = el.cells || []
                const colHdrs = el.colHeaders || []
                const rowHdrs = el.rowHeaders || []
                const nRows = Math.max(1, cells.length || rowHdrs.length || 2)
                const nCols = Math.max(
                  1,
                  colHdrs.length,
                  cells.reduce((m, r) => Math.max(m, r?.length ?? 0), 0) || 2,
                )
                const rowHdrW = rowHdrs.length > 0 ? Math.min(82, Math.round(ew * 0.28)) : 0
                const colHdrH = colHdrs.length > 0 ? 30 : 0
                const gridX = ex + rowHdrW
                const gridY = ey + colHdrH
                const gridW = Math.max(80, ew - rowHdrW)
                const gridH = Math.max(60, eh - colHdrH)
                const cellW = gridW / nCols
                const cellH = gridH / nRows
                const borderCol = strokeColor(el.stroke || el.tone, '#5B6572')
                const hLines = Array.from({ length: nRows + 1 }, (_, rIdx) => {
                  const ly = gridY + rIdx * cellH
                  return pointsToSvgPath(
                    handBowSegments([[gridX, ly], [gridX + gridW, ly]], false, `${id}-tbl-h-${idx}-${rIdx}`, 0.55, 'pen'),
                  )
                })
                const vLines = Array.from({ length: nCols + 1 }, (_, cIdx) => {
                  const lx = gridX + cIdx * cellW
                  return pointsToSvgPath(
                    handBowSegments([[lx, gridY], [lx, gridY + gridH]], false, `${id}-tbl-v-${idx}-${cIdx}`, 0.55, 'pen'),
                  )
                })
                return (
                  <g key={idx} data-testid={`board-table-${id}-${idx}`}>
                    {cells.map((row, rIdx) =>
                      row.map((rawCell, cIdx) => {
                        const cellObj: BoardTableCell =
                          typeof rawCell === 'string' ? { text: rawCell } : rawCell || { text: '' }
                        const cx = gridX + cIdx * cellW
                        const cy = gridY + rIdx * cellH
                        const hiTone = cellObj.highlight || cellObj.tone
                        const cellDelay = delayMs + (rIdx * nCols + cIdx + 1) * 140
                        return (
                          <g key={`c-${rIdx}-${cIdx}`}>
                            {hiTone && (
                              <rect
                                x={cx + 3}
                                y={cy + 3}
                                width={Math.max(4, cellW - 6)}
                                height={Math.max(4, cellH - 6)}
                                rx={6}
                                fill={fillColor(hiTone, '#DCEAF7')}
                                style={{
                                  opacity: 0,
                                  animation: `clickyElemFadeIn 380ms cubic-bezier(0.22, 1, 0.36, 1) ${cellDelay}ms forwards`,
                                }}
                              />
                            )}
                            {cellObj.text && (
                              <text
                                x={cx + cellW / 2}
                                y={cy + cellH / 2 + 5}
                                textAnchor="middle"
                                fill="#262A32"
                                fontSize={15}
                                fontWeight={hiTone ? 700 : 600}
                                style={{
                                  fontFamily: CLICKY_HAND_FONT,
                                  opacity: 0,
                                  animation: `clickyElemFadeIn 360ms cubic-bezier(0.22, 1, 0.36, 1) ${cellDelay}ms forwards`,
                                }}
                              >
                                {cellObj.text}
                              </text>
                            )}
                          </g>
                        )
                      }),
                    )}
                    {hLines.map((dLine, rIdx) => (
                      <AnimatedPenStroke
                        key={`hl-${rIdx}`}
                        d={dLine}
                        stroke={borderCol}
                        strokeWidth={1.6}
                        delayMs={delayMs + rIdx * 70}
                        durationMs={360}
                        showPenTip={rIdx === nRows}
                      />
                    ))}
                    {vLines.map((dLine, cIdx) => (
                      <AnimatedPenStroke
                        key={`vl-${cIdx}`}
                        d={dLine}
                        stroke={borderCol}
                        strokeWidth={1.6}
                        delayMs={delayMs + cIdx * 70}
                        durationMs={360}
                        showPenTip={cIdx === nCols}
                      />
                    ))}
                    {colHdrs.map((hdr, cIdx) => (
                      <text
                        key={`ch-${cIdx}`}
                        x={gridX + cIdx * cellW + cellW / 2}
                        y={ey + 20}
                        textAnchor="middle"
                        fill="#475569"
                        fontSize={13.5}
                        fontWeight={700}
                        style={{ fontFamily: CLICKY_HAND_FONT, ...fadeStyle }}
                      >
                        {hdr}
                      </text>
                    ))}
                    {rowHdrs.map((hdr, rIdx) => (
                      <text
                        key={`rh-${rIdx}`}
                        x={ex + rowHdrW - 8}
                        y={gridY + rIdx * cellH + cellH / 2 + 5}
                        textAnchor="end"
                        fill="#475569"
                        fontSize={13.5}
                        fontWeight={700}
                        style={{ fontFamily: CLICKY_HAND_FONT, ...fadeStyle }}
                      >
                        {hdr}
                      </text>
                    ))}
                  </g>
                )
              }

              if (kind === 'tree') {
                const fCol = fillColor(el.fill, '#DCEAF7')
                const sCol = strokeColor(el.stroke, '#5B6572')
                const outerPoly = handBowSegments(roundRectPoints(ex, ey, ew, eh, 4), true, `${id}-tree-${idx}`, 0.85, 'pen')
                const treeRibbonD = taperedStrokePolygonPath(outerPoly, 2.4, 0.4)
                const treeItems = (el.items || []).map((row) =>
                  typeof row === 'string' ? { label: row, depth: 0, active: false } : row,
                )
                const startY = el.title ? ey + 64 : ey + 34
                const rowStep = 34
                return (
                  <g key={idx}>
                    <path d={pointsToSvgPath(outerPoly)} fill={fCol} stroke={sCol} strokeWidth={1.6} pathLength={1} style={animStyle} />
                    {treeRibbonD && <path d={treeRibbonD} fill={sCol} style={fadeStyle} />}
                    {el.title && (
                      <text
                        x={ex + 16}
                        y={ey + 30}
                        fill="#262A32"
                        fontSize={16}
                        fontWeight={600}
                        style={{ fontFamily: CLICKY_HAND_FONT }}
                      >
                        {el.title}
                      </text>
                    )}
                    {treeItems.length > 0 && (
                      <line
                        x1={ex + 24}
                        y1={startY - 18}
                        x2={ex + 24}
                        y2={startY + (treeItems.length - 1) * rowStep}
                        stroke="#8B96A5"
                        strokeWidth={1.6}
                        strokeLinecap="round"
                      />
                    )}
                    {treeItems.map((node, rIdx) => {
                      const ry = startY + rIdx * rowStep
                      const rx = ex + 40 + Number(node.depth || 0) * 8
                      const hiW = Math.max(82, node.label.length * 10 + 18)
                      const hiPoly = node.active
                        ? handBowSegments(roundRectPoints(rx - 6, ry - 18, Math.min(hiW, ew - 46), 28, 3), true, `${id}-act-${rIdx}`, 0.7, 'pen')
                        : null
                      return (
                        <g key={rIdx}>
                          <line x1={ex + 24} y1={ry - 4} x2={rx - 8} y2={ry - 4} stroke="#8B96A5" strokeWidth={1.6} strokeLinecap="round" />
                          {hiPoly && (
                            <path
                              d={pointsToSvgPath(hiPoly)}
                              fill={fillColor(node.tone, '#D4F2E3')}
                              stroke="#2B7FFF"
                              strokeWidth={2.2}
                              pathLength={1}
                              style={animStyle}
                            />
                          )}
                          <text
                            x={rx}
                            y={ry + 1}
                            fill="#262A32"
                            fontSize={15}
                            fontWeight={node.active ? 700 : 500}
                            style={{ fontFamily: CLICKY_HAND_FONT }}
                          >
                            {node.label}
                          </text>
                        </g>
                      )
                    })}
                  </g>
                )
              }

              if (kind === 'arrow' || kind === 'curve' || kind === 'line') {
                const rawPts: Point2D[] =
                  el.pts && el.pts.length >= 2
                    ? el.pts
                    : el.from && el.to
                      ? (() => {
                          const [fx, fy] = el.from
                          const [tx, ty] = el.to
                          if (!el.curve) return [el.from, el.to]
                          const bend = typeof el.curve === 'number' ? el.curve : 24
                          const mx = (fx + tx) / 2
                          const my = (fy + ty) / 2 + bend
                          return [el.from, [mx, my], el.to]
                        })()
                      : [[ex, ey], [ex + ew, ey]]
                const smoothed = rawPts.length >= 3 ? catmullRom(rawPts, false, 7) : handBowSegments(rawPts, false, `${id}-a-${idx}`, 0.9, 'pen')
                const shaftRibbonD = taperedStrokePolygonPath(smoothed, 2.7, 0.75)
                const sCol = strokeColor(el.tone || el.color, '#2B7FFF')
                const last = smoothed[smoothed.length - 1]
                const prev = smoothed[Math.max(0, smoothed.length - 2)]
                const first = smoothed[0]
                const second = smoothed[Math.min(smoothed.length - 1, 1)]
                const mid = smoothed[Math.floor(smoothed.length / 2)]
                const arrowLabel = el.label || el.text
                return (
                  <g key={idx}>
                    <AnimatedPenStroke
                      d={pointsToSvgPath(smoothed)}
                      stroke={sCol}
                      strokeWidth={2.0}
                      delayMs={delayMs}
                      durationMs={560}
                      penColor={sCol}
                    />
                    {shaftRibbonD && <path d={shaftRibbonD} fill={sCol} style={fadeStyle} />}
                    {kind !== 'line' && (
                      <path
                        d={openArrowHeadPath(prev, last, 10)}
                        fill="none"
                        stroke={sCol}
                        strokeWidth={2.5}
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        style={fadeStyle}
                      />
                    )}
                    {kind !== 'line' && el.bidirectional && (
                      <path
                        d={openArrowHeadPath(second, first, 10)}
                        fill="none"
                        stroke={sCol}
                        strokeWidth={2.5}
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        style={fadeStyle}
                      />
                    )}
                    {arrowLabel && (
                      <text
                        x={mid[0]}
                        y={mid[1] - 10}
                        textAnchor="middle"
                        fill={sCol === '#2B7FFF' ? '#1E3A8A' : '#262A32'}
                        fontSize={13.5}
                        fontWeight={700}
                        style={{ fontFamily: CLICKY_HAND_FONT, ...fadeStyle }}
                      >
                        {arrowLabel}
                      </text>
                    )}
                  </g>
                )
              }

              if (kind === 'squiggle') {
                const sCol = strokeColor(el.tone || el.color, '#E5484D')
                const sx = ex
                const sy = ey
                const rawLoop: Point2D[] = [
                  [sx, sy],
                  [sx + 20, sy + 18],
                  [sx + 46, sy + 6],
                  [sx + 38, sy - 10],
                  [sx + 48, sy + 10],
                  [sx + 74, sy - 2],
                ]
                const curvePts = catmullRom(rawLoop, false, 8)
                const ribbonD = taperedStrokePolygonPath(curvePts, 2.8, 1)
                return (
                  <path
                    key={idx}
                    d={ribbonD}
                    fill={sCol}
                    style={fadeStyle}
                  />
                )
              }

              if (kind === 'circle' || kind === 'ring') {
                const r = Number(el.r ?? Math.min(ew, eh) / 2) || 28
                const sCol = strokeColor(el.stroke || el.tone, '#2B7FFF')
                const fCol = el.fill ? fillColor(el.fill, 'transparent') : 'transparent'
                const pts = wobblyEllipsePoints(ex + r, ey + r, r, r, `${id}-c-${idx}`, true)
                const circleRibbonD = taperedStrokePolygonPath(pts, 2.6, 0.7)
                const pathD = pointsToSvgPath(pts)
                return (
                  <g key={idx}>
                    {fCol !== 'transparent' && <path d={pathD} fill={fCol} stroke="none" style={fadeStyle} />}
                    <AnimatedPenStroke
                      d={pathD}
                      stroke={sCol}
                      strokeWidth={1.9}
                      delayMs={delayMs}
                      durationMs={600}
                      penColor={sCol}
                    />
                    {circleRibbonD && <path d={circleRibbonD} fill={sCol} style={fadeStyle} />}
                    {(el.label || el.text) && (
                      <text
                        x={ex + r}
                        y={ey + r + 5}
                        textAnchor="middle"
                        fill="#262A32"
                        fontSize={14}
                        fontWeight={600}
                        style={{ fontFamily: CLICKY_HAND_FONT, ...fadeStyle }}
                      >
                        {el.label || el.text}
                      </text>
                    )}
                  </g>
                )
              }

              if (kind === 'callout' && el.from && el.to) {
                const sCol = strokeColor(el.tone, '#2F3540')
                const [fx, fy] = el.from
                const [tx, ty] = el.to
                const lines = String(el.label || el.text || '').split('\n')
                return (
                  <g key={idx}>
                    <circle cx={fx} cy={fy} r={4.5} fill={sCol} />
                    <line x1={fx} y1={fy} x2={tx} y2={ty} stroke={sCol} strokeWidth={2.4} strokeLinecap="round" />
                    <text
                      x={tx + 8}
                      y={ty + 4}
                      fill="#262A32"
                      fontSize={17}
                      fontWeight={600}
                      style={{ fontFamily: CLICKY_HAND_FONT }}
                    >
                      {lines.map((ln, lIdx) => (
                        <tspan key={lIdx} x={tx + 8} dy={lIdx === 0 ? 0 : 20}>
                          {ln}
                        </tspan>
                      ))}
                    </text>
                  </g>
                )
              }

              // Fallback handwritten text (supports multi-line wrapping)
              const txt = el.text || el.label || ''
              const tCol = strokeColor(el.tone || el.color, '#262A32')
              const textLines = String(txt).split('\n')
              const lineH = Math.round(Number(el.size ?? 18) * 1.32)
              return (
                <text
                  key={idx}
                  x={ex}
                  y={ey}
                  fill={tCol}
                  fontSize={Number(el.size ?? 18)}
                  fontWeight={700}
                  style={{ fontFamily: CLICKY_HAND_FONT, ...fadeStyle }}
                >
                  {textLines.map((ln, lIdx) => (
                    <tspan key={lIdx} x={ex} dy={lIdx === 0 ? 0 : lineH}>
                      {ln}
                    </tspan>
                  ))}
                </text>
              )
            })}
          </svg>
        )}

        {/* Fallback prose/list card if rendered as plain paper note */}
        {!computedElements.length && (text || (items && items.length > 0)) && !children && (
          <div className="px-6 py-4 space-y-2 text-[15px] leading-snug text-[#262A32]" style={{ fontFamily: CLICKY_HAND_FONT }}>
            {text && <p>{text}</p>}
            {items && items.length > 0 && (
              <ul className="space-y-1.5 pl-1">
                {items.map((row, idx) => (
                  <li key={idx}>• {row}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
