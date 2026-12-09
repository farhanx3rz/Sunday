import React, { useMemo, useRef, useState } from 'react'
import { X } from 'lucide-react'
import type { MemoryGraphNode } from '../api/types'

interface MobileMemoryBklitAtlasProps {
  userName: string
  rootNode: MemoryGraphNode
  hubNodes: MemoryGraphNode[]
  leafNodes: MemoryGraphNode[]
  totalMemories: number
  totalConnections: number
  selectedId: string | null
  focusedHubKey: string | null
  onFocusHubChange: (hubKey: string | null) => void
  onSelectNode: (node: MemoryGraphNode) => void
}

interface HoveredSlice {
  kind: 'leaf' | 'hub'
  id: string
  label: string
  detail?: string
  sub: string
  confidence: number
  sharePct?: number
  count?: number
  color: string
  hubKey: string
  node?: MemoryGraphNode
}

const HUB_COLORS: Record<string, string> = {
  Root: '#f5a623',
  Projects: '#4cc38a',
  Interests: '#38bdf8',
  'Tech & Tools': '#818cf8',
  Personal: '#f472b6',
  Academics: '#2dd4bf',
  Preferences: '#fbbf24',
}

const TYPE_COLORS: string[] = ['#f5a623', '#38bdf8', '#4cc38a', '#818cf8', '#f472b6', '#2dd4bf']

function getHubKey(hub: MemoryGraphNode): string {
  return String(hub.hub_key || hub.label || 'General')
}

function polar(cx: number, cy: number, r: number, angleDeg: number) {
  const rad = ((angleDeg - 90) * Math.PI) / 180
  return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) }
}

function angularDist(a: number, b: number): number {
  const d = Math.abs(a - b) % 360
  return d > 180 ? 360 - d : d
}

function pointerToSvgPolar(
  e: React.PointerEvent<SVGSVGElement>,
  viewW: number,
  viewH: number,
  cx: number,
  cy: number,
): { dist: number; angleDeg: number } | null {
  if (!Number.isFinite(e.clientX) || !Number.isFinite(e.clientY)) return null
  const rect = e.currentTarget.getBoundingClientRect()
  if (!rect || rect.width <= 0 || rect.height <= 0) return null
  const scale = Math.min(rect.width / viewW, rect.height / viewH)
  if (scale <= 0) return null
  const renderedW = viewW * scale
  const renderedH = viewH * scale
  const offsetX = rect.left + (rect.width - renderedW) / 2
  const offsetY = rect.top + (rect.height - renderedH) / 2
  const vx = (e.clientX - offsetX) / scale
  const vy = (e.clientY - offsetY) / scale
  const dx = vx - cx
  const dy = vy - cy
  return {
    dist: Math.hypot(dx, dy),
    angleDeg: ((Math.atan2(dy, dx) * 180) / Math.PI + 450) % 360,
  }
}

function findSliceAtAngle<T extends { start: number; end: number }>(
  slices: T[],
  angleDeg: number,
  maxGapDeg = 360,
): T | null {
  if (slices.length === 0) return null
  for (const s of slices) {
    if (angleDeg >= s.start && angleDeg <= s.end) {
      return s
    }
  }
  let best: T | null = null
  let bestDist = Infinity
  for (const s of slices) {
    const mid = (s.start + s.end) / 2
    const halfSpan = Math.max(0, (s.end - s.start) / 2)
    const d = Math.max(0, angularDist(angleDeg, mid) - halfSpan)
    if (d < bestDist) {
      bestDist = d
      best = s
    }
  }
  return bestDist <= maxGapDeg ? best : null
}

function ringSectorPath(
  cx: number,
  cy: number,
  innerR: number,
  outerR: number,
  startDeg: number,
  endDeg: number,
): string {
  const span = Math.max(0.4, endDeg - startDeg)
  const clampedEnd = startDeg + Math.min(span, 359.4)
  const p1 = polar(cx, cy, outerR, startDeg)
  const p2 = polar(cx, cy, outerR, clampedEnd)
  const p3 = polar(cx, cy, innerR, clampedEnd)
  const p4 = polar(cx, cy, innerR, startDeg)
  const large = clampedEnd - startDeg > 180 ? 1 : 0
  return [
    `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)}`,
    `A ${outerR} ${outerR} 0 ${large} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`,
    `L ${p3.x.toFixed(2)} ${p3.y.toFixed(2)}`,
    `A ${innerR} ${innerR} 0 ${large} 0 ${p4.x.toFixed(2)} ${p4.y.toFixed(2)}`,
    'Z',
  ].join(' ')
}

