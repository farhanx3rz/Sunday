/**
 * Clean-room 2D hand-drawn geometry engine, stateful CanvasStore, and speech pacer
 * for Sunday's click-through visual teaching overlay.
 */

export type Point2D = [number, number]
export type Rect2D = [number, number, number, number]

export const DRAW_TONES: Record<string, string> = {
  ink: '#262A32',
  charcoal: '#262A32',
  slate: '#5B6572',
  white: '#FFFFFF',
  grey: '#7E838D',
  butter: '#FEF7D6',
  gold: '#D97706',
  amber: '#D97706',
  sun: '#FFB930',
  orange: '#FF9A3C',
  peach: '#FDE8D7',
  coral: '#E5484D',
  red: '#E5484D',
  pink: '#F59AB5',
  lilac: '#A897F5',
  purple: '#7C3AED',
  violet: '#6E5BD8',
  sky: '#2B7FFF',
  cobalt: '#2B7FFF',
  blue: '#2B7FFF',
  mint: '#1D9A6C',
  green: '#1D9A6C',
  leaf: '#3E9E5C',
  cream: '#FFF3D6',
  crimson: '#B91C1C',
  scarlet: '#C92A2A',
  maroon: '#7F1D1D',
  silver: '#CBD5E1',
  gunmetal: '#374151',
  navy: '#1E3A8A',
  cyan: '#38BDF8',
  black: '#181B20',
  skin: '#E0AC8B',
  ivory: '#F5F2EB',
}

export const PAPER_TONES: Record<string, string> = {
  butter: '#FFE27A',
  mint: '#BFEFCF',
  peach: '#FFD0BC',
  lilac: '#D9D1FB',
  sky: '#CFE6FF',
  white: '#FAF5EA',
  news: '#F3EEE4',
}

export function resolveTone(tone?: string, fallback = DRAW_TONES.sky): string {
  if (!tone) return fallback
  return DRAW_TONES[tone.toLowerCase()] || tone
}

export function createSeededRng(seedStr: string): () => number {
  let s = 2166136261 >>> 0
  for (let i = 0; i < seedStr.length; i++) {
    s ^= seedStr.charCodeAt(i)
    s = Math.imul(s, 16777619) >>> 0
  }
  return () => {
    s = (Math.imul(1664525, s) + 1013904223) >>> 0
    return s / 4294967296
  }
}

function ptDist(a: Point2D, b: Point2D): number {
  return Math.hypot(b[0] - a[0], b[1] - a[1])
}

