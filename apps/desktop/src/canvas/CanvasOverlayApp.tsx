import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { emit, listen } from '@tauri-apps/api/event'
import { Pin } from 'lucide-react'
import { isTauriEnvironment } from '../credentialService'
import {
  CanvasItem,
  CanvasStore,
  DRAW_TONES,
  type DrawOp,
  PAPER_TONES,
  SpeechPacer,
  getCanvasItemRect,
  handBowSegments,
  pointsToSvgPath,
  resolveTone,
  roundRectPoints,
  wobblyEllipsePoints,
  type Point2D,
} from './drawEngine2D'
import { foleyAudio } from './foleyAudio'
import { AnimatedPenStroke } from './AnimatedPenStroke'
import { CLICKY_HAND_FONT, ClickyWhiteboardCard, type BoardElementSpec } from './ClickyWhiteboardCard'
import { FigurePartSpec, Stage3DOverlay, type Stage3DCallout } from './Stage3DOverlay'

export interface InteractiveRectPayload {
  x: number
  y: number
  width: number
  height: number
}

interface DissolveBurst {
  id: string
  cx: number
  cy: number
  color: string
}

const SPARKLE_OFFSETS: Array<[number, number, number]> = [
  [-38, -26, 4.2],
  [34, -30, 3.6],
  [-44, 18, 3.4],
  [42, 22, 4.5],
  [0, -44, 3.8],
  [0, 38, 3.2],
  [-22, 40, 2.8],
  [24, -14, 3.0],
]

const EMPTY_FIGURE_PARTS: FigurePartSpec[] = []
const EMPTY_STAGE_CALLOUTS: Stage3DCallout[] = []

function openVHeadPath(prev: Point2D, tip: Point2D, headLen = 13): string {
  const ang = Math.atan2(tip[1] - prev[1], tip[0] - prev[0])
  const spread = Math.PI / 7
  const p1: Point2D = [tip[0] - headLen * Math.cos(ang - spread), tip[1] - headLen * Math.sin(ang - spread)]
  const p2: Point2D = [tip[0] - headLen * Math.cos(ang + spread), tip[1] - headLen * Math.sin(ang + spread)]
  return `M${p1[0].toFixed(1)},${p1[1].toFixed(1)} L${tip[0].toFixed(1)},${tip[1].toFixed(1)} L${p2[0].toFixed(1)},${p2[1].toFixed(1)}`
}

function smartRingRadius(bw: number, bh: number): number {
  const short = Math.min(bw, bh)
  const long = Math.max(bw, bh)
  if (short <= 56) return short / 2
  if (long <= 120 && long < short * 1.4) return short / 2
  return Math.max(8, Math.min(18, short * 0.12))
}

function resolveHighlightColor(tone?: string): string {
  const low = (tone || '').trim().toLowerCase()
  if (low === 'butter' || low === 'gold' || low === 'amber' || low === 'sun' || low === 'yellow') return '#FACC15'
  if (low === 'mint' || low === 'green' || low === 'leaf') return '#34D399'
  if (low === 'coral' || low === 'red' || low === 'crimson') return '#FB7185'
  return '#38BDF8'
}

function buildDiagramElementsForOp(op: DrawOp): BoardElementSpec[] {
  if (op.elements && op.elements.length > 0) {
    return op.elements as unknown as BoardElementSpec[]
  }
  const opName = String(op.op || '').toLowerCase()
  const w = Math.max(320, Number(op.w ?? 460))
  const h = Math.max(220, Number(op.h ?? 360))
  if (opName === 'graph' && Array.isArray(op.points) && op.points.length > 0) {
    const padX = 48
    const topY = 74
    const botY = Math.max(topY + 90, h - 78)
    const rightX = Math.max(padX + 160, w - 44)
    const els: BoardElementSpec[] = [
      { kind: 'line', from: [padX, topY], to: [padX, botY], tone: 'slate' },
      { kind: 'line', from: [padX, botY], to: [rightX, botY], tone: 'slate' },
    ]
    const xs = op.points.map((pt) => Number(pt.x))
    const ys = op.points.map((pt) => Number(pt.y))
    const minX = Math.min(...xs)
    const maxX = Math.max(...xs) === minX ? minX + 1 : Math.max(...xs)
    const minY = Math.min(...ys)
    const maxY = Math.max(...ys) === minY ? minY + 1 : Math.max(...ys)
    const mapped: Point2D[] = op.points.map((pt) => [
      padX + 20 + ((Number(pt.x) - minX) / (maxX - minX)) * (rightX - padX - 44),
      botY - 18 - ((Number(pt.y) - minY) / (maxY - minY)) * (botY - topY - 34),
    ])
    if (mapped.length >= 2) {
      els.push({ kind: 'curve', pts: mapped, tone: op.tone || 'cobalt' })
    }
    op.points.forEach((pt, idx) => {
      const [px, py] = mapped[idx]
      els.push({ kind: 'circle', x: px - 12, y: py - 12, r: 12, fill: 'blue', stroke: 'cobalt', label: pt.label || '' })
    })
    return els
  }
  if (opName === 'timeline' && Array.isArray(op.events) && op.events.length > 0) {
    const shown = op.events.slice(0, 4)
    const startX = 36
    const trackY = Math.max(120, Math.round(h * 0.44))
    const stepX = shown.length > 1 ? Math.max(96, Math.round((w - 170) / (shown.length - 1))) : 0
    const els: BoardElementSpec[] = []
    shown.forEach((ev, idx) => {
      const bx = startX + idx * stepX
      els.push({ kind: 'box', x: bx, y: trackY - 26, w: 108, h: 52, label: ev.label, fill: idx % 2 === 0 ? 'blue' : 'mint', stroke: idx % 2 === 0 ? 'cobalt' : 'mint' })
      els.push({ kind: 'text', x: bx + 6, y: trackY + 46, text: ev.date, tone: 'slate', size: 14 })
      if (idx < shown.length - 1) {
        els.push({ kind: 'arrow', from: [bx + 110, trackY], to: [startX + (idx + 1) * stepX - 4, trackY], tone: 'cobalt' })
      }
    })
    return els
  }
  return []
}

function itemBounds(item: CanvasItem): InteractiveRectPayload | null {
  const { op, dx, dy } = item
  if (op.op === 'target') {
    return {
      x: (op.x ?? 200) + dx - 8,
      y: (op.y ?? 200) + dy - 36,
      width: (op.w ?? 100) + 16,
      height: (op.h ?? 44) + 44,
    }
  }
  if (op.op === 'scroll_cue') {
    return {
      x: (op.x ?? 1320) + dx,
      y: (op.y ?? 860) + dy,
      width: op.w ?? 190,
      height: op.h ?? 38,
    }
  }
  if (
    op.op === 'board' ||
    op.op === 'figure3d' ||
    op.op === 'sticky' ||
    op.op === 'paper' ||
    op.op === 'receipt' ||
    op.op === 'clipping' ||
    op.op === 'reference_card' ||
    op.op === 'graph' ||
    op.op === 'timeline'
  ) {
    const [x, y, width, height] = getCanvasItemRect(item)
    return { x, y, width, height }
  }
  return null
}

function itemCenter(item: CanvasItem): [number, number] {
  const b = itemBounds(item)
  if (b) return [b.x + b.width / 2, b.y + b.height / 2]
  const x = (item.op.x ?? item.op.from?.[0] ?? 480) + item.dx
  const y = (item.op.y ?? item.op.from?.[1] ?? 320) + item.dy
  return [x + (item.op.w ?? 80) / 2, y + (item.op.h ?? 24) / 2]
}

const CanvasLabelBadgeSvg: React.FC<{ x: number; y: number; w: number; h: number; label: string }> = ({
  x,
  y,
  w,
  h,
  label,
}) => {
  const rx = Math.min(8, h / 2)
  return (
    <g transform={`translate(${x}, ${y})`}>
      <rect
        x={0}
        y={0}
        width={w}
        height={h}
        rx={rx}
        fill="#19191b"
        stroke="rgba(237, 237, 237, 0.16)"
        strokeWidth={1}
      />
      <text
        x={w / 2}
        y={h * 0.67}
        textAnchor="middle"
        fill="#ededed"
        fontSize={Math.min(13, h * 0.54)}
        fontWeight={500}
        style={{ fontFamily: 'system-ui, -apple-system, sans-serif' }}
      >
        {label}
      </text>
    </g>
  )
}

interface PolaroidCardProps {
  item: CanvasItem
  hideWhenNoPhoto?: boolean
  onClose: (id: string) => void
  onMoveOffset: (id: string, dx: number, dy: number) => void
  onFocus?: (id: string) => void
}