export const MemoryBklitAtlas: React.FC<MobileMemoryBklitAtlasProps> = ({
  userName: _userName,
  rootNode,
  hubNodes,
  leafNodes,
  totalMemories,
  totalConnections,
  selectedId,
  focusedHubKey,
  onFocusHubChange,
  onSelectNode,
}) => {
  const [hoveredSlice, setHoveredSlice] = useState<HoveredSlice | null>(null)
  const [hoveredType, setHoveredType] = useState<string | null>(null)
  const [sunburstScrubbing, setSunburstScrubbing] = useState(false)
  const [sunburstAngle, setSunburstAngle] = useState<number | null>(null)
  const [ringScrubbing, setRingScrubbing] = useState(false)
  const [ringAngle, setRingAngle] = useState<number | null>(null)

  const sunburstPointerRef = useRef<{ x: number; y: number; moved: boolean } | null>(null)
  const suppressClickRef = useRef(false)
  const ringPointerActiveRef = useRef(false)

  const sunburstData = useMemo(() => {
    const groups = hubNodes.map((h) => {
      const hKey = getHubKey(h)
      const items = leafNodes.filter((n) => n.hub_key === hKey)
      return {
        hub: h,
        hubKey: hKey,
        color: HUB_COLORS[hKey] || '#38bdf8',
        items,
        weight: Math.max(1, items.length),
      }
    })
    const totalWeight = groups.reduce((acc, g) => acc + g.weight, 0) || 1
    const totalLeafCount = leafNodes.length || totalMemories || 0
    const gapDeg = groups.length > 1 ? 2.4 : 0
    const usableDeg = 360 - gapDeg * groups.length

    let cursor = 0
    const hubsOut: Array<{
      hub: MemoryGraphNode
      id: string
      key: string
      count: number
      sharePct: number
      color: string
      start: number
      end: number
      avgConfidence: number
    }> = []
    const leavesOut: Array<{
      node: MemoryGraphNode
      color: string
      start: number
      end: number
    }> = []

    for (const g of groups) {
      const sweep = (g.weight / totalWeight) * usableDeg
      const start = cursor
      const end = cursor + sweep
      const avgConf = g.items.length
        ? Math.round((g.items.reduce((s, n) => s + (n.confidence ?? 0.9), 0) / g.items.length) * 100)
        : 0
      const sharePct = totalLeafCount > 0 ? Math.round((g.items.length / totalLeafCount) * 100) : 0

      hubsOut.push({
        hub: g.hub,
        id: g.hub.id,
        key: g.hubKey,
        count: g.items.length,
        sharePct,
        color: g.color,
        start,
        end,
        avgConfidence: avgConf,
      })

      if (g.items.length > 0) {
        const innerGap = g.items.length > 1 ? 0.9 : 0
        const leafUsable = Math.max(1, sweep - innerGap * (g.items.length - 1))
        const eachSweep = leafUsable / g.items.length
        let lCursor = start
        for (const item of g.items) {
          leavesOut.push({
            node: item,
            color: g.color,
            start: lCursor,
            end: lCursor + eachSweep,
          })
          lCursor += eachSweep + innerGap
        }
      }
      cursor = end + gapDeg
    }

    return { hubsOut, leavesOut }
  }, [hubNodes, leafNodes])

  const radarData = useMemo(() => {
    const axes =
      hubNodes.length > 0
        ? hubNodes.map((h) => {
            const hKey = getHubKey(h)
            const items = leafNodes.filter((n) => n.hub_key === hKey)
            const avgConf = items.length
              ? items.reduce((s, n) => s + (n.confidence ?? 0.9), 0) / items.length
              : 0.45
            return {
              hub: h,
              id: h.id,
              key: hKey,
              count: items.length,
              avgConf,
              color: HUB_COLORS[hKey] || '#38bdf8',
            }
          })
        : [{ hub: rootNode, id: rootNode.id, key: 'Core', count: 1, avgConf: 1, color: '#f5a623' }]

    const maxCount = Math.max(1, ...axes.map((a) => a.count))
    const cx = 140
    const cy = 125
    const maxR = 76

    const points = axes.map((a, idx) => {
      const angle = (idx / axes.length) * 360
      const volNorm = a.count === 0 ? 0.14 : Math.max(0.24, a.count / maxCount)
      const confNorm = Math.max(0.2, a.avgConf)
      return {
        ...a,
        angle,
        volPt: polar(cx, cy, maxR * volNorm, angle),
        confPt: polar(cx, cy, maxR * confNorm, angle),
        outerPt: polar(cx, cy, maxR, angle),
        labelPt: polar(cx, cy, maxR + 20, angle),
      }
    })

    const toPoly = (pts: Array<{ x: number; y: number }>) =>
      pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')

    return {
      cx,
      cy,
      maxR,
      points,
      volPoly: toPoly(points.map((p) => p.volPt)),
      confPoly: toPoly(points.map((p) => p.confPt)),
    }
  }, [hubNodes, leafNodes, rootNode])

  const typeRingData = useMemo(() => {
    const counts = new Map<string, number>()
    for (const n of leafNodes) {
      const key = String(n.memory_type || 'semantic').toLowerCase()
      counts.set(key, (counts.get(key) ?? 0) + 1)
    }
    const entries = Array.from(counts.entries()).sort((a, b) => b[1] - a[1])
    const total = leafNodes.length || 1
    let cursor = 0
    const gap = entries.length > 1 ? 3 : 0
    const usable = 360 - gap * entries.length
    return entries.map(([type, count], idx) => {
      const sweep = (count / total) * usable
      const slice = {
        type,
        count,
        pct: Math.round((count / total) * 100),
        color: TYPE_COLORS[idx % TYPE_COLORS.length],
        start: cursor,
        end: cursor + sweep,
      }
      cursor += sweep + gap
      return slice
    })
  }, [leafNodes])

  const resolveSunburstAt = (
    e: React.PointerEvent<SVGSVGElement>,
  ): { slice: HoveredSlice | null; angleDeg: number | null; isCenter: boolean } => {
    const pt = pointerToSvgPolar(e, 320, 270, 160, 135)
    if (!pt) return { slice: null, angleDeg: null, isCenter: false }
    if (pt.dist < 40) return { slice: null, angleDeg: pt.angleDeg, isCenter: true }

    const toHubSlice = (h: (typeof sunburstData.hubsOut)[number]): HoveredSlice => ({
      kind: 'hub',
      id: h.id,
      label: h.key,
      sub: `${h.count} mem`,
      confidence: h.avgConfidence || 100,
      sharePct: h.sharePct,
      count: h.count,
      color: h.color,
      hubKey: h.key,
    })

    if (pt.dist <= 78) {
      const hubMatch = findSliceAtAngle(sunburstData.hubsOut, pt.angleDeg)
      return {
        slice: hubMatch ? toHubSlice(hubMatch) : null,
        angleDeg: pt.angleDeg,
        isCenter: false,
      }
    }

    const leafMatch = findSliceAtAngle(sunburstData.leavesOut, pt.angleDeg, 12)
    if (leafMatch) {
      return {
        slice: {
          kind: 'leaf',
          id: leafMatch.node.id,
          label: String(leafMatch.node.label || 'Memory'),
          detail: leafMatch.node.content,
          sub: String(leafMatch.node.hub_key || 'General'),
          confidence: Math.round((leafMatch.node.confidence ?? 0.9) * 100),
          color: leafMatch.color,
          hubKey: String(leafMatch.node.hub_key || 'General'),
          node: leafMatch.node,
        },
        angleDeg: pt.angleDeg,
        isCenter: false,
      }
    }

    const fallbackHub = findSliceAtAngle(sunburstData.hubsOut, pt.angleDeg)
    return {
      slice: fallbackHub ? toHubSlice(fallbackHub) : null,
      angleDeg: pt.angleDeg,
      isCenter: false,
    }
  }

  const handleSunburstPointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId)
    } catch {
      // Ignore synthetic/unsupported pointer capture errors
    }
    sunburstPointerRef.current = { x: e.clientX, y: e.clientY, moved: false }
    setSunburstScrubbing(true)
    const resolved = resolveSunburstAt(e)
    if (resolved.slice) {
      setHoveredSlice(resolved.slice)
      setSunburstAngle(resolved.angleDeg)
    } else if (resolved.isCenter) {
      setHoveredSlice(null)
      setSunburstAngle(null)
    }
  }

  const handleSunburstPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const down = sunburstPointerRef.current
    if (!down && e.pointerType !== 'mouse') return
    if (down && !down.moved && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 6) {
      down.moved = true
    }
    const resolved = resolveSunburstAt(e)
    if (resolved.slice) {
      setHoveredSlice(resolved.slice)
      setSunburstAngle(resolved.angleDeg)
    } else if (resolved.isCenter) {
      setHoveredSlice(null)
      setSunburstAngle(null)
    }
  }

  const handleSunburstPointerEnd = (e: React.PointerEvent<SVGSVGElement>, isCancel: boolean) => {
    try {
      e.currentTarget.releasePointerCapture?.(e.pointerId)
    } catch {
      // Ignore release errors when pointer was not captured
    }
    const down = sunburstPointerRef.current
    sunburstPointerRef.current = null
    setSunburstScrubbing(false)
    setSunburstAngle(null)
    if (isCancel || !down || down.moved) return

    suppressClickRef.current = true
    queueMicrotask(() => {
      suppressClickRef.current = false
    })

    const resolved = resolveSunburstAt(e)
    if (resolved.isCenter) {
      setHoveredSlice(null)
      onFocusHubChange(null)
    } else if (resolved.slice?.kind === 'hub') {
      onFocusHubChange(focusedHubKey === resolved.slice.hubKey ? null : resolved.slice.hubKey)
    } else if (resolved.slice?.kind === 'leaf' && resolved.slice.node) {
      onSelectNode(resolved.slice.node)
    }
  }

  const handleRingPointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId)
    } catch {
      // Ignore synthetic/unsupported pointer capture errors
    }
    ringPointerActiveRef.current = true
    setRingScrubbing(true)
    const pt = pointerToSvgPolar(e, 120, 120, 60, 60)
    if (!pt) return
    if (pt.dist < 16) {
      setHoveredType(null)
      setRingAngle(null)
      return
    }
    const slice = findSliceAtAngle(typeRingData, pt.angleDeg)
    if (slice) {
      setHoveredType(slice.type)
      setRingAngle(pt.angleDeg)
    }
  }

  const handleRingPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!ringPointerActiveRef.current && e.pointerType !== 'mouse') return
    const pt = pointerToSvgPolar(e, 120, 120, 60, 60)
    if (!pt) return
    if (pt.dist < 14) {
      if (ringPointerActiveRef.current) {
        setHoveredType(null)
        setRingAngle(null)
      }
      return
    }
    const slice = findSliceAtAngle(typeRingData, pt.angleDeg)
    if (slice) {
      setHoveredType(slice.type)
      setRingAngle(pt.angleDeg)
    }
  }

  const handleRingPointerEnd = (e: React.PointerEvent<SVGSVGElement>) => {
    try {
      e.currentTarget.releasePointerCapture?.(e.pointerId)
    } catch {
      // Ignore release errors when pointer was not captured
    }
    ringPointerActiveRef.current = false
    setRingScrubbing(false)
    setRingAngle(null)
  }

  const sunburstIndicatorPt =
    sunburstScrubbing && sunburstAngle !== null
      ? polar(160, 135, hoveredSlice?.kind === 'hub' ? 76 : 120, sunburstAngle)
      : null

  const activeRingSlice = hoveredType ? typeRingData.find((x) => x.type === hoveredType) : null
  const ringIndicatorPt =
    ringScrubbing && ringAngle !== null ? polar(60, 60, 56, ringAngle) : null

  return (
    <div data-testid="mobile-bklit-atlas" className="space-y-3">
      {/* Universe Header Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-0.5">
        <div className="flex items-center gap-2">
          {focusedHubKey && (
            <button
              type="button"
              onClick={() => onFocusHubChange(null)}
              className="inline-flex items-center gap-1 rounded-full border border-sky-400/30 bg-sky-500/10 px-2 py-0.5 text-[10.5px] font-mono text-sky-300"
            >
              <span>{focusedHubKey}</span>
              <X size={10} />
            </button>
          )}
          <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
            {totalMemories} mem · {totalConnections} links
          </span>
        </div>
      </div>

      {/* Bklit Composable Sunburst */}
      <div data-testid="bklit-sunburst" className="rounded-2xl border border-border bg-card p-3.5 relative">
        <div className="flex items-center justify-between gap-2 mb-1">
          <div>
            <h2 className="text-[13.5px] font-semibold text-foreground">Memory Sunburst</h2>
            <p className="text-[11px] text-muted-foreground">Drag thumb around rings to scrub · tap to filter</p>
          </div>
        </div>

        <div className="flex items-center justify-center">
          <svg
            data-testid="mobile-sunburst-svg"
            viewBox="0 0 320 270"
            className="w-full max-w-[290px] h-[220px] overflow-visible select-none touch-none"
            onPointerDown={handleSunburstPointerDown}
            onPointerMove={handleSunburstPointerMove}
            onPointerUp={(e) => handleSunburstPointerEnd(e, false)}
            onPointerCancel={(e) => handleSunburstPointerEnd(e, true)}
            onPointerLeave={(e) => {
              if (e.pointerType === 'mouse' && !sunburstPointerRef.current) {
                setHoveredSlice(null)
                setSunburstAngle(null)
              }
            }}
          >
            {sunburstData.leavesOut.map(({ node, color, start, end }) => {
              const isSelected = selectedId === node.id
              const isHovered = hoveredSlice?.id === node.id
              const outerR = isHovered || isSelected ? 118 : 112
              return (
                <path
                  key={node.id}
                  data-testid={`mobile-sunburst-leaf-${node.id}`}
                  d={ringSectorPath(160, 135, 80, outerR, start, end)}
                  fill={color}
                  fillOpacity={isSelected || isHovered ? 0.92 : 0.54}
                  stroke="#09090b"
                  strokeWidth={1.4}
                  className="cursor-pointer"
                  onClick={() => {
                    if (suppressClickRef.current) return
                    onSelectNode(node)
                  }}
                />
              )
            })}

            {sunburstData.hubsOut.map((h) => {
              const isSelected = focusedHubKey === h.key || selectedId === h.id
              const isHovered = hoveredSlice?.id === h.id
              const outerR = isHovered || isSelected ? 75 : 72
              return (
                <path
                  key={h.id}
                  data-testid={`mobile-sunburst-hub-${h.id}`}
                  d={ringSectorPath(160, 135, 45, outerR, h.start, h.end)}
                  fill={h.color}
                  fillOpacity={isSelected || isHovered ? 0.88 : 0.38}
                  stroke="#09090b"
                  strokeWidth={1.4}
                  className="cursor-pointer"
                  onClick={() => {
                    if (suppressClickRef.current) return
                    onFocusHubChange(focusedHubKey === h.key ? null : h.key)
                  }}
                />
              )
            })}

            {sunburstIndicatorPt && (
              <g className="pointer-events-none">
                <line
                  x1={160}
                  y1={135}
                  x2={sunburstIndicatorPt.x}
                  y2={sunburstIndicatorPt.y}
                  stroke={hoveredSlice?.color || '#f5a623'}
                  strokeOpacity={0.5}
                  strokeWidth={1.2}
                  strokeDasharray="2 2"
                />
                <circle
                  cx={sunburstIndicatorPt.x}
                  cy={sunburstIndicatorPt.y}
                  r={4.2}
                  fill={hoveredSlice?.color || '#f5a623'}
                  stroke="#09090b"
                  strokeWidth={1.5}
                />
              </g>
            )}

            <circle cx={160} cy={135} r={40} fill="rgba(12, 13, 18, 0.92)" stroke="rgba(255,255,255,0.1)" />
            <text
              data-testid="mobile-sunburst-center-value"
              x={160}
              y={131}
              textAnchor="middle"
              className="fill-[#f4f4f6] text-[16px] font-mono font-semibold"
            >
              {hoveredSlice
                ? hoveredSlice.kind === 'hub'
                  ? `${hoveredSlice.sharePct ?? 0}%`
                  : `${hoveredSlice.confidence}%`
                : totalMemories}
            </text>
            <text x={160} y={147} textAnchor="middle" className="fill-[#7e808a] text-[8.5px] font-mono uppercase">
              {hoveredSlice ? String(hoveredSlice.label || '').slice(0, 12) : 'MEMORIES'}
            </text>
          </svg>
        </div>

        {hoveredSlice && (
          <div
            data-testid="mobile-sunburst-readout"
            className="mb-2 flex items-center justify-between gap-2 rounded-xl border border-white/[0.1] bg-black/55 px-2.5 py-2"
          >
            <div className="flex items-center gap-2 min-w-0">
              <span className="size-2 rounded-full shrink-0" style={{ background: hoveredSlice.color }} />
              <div className="min-w-0">
                <div className="text-[11.5px] font-medium text-foreground truncate">{hoveredSlice.label}</div>
                <div className="font-mono text-[9.5px] text-muted-foreground truncate">
                  {hoveredSlice.kind === 'hub'
                    ? `${hoveredSlice.sub} · ${hoveredSlice.sharePct ?? 0}% of total`
                    : `${hoveredSlice.sub} · ${hoveredSlice.confidence}% conf`}
                </div>
              </div>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              {hoveredSlice.kind === 'leaf' && hoveredSlice.node ? (
                <button
                  type="button"
                  onClick={() => hoveredSlice.node && onSelectNode(hoveredSlice.node)}
                  className="sunday-btn-secondary px-2.5 py-1 rounded-lg font-mono text-[10.5px]"
                >
                  Inspect
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => onFocusHubChange(focusedHubKey === hoveredSlice.hubKey ? null : hoveredSlice.hubKey)}
                  className="sunday-btn-secondary px-2.5 py-1 rounded-lg font-mono text-[10.5px]"
                >
                  {focusedHubKey === hoveredSlice.hubKey ? 'Clear' : 'Filter'}
                </button>
              )}
              <button
                type="button"
                aria-label="Clear scrubbed memory"
                onClick={() => setHoveredSlice(null)}
                className="p-1 rounded-lg text-muted-foreground hover:text-foreground"
              >
                <X size={12} />
              </button>
            </div>
          </div>
        )}

        <div className="flex flex-wrap gap-1.5 pt-2 border-t border-white/[0.07]">
          {sunburstData.hubsOut.map((h) => (
            <button
              key={h.id}
              type="button"
              onClick={() => onFocusHubChange(focusedHubKey === h.key ? null : h.key)}
              className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10.5px] border transition-colors ${
                focusedHubKey === h.key
                  ? 'border-white/[0.22] bg-white/[0.09] text-foreground'
                  : 'border-white/[0.08] bg-white/[0.03] text-muted-foreground'
              }`}
            >
              <span className="size-1.5 rounded-full" style={{ background: h.color }} />
              <span>{h.key}</span>
              <span className="font-mono text-[9.5px] opacity-75">{h.count}</span>
            </button>
          ))}
        </div>
      </div>

      {/* Bklit Domain Balance Radar + Type Ring */}
      <div data-testid="bklit-radar" className="rounded-2xl border border-border bg-card p-3.5">
        <div className="flex items-center justify-between gap-2 mb-1">
          <h2 className="text-[13.5px] font-semibold text-foreground">Domain Balance Radar</h2>
          <div className="flex items-center gap-2.5 text-[10px] font-mono">
            <span className="inline-flex items-center gap-1 text-[#f5a623]">
              <span className="size-1.5 rounded-full bg-[#f5a623]" /> Volume
            </span>
            <span className="inline-flex items-center gap-1 text-sky-300">
              <span className="size-1.5 rounded-full bg-sky-400" /> Conf
            </span>
          </div>
        </div>
        <div className="flex items-center justify-center">
          <svg viewBox="0 0 280 248" className="w-full max-w-[270px] h-[196px] overflow-visible select-none">
            {[0.25, 0.5, 0.75, 1].map((lvl) => {
              const pts = radarData.points.map((p) => polar(radarData.cx, radarData.cy, radarData.maxR * lvl, p.angle))
              return (
                <polygon
                  key={lvl}
                  points={pts.map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(' ')}
                  fill="none"
                  stroke="rgba(255,255,255,0.07)"
                  strokeWidth={1}
                />
              )
            })}
            {radarData.points.map((p) => (
              <g key={p.id}>
                <line
                  x1={radarData.cx}
                  y1={radarData.cy}
                  x2={p.outerPt.x}
                  y2={p.outerPt.y}
                  stroke="rgba(255,255,255,0.08)"
                  strokeWidth={1}
                />
                <text
                  x={p.labelPt.x}
                  y={p.labelPt.y}
                  textAnchor="middle"
                  dominantBaseline="middle"
                  onClick={() => onFocusHubChange(focusedHubKey === p.key ? null : p.key)}
                  className="fill-[#a1a1aa] text-[9.5px] font-mono cursor-pointer"
                >
                  {p.key}
                </text>
              </g>
            ))}
            <polygon points={radarData.confPoly} fill="rgba(56, 189, 248, 0.14)" stroke="#38bdf8" strokeWidth={1.5} />
            <polygon points={radarData.volPoly} fill="rgba(245, 166, 35, 0.18)" stroke="#f5a623" strokeWidth={1.6} />
          </svg>
        </div>
      </div>

      {/* Bklit Composition Donut */}
      <div data-testid="bklit-ring" className="rounded-2xl border border-border bg-card p-3.5 flex items-center gap-3.5">
        <svg
          data-testid="mobile-composition-svg"
          viewBox="0 0 120 120"
          className="w-[104px] h-[104px] shrink-0 select-none touch-none overflow-visible"
          onPointerDown={handleRingPointerDown}
          onPointerMove={handleRingPointerMove}
          onPointerUp={handleRingPointerEnd}
          onPointerCancel={handleRingPointerEnd}
          onPointerLeave={(e) => {
            if (e.pointerType === 'mouse' && !ringPointerActiveRef.current) {
              setHoveredType(null)
              setRingAngle(null)
            }
          }}
        >
          {typeRingData.map((s) => (
            <path
              key={s.type}
              d={ringSectorPath(60, 60, 34, hoveredType === s.type ? 54 : 50, s.start, s.end)}
              fill={s.color}
              fillOpacity={!hoveredType || hoveredType === s.type ? 0.88 : 0.3}
              stroke="#09090b"
              strokeWidth={1.2}
            />
          ))}
          {ringIndicatorPt && (
            <circle
              cx={ringIndicatorPt.x}
              cy={ringIndicatorPt.y}
              r={3.5}
              fill={activeRingSlice?.color || '#f5a623'}
              stroke="#09090b"
              strokeWidth={1.2}
              className="pointer-events-none"
            />
          )}
          <text
            data-testid="mobile-composition-pct"
            x={60}
            y={58}
            textAnchor="middle"
            className="fill-[#f4f4f6] text-[13px] font-mono font-semibold"
          >
            {hoveredType ? `${activeRingSlice?.pct ?? 0}%` : typeRingData.length}
          </text>
          <text
            data-testid="mobile-composition-label"
            x={60}
            y={72}
            textAnchor="middle"
            className="fill-[#7e808a] text-[8px] font-mono uppercase"
          >
            {hoveredType || 'TYPES'}
          </text>
        </svg>
        <div className="min-w-0 flex-1 space-y-1.5">
          <div>
            <div className="text-[12.5px] font-semibold text-foreground">Memory Composition</div>
            <div className="text-[10.5px] text-muted-foreground">Drag ring or tap type</div>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {typeRingData.map((s) => (
              <button
                key={s.type}
                type="button"
                onClick={() => setHoveredType((prev) => (prev === s.type ? null : s.type))}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-0.5 text-[10.5px] font-mono transition-colors ${
                  hoveredType === s.type
                    ? 'border-white/[0.25] bg-white/[0.1] text-foreground'
                    : 'border-white/[0.08] bg-white/[0.03] text-muted-foreground'
                }`}
              >
                <span className="size-1.5 rounded-full" style={{ background: s.color }} />
                <span className="capitalize text-foreground/90">{s.type}</span>
                <span>{s.count}</span>
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