export function catmullRom(pts: Point2D[], closed = false, seg = 8): Point2D[] {
  if (pts.length < 2) return pts.slice()
  if (pts.length === 2 && !closed) return pts.slice()
  const P = closed ? [pts[pts.length - 1], ...pts, pts[0], pts[1]] : [pts[0], ...pts, pts[pts.length - 1]]
  const out: Point2D[] = []
  for (let i = 1; i < P.length - 2; i++) {
    const [p0, p1, p2, p3] = [P[i - 1], P[i], P[i + 1], P[i + 2]]
    const n = Math.max(2, Math.min(seg * 3, Math.ceil(ptDist(p1, p2) / 5)))
    for (let s = 0; s < n; s++) {
      const t = s / n
      const t2 = t * t
      const t3 = t2 * t
      const x =
        0.5 *
        (2 * p1[0] +
          (-p0[0] + p2[0]) * t +
          (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 +
          (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
      const y =
        0.5 *
        (2 * p1[1] +
          (-p0[1] + p2[1]) * t +
          (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 +
          (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
      out.push([x, y])
    }
  }
  out.push(closed ? pts[0] : pts[pts.length - 1])
  return out
}

export function handBowSegments(
  pts: Point2D[],
  closed: boolean,
  seed: string,
  amount = 1,
  style: 'paper' | 'pen' = 'paper',
): Point2D[] {
  if (pts.length < 2) return pts.slice()
  const r = createSeededRng(seed)
  const src = closed ? [...pts, pts[0]] : pts
  const out: Point2D[] = [src[0]]
  for (let i = 1; i < src.length; i++) {
    const a = src[i - 1]
    const b = src[i]
    const L = ptDist(a, b)
    const n = Math.max(2, Math.ceil(L / 8))
    const penBow = L < 24 ? L * 0.03 : Math.min(Math.max(L * 0.03, 2), 7)
    const bow =
      style === 'pen'
        ? (r() < 0.5 ? -1 : 1) * penBow * (0.6 + 0.4 * r()) * amount
        : (r() - 0.5) * Math.min(3.6, L * 0.03) * amount
    const nx = -(b[1] - a[1]) / (L || 1)
    const ny = (b[0] - a[0]) / (L || 1)
    for (let s = 1; s <= n; s++) {
      const t = s / n
      const k = Math.sin(Math.PI * t) * bow
      out.push([a[0] + (b[0] - a[0]) * t + nx * k, a[1] + (b[1] - a[1]) * t + ny * k])
    }
  }
  return out
}

export function taperedStrokePolygonPath(pts: Point2D[], size = 2.6, taper = 1): string {
  const n = pts.length
  if (n < 2) return ''
  const dists = [0]
  for (let i = 1; i < n; i++) {
    dists.push(dists[i - 1] + ptDist(pts[i - 1], pts[i]))
  }
  const total = dists[n - 1] || 1
  const ramp = Math.min(total * 0.28, size * 4.8) * Math.max(0.001, taper)
  const left: Point2D[] = []
  const right: Point2D[] = []
  for (let i = 0; i < n; i++) {
    const a = pts[Math.max(0, i - 1)]
    const b = pts[Math.min(n - 1, i + 1)]
    const d = ptDist(a, b) || 1
    const nx = -(b[1] - a[1]) / d
    const ny = (b[0] - a[0]) / d
    const u = dists[i]
    const press = taper === 0 ? 1 : Math.min(1, 0.36 + 0.64 * (Math.min(u, total - u) / ramp))
    const swell = taper === 0 ? 1 : 0.94 + 0.06 * Math.sin(u / 7)
    const w = (size / 2) * press * swell
    left.push([pts[i][0] + nx * w, pts[i][1] + ny * w])
    right.push([pts[i][0] - nx * w, pts[i][1] - ny * w])
  }
  const f = (v: number) => v.toFixed(1)
  return (
    'M' +
    left.map((p) => `${f(p[0])},${f(p[1])}`).join(' L') +
    ' L' +
    right
      .reverse()
      .map((p) => `${f(p[0])},${f(p[1])}`)
      .join(' L') +
    ' Z'
  )
}

export function wobblyEllipsePoints(
  cx: number,
  cy: number,
  rx: number,
  ry: number,
  seed: string,
  overshoot = true,
): Point2D[] {
  const r = createSeededRng(seed)
  const n = Math.max(24, Math.round((rx + ry) / 4))
  const start = r() * Math.PI * 2
  const span = Math.PI * 2 * (overshoot ? 1.06 : 1.0)
  const p1 = r() * 6
  const p2 = r() * 6
  const out: Point2D[] = []
  for (let i = 0; i <= n; i++) {
    const a = start + (span * i) / n
    const k = 1 + (0.018 * Math.sin(a * 2 + p1) + 0.012 * Math.sin(a * 3 + p2)) + (overshoot ? (0.02 * i) / n : 0)
    out.push([cx + Math.cos(a) * rx * k, cy + Math.sin(a) * ry * k])
  }
  return out
}

export function pointsToSvgPath(pts: Point2D[]): string {
  if (!pts.length) return ''
  return pts
    .map((p, idx) => `${idx === 0 ? 'M' : 'L'}${p[0].toFixed(1)},${p[1].toFixed(1)}`)
    .join(' ')
}

export function roundRectPoints(x: number, y: number, w: number, h: number, r = 10): Point2D[] {
  const rad = Math.max(0, Math.min(r, w / 2, h / 2))
  const pts: Point2D[] = []
  const arc = (cx: number, cy: number, a0: number) => {
    for (let k = 0; k <= 5; k++) {
      const a = a0 + (k * Math.PI) / 10
      pts.push([cx + Math.cos(a) * rad, cy + Math.sin(a) * rad])
    }
  }
  arc(x + w - rad, y + rad, -Math.PI / 2)
  arc(x + w - rad, y + h - rad, 0)
  arc(x + rad, y + h - rad, Math.PI / 2)
  arc(x + rad, y + rad, Math.PI)
  return pts
}

export function avoidOverlapPlacement(
  desired: Rect2D,
  occupied: Rect2D[],
  bounds: { width: number; height: number },
): Rect2D {
  const [dx, dy, dw, dh] = desired
  const overlaps = (b: Rect2D) =>
    occupied.some((o) => b[0] < o[0] + o[2] + 6 && b[0] + b[2] + 6 > o[0] && b[1] < o[1] + o[3] + 6 && b[1] + b[3] + 6 > o[1])
  const clampBox = (bx: number, by: number): Rect2D => [
    Math.max(24, Math.min(bx, bounds.width - dw - 24)),
    Math.max(76, Math.min(by, bounds.height - dh - 72)),
    dw,
    dh,
  ]

  const centerX = Math.round((bounds.width - dw) / 2)
  const centerY = Math.round(510 - dh / 2)
  const candidates: Rect2D[] = [
    clampBox(dx, dy),
    clampBox(dx, dy - dh - 14),
    clampBox(dx, dy + dh + 14),
    clampBox(dx + dw + 18, dy),
    clampBox(dx - dw - 18, dy),
  ]
  for (const o of occupied) {
    candidates.push(
      clampBox(o[0] + o[2] + 20, dy),
      clampBox(o[0] - dw - 20, dy),
      clampBox(dx, o[1] + o[3] + 20),
      clampBox(dx, o[1] - dh - 20),
    )
  }
  candidates.push(
    clampBox(centerX, centerY),
    clampBox(centerX, 118),
    clampBox(482, 118),
    clampBox(978, 118),
    clampBox(242, 118),
    clampBox(1218, 118),
    clampBox(centerX, bounds.height - dh - 84),
    clampBox(bounds.width - dw - 32, 118),
    clampBox(32, 118),
    clampBox(bounds.width - dw - 32, bounds.height - dh - 84),
    clampBox(32, bounds.height - dh - 84),
  )
  for (const cand of candidates) {
    if (!overlaps(cand)) return cand
  }

  // Universal 2D grid scan across screen sorted by distance from desired (dx, dy)
  const gridCandidates: Rect2D[] = []
  const maxX = Math.max(24, bounds.width - dw - 24)
  const maxY = Math.max(76, bounds.height - dh - 72)
  for (let gx = 24; gx <= maxX + 1; gx += 140) {
    for (let gy = 76; gy <= maxY + 1; gy += 110) {
      gridCandidates.push(clampBox(Math.min(gx, maxX), Math.min(gy, maxY)))
    }
  }
  gridCandidates.push(clampBox(maxX, maxY))
  gridCandidates.sort((a, b) => Math.hypot(a[0] - dx, a[1] - dy) - Math.hypot(b[0] - dx, b[1] - dy))
  for (const cand of gridCandidates) {
    if (!overlaps(cand)) return cand
  }

  // Fallback: minimum total overlap area across all candidates rather than blind candidates[0]
  const overlapArea = (b: Rect2D): number => {
    let total = 0
    for (const o of occupied) {
      const ix = Math.max(0, Math.min(b[0] + b[2], o[0] + o[2]) - Math.max(b[0], o[0]))
      const iy = Math.max(0, Math.min(b[1] + b[3], o[1] + o[3]) - Math.max(b[1], o[1]))
      total += ix * iy
    }
    return total
  }
  let best = candidates[0]
  let bestArea = overlapArea(best)
  for (const cand of [...candidates, ...gridCandidates]) {
    const area = overlapArea(cand)
    if (area < bestArea) {
      bestArea = area
      best = cand
    }
  }
  return best
}

export function avoidMarginOverlapPlacement(
  desired: Rect2D,
  occupied: Rect2D[],
  bounds: { width: number; height: number },
): Rect2D {
  const [dx, dy, dw, dh] = desired
  const overlaps = (b: Rect2D) =>
    occupied.some((o) => b[0] < o[0] + o[2] + 8 && b[0] + b[2] + 8 > o[0] && b[1] < o[1] + o[3] + 8 && b[1] + b[3] + 8 > o[1])
  const clampBox = (bx: number, by: number): Rect2D => [
    Math.max(20, Math.min(bx, bounds.width - dw - 20)),
    Math.max(88, Math.min(by, bounds.height - dh - 72)),
    dw,
    dh,
  ]
  const desiredBox = clampBox(dx, dy)
  if (!overlaps(desiredBox)) return desiredBox

  const existingLeft = occupied.find((o) => o[0] + o[2] / 2 < bounds.width / 2)
  const existingRight = occupied.find((o) => o[0] + o[2] / 2 >= bounds.width / 2)
  const defaultSafeLeft = Math.max(28, Math.min(340, Math.round(bounds.width * 0.17)))
  const leftX = dx < bounds.width / 2 ? Math.max(24, dx) : existingLeft ? existingLeft[0] : defaultSafeLeft
  const rightX =
    dx >= bounds.width / 2
      ? Math.min(bounds.width - dw - 24, dx)
      : existingRight
        ? existingRight[0]
        : Math.max(28, bounds.width - dw - 28)
  const preferRight = dx >= bounds.width / 2
  const primaryYs = [100, 412, 710]
  const dynamicRightYs = occupied
    .filter((o) => o[0] + o[2] / 2 >= bounds.width / 2)
    .map((o) => o[1] + o[3] + 14)
  const dynamicLeftYs = occupied
    .filter((o) => o[0] + o[2] / 2 < bounds.width / 2)
    .map((o) => o[1] + o[3] + 14)
  const leftSlots = [...primaryYs, ...dynamicLeftYs].map((sy) => clampBox(leftX, sy))
  const rightSlots = [...primaryYs, ...dynamicRightYs].map((sy) => clampBox(rightX, sy))
  const marginSlots = preferRight ? [...rightSlots, ...leftSlots] : [...leftSlots, ...rightSlots]
  for (const cand of marginSlots) {
    if (!overlaps(cand)) return cand
  }

  // If all 6 margin slots are occupied, stack compactly near top/bottom of the least-crowded margin
  const leftHits = occupied.filter((o) => o[0] + o[2] / 2 < bounds.width / 2).length
  const rightHits = occupied.length - leftHits
  const stackX = rightHits <= leftHits ? rightX : leftX
  const stackCandidates: Rect2D[] = []
  for (let sy = 96; sy <= bounds.height - dh - 72; sy += 90) {
    stackCandidates.push(clampBox(stackX, sy))
  }
  const otherX = stackX === rightX ? leftX : rightX
  for (let sy = 96; sy <= bounds.height - dh - 72; sy += 90) {
    stackCandidates.push(clampBox(otherX, sy))
  }
  for (const cand of stackCandidates) {
    if (!overlaps(cand)) return cand
  }
  return avoidOverlapPlacement(desired, occupied, bounds)
}

export interface DrawOp {
  op: string
  id?: string
  kind?: string
  value?: string
  board_id?: string
  x?: number
  y?: number
  w?: number
  h?: number
  r?: number
  top_w?: number
  top_d?: number
  size?: [number, number, number]
  pts?: Point2D[]
  from?: Point2D
  to?: Point2D
  label?: string
  text?: string
  title?: string
  subtitle?: string
  photo_query?: string
  facts?: string[]
  accent?: string
  app?: string
  headline?: string
  elements?: Array<Record<string, unknown>>
  element?: Record<string, unknown>
  callouts?: Array<{ from: Point2D; to: Point2D; label: string }>
  framed?: boolean
  mat?: string
  bevel?: number
  cut?: unknown
  axis?: unknown
  tone?: string
  color?: string
  step?: number
  steps_total?: number
  instruction?: string
  items?: string[]
  points?: Array<{ x: number; y: number; label?: string }>
  events?: Array<{ date: string; label: string }>
  dx?: number
  dy?: number
  k?: number
  line?: number
  code?: string
  parts?: Array<Record<string, unknown>>
  stage_mode?: 'spotlight_assemble' | 'exploded' | 'build' | string
  stages?: Array<{ line?: number; title: string; caption?: string; mode?: 'solo' | 'exploded' | 'assembled' }>
  assemble_line?: number
  wait_for_user?: boolean
  pinned?: boolean
  replace_group?: string
  shape?: 'ellipse' | 'rect' | string
  preserve_position?: boolean
  bidirectional?: boolean
  dashed?: boolean
}

export interface CanvasItem {
  id: string
  op: DrawOp
  anchoredToScreen: boolean
  dx: number
  dy: number
  scale: number
  zIndex: number
  userMoved?: boolean
  highlighted: boolean
  erasing: boolean
  createdAt: number
}

const FLOATING_OPS = new Set(['sticky', 'paper', 'receipt', 'clipping', 'reference_card', 'board', 'figure3d', 'graph', 'timeline'])
const SHOWCASE_OPS = new Set(['figure3d', 'board', 'graph', 'timeline', 'paper', 'reference_card'])
const ANCHORED_ANNOTATION_OPS = new Set(['highlight', 'underline', 'ring', 'frame', 'spotlight', 'check', 'cross', 'target', 'scroll_cue'])

export function getDefaultOpDims(opName: string): { w: number; h: number } {
  switch (String(opName || '').toLowerCase()) {
    case 'figure3d':
      return { w: 760, h: 560 }
    case 'board':
    case 'graph':
    case 'timeline':
      return { w: 460, h: 380 }
    case 'paper':
      return { w: 320, h: 260 }
    case 'reference_card':
      return { w: 295, h: 365 }
    case 'sticky':
    case 'receipt':
    case 'clipping':
      return { w: 240, h: 160 }
    case 'target':
      return { w: 100, h: 44 }
    case 'highlight':
    case 'underline':
    case 'ring':
    case 'frame':
    case 'spotlight':
      return { w: 160, h: 40 }
    default:
      return { w: 160, h: 48 }
  }
}

export function getCanvasItemRect(item: Pick<CanvasItem, 'op' | 'dx' | 'dy' | 'scale'>): Rect2D {
  const opName = String(item.op.op || '').toLowerCase()
  const def = getDefaultOpDims(opName)
  const defX = Math.round((1920 - def.w) / 2)
  const defY = Math.round(510 - def.h / 2)
  const rawX = item.op.x ?? item.op.from?.[0] ?? defX
  const rawY = item.op.y ?? item.op.from?.[1] ?? defY
  const rawW =
    item.op.w ??
    (item.op.from && item.op.to ? Math.max(80, Math.abs(item.op.to[0] - item.op.from[0])) : undefined) ??
    def.w
  const rawH =
    item.op.h ??
    (item.op.from && item.op.to ? Math.max(28, Math.abs(item.op.to[1] - item.op.from[1]) + 28) : undefined) ??
    def.h
  const scale = item.scale || 1
  return [rawX + (item.dx || 0), rawY + (item.dy || 0), rawW * scale, rawH * scale]
}

export class CanvasStore {
  private items: CanvasItem[] = []
  private seq = 0
  private topZ = 20
  private hasScreenSession = false

  public getItems(): CanvasItem[] {
    return this.items.slice()
  }

  public bringToFront(id: string): void {
    const idx = this.items.findIndex((it) => it.id === id)
    if (idx < 0) return
    this.items = this.items.map((it, i) => (i === idx ? { ...it, zIndex: ++this.topZ } : it))
  }

  private reflowStandaloneShowcaseLayout(): void {
    const showcaseIndices: number[] = []
    for (let i = 0; i < this.items.length; i++) {
      if (SHOWCASE_OPS.has(this.items[i].op.op)) {
        showcaseIndices.push(i)
      }
    }
    if (showcaseIndices.length === 0) return

    const showcaseItems = showcaseIndices.map((idx) => this.items[idx])
    const heroIdx = showcaseItems.findIndex((it) => it.op.op === 'figure3d')
    let ordered: CanvasItem[]
    if (showcaseItems.length === 2 && heroIdx >= 0) {
      const other = showcaseItems[heroIdx === 0 ? 1 : 0]
      ordered = [showcaseItems[heroIdx], other]
    } else if (showcaseItems.length === 3 && heroIdx >= 0) {
      const others = showcaseItems.filter((_, idx) => idx !== heroIdx)
      ordered = [others[0], showcaseItems[heroIdx], others[1]]
    } else {
      ordered = showcaseItems
    }

    const STAGE_W = 1920
    const TOP_SAFE = 84
    const BOTTOM_SAFE = 960
    const TARGET_CY = 510

    const getScaledSize = (it: CanvasItem): { w: number; h: number } => {
      const def = getDefaultOpDims(it.op.op)
      const s = it.scale || 1
      return {
        w: Math.round((it.op.w ?? def.w) * s),
        h: Math.round((it.op.h ?? def.h) * s),
      }
    }

    const getRawSize = (it: CanvasItem): { w: number; h: number } => {
      const def = getDefaultOpDims(it.op.op)
      return {
        w: Math.round(it.op.w ?? def.w),
        h: Math.round(it.op.h ?? def.h),
      }
    }

    const positions = new Map<string, { x: number; y: number; scale?: number }>()
    const n = ordered.length
    const singleRowGap = n === 2 ? 36 : 28
    const singleRowTotalW =
      ordered.reduce((sum, it) => sum + getScaledSize(it).w, 0) + Math.max(0, n - 1) * singleRowGap

    if (n <= 3 && singleRowTotalW <= 1840) {
      let curX = Math.round((STAGE_W - singleRowTotalW) / 2)
      for (const it of ordered) {
        const { w, h } = getScaledSize(it)
        const cy = Math.round(TARGET_CY - h / 2)
        const clampedY = Math.max(TOP_SAFE, Math.min(BOTTOM_SAFE - h, cy))
        positions.set(it.id, { x: curX, y: clampedY })
        curX += w + singleRowGap
      }
    } else if (n <= 3) {
      const rawW = ordered.reduce((sum, it) => sum + getRawSize(it).w, 0)
      const availW = 1820 - Math.max(0, n - 1) * singleRowGap
      const fitScale = Math.max(0.55, Math.min(1, availW / Math.max(1, rawW)))
      const totalScaledW =
        ordered.reduce((sum, it) => sum + Math.round(getRawSize(it).w * fitScale), 0) + Math.max(0, n - 1) * singleRowGap
      let curX = Math.max(24, Math.round((STAGE_W - totalScaledW) / 2))
      for (const it of ordered) {
        const raw = getRawSize(it)
        const w = Math.round(raw.w * fitScale)
        const h = Math.round(raw.h * fitScale)
        const cy = Math.round(TARGET_CY - h / 2)
        const clampedY = Math.max(TOP_SAFE, Math.min(BOTTOM_SAFE - h, cy))
        positions.set(it.id, { x: curX, y: clampedY, scale: fitScale })
        curX += w + singleRowGap
      }
    } else {
      const row1Count = Math.ceil(n / 2)
      const rows = [ordered.slice(0, row1Count), ordered.slice(row1Count)]
      const colGap = 28
      const rowGap = 24
      const maxRowRawW = Math.max(
        ...rows.map((row) => row.reduce((sum, it) => sum + getRawSize(it).w, 0)),
      )
      const maxRowCols = Math.max(...rows.map((row) => row.length))
      const availRowW = 1820 - Math.max(0, maxRowCols - 1) * colGap
      const rowRawHeights = rows.map((row) => Math.max(...row.map((it) => getRawSize(it).h)))
      const totalRawH = rowRawHeights.reduce((a, b) => a + b, 0)
      const availTotalH = BOTTOM_SAFE - TOP_SAFE - rowGap
      const fitScale = Math.max(
        0.5,
        Math.min(1, availRowW / Math.max(1, maxRowRawW), availTotalH / Math.max(1, totalRawH)),
      )
      const rowHeights = rows.map((row) => Math.max(...row.map((it) => Math.round(getRawSize(it).h * fitScale))))
      const totalH = rowHeights.reduce((a, b) => a + b, 0) + rowGap
      let curY = Math.max(TOP_SAFE, Math.min(BOTTOM_SAFE - totalH, Math.round(515 - totalH / 2)))
      rows.forEach((row, rIdx) => {
        const rowW =
          row.reduce((sum, it) => sum + Math.round(getRawSize(it).w * fitScale), 0) + Math.max(0, row.length - 1) * colGap
        let curX = Math.max(24, Math.round((STAGE_W - rowW) / 2))
        const rh = rowHeights[rIdx]
        for (const it of row) {
          const raw = getRawSize(it)
          const w = Math.round(raw.w * fitScale)
          const h = Math.round(raw.h * fitScale)
          const iy = Math.max(TOP_SAFE, Math.min(BOTTOM_SAFE - h, curY + Math.round((rh - h) / 2)))
          positions.set(it.id, { x: curX, y: iy, scale: fitScale })
          curX += w + colGap
        }
        curY += rh + rowGap
      })
    }

    this.items = this.items.map((it) => {
      const pos = positions.get(it.id)
      if (!pos) return it
      return {
        ...it,
        dx: 0,
        dy: 0,
        scale: pos.scale ?? it.scale,
        op: { ...it.op, x: pos.x, y: pos.y },
      }
    })
  }

  public applyOp(rawOp: DrawOp): void {
    const opName = String(rawOp.op || '').toLowerCase()
    if (opName === 'clear') {
      this.items = []
      this.topZ = 20
      this.hasScreenSession = false
      return
    }
    if (opName === 'keep_notes_only') {
      this.hasScreenSession = true
      this.items = this.items.filter((it) => !it.anchoredToScreen)
      return
    }
    if (opName === 'erase') {
      const targetId = rawOp.id
      if (targetId) {
        this.items = this.items.filter((it) => it.id !== targetId)
      }
      return
    }
    if (opName === 'move') {
      const targetId = rawOp.id
      const mdx = Number(rawOp.dx || 0)
      const mdy = Number(rawOp.dy || 0)
      this.items = this.items.map((it) =>
        it.id === targetId
          ? { ...it, dx: it.dx + mdx, dy: it.dy + mdy, userMoved: true, zIndex: ++this.topZ }
          : it,
      )
      return
    }
    if (opName === 'recolor') {
      const targetId = rawOp.id
      const nextTone = rawOp.color || rawOp.tone
      this.items = this.items.map((it) =>
        it.id === targetId ? { ...it, op: { ...it.op, tone: nextTone, color: nextTone } } : it,
      )
      return
    }
    if (opName === 'scale') {
      const targetId = rawOp.id
      const k = Math.max(0.25, Math.min(3.0, Number(rawOp.k || 1)))
      this.items = this.items.map((it) => (it.id === targetId ? { ...it, scale: k } : it))
      return
    }
    if (opName === 'highlight') {
      const targetId = rawOp.id
      if (
        rawOp.x === undefined &&
        rawOp.from === undefined &&
        targetId &&
        this.items.some((it) => it.id === targetId)
      ) {
        this.items = this.items.map((it) => (it.id === targetId ? { ...it, highlighted: true } : it))
        return
      }
    }
    if (opName === 'subtitle' || opName === 'followups' || opName === 'transition_topic') {
      return
    }
    if (opName === 'board_add') {
      const targetBoardId = rawOp.board_id || rawOp.id
      let targetIdx = targetBoardId
        ? this.items.findIndex((it) => it.id === targetBoardId && it.op.op === 'board')
        : -1
      if (targetIdx < 0) {
        for (let i = this.items.length - 1; i >= 0; i--) {
          if (this.items[i].op.op === 'board') {
            targetIdx = i
            break
          }
        }
      }
      const incoming: Array<Record<string, unknown>> = []
      if (Array.isArray(rawOp.elements)) incoming.push(...rawOp.elements)
      if (rawOp.element && typeof rawOp.element === 'object') incoming.push(rawOp.element)
      if (targetIdx >= 0 && incoming.length > 0) {
        const cur = this.items[targetIdx]
        const nextElements = [...(cur.op.elements || []), ...incoming]
        this.items[targetIdx] = { ...cur, op: { ...cur.op, elements: nextElements } }
      }
      return
    }

    const id = rawOp.id || `p${++this.seq}`
    const replaceGroup = typeof rawOp.replace_group === 'string' ? rawOp.replace_group.trim() : ''
    if (replaceGroup) {
      this.items = this.items.filter((it) => it.op.replace_group !== replaceGroup || it.id === id)
    }
    const existingIdx = this.items.findIndex((it) => it.id === id)
    const anchored = !rawOp.pinned && !FLOATING_OPS.has(opName)
    let resolvedOp: DrawOp = { ...rawOp, id, op: opName }
    if (ANCHORED_ANNOTATION_OPS.has(opName) || rawOp.preserve_position === true) {
      this.hasScreenSession = true
    }
    const hasAnchoredAnnotations = this.items.some((it) => ANCHORED_ANNOTATION_OPS.has(it.op.op))
    const hasUserMovedShowcase = this.items.some((it) => SHOWCASE_OPS.has(it.op.op) && it.userMoved)
    const isStandaloneShowcaseMode =
      SHOWCASE_OPS.has(opName) && !hasAnchoredAnnotations && !hasUserMovedShowcase && !this.hasScreenSession

    if (
      existingIdx < 0 &&
      !isStandaloneShowcaseMode &&
      ['board', 'figure3d', 'sticky', 'paper', 'reference_card', 'graph', 'timeline'].includes(opName)
    ) {
      const def = getDefaultOpDims(opName)
      const desiredW = Number(rawOp.w ?? def.w)
      const desiredH = Number(rawOp.h ?? def.h)
      const defX = Math.round((1920 - desiredW) / 2)
      const defY = Math.round(510 - desiredH / 2)
      const desired: Rect2D = [Number(rawOp.x ?? defX), Number(rawOp.y ?? defY), desiredW, desiredH]
      const occupied: Rect2D[] = this.items
        .filter(
          (it) =>
            !it.erasing &&
            [
              'board',
              'figure3d',
              'sticky',
              'paper',
              'reference_card',
              'graph',
              'timeline',
              'highlight',
              'ring',
              'frame',
              'spotlight',
            ].includes(it.op.op),
        )
        .map((it) => {
          const isAnchoredAnnotation = ['highlight', 'ring', 'frame', 'spotlight'].includes(it.op.op)
          const pad = isAnchoredAnnotation ? 16 : opName === 'reference_card' && it.op.op === 'figure3d' ? 18 : 0
          const r = getCanvasItemRect(it)
          return [r[0] - pad, r[1] - pad, r[2] + pad * 2, r[3] + pad * 2]
        })
      if (occupied.length > 0) {
        if (this.hasScreenSession) {
          // If 4+ floating margin boards/figures already occupy the calm margins, evict the oldest unpinned one
          // on the least-recently-used side before placing so new boards NEVER spill into the center column or sidebar.
          const floatingMargin = this.items.filter(
            (it) =>
              !it.erasing &&
              ['board', 'figure3d', 'sticky', 'paper', 'reference_card', 'graph', 'timeline'].includes(it.op.op) &&
              !it.userMoved,
          )
          if (floatingMargin.length >= 4) {
            const victim = floatingMargin[0]
            this.items = this.items.filter((it) => it.id !== victim.id)
          }
          const refreshedOccupied: Rect2D[] = this.items
            .filter(
              (it) =>
                !it.erasing &&
                [
                  'board',
                  'figure3d',
                  'sticky',
                  'paper',
                  'reference_card',
                  'graph',
                  'timeline',
                  'highlight',
                  'ring',
                  'frame',
                  'spotlight',
                ].includes(it.op.op),
            )
            .map((it) => {
              const isAnchoredAnnotation = ['highlight', 'ring', 'frame', 'spotlight'].includes(it.op.op)
              const pad = isAnchoredAnnotation ? 16 : opName === 'reference_card' && it.op.op === 'figure3d' ? 18 : 0
              const r = getCanvasItemRect(it)
              return [r[0] - pad, r[1] - pad, r[2] + pad * 2, r[3] + pad * 2]
            })
          const placed = avoidMarginOverlapPlacement(desired, refreshedOccupied, { width: 1920, height: 1080 })
          resolvedOp = { ...resolvedOp, x: placed[0], y: placed[1] }
        } else {
          const placed = avoidOverlapPlacement(desired, occupied, { width: 1920, height: 1080 })
          resolvedOp = { ...resolvedOp, x: placed[0], y: placed[1] }
        }
      }
    }
    const item: CanvasItem = {
      id,
      op: resolvedOp,
      anchoredToScreen: anchored,
      dx: 0,
      dy: 0,
      scale: 1,
      zIndex: ++this.topZ,
      highlighted: false,
      erasing: false,
      createdAt: Date.now(),
    }
    if (existingIdx >= 0) {
      this.items[existingIdx] = item
    } else {
      this.items.push(item)
    }
    if (isStandaloneShowcaseMode) {
      this.reflowStandaloneShowcaseLayout()
    }
  }

  public markAllErasing(opts?: { keepIds?: Set<string>; includeFloating?: boolean }): string[] {
    const keepIds = opts?.keepIds
    const includeFloating = opts?.includeFloating ?? true
    const marked: string[] = []
    this.items = this.items.map((it) => {
      if (it.erasing) return it
      if (keepIds && keepIds.has(it.id)) return it
      if (!includeFloating && !it.anchoredToScreen) return it
      marked.push(it.id)
      return { ...it, erasing: true }
    })
    return marked
  }

  public purgeErasing(ids?: Set<string>): void {
    this.items = this.items.filter((it) => !(it.erasing && (!ids || ids.has(it.id))))
  }

  public applyScrollDelta(dx: number, dy: number): void {
    this.items = this.items.map((it) =>
      it.anchoredToScreen ? { ...it, dx: it.dx + dx, dy: it.dy + dy } : it,
    )
  }

  public applyStaleScreen(keepNotes = true): void {
    if (keepNotes) {
      this.items = this.items.filter((it) => !it.anchoredToScreen)
    } else {
      this.items = []
    }
  }

  public serializeStateForModel(): string {
    const active = this.items.filter((it) => !it.erasing)
    if (!active.length) return ''
    return active
      .map((it) => {
        const x = Math.round((it.op.x ?? 0) + it.dx)
        const y = Math.round((it.op.y ?? 0) + it.dy)
        const text = it.op.label || it.op.title || it.op.headline || it.op.text || ''
        if (FLOATING_OPS.has(it.op.op)) {
          const rect = getCanvasItemRect(it)
          return `${it.id}: ${it.op.op} at (${x},${y}) (${Math.round(rect[2])}x${Math.round(rect[3])})${text ? ` "${text.slice(0, 40)}"` : ''}`
        }
        return `${it.id}: ${it.op.op} at (${x},${y})${text ? ` "${text.slice(0, 40)}"` : ''}`
      })
      .join('\n')
  }
}

export class SpeechPacer {
  private pendingByLine = new Map<number, DrawOp[]>()
  private releasedLines = new Set<number>()
  private maxReleased = -1

  public enqueue(op: DrawOp, onRelease: (op: DrawOp) => void): void {
    if (typeof op.line !== 'number' || op.line <= this.maxReleased || this.releasedLines.has(op.line)) {
      onRelease(op)
      return
    }
    const list = this.pendingByLine.get(op.line) || []
    list.push(op)
    this.pendingByLine.set(op.line, list)
  }

  public releaseLine(lineIndex: number, onRelease: (op: DrawOp) => void): void {
    this.maxReleased = Math.max(this.maxReleased, lineIndex)
    this.releasedLines.add(lineIndex)
    const dueLines = Array.from(this.pendingByLine.keys())
      .filter((k) => k <= lineIndex)
      .sort((a, b) => a - b)
    for (const k of dueLines) {
      this.releasedLines.add(k)
      const list = this.pendingByLine.get(k)
      this.pendingByLine.delete(k)
      if (!list) continue
      for (const op of list) {
        onRelease(op)
      }
    }
  }

  public hasPending(): boolean {
    return this.pendingByLine.size > 0
  }

  public flushAll(onRelease: (op: DrawOp) => void): void {
    const remaining = Array.from(this.pendingByLine.keys()).sort((a, b) => a - b)
    for (const lineIdx of remaining) {
      this.maxReleased = Math.max(this.maxReleased, lineIdx)
      this.releasedLines.add(lineIdx)
      const list = this.pendingByLine.get(lineIdx)
      if (!list) continue
      for (const op of list) {
        onRelease(op)
      }
    }
    this.pendingByLine.clear()
  }

  public reset(): void {
    this.pendingByLine.clear()
    this.releasedLines.clear()
    this.maxReleased = -1
  }
}