const PolaroidReferenceCard: React.FC<PolaroidCardProps> = ({ item, hideWhenNoPhoto = false, onClose, onMoveOffset, onFocus }) => {
  const { op } = item
  const [x, y, w, h] = getCanvasItemRect(item)
  const accentColor = resolveTone(op.accent || op.tone, '#3380FF')
  const facts = op.facts || op.items || []
  const queryText = (op.photo_query || op.title || '').trim()
  const isJsdom = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)
  const [photoUri, setPhotoUri] = useState<string | null>(null)
  const [loading, setLoading] = useState<boolean>(Boolean(queryText) && !isJsdom)
  const [imgLoaded, setImgLoaded] = useState<boolean>(false)
  const [isWideAspect, setIsWideAspect] = useState<boolean>(false)

  useEffect(() => {
    if (!queryText || isJsdom) {
      setLoading(false)
      return
    }
    let active = true
    setLoading(true)
    setImgLoaded(false)
    void fetch(`http://127.0.0.1:8000/companion/reference-image?q=${encodeURIComponent(queryText)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { data_uri?: string | null } | null) => {
        if (!active) return
        if (data?.data_uri && data.data_uri.startsWith('data:image/')) {
          setPhotoUri(data.data_uri)
        }
      })
      .catch(() => {})
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [queryText, isJsdom])

  if (hideWhenNoPhoto && !loading && !photoUri && !isJsdom) {
    return null
  }

  return (
    <div
      data-testid={`reference-card-${item.id}`}
      style={{
        left: x,
        top: y,
        width: w,
        minHeight: h,
        zIndex: item.zIndex,
        backgroundColor: '#F1F4F9',
        opacity: item.erasing ? 0 : 1,
        pointerEvents: item.erasing ? 'none' : undefined,
        transform: item.erasing ? 'translateY(-10px) scale(0.96)' : undefined,
        animation: item.erasing ? undefined : 'sundayPolaroidEnter 400ms cubic-bezier(0.16, 1, 0.3, 1) forwards',
        transition: 'opacity 420ms cubic-bezier(0.22, 1, 0.36, 1), transform 420ms cubic-bezier(0.22, 1, 0.36, 1)',
      }}
      onPointerDownCapture={() => onFocus?.(item.id)}
      className="group absolute pointer-events-auto rounded-[8px] border border-[#C6D1DE] p-3 pb-4 shadow-[0_18px_44px_rgba(15,23,42,0.34)] flex flex-col gap-2 text-[#1E232A]"
    >
      {/* Translucent pastel masking tape strip at top center */}
      <div
        data-testid={`reference-tape-${item.id}`}
        style={{
          backgroundColor: 'rgba(162, 199, 255, 0.78)',
          clipPath: 'polygon(2% 0%, 98% 0%, 100% 30%, 97% 65%, 100% 100%, 1% 100%, 0% 62%, 3% 28%)',
          transform: 'rotate(2.5deg)',
        }}
        className="absolute -top-2.5 left-1/2 -translate-x-1/2 w-[42%] h-[18px] shadow-sm pointer-events-none"
      />
      <button
        type="button"
        aria-label="Close reference card"
        onClick={() => onClose(item.id)}
        className="absolute top-3.5 right-3.5 z-10 w-5 h-5 rounded-full bg-black/45 hover:bg-black/65 text-white text-[12px] flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity duration-150"
      >
        ×
      </button>
      <div
        onPointerDown={(e) => {
          if ((e.target as HTMLElement).closest('button')) return
          let sx = e.clientX
          let sy = e.clientY
          const onMove = (ev: PointerEvent) => {
            onMoveOffset(item.id, ev.clientX - sx, ev.clientY - sy)
            sx = ev.clientX
            sy = ev.clientY
          }
          const onUp = () => {
            window.removeEventListener('pointermove', onMove)
            window.removeEventListener('pointerup', onUp)
          }
          window.addEventListener('pointermove', onMove)
          window.addEventListener('pointerup', onUp)
        }}
        className={`flex-1 rounded-[4px] overflow-hidden cursor-grab active:cursor-grabbing relative flex flex-col justify-between min-h-[245px] ${
          loading && !photoUri ? 'bg-[#DCE5F2]' : 'bg-[#0F131A]'
        }`}
      >
        {photoUri ? (
          <img
            src={photoUri}
            alt={op.title || queryText}
            draggable={false}
            onLoad={(e) => {
              const im = e.currentTarget
              const ratio = im.naturalWidth > 0 && im.naturalHeight > 0 ? im.naturalWidth / im.naturalHeight : 1
              setIsWideAspect(ratio > 1.48 || ratio < 0.65)
              setImgLoaded(true)
            }}
            className={`w-full h-[255px] block transition-opacity duration-300 ${imgLoaded ? 'opacity-100' : 'opacity-0'} ${
              isWideAspect ? 'object-contain bg-[#0B0F17] p-1' : 'object-cover object-top'
            }`}
          />
        ) : loading ? (
          <div className="flex-1 flex items-center justify-center min-h-[245px]">
            <div className="w-3 h-3 rounded-full bg-online" />
          </div>
        ) : (
          <div className="p-3.5 flex-1 flex flex-col justify-between">
            <div style={{ backgroundColor: accentColor }} className="w-8 h-1 rounded-full opacity-90" />
            {op.subtitle && (
              <div className="text-[11px] font-medium uppercase tracking-wider text-white/60 mt-2">{op.subtitle}</div>
            )}
            {facts.length > 0 ? (
              <ul className="mt-2 space-y-1.5 text-[12px] text-white/90 leading-snug">
                {facts.slice(0, 4).map((f, fIdx) => (
                  <li key={fIdx} className="flex items-start gap-1.5">
                    <span style={{ color: accentColor }} className="mt-[2px]">
                      •
                    </span>
                    <span>{f}</span>
                  </li>
                ))}
              </ul>
            ) : (
              op.text && <p className="mt-2 text-[12.5px] text-white/90 leading-snug">{op.text}</p>
            )}
          </div>
        )}
      </div>
      <div className="text-center px-1 pt-1">
        <div style={{ fontFamily: CLICKY_HAND_FONT }} className="text-[20px] font-bold text-[#262A32] leading-tight truncate">
          {op.title || op.label || 'Reference'}
        </div>
        {op.subtitle && photoUri && (
          <div style={{ fontFamily: CLICKY_HAND_FONT }} className="text-[12px] text-[#5B6572] leading-tight truncate">
            {op.subtitle}
          </div>
        )}
      </div>
    </div>
  )
}

export const CanvasOverlayApp: React.FC = () => {
  const isJsdom = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)
  const storeRef = useRef(new CanvasStore())
  const pacerRef = useRef(new SpeechPacer())
  const [items, setItems] = useState<CanvasItem[]>([])
  const [activePenTip, setActivePenTip] = useState<[number, number] | null>(null)
  const [subtitleText, setSubtitleText] = useState('')
  const [dissolveBursts, setDissolveBursts] = useState<DissolveBurst[]>([])
  const [maxReleasedLine, setMaxReleasedLine] = useState<number>(0)
  const [followups, setFollowups] = useState<string[]>([])
  const [followupsVisible, setFollowupsVisible] = useState<boolean>(false)
  const [pinnedIds, setPinnedIds] = useState<Set<string>>(() => new Set())
  const [fullscreenId, setFullscreenId] = useState<string | null>(null)
  const [toastText, setToastText] = useState<string>('')
  const [liveIntent, setLiveIntent] = useState<{
    id: string
    x: number
    y: number
    w: number
    h: number
    label: string
    tier: string
    action: string
    tone: string
  } | null>(null)
  const [takebackFlash, setTakebackFlash] = useState<{ id: string; reason: string } | null>(null)
  const [vpSize, setVpSize] = useState<{ w: number; h: number }>(() => ({
    w: typeof window !== 'undefined' ? window.innerWidth || 1920 : 1920,
    h: typeof window !== 'undefined' ? window.innerHeight || 1080 : 1080,
  }))
  const vpScaleX = !isJsdom && vpSize.w > 100 ? vpSize.w / 1920 : 1
  const vpScaleY = !isJsdom && vpSize.h > 100 ? vpSize.h / 1080 : 1
  const vpScaleRef = useRef({ x: vpScaleX, y: vpScaleY })
  vpScaleRef.current = { x: vpScaleX, y: vpScaleY }
  const penTipTimerRef = useRef<number | null>(null)
  const hideTimerRef = useRef<number | null>(null)
  const subtitleTimerRef = useRef<number | null>(null)
  const followupTimerRef = useRef<number | null>(null)
  const toastTimerRef = useRef<number | null>(null)
  const liveIntentTimerRef = useRef<number | null>(null)
  const takebackTimerRef = useRef<number | null>(null)
  const cadenceTimersRef = useRef<Map<number, number>>(new Map())
  const fadeTimersRef = useRef<Set<number>>(new Set())
  const itemsRef = useRef<CanvasItem[]>([])
  const subtitleRef = useRef('')
  const followupsRef = useRef<string[]>([])
  const followupsVisibleRef = useRef<boolean>(false)
  const pinnedIdsRef = useRef<Set<string>>(pinnedIds)
  const fullscreenIdRef = useRef<string | null>(fullscreenId)
  followupsRef.current = followups
  followupsVisibleRef.current = followupsVisible
  pinnedIdsRef.current = pinnedIds
  fullscreenIdRef.current = fullscreenId

  const syncItems = useCallback((nextSubtitle?: string, nextFollowupsVisible?: boolean, nextFollowupsCount?: number, nextPinnedCount?: number, nextFullscreenId?: string | null) => {
    const next = storeRef.current.getItems()
    itemsRef.current = next
    setItems(next)
    const activeSub = nextSubtitle !== undefined ? nextSubtitle : subtitleRef.current
    const activeFuVis = nextFollowupsVisible !== undefined ? nextFollowupsVisible : followupsVisibleRef.current
    const activeFuCount = nextFollowupsCount !== undefined ? nextFollowupsCount : followupsRef.current.length
    const activePinned = nextPinnedCount !== undefined ? nextPinnedCount : pinnedIdsRef.current.size
    const activeFs = nextFullscreenId !== undefined ? nextFullscreenId : fullscreenIdRef.current
    const stateStr = storeRef.current.serializeStateForModel()
    window.dispatchEvent(new CustomEvent('sunday:canvas-state', { detail: { state: stateStr } }))

    if (isTauriEnvironment()) {
      if (typeof emit === 'function') {
        void emit('sunday:canvas-state', { state: stateStr }).catch(() => {})
      }
      const { x: sx, y: sy } = vpScaleRef.current
      const rects: InteractiveRectPayload[] = []
      if (activeFs) {
        rects.push({ x: 0, y: 0, width: 1920 * sx, height: 1080 * sy })
      } else {
        for (const it of next) {
          if (it.erasing || pinnedIdsRef.current.has(it.id)) continue
          if (it.op.op === 'action_button') {
            const ax = (it.op.x ?? 840) + it.dx
            const ay = (it.op.y ?? 760) + it.dy
            rects.push({ x: ax * sx, y: ay * sy, width: (it.op.w ?? 200) * sx, height: (it.op.h ?? 42) * sy })
            continue
          }
          const b = itemBounds(it)
          if (b) {
            rects.push({
              x: b.x * sx,
              y: b.y * sy,
              width: b.width * sx,
              height: b.height * sy,
            })
          }
        }
        if (activePinned > 0) {
          rects.push({ x: (1920 - 220) * sx, y: 240 * sy, width: 220 * sx, height: 600 * sy })
        }
        if (next.some((it) => !it.erasing) || activePinned > 0) {
          rects.push({ x: (1920 - 110) * sx, y: 12 * sy, width: 100 * sx, height: 40 * sy })
        }
      }
      if (activeFuVis && activeFuCount > 0) {
        rects.push({
          x: ((1920 - 840) / 2) * sx,
          y: 38 * sy,
          width: 840 * sx,
          height: 64 * sy,
        })
      }
      void invoke('set_canvas_interactive_rects', { rects }).catch(() => {})

      if (hideTimerRef.current) {
        window.clearTimeout(hideTimerRef.current)
        hideTimerRef.current = null
      }
      if (next.length === 0 && activePinned === 0 && !activeSub && !(activeFuVis && activeFuCount > 0)) {
        hideTimerRef.current = window.setTimeout(() => {
          void invoke('hide_canvas_overlay').catch(() => {})
        }, 600)
      }
    }
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onResize = () => {
      setVpSize({
        w: window.innerWidth || 1920,
        h: window.innerHeight || 1080,
      })
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  useEffect(() => {
    if (itemsRef.current.length > 0) {
      syncItems()
    }
  }, [vpScaleX, vpScaleY, syncItems])

  const showSubtitle = useCallback(
    (text: string, durationMs = 4500) => {
      const clean = (text || '').trim()
      subtitleRef.current = clean
      setSubtitleText(clean)
      if (subtitleTimerRef.current) {
        window.clearTimeout(subtitleTimerRef.current)
        subtitleTimerRef.current = null
      }
      if (clean && durationMs > 0) {
        subtitleTimerRef.current = window.setTimeout(() => {
          subtitleRef.current = ''
          setSubtitleText('')
          subtitleTimerRef.current = null
          syncItems('')
        }, durationMs)
      } else {
        syncItems(clean)
      }
    },
    [syncItems],
  )

  const clearCadenceTimers = useCallback(() => {
    cadenceTimersRef.current.forEach((tid) => window.clearTimeout(tid))
    cadenceTimersRef.current.clear()
  }, [])

  const softFadeOutPreviousTopic = useCallback(
    (opts?: { includeFloating?: boolean; resetPacer?: boolean }) => {
      const includeFloating = opts?.includeFloating ?? true
      const activeNonErasing = storeRef.current
        .getItems()
        .filter((it) => !it.erasing && !pinnedIdsRef.current.has(it.id))
      const shouldResetPacer = opts?.resetPacer ?? (includeFloating && activeNonErasing.length > 0)
      if (shouldResetPacer) {
        clearCadenceTimers()
        setMaxReleasedLine(0)
        pacerRef.current.reset()
        showSubtitle('', 0)
      }
      if (includeFloating) {
        if (followupTimerRef.current) {
          window.clearTimeout(followupTimerRef.current)
          followupTimerRef.current = null
        }
        followupsRef.current = []
        followupsVisibleRef.current = false
        setFollowups([])
        setFollowupsVisible(false)
        setFullscreenId(null)
        fullscreenIdRef.current = null
      }
      if (penTipTimerRef.current) {
        window.clearTimeout(penTipTimerRef.current)
        penTipTimerRef.current = null
      }
      setActivePenTip(null)
      const fadingIds = storeRef.current.markAllErasing({
        keepIds: pinnedIdsRef.current,
        includeFloating,
      })
      syncItems()
      if (fadingIds.length > 0) {
        const victimSet = new Set(fadingIds)
        const tid = window.setTimeout(() => {
          fadeTimersRef.current.delete(tid)
          storeRef.current.purgeErasing(victimSet)
          syncItems()
        }, 460)
        fadeTimersRef.current.add(tid)
      }
    },
    [clearCadenceTimers, showSubtitle, syncItems],
  )

  const spawnDissolveBursts = useCallback((removed: CanvasItem[]) => {
    if (!removed.length) return
    const bursts: DissolveBurst[] = removed.slice(0, 6).map((it, idx) => {
      const [cx, cy] = itemCenter(it)
      return {
        id: `${it.id}-${Date.now()}-${idx}`,
        cx,
        cy,
        color: resolveTone(it.op.tone || it.op.color || it.op.accent, '#60A5FA'),
      }
    })
    setDissolveBursts((prev) => [...prev, ...bursts])
    window.setTimeout(() => {
      if (typeof window === 'undefined') return
      const ids = new Set(bursts.map((b) => b.id))
      setDissolveBursts((prev) => prev.filter((b) => !ids.has(b.id)))
    }, 340)
  }, [])

  const commitReleasedOp = useCallback(
    (released: Parameters<CanvasStore['applyOp']>[0]) => {
      const opLow = String(released.op || '').toLowerCase()
      if (opLow === 'clear') {
        fadeTimersRef.current.forEach((tid) => window.clearTimeout(tid))
        fadeTimersRef.current.clear()
        spawnDissolveBursts(storeRef.current.getItems())
        clearCadenceTimers()
        setMaxReleasedLine(0)
        pacerRef.current.reset()
        showSubtitle('', 0)
        if (followupTimerRef.current) {
          window.clearTimeout(followupTimerRef.current)
          followupTimerRef.current = null
        }
        followupsRef.current = []
        followupsVisibleRef.current = false
        setFollowups([])
        setFollowupsVisible(false)
        setPinnedIds(new Set())
        pinnedIdsRef.current = new Set()
        setFullscreenId(null)
        fullscreenIdRef.current = null
      } else if (opLow === 'erase' && released.id) {
        const victim = storeRef.current.getItems().find((it) => it.id === released.id)
        if (victim) spawnDissolveBursts([victim])
      } else if (typeof released.replace_group === 'string' && released.replace_group.trim()) {
        const rg = released.replace_group.trim()
        const victims = storeRef.current
          .getItems()
          .filter((it) => it.op.replace_group === rg && it.id !== released.id)
        if (victims.length > 0) spawnDissolveBursts(victims)
      }

      storeRef.current.applyOp(released)

      if (opLow === 'target') {
        foleyAudio.play('target_ping')
      } else if (opLow === 'sticky' || opLow === 'paper' || opLow === 'board') {
        foleyAudio.play('paper_place')
      } else if (opLow === 'reference_card') {
        foleyAudio.play('photo_drop')
      } else if (opLow === 'label') {
        foleyAudio.play('gel_pop')
      } else if (opLow === 'num') {
        foleyAudio.play('badge_pop')
      } else if (opLow === 'board_add') {
        foleyAudio.play('pen_scratch')
      } else if (opLow === 'erase') {
        foleyAudio.play('paper_rustle')
      } else if (opLow === 'clear') {
        foleyAudio.play('sparkle')
        if (penTipTimerRef.current) {
          window.clearTimeout(penTipTimerRef.current)
          penTipTimerRef.current = null
        }
        setActivePenTip(null)
      } else if (opLow === 'keep_notes_only') {
        if (penTipTimerRef.current) {
          window.clearTimeout(penTipTimerRef.current)
          penTipTimerRef.current = null
        }
        setActivePenTip(null)
        if (followupTimerRef.current) {
          window.clearTimeout(followupTimerRef.current)
          followupTimerRef.current = null
        }
        followupsRef.current = []
        followupsVisibleRef.current = false
        setFollowups([])
        setFollowupsVisible(false)
      } else if (opLow !== 'subtitle' && opLow !== 'figure3d') {
        foleyAudio.play('pen_scratch')
        const tipX = typeof released.x === 'number' ? released.x : released.from?.[0]
        const tipY = typeof released.y === 'number' ? released.y : released.from?.[1]
        if (typeof tipX === 'number' && typeof tipY === 'number') {
          setActivePenTip([tipX, tipY])
          if (penTipTimerRef.current) window.clearTimeout(penTipTimerRef.current)
          penTipTimerRef.current = window.setTimeout(() => setActivePenTip(null), 450)
        }
      }
      syncItems()
    },
    [clearCadenceTimers, showSubtitle, spawnDissolveBursts, syncItems],
  )

  const reschedulePendingCadenceAfter = useCallback(
    (releasedLine: number) => {
      const pending = Array.from(cadenceTimersRef.current.entries())
      for (const [pendingLine, tid] of pending) {
        window.clearTimeout(tid)
        cadenceTimersRef.current.delete(pendingLine)
        if (pendingLine > releasedLine) {
          const nextTid = window.setTimeout(() => {
            cadenceTimersRef.current.delete(pendingLine)
            pacerRef.current.releaseLine(pendingLine, (released) => commitReleasedOp(released))
          }, Math.min(24000, (pendingLine - releasedLine) * 3800))
          cadenceTimersRef.current.set(pendingLine, nextTid)
        }
      }
    },
    [commitReleasedOp],
  )

  const applyDrawOp = useCallback(
    (rawOp: Record<string, unknown>) => {
      const op = rawOp as unknown as Parameters<CanvasStore['applyOp']>[0]
      const opLow = String(op.op || '').toLowerCase()
      if (opLow === 'cursor_intent') {
        const rawRec = rawOp as Record<string, unknown>
        const ttlMs = typeof rawRec.ttl_ms === 'number' ? rawRec.ttl_ms : 1600
        setTakebackFlash(null)
        if (takebackTimerRef.current) {
          window.clearTimeout(takebackTimerRef.current)
          takebackTimerRef.current = null
        }
        setLiveIntent({
          id: String(rawRec.id || `intent_${Date.now()}`),
          x: Number(rawRec.x ?? (Number(rawRec.cx ?? 200) - 44)),
          y: Number(rawRec.y ?? (Number(rawRec.cy ?? 200) - 18)),
          w: Math.max(24, Number(rawRec.w ?? 88)),
          h: Math.max(20, Number(rawRec.h ?? 36)),
          label: String(rawRec.label || 'Clicking target'),
          tier: String(rawRec.tier || 'uia'),
          action: String(rawRec.action || 'click'),
          tone: String(rawRec.tone || 'sky'),
        })
        foleyAudio.play('target_ping')
        if (liveIntentTimerRef.current) window.clearTimeout(liveIntentTimerRef.current)
        liveIntentTimerRef.current = window.setTimeout(() => {
          liveIntentTimerRef.current = null
          setLiveIntent(null)
        }, ttlMs)
        return
      }
      if (opLow === 'takeback_flash') {
        const rawRec = rawOp as Record<string, unknown>
        const ttlMs = typeof rawRec.ttl_ms === 'number' ? rawRec.ttl_ms : 1400
        setLiveIntent(null)
        if (liveIntentTimerRef.current) {
          window.clearTimeout(liveIntentTimerRef.current)
          liveIntentTimerRef.current = null
        }
        setTakebackFlash({
          id: `tb_${Date.now()}`,
          reason: String(rawRec.reason || 'user_take_back'),
        })
        if (takebackTimerRef.current) window.clearTimeout(takebackTimerRef.current)
        takebackTimerRef.current = window.setTimeout(() => {
          takebackTimerRef.current = null
          setTakebackFlash(null)
        }, ttlMs)
        return
      }
      if (opLow === 'live_clear') {
        if (liveIntentTimerRef.current) {
          window.clearTimeout(liveIntentTimerRef.current)
          liveIntentTimerRef.current = null
        }
        if (takebackTimerRef.current) {
          window.clearTimeout(takebackTimerRef.current)
          takebackTimerRef.current = null
        }
        setLiveIntent(null)
        setTakebackFlash(null)
        return
      }
      if (opLow === 'subtitle') {
        const txt = String(op.text || op.label || '').trim()
        showSubtitle(txt, 4500)
        return
      }
      if (opLow === 'followups') {
        const list = Array.isArray(op.items)
          ? op.items.map((s) => String(s || '').trim()).filter(Boolean).slice(0, 3)
          : []
        followupsRef.current = list
        followupsVisibleRef.current = false
        setFollowups(list)
        setFollowupsVisible(false)
        if (followupTimerRef.current) {
          window.clearTimeout(followupTimerRef.current)
          followupTimerRef.current = null
        }
        if (list.length > 0) {
          followupTimerRef.current = window.setTimeout(() => {
            followupTimerRef.current = null
            followupsVisibleRef.current = true
            setFollowupsVisible(true)
            syncItems(undefined, true, list.length)
          }, 5500)
        }
        return
      }
      if (opLow === 'clear') {
        commitReleasedOp(op)
        return
      }
      if (opLow === 'transition_topic') {
        softFadeOutPreviousTopic({ includeFloating: true })
        return
      }
      let releasedImmediately = false
      pacerRef.current.enqueue(op, (released) => {
        releasedImmediately = true
        commitReleasedOp(released)
      })
      if (!releasedImmediately && typeof op.line === 'number' && op.line >= 0 && !cadenceTimersRef.current.has(op.line)) {
        const lineNum = op.line
        const fallbackDelayMs = lineNum === 0 ? 1800 : Math.min(24000, lineNum * 3800)
        const tid = window.setTimeout(() => {
          cadenceTimersRef.current.delete(lineNum)
          pacerRef.current.releaseLine(lineNum, (released) => commitReleasedOp(released))
        }, fallbackDelayMs)
        cadenceTimersRef.current.set(lineNum, tid)
      }
    },
    [commitReleasedOp, showSubtitle],
  )

  useEffect(() => {
    const onWindowOps = (ev: Event) => {
      const detail = (ev as CustomEvent).detail
      if (Array.isArray(detail)) detail.forEach((op) => applyDrawOp(op))
      else if (detail && typeof detail === 'object') applyDrawOp(detail)
    }
    const onWindowSubtitle = (ev: Event) => {
      const detail = (ev as CustomEvent<{ text?: string; clear?: boolean; durationMs?: number }>).detail
      if (detail?.clear) showSubtitle('', 0)
      else if (typeof detail?.text === 'string') showSubtitle(detail.text, detail.durationMs ?? 4500)
    }
    const onWindowTtsLine = (ev: Event) => {
      const detail = (ev as CustomEvent<{ line?: number; flush?: boolean; text?: string; reset?: boolean }>).detail
      if (detail?.reset) {
        clearCadenceTimers()
        setMaxReleasedLine(0)
        pacerRef.current.reset()
        return
      }
      if (detail?.text) showSubtitle(detail.text, 4800)
      if (detail?.flush) {
        clearCadenceTimers()
        setMaxReleasedLine(Number.POSITIVE_INFINITY)
        pacerRef.current.flushAll((op) => commitReleasedOp(op))
        if (followupTimerRef.current) {
          window.clearTimeout(followupTimerRef.current)
          followupTimerRef.current = null
        }
        if (followupsRef.current.length > 0) {
          followupsVisibleRef.current = true
          setFollowupsVisible(true)
          syncItems(undefined, true, followupsRef.current.length)
        }
      } else if (typeof detail?.line === 'number') {
        const lineNum = detail.line
        reschedulePendingCadenceAfter(lineNum)
        setMaxReleasedLine((prev) => Math.max(prev, lineNum))
        pacerRef.current.releaseLine(lineNum, (op) => commitReleasedOp(op))
      }
    }

    const onWindowScroll = (ev: Event) => {
      const detail = (ev as CustomEvent<{ dx?: number; dy?: number }>).detail
      storeRef.current.applyScrollDelta(Number(detail?.dx || 0), Number(detail?.dy || 0))
      syncItems()
    }
    const onWindowStale = (ev: Event) => {
      const detail = (ev as CustomEvent<{ keep_notes?: boolean; subtle_fade?: boolean }>).detail
      if (detail?.subtle_fade) {
        softFadeOutPreviousTopic({ includeFloating: detail?.keep_notes === false })
      } else {
        storeRef.current.applyStaleScreen(detail?.keep_notes ?? true)
        syncItems()
      }
    }
    const onWindowTopicTransition = () => {
      softFadeOutPreviousTopic({ includeFloating: true })
    }

    window.addEventListener('sunday:canvas-ops', onWindowOps)
    window.addEventListener('sunday:canvas-subtitle', onWindowSubtitle)
    window.addEventListener('sunday:tts-line', onWindowTtsLine)
    window.addEventListener('sunday:canvas-scroll', onWindowScroll)
    window.addEventListener('sunday:canvas-stale', onWindowStale)
    window.addEventListener('sunday:canvas-topic-transition', onWindowTopicTransition)

    if (!isTauriEnvironment()) {
      return () => {
        window.removeEventListener('sunday:canvas-ops', onWindowOps)
        window.removeEventListener('sunday:canvas-subtitle', onWindowSubtitle)
        window.removeEventListener('sunday:tts-line', onWindowTtsLine)
        window.removeEventListener('sunday:canvas-scroll', onWindowScroll)
        window.removeEventListener('sunday:canvas-stale', onWindowStale)
        window.removeEventListener('sunday:canvas-topic-transition', onWindowTopicTransition)
        clearCadenceTimers()
        fadeTimersRef.current.forEach((tid) => window.clearTimeout(tid))
        fadeTimersRef.current.clear()
      }
    }

    const unlisteners: Array<() => void> = []
    void listen<unknown>('sunday:canvas-ops', (event) => {
      const payload = event.payload
      if (Array.isArray(payload)) payload.forEach((op) => applyDrawOp(op as Record<string, unknown>))
      else if (payload && typeof payload === 'object') applyDrawOp(payload as Record<string, unknown>)
    }).then((fn) => unlisteners.push(fn))

    void listen<{ text?: string; clear?: boolean; speaking?: boolean; durationMs?: number }>('sunday:canvas-subtitle', (event) => {
      if (event.payload?.clear || event.payload?.text === '') {
        showSubtitle('', 0)
      } else if (typeof event.payload?.text === 'string') {
        showSubtitle(event.payload.text, event.payload.durationMs ?? 4800)
      }
    }).then((fn) => unlisteners.push(fn))

    void listen<{ dx?: number; dy?: number }>('sunday:canvas-scroll', (event) => {
      storeRef.current.applyScrollDelta(Number(event.payload?.dx || 0), Number(event.payload?.dy || 0))
      syncItems()
    }).then((fn) => unlisteners.push(fn))

    void listen<{ keep_notes?: boolean; subtle_fade?: boolean }>('sunday:canvas-stale', (event) => {
      if (event.payload?.subtle_fade) {
        softFadeOutPreviousTopic({ includeFloating: event.payload?.keep_notes === false })
      } else {
        storeRef.current.applyStaleScreen(event.payload?.keep_notes ?? true)
        syncItems()
      }
    }).then((fn) => unlisteners.push(fn))

    void listen('sunday:canvas-topic-transition', () => {
      softFadeOutPreviousTopic({ includeFloating: true })
    }).then((fn) => unlisteners.push(fn))

    void listen<{ line?: number; flush?: boolean; text?: string; reset?: boolean }>('sunday:tts-line', (event) => {
      if (event.payload?.reset) {
        clearCadenceTimers()
        setMaxReleasedLine(0)
        pacerRef.current.reset()
        return
      }
      if (event.payload?.text) {
        showSubtitle(event.payload.text, 4800)
      }
      if (event.payload?.flush) {
        clearCadenceTimers()
        setMaxReleasedLine(Number.POSITIVE_INFINITY)
        pacerRef.current.flushAll((op) => commitReleasedOp(op))
        if (followupTimerRef.current) {
          window.clearTimeout(followupTimerRef.current)
          followupTimerRef.current = null
        }
        if (followupsRef.current.length > 0) {
          followupsVisibleRef.current = true
          setFollowupsVisible(true)
          syncItems(undefined, true, followupsRef.current.length)
        }
      } else if (typeof event.payload?.line === 'number') {
        const lineNum = event.payload.line
        reschedulePendingCadenceAfter(lineNum)
        setMaxReleasedLine((prev) => Math.max(prev, lineNum))
        pacerRef.current.releaseLine(lineNum, (op) => commitReleasedOp(op))
      }
    }).then((fn) => unlisteners.push(fn))

    return () => {
      window.removeEventListener('sunday:canvas-ops', onWindowOps)
      window.removeEventListener('sunday:canvas-subtitle', onWindowSubtitle)
      window.removeEventListener('sunday:tts-line', onWindowTtsLine)
      window.removeEventListener('sunday:canvas-scroll', onWindowScroll)
      window.removeEventListener('sunday:canvas-stale', onWindowStale)
      window.removeEventListener('sunday:canvas-topic-transition', onWindowTopicTransition)
      clearCadenceTimers()
      fadeTimersRef.current.forEach((tid) => window.clearTimeout(tid))
      fadeTimersRef.current.clear()
      unlisteners.forEach((fn) => fn())
    }
  }, [applyDrawOp, clearCadenceTimers, commitReleasedOp, reschedulePendingCadenceAfter, showSubtitle, softFadeOutPreviousTopic, syncItems])

  const showToast = useCallback((msg: string) => {
    setToastText(msg)
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current)
    toastTimerRef.current = window.setTimeout(() => {
      setToastText('')
      toastTimerRef.current = null
    }, 2200)
  }, [])

  useEffect(() => {
    if (!fullscreenId) return
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        foleyAudio.play('slide')
        fullscreenIdRef.current = null
        setFullscreenId(null)
        syncItems(undefined, undefined, undefined, undefined, null)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [fullscreenId, syncItems])

  const handleCloseItem = useCallback(
    (id: string) => {
      const victim = itemsRef.current.find((it) => it.id === id)
      if (victim) spawnDissolveBursts([victim])
      foleyAudio.play('paper_rustle')
      setPinnedIds((prev) => {
        if (!prev.has(id)) return prev
        const next = new Set(prev)
        next.delete(id)
        pinnedIdsRef.current = next
        return next
      })
      if (fullscreenIdRef.current === id) {
        fullscreenIdRef.current = null
        setFullscreenId(null)
      }
      storeRef.current.applyOp({ op: 'erase', id })
      syncItems()
    },
    [spawnDissolveBursts, syncItems],
  )

  const handlePinItem = useCallback(
    (id: string) => {
      foleyAudio.play('pin_tuck')
      const next = new Set(pinnedIdsRef.current)
      next.add(id)
      pinnedIdsRef.current = next
      setPinnedIds(next)
      let nextFs = fullscreenIdRef.current
      if (nextFs === id) {
        nextFs = null
        fullscreenIdRef.current = null
        setFullscreenId(null)
      }
      syncItems(undefined, undefined, undefined, next.size, nextFs)
    },
    [syncItems],
  )

  const handleUnpinItem = useCallback(
    (id: string) => {
      foleyAudio.play('pin_unpin')
      const next = new Set(pinnedIdsRef.current)
      next.delete(id)
      pinnedIdsRef.current = next
      setPinnedIds(next)
      storeRef.current.bringToFront(id)
      syncItems(undefined, undefined, undefined, next.size)
    },
    [syncItems],
  )

  const handleToggleFullscreen = useCallback(
    (id: string) => {
      foleyAudio.play('slide')
      const nextFs = fullscreenIdRef.current === id ? null : id
      fullscreenIdRef.current = nextFs
      setFullscreenId(nextFs)
      if (nextFs) storeRef.current.bringToFront(id)
      syncItems(undefined, undefined, undefined, undefined, nextFs)
    },
    [syncItems],
  )

  const handleDownloadItem = useCallback(
    (_id: string, dataUrlOrSvg?: string | SVGSVGElement | null) => {
      foleyAudio.play('copy_tick')
      showToast('Saved PNG')
      if (isJsdom || typeof document === 'undefined') return
      const triggerHref = (href: string) => {
        const a = document.createElement('a')
        a.href = href
        a.download = `Sunday-drawing-${Date.now()}.png`
        document.body.appendChild(a)
        a.click()
        document.body.removeChild(a)
      }
      if (typeof dataUrlOrSvg === 'string' && dataUrlOrSvg.startsWith('data:image/')) {
        triggerHref(dataUrlOrSvg)
        return
      }
      if (dataUrlOrSvg && typeof dataUrlOrSvg !== 'string' && typeof XMLSerializer !== 'undefined') {
        try {
          const xml = new XMLSerializer().serializeToString(dataUrlOrSvg)
          const blob = new Blob([xml], { type: 'image/svg+xml;charset=utf-8' })
          const url = URL.createObjectURL(blob)
          const img = new Image()
          img.onload = () => {
            const c = document.createElement('canvas')
            c.width = img.width || 920
            c.height = img.height || 760
            const ctx = c.getContext('2d')
            if (ctx) {
              ctx.fillStyle = '#EFF2F6'
              ctx.fillRect(0, 0, c.width, c.height)
              ctx.drawImage(img, 0, 0)
              try {
                triggerHref(c.toDataURL('image/png'))
              } catch {
                // ignore
              }
            }
            URL.revokeObjectURL(url)
          }
          img.src = url
        } catch {
          // ignore serialization errors
        }
      }
    },
    [isJsdom, showToast],
  )

  const handleClearAll = useCallback(() => {
    foleyAudio.play('page_clear')
    commitReleasedOp({ op: 'clear' })
    syncItems('', false, 0, 0, null)
    window.dispatchEvent(new CustomEvent('sunday:canvas-cleared'))
    if (isTauriEnvironment() && typeof emit === 'function') {
      void emit('sunday:canvas-cleared').catch(() => {})
    }
  }, [commitReleasedOp, syncItems])

  const handleMoveOffset = useCallback(
    (id: string, dx: number, dy: number) => {
      const sx = vpScaleRef.current.x || 1
      const sy = vpScaleRef.current.y || 1
      storeRef.current.applyOp({ op: 'move', id, dx: dx / sx, dy: dy / sy })
      syncItems()
    },
    [syncItems],
  )

  const handleFocusItem = useCallback(
    (id: string) => {
      storeRef.current.bringToFront(id)
      syncItems()
    },
    [syncItems],
  )

  const handleTriggerFollowup = useCallback(
    (prompt: string) => {
      if (followupTimerRef.current) {
        window.clearTimeout(followupTimerRef.current)
        followupTimerRef.current = null
      }
      followupsRef.current = []
      followupsVisibleRef.current = false
      setFollowups([])
      setFollowupsVisible(false)
      syncItems(undefined, false, 0)
      window.dispatchEvent(new CustomEvent('sunday:followup-prompt', { detail: { prompt } }))
      if (isTauriEnvironment() && typeof emit === 'function') {
        void emit('sunday:followup-prompt', { prompt }).catch(() => {})
      }
    },
    [syncItems],
  )

  const handleDismissFollowups = useCallback(() => {
    if (followupTimerRef.current) {
      window.clearTimeout(followupTimerRef.current)
      followupTimerRef.current = null
    }
    followupsRef.current = []
    followupsVisibleRef.current = false
    setFollowups([])
    setFollowupsVisible(false)
    syncItems(undefined, false, 0)
  }, [syncItems])

  const vectorItems = useMemo(
    () =>
      items.filter(
        (it) =>
          ![
            'board',
            'sticky',
            'paper',
            'receipt',
            'clipping',
            'reference_card',
            'figure3d',
            'target',
            'graph',
            'timeline',
            'action_button',
            'scroll_cue',
          ].includes(it.op.op),
      ),
    [items],
  )
  const scrollCues = useMemo(() => items.filter((it) => it.op.op === 'scroll_cue'), [items])
  const boardItems = useMemo(
    () => items.filter((it) => !pinnedIds.has(it.id) && ['board', 'paper', 'graph', 'timeline'].includes(it.op.op)),
    [items, pinnedIds],
  )
  const cardItems = useMemo(
    () => items.filter((it) => !pinnedIds.has(it.id) && ['sticky', 'receipt', 'clipping'].includes(it.op.op)),
    [items, pinnedIds],
  )
  const referenceCards = useMemo(
    () => items.filter((it) => !pinnedIds.has(it.id) && it.op.op === 'reference_card'),
    [items, pinnedIds],
  )
  const figureItems = useMemo(
    () => items.filter((it) => !pinnedIds.has(it.id) && it.op.op === 'figure3d'),
    [items, pinnedIds],
  )
  const targetItems = useMemo(() => items.filter((it) => it.op.op === 'target'), [items])
  const actionButtons = useMemo(() => items.filter((it) => it.op.op === 'action_button'), [items])
  const pinnedItems = useMemo(() => items.filter((it) => pinnedIds.has(it.id)), [items, pinnedIds])

  const dissolveLayer =
    dissolveBursts.length > 0 ? (
      <svg className="absolute inset-0 w-full h-full pointer-events-none">
        <style>{`
          @keyframes sundaySparkleBurst {
            0% { opacity: 0.95; transform: translate(0px, 0px) scale(1); }
            100% { opacity: 0; transform: translate(var(--tx), var(--ty)) scale(0.15); }
          }
        `}</style>
        {dissolveBursts.map((burst) => (
          <g key={burst.id} transform={`translate(${burst.cx}, ${burst.cy})`}>
            {SPARKLE_OFFSETS.map(([sx, sy, sr], idx) => (
              <circle
                key={idx}
                cx={0}
                cy={0}
                r={sr}
                fill={burst.color}
                style={
                  {
                    '--tx': `${sx}px`,
                    '--ty': `${sy}px`,
                    animation: 'sundaySparkleBurst 320ms cubic-bezier(0.22, 1, 0.36, 1) forwards',
                  } as React.CSSProperties
                }
              />
            ))}
          </g>
        ))}
      </svg>
    ) : null

  const stageStyle: React.CSSProperties = {
    position: 'absolute',
    left: 0,
    top: 0,
    width: 1920,
    height: 1080,
    transform: vpScaleX !== 1 || vpScaleY !== 1 ? `scale(${vpScaleX}, ${vpScaleY})` : undefined,
    transformOrigin: '0 0',
    pointerEvents: 'none',
  }

  if (
    items.length === 0 &&
    !activePenTip &&
    !subtitleText &&
    !liveIntent &&
    !takebackFlash &&
    !(followupsVisible && followups.length > 0)
  ) {
    return (
      <div data-testid="canvas-idle-empty" className="relative w-screen h-screen bg-transparent pointer-events-none">
        {dissolveLayer && <div style={stageStyle}>{dissolveLayer}</div>}
      </div>
    )
  }

  return (
    <div data-testid="canvas-active-overlay" className="relative w-screen h-screen overflow-hidden bg-transparent pointer-events-none select-none">
      <style>{`
        @keyframes sundayStrokeReveal {
          from { stroke-dashoffset: 1; }
          to { stroke-dashoffset: 0; }
        }
        @keyframes clickyStrokeDraw {
          from { stroke-dashoffset: 1; }
          to { stroke-dashoffset: 0; }
        }
        @keyframes clickyElemFadeIn {
          from { opacity: 0; transform: translateY(3px); }
          to { opacity: 1; transform: translateY(0); }
        }
        @keyframes sundayScrollBob {
          0%, 100% { transform: translateY(0); }
          50% { transform: translateY(4px); }
        }
        @keyframes sundaySubtitleIn {
          from { opacity: 0; transform: translate(-50%, 6px); }
          to { opacity: 1; transform: translate(-50%, 0); }
        }
        @keyframes sundayPolaroidEnter {
          from { opacity: 0; transform: translateY(-16px) scale(0.92) rotate(-5deg); }
          to { opacity: 1; transform: translateY(0) scale(1) rotate(-2deg); }
        }
        @keyframes sundayHighlightWipe {
          from { transform: scaleX(0); opacity: 0.25; }
          to { transform: scaleX(1); opacity: 1; }
        }
      `}</style>

      <div data-testid="canvas-design-stage" style={stageStyle}>
      {/* Direct Screen 2D Vector Overlay Layer */}
      <svg className="absolute inset-0 w-full h-full pointer-events-none">

        {vectorItems.map((it) => {
          const color = resolveTone(it.op.tone || it.op.color, '#3380FF')
          const tx = it.dx
          const ty = it.dy
          const x = it.op.x ?? 100
          const y = it.op.y ?? 100
          const w = (it.op.w ?? 120) * it.scale
          const h = (it.op.h ?? 48) * it.scale
          const strokeAnim = {
            strokeDasharray: '1',
            strokeDashoffset: '1',
            animation: 'sundayStrokeReveal 620ms cubic-bezier(0.22, 1, 0.36, 1) forwards',
          }
          const vecNode = (() => {

          if (it.op.op === 'ring') {
            const bw = w + 8
            const bh = h + 8
            const isRound =
              it.op.shape !== 'rect' &&
              Math.max(bw, bh) <= 240 &&
              Math.max(bw, bh) <= Math.min(bw, bh) * 3.6
            const pts = isRound
              ? wobblyEllipsePoints(x + w / 2, y + h / 2, bw / 2, bh / 2, it.id, true)
              : handBowSegments(roundRectPoints(x - 4, y - 4, bw, bh, smartRingRadius(bw, bh)), true, it.id, 0.85, 'pen')
            const pw = it.op.label ? Math.max(76, it.op.label.length * 7.5 + 24) : 0
            return (
              <g key={it.id} transform={`translate(${tx}, ${ty})`}>
                <AnimatedPenStroke
                  d={pointsToSvgPath(pts)}
                  stroke={color}
                  strokeWidth={3.2}
                  durationMs={580}
                  penColor={color}
                />
                {it.op.label && <CanvasLabelBadgeSvg x={x} y={Math.max(28, y - 32)} w={pw} h={24} label={it.op.label} />}
              </g>
            )
          }

          if (it.op.op === 'frame' || it.op.op === 'spotlight') {
            const pts = handBowSegments(roundRectPoints(x, y, w, h, 8), true, it.id, 0.6, 'pen')
            const pathD = pointsToSvgPath(pts)
            const pw = it.op.label ? Math.max(76, it.op.label.length * 7.5 + 24) : 0
            return (
              <g key={it.id} data-testid={`canvas-frame-${it.id}`} transform={`translate(${tx}, ${ty})`}>
                <path
                  d={pathD}
                  fill={it.op.op === 'spotlight' ? 'rgba(43, 127, 255, 0.14)' : 'rgba(43, 127, 255, 0.11)'}
                  stroke="none"
                  style={{ opacity: 0, animation: 'clickyElemFadeIn 380ms cubic-bezier(0.22, 1, 0.36, 1) forwards' }}
                />
                <AnimatedPenStroke
                  d={pathD}
                  stroke={color}
                  strokeWidth={2.8}
                  strokeDasharray={it.op.dashed ? '8 5' : undefined}
                  durationMs={560}
                  penColor={color}
                />
                {it.op.label && <CanvasLabelBadgeSvg x={x} y={Math.max(26, y - 30)} w={pw} h={24} label={it.op.label} />}
              </g>
            )
          }

          if (it.op.op === 'arrow' || it.op.op === 'line' || it.op.op === 'curve' || it.op.op === 'underline') {
            const pts =
              it.op.pts && it.op.pts.length >= 2
                ? it.op.pts
                : it.op.from && it.op.to
                  ? [it.op.from, it.op.to]
                  : ([[x, y], [x + w, y + (it.op.op === 'underline' ? 0 : h)]] as Point2D[])
            const bowed = handBowSegments(pts, false, it.id, it.op.op === 'underline' ? 0.55 : 0.9, 'pen')
            const last = bowed[bowed.length - 1]
            const prev = bowed[Math.max(0, bowed.length - 2)]
            const lineColor = it.op.op === 'underline' ? resolveTone(it.op.tone || it.op.color, '#2B7FFF') : color
            return (
              <g key={it.id} transform={`translate(${tx}, ${ty})`}>
                <AnimatedPenStroke
                  d={pointsToSvgPath(bowed)}
                  stroke={lineColor}
                  strokeWidth={3.2}
                  durationMs={520}
                  penColor={lineColor}
                />
                {it.op.op === 'arrow' && (
                  <path
                    d={openVHeadPath(prev, last, 13)}
                    fill="none"
                    stroke={lineColor}
                    strokeWidth={3.4}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                )}
              </g>
            )
          }

          if (it.op.op === 'num') {
            const lbl = String(it.op.step ?? it.op.label ?? '1')
            return (
              <g key={it.id} transform={`translate(${x + tx}, ${y + ty})`}>
                <CanvasLabelBadgeSvg x={0} y={0} w={26} h={26} label={lbl} />
              </g>
            )
          }

          if (it.op.op === 'highlight') {
            const hx = it.op.x ?? it.op.from?.[0] ?? 100
            const hy = it.op.y ?? (it.op.from ? it.op.from[1] - 18 : 100)
            const hw =
              (it.op.w ?? (it.op.from && it.op.to ? Math.max(80, Math.abs(it.op.to[0] - it.op.from[0])) : 220)) *
              it.scale
            const hh = (it.op.h ?? 28) * it.scale
            const markerColor = resolveHighlightColor(it.op.tone || it.op.color)
            const pw = it.op.label ? Math.max(76, it.op.label.length * 7.5 + 24) : 0
            return (
              <g key={it.id} data-testid={`canvas-highlight-${it.id}`} transform={`translate(${tx}, ${ty})`}>
                <g
                  style={{
                    transformOrigin: `${hx}px ${hy}px`,
                    animation: 'sundayHighlightWipe 580ms cubic-bezier(0.22, 1, 0.36, 1) forwards',
                  }}
                >
                  <rect x={hx} y={hy} width={hw} height={hh} rx={5} fill={markerColor} fillOpacity={0.26} />
                  <rect x={hx} y={hy + 2} width={3.5} height={Math.max(8, hh - 4)} rx={1.5} fill={markerColor} />
                  <line
                    x1={hx}
                    y1={hy + hh}
                    x2={hx + hw}
                    y2={hy + hh}
                    stroke={markerColor}
                    strokeWidth={2.4}
                    strokeLinecap="round"
                  />
                </g>
                {it.op.label && <CanvasLabelBadgeSvg x={hx} y={Math.max(26, hy - 30)} w={pw} h={24} label={it.op.label} />}
              </g>
            )
          }

          if (it.op.op === 'check' || it.op.op === 'cross') {
            const s = Math.max(18, Math.min(44, Math.min(w, h) || 26))
            const isCheck = it.op.op === 'check'
            const strokeCol = resolveTone(it.op.tone || it.op.color, isCheck ? '#1D9A6C' : '#E5484D')
            const pw = it.op.label ? Math.max(76, it.op.label.length * 7.5 + 24) : 0
            return (
              <g key={it.id} transform={`translate(${tx}, ${ty})`}>
                {isCheck ? (
                  <path
                    d={`M${x},${y + s * 0.52} L${x + s * 0.38},${y + s * 0.9} L${x + s},${y + s * 0.14}`}
                    fill="none"
                    stroke={strokeCol}
                    strokeWidth={3.6}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    pathLength={1}
                    style={strokeAnim}
                  />
                ) : (
                  <g>
                    <path
                      d={`M${x},${y} L${x + s},${y + s}`}
                      fill="none"
                      stroke={strokeCol}
                      strokeWidth={3.6}
                      strokeLinecap="round"
                      pathLength={1}
                      style={strokeAnim}
                    />
                    <path
                      d={`M${x + s},${y} L${x},${y + s}`}
                      fill="none"
                      stroke={strokeCol}
                      strokeWidth={3.6}
                      strokeLinecap="round"
                      pathLength={1}
                      style={strokeAnim}
                    />
                  </g>
                )}
                {it.op.label && <CanvasLabelBadgeSvg x={x + s + 10} y={y} w={pw} h={24} label={it.op.label} />}
              </g>
            )
          }

          if (it.op.op === 'label') {
            const txt = it.op.label || it.op.text || ''
            const pw = Math.max(70, txt.length * 7.6 + 24)
            return (
              <g key={it.id} transform={`translate(${x + tx}, ${y + ty})`}>
                <CanvasLabelBadgeSvg x={0} y={0} w={pw} h={25} label={txt} />
              </g>
            )
          }

          return null
          })()
          if (!vecNode) return null
          return (
            <g
              key={it.id}
              data-erasing={it.erasing ? 'true' : undefined}
              style={{
                opacity: it.erasing ? 0 : 1,
                transition: 'opacity 380ms cubic-bezier(0.22, 1, 0.36, 1)',
              }}
            >
              {vecNode}
            </g>
          )
        })}

        {/* Minimal active pen-tip ONLY while strokes are actively drawing */}
        {activePenTip && (
          <g>
            <circle data-testid="active-pen-tip" cx={activePenTip[0]} cy={activePenTip[1]} r={5} fill="#3380FF" stroke="#FFFFFF" strokeWidth={1.5} />
          </g>
        )}
      </svg>

      {dissolveLayer}

      {/* Fullscreen Showcase Dim Backdrop */}
      {fullscreenId && (
        <div
          data-testid="canvas-fullscreen-backdrop"
          onClick={() => handleToggleFullscreen(fullscreenId)}
          className="fixed inset-0 z-[9990] pointer-events-auto bg-black/70 transition-opacity duration-200"
        />
      )}

      {/* Guided Target Rings */}
      {targetItems.map((it) => {
        const x = (it.op.x ?? 200) + it.dx
        const y = (it.op.y ?? 200) + it.dy
        const w = it.op.w ?? 100
        const h = it.op.h ?? 44
        return (
          <div
            key={it.id}
            data-testid={`guided-target-${it.id}`}
            style={{ left: x - 6, top: y - 6, width: w + 12, height: h + 12 }}
            className="absolute pointer-events-auto rounded-[8px] border-2 border-[#3380FF] bg-[#A2C7FF]/25"
          >
            <div
              style={{
                background: 'linear-gradient(180deg, #EDF4FF 0%, #A2C7FF 58%, #A2D2F7 100%)',
                borderColor: '#221898',
              }}
              className="absolute -top-8 left-0 flex items-center gap-1.5 px-2.5 py-0.5 rounded-full border text-[#15171C] text-xs font-semibold shadow-md whitespace-nowrap"
            >
              {it.op.step && <span>{it.op.step}.</span>}
              <span>{it.op.label || 'Click here'}</span>
              <button
                type="button"
                onClick={() => handleCloseItem(it.id)}
                className="ml-1 text-[#15171C]/70 hover:text-[#15171C]"
              >
                ×
              </button>
            </div>
          </div>
        )
      })}

      {/* Clicky Sketchbook Whiteboard Cards (board, paper, graph, timeline) */}
      {boardItems.map((it) => {
        const isFs = fullscreenId === it.id
        const [rawX, rawY, rawW, rawH] = getCanvasItemRect(it)
        const bx = isFs ? 400 : rawX
        const by = isFs ? 150 : rawY
        const bw = isFs ? 1120 : rawW
        const bh = isFs ? 760 : rawH
        return (
          <ClickyWhiteboardCard
            key={it.id}
            id={it.id}
            x={bx}
            y={by}
            width={bw}
            height={bh}
            zIndex={isFs ? 9999 : it.zIndex}
            isFullscreen={isFs}
            erasing={it.erasing}
            app={it.op.app || (it.op.op === 'graph' ? 'graph' : it.op.op === 'timeline' ? 'timeline' : undefined)}
            headline={it.op.headline}
            title={it.op.title || it.op.label}
            text={it.op.text}
            items={it.op.items}
            elements={buildDiagramElementsForOp(it.op)}
            onClose={handleCloseItem}
            onPin={handlePinItem}
            onToggleFullscreen={handleToggleFullscreen}
            onDownload={handleDownloadItem}
            onMoveOffset={handleMoveOffset}
            onFocus={handleFocusItem}
          />
        )
      })}

      {/* Clicky Polaroid Reference Cards with Masking Tape & Optional Wikipedia Photo */}
      {referenceCards.map((it) => (
        <PolaroidReferenceCard
          key={it.id}
          item={it}
          hideWhenNoPhoto={figureItems.length > 0}
          onClose={handleCloseItem}
          onMoveOffset={handleMoveOffset}
          onFocus={handleFocusItem}
        />
      ))}

      {/* Compact Sticky / Receipt / Clipping Notes */}
      {cardItems.map((it) => {
        const [cx, cy, cw] = getCanvasItemRect(it)
        const bg = PAPER_TONES[it.op.tone || 'butter'] || PAPER_TONES.white
        return (
          <div
            key={it.id}
            data-testid={`canvas-card-${it.id}`}
            style={{
              left: cx,
              top: cy,
              width: cw,
              zIndex: it.zIndex,
              backgroundColor: bg,
              fontFamily: CLICKY_HAND_FONT,
              opacity: it.erasing ? 0 : 1,
              pointerEvents: it.erasing ? 'none' : undefined,
              transform: it.erasing ? 'translateY(-10px) scale(0.96)' : undefined,
              transition: 'opacity 420ms cubic-bezier(0.22, 1, 0.36, 1), transform 420ms cubic-bezier(0.22, 1, 0.36, 1)',
            }}
            onPointerDownCapture={() => handleFocusItem(it.id)}
            className="absolute pointer-events-auto rounded-[10px] border-2 border-[#5B6572] shadow-[0_14px_32px_rgba(15,23,42,0.22)] p-3 text-[#262A32]"
          >
            <div className="flex items-center justify-between mb-1">
              <span className="text-xs font-bold text-[#5B6572]">{it.op.title || it.op.op}</span>
              <button
                type="button"
                onClick={() => handleCloseItem(it.id)}
                className="text-xs px-1.5 rounded hover:bg-black/10 text-[#5B6572]"
              >
                ×
              </button>
            </div>
            {it.op.text && <p className="text-sm leading-snug font-medium">{it.op.text}</p>}
            {it.op.items && it.op.items.length > 0 && (
              <ul className="mt-1.5 space-y-1 text-xs">
                {it.op.items.map((row, idx) => (
                  <li key={idx}>• {row}</li>
                ))}
              </ul>
            )}
          </div>
        )
      })}

      {/* Free-Floating Transparent Studio 3D Models OR Whiteboard-Framed Studio 3D Stages */}
      {figureItems.map((it) => {
        const isFs = fullscreenId === it.id
        const [rawX, rawY, rawW, rawH] = getCanvasItemRect(it)
        const fx = isFs ? 400 : rawX
        const fy = isFs ? 150 : rawY
        const fw = isFs ? 1120 : rawW
        const fh = isFs ? 760 : rawH
        return (
          <Stage3DOverlay
            key={it.id}
            id={it.id}
            x={fx}
            y={fy}
            width={fw}
            height={fh}
            zIndex={isFs ? 9999 : it.zIndex}
            isFullscreen={isFs}
            erasing={it.erasing}
            framed={it.op.framed}
            releasedMaxLine={maxReleasedLine}
            app={it.op.app}
            headline={it.op.headline}
            title={it.op.title || it.op.label}
            code={it.op.code}
            parts={((it.op.parts || it.op.elements || (it.op as unknown as Record<string, unknown>).shapes || (it.op as unknown as Record<string, unknown>).components || EMPTY_FIGURE_PARTS) as unknown as FigurePartSpec[])}
            callouts={(it.op.callouts || EMPTY_STAGE_CALLOUTS) as unknown as Stage3DCallout[]}
            stageMode={it.op.stage_mode}
            stages={it.op.stages}
            assembleLine={it.op.assemble_line}
            onClose={handleCloseItem}
            onPin={handlePinItem}
            onToggleFullscreen={handleToggleFullscreen}
            onDownload={handleDownloadItem}
            onAskPart={(partName) => handleTriggerFollowup(`Tell me more about the ${partName}`)}
            onMoveOffset={handleMoveOffset}
            onFocus={handleFocusItem}
          />
        )
      })}

      {/* Floating Scroll-Next Cue Pills */}
      {scrollCues.map((it) => {
        const sx = (it.op.x ?? 1320) + it.dx
        const sy = (it.op.y ?? 860) + it.dy
        const label = it.op.label || it.op.text || 'Scroll to next topic'
        return (
          <div
            key={it.id}
            data-testid={`canvas-scroll-cue-${it.id}`}
            style={{
              left: sx,
              top: sy,
              zIndex: it.zIndex,
              opacity: it.erasing ? 0 : 1,
              transition: 'opacity 360ms cubic-bezier(0.22, 1, 0.36, 1)',
            }}
            className="absolute pointer-events-none flex items-center gap-2 px-3.5 py-1.5 rounded-full border border-online/45 bg-card text-foreground text-[12.5px] font-medium shadow-lg whitespace-nowrap"
          >
            <span>{label}</span>
            <span className="text-[14px] leading-none font-bold text-online">↓</span>
          </div>
        )
      })}

      {/* Floating Glass Action Buttons (copy / open / ask) */}
      {actionButtons.map((it) => {
        const ax = (it.op.x ?? 840) + it.dx
        const ay = (it.op.y ?? 760) + it.dy
        const kind = String(it.op.kind || 'ask').toLowerCase()
        const label = it.op.label || it.op.title || 'Action'
        const val = it.op.value || it.op.text || label
        return (
          <button
            key={it.id}
            type="button"
            data-testid={`action-btn-${it.id}`}
            style={{ left: ax, top: ay, zIndex: it.zIndex }}
            onClick={() => {
              if (kind === 'copy') {
                foleyAudio.play('copy_tick')
                try {
                  void navigator.clipboard?.writeText(val)
                } catch {
                  // ignore
                }
                showToast('Copied')
              } else if (kind === 'open' && /^https?:\/\//i.test(val)) {
                foleyAudio.play('gel_pop')
                window.open(val, '_blank', 'noopener,noreferrer')
              } else {
                foleyAudio.play('gel_pop')
                handleTriggerFollowup(val)
              }
            }}
            className="absolute pointer-events-auto px-3.5 py-1.5 rounded-full bg-card hover:bg-secondary border border-border text-foreground text-[12.5px] font-medium shadow-lg transition-colors duration-150"
          >
            {label}
          </button>
        )
      })}
      </div>

      {/* Pinned Edge Dock (tucked right-edge tabs, expand on hover, click to restore) */}
      {pinnedItems.length > 0 && (
        <div
          data-testid="pinned-edge-dock"
          className="fixed right-3 top-1/2 -translate-y-1/2 z-50 pointer-events-auto flex flex-col items-end gap-2"
        >
          {pinnedItems.map((it) => {
            const label = it.op.headline || it.op.title || it.op.label || it.op.op
            return (
              <button
                key={it.id}
                type="button"
                data-testid={`pinned-tab-${it.id}`}
                onClick={() => handleUnpinItem(it.id)}
                className="group flex items-center gap-2 px-3 py-2 rounded-l-xl rounded-r-md bg-card hover:bg-secondary border border-border text-foreground text-[12px] font-medium shadow-lg transition-all duration-150 max-w-[160px] hover:max-w-[220px]"
              >
                <Pin size={12} strokeWidth={1.5} className="text-muted-foreground shrink-0" />
                <span className="truncate">{label}</span>
              </button>
            )
          })}
        </div>
      )}

      {/* Subtle Top-Right Clear All Pill */}
      {(items.length > 0 || pinnedItems.length > 0) && (
        <button
          type="button"
          data-testid="canvas-clear-btn"
          onClick={handleClearAll}
          className="fixed top-4 right-4 z-50 pointer-events-auto px-3 py-1 rounded-full bg-card hover:bg-secondary border border-border text-foreground text-[11.5px] font-medium shadow-md transition-colors duration-150"
        >
          × Clear
        </button>
      )}

      {/* Ephemeral Toast Notification (Saved PNG / Copied) */}
      {toastText && (
        <div
          data-testid="canvas-toast"
          className="fixed top-14 right-4 z-[10000] pointer-events-none px-3.5 py-1.5 rounded-full bg-card border border-border text-foreground text-[12px] font-medium shadow-lg"
        >
          {toastText}
        </div>
      )}

      {/* Post-Turn Clickable Follow-Up Chips under the Top Notch */}
      {followupsVisible && followups.length > 0 && (
        <div
          data-testid="canvas-followup-chips"
          style={{ animation: 'sundaySubtitleIn 220ms cubic-bezier(0.22, 1, 0.36, 1) forwards' }}
          className="fixed top-[42px] left-1/2 -translate-x-1/2 z-50 pointer-events-auto flex items-center gap-2 max-w-[920px] px-2"
        >
          <span className="px-2.5 py-1 rounded-full bg-card border border-border text-muted-foreground text-[11px] font-medium">
            Done
          </span>
          {followups.map((q, idx) => (
            <button
              key={idx}
              type="button"
              onClick={() => handleTriggerFollowup(q)}
              className="px-3 py-1 rounded-full bg-card hover:bg-secondary border border-border text-foreground text-[11.5px] font-medium shadow-md transition-colors duration-150 whitespace-nowrap"
            >
              ↗ {q}
            </button>
          ))}
          <button
            type="button"
            aria-label="Dismiss follow-ups"
            onClick={handleDismissFollowups}
            className="w-6 h-6 rounded-full bg-card hover:bg-secondary border border-border text-muted-foreground hover:text-foreground text-[12px] flex items-center justify-center"
          >
            ×
          </button>
        </div>
      )}

      {/* Bottom-Center Clicky Live Subtitle Pill */}
      {subtitleText && (
        <div
          data-testid="canvas-subtitle-bar"
          style={{ animation: 'sundaySubtitleIn 180ms cubic-bezier(0.22, 1, 0.36, 1) forwards' }}
          className="fixed bottom-8 left-1/2 -translate-x-1/2 z-50 pointer-events-none max-w-[720px] px-5 py-2.5 rounded-[14px] bg-[#101215]/88 border border-white/10 shadow-[0_12px_36px_rgba(0,0,0,0.45)] text-[#F5F7FA] text-[13.5px] font-medium leading-snug text-center"
        >
          {subtitleText}
        </div>
      )}

      {/* Skydive-style Transient Live Cursor Intent Reticle */}
      {liveIntent && (
        <div
          data-testid="canvas-live-intent"
          style={{
            left: liveIntent.x * vpScaleX,
            top: liveIntent.y * vpScaleY,
            width: liveIntent.w * vpScaleX,
            height: liveIntent.h * vpScaleY,
          }}
          className="fixed z-[9990] pointer-events-none rounded-[10px] border-2 border-[#38BDF8] shadow-[0_0_0_4px_rgba(56,189,248,0.22)] animate-pulse"
        >
          <div className="absolute -top-7 left-0 flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-[#101215]/90 border border-[#38BDF8]/50 text-[#F5F7FA] text-[11px] font-medium whitespace-nowrap shadow-md">
            <span className="uppercase tracking-wider text-[9px] font-semibold text-[#38BDF8]">
              {liveIntent.tier}
            </span>
            <span>{liveIntent.label}</span>
          </div>
        </div>
      )}

      {/* Instant User Take-Back Flash */}
      {takebackFlash && (
        <div
          data-testid="canvas-takeback-flash"
          className="fixed top-14 left-1/2 -translate-x-1/2 z-[9995] pointer-events-none px-4 py-1.5 rounded-full bg-[#1A1315]/92 border border-[#F59E0B]/60 text-[#FEF3C7] text-[12px] font-medium shadow-lg"
        >
          Control returned to you ({takebackFlash.reason})
        </div>
      )}
    </div>
  )
}
