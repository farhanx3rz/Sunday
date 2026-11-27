import React, { useMemo, useState } from 'react'
import { Search, X } from 'lucide-react'
import type { MemoryGraphEdge, MemoryGraphNode } from '../../types'

interface MemoryBklitAtlasProps {
  userName: string
  rootNode: MemoryGraphNode
  hubNodes: MemoryGraphNode[]
  leafNodes: MemoryGraphNode[]
  filteredLeafNodes: MemoryGraphNode[]
  edges: MemoryGraphEdge[]
  totalMemories: number
  totalConnections: number
  selectedId: string | null
  searchQuery: string
  onSearchChange: (value: string) => void
  onSelectNode: (id: string) => void
}

function getHubKey(hub: MemoryGraphNode): string {
  return String(hub.hub_key || hub.label || 'General')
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

function polar(cx: number, cy: number, r: number, angleDeg: number) {
  const rad = ((angleDeg - 90) * Math.PI) / 180
  return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) }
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

export const MemoryBklitAtlas: React.FC<MemoryBklitAtlasProps> = ({
  userName,
  rootNode,
  hubNodes,
  leafNodes,
  filteredLeafNodes,
  totalMemories,
  totalConnections,
  selectedId,
  searchQuery,
  onSearchChange,
  onSelectNode,
}) => {
  const [hoveredSlice, setHoveredSlice] = useState<{
    id: string
    label: string
    sub: string
    centerText: string
    color: string
  } | null>(null)
  const [focusedHubKey, setFocusedHubKey] = useState<string | null>(null)
  const [hoveredType, setHoveredType] = useState<string | null>(null)

  const displayMemories = useMemo(() => {
    const base = filteredLeafNodes
    if (!focusedHubKey) return base
    return base.filter((m) => m.hub_key === focusedHubKey)
  }, [filteredLeafNodes, focusedHubKey])

  // Sunburst geometry: Inner ring = Hubs, Outer ring = Memory slices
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
      matched: boolean
    }> = []

    const filteredSet = new Set(filteredLeafNodes.map((n) => n.id))

    for (const g of groups) {
      const sweep = (g.weight / totalWeight) * usableDeg
      const start = cursor
      const end = cursor + sweep
      const avgConf = g.items.length
        ? Math.round((g.items.reduce((s, n) => s + (n.confidence ?? 0.9), 0) / g.items.length) * 100)
        : 0
      const sharePct = totalLeafCount > 0 ? Math.round((g.items.length / totalLeafCount) * 100) : 0

      hubsOut.push({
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
            matched: filteredSet.has(item.id),
          })
          lCursor += eachSweep + innerGap
        }
      }

      cursor = end + gapDeg
    }

    return { hubsOut, leavesOut }
  }, [hubNodes, leafNodes, filteredLeafNodes])

  // Radar geometry across domains
  const radarData = useMemo(() => {
    const axes = hubNodes.length > 0
      ? hubNodes.map((h) => {
          const hKey = getHubKey(h)
          const items = leafNodes.filter((n) => n.hub_key === hKey)
          const avgConf = items.length
            ? items.reduce((s, n) => s + (n.confidence ?? 0.9), 0) / items.length
            : 0.45
          return {
            id: h.id,
            key: hKey,
            count: items.length,
            avgConf,
            color: HUB_COLORS[hKey] || '#38bdf8',
          }
        })
      : [{ id: rootNode.id, key: 'Core', count: 1, avgConf: 1, color: '#f5a623' }]

    const maxCount = Math.max(1, ...axes.map((a) => a.count))
    const cx = 150
    const cy = 140
    const maxR = 90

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
        labelPt: polar(cx, cy, maxR + 22, angle),
      }
    })

    const toPoly = (pts: Array<{ x: number; y: number }>) =>
      pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')

    return { cx, cy, maxR, points, volPoly: toPoly(points.map((p) => p.volPt)), confPoly: toPoly(points.map((p) => p.confPt)) }
  }, [hubNodes, leafNodes, rootNode.id])

  // Composable Ring/Donut breakdown by memory_type
  const typeRingData = useMemo(() => {
    const counts = new Map<string, number>()
    for (const n of leafNodes) {
      const key = (n.memory_type || 'semantic').toLowerCase()
      counts.set(key, (counts.get(key) ?? 0) + 1)
    }
    const entries = Array.from(counts.entries()).sort((a, b) => b[1] - a[1])
    const total = leafNodes.length || 1
    let cursor = 0
    const gap = entries.length > 1 ? 3 : 0
    const usable = 360 - gap * entries.length
    const slices = entries.map(([type, count], idx) => {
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
    return slices
  }, [leafNodes])

  const rankedMemories = useMemo(
    () =>
      [...displayMemories]
        .sort((a, b) => (b.importance ?? 0.75) + (b.confidence ?? 0.9) - ((a.importance ?? 0.75) + (a.confidence ?? 0.9)))
        .slice(0, 12),
    [displayMemories],
  )

  const searchActive = searchQuery.trim().length > 0

  return (
    <div
      data-testid="memory-bklit-atlas"
      className="relative flex-1 min-h-[580px] p-5 space-y-5 bg-gradient-to-b from-[#0b0c10] via-[#090a0d] to-[#08090c]"
    >
      {/* Top Studio Context & Instant Search Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5 flex-wrap">
          <span className="text-[12px] text-muted-foreground font-mono tabular-nums">
            {totalMemories} memories · {totalConnections} connections
          </span>
          {focusedHubKey && (
            <button
              type="button"
              onClick={() => setFocusedHubKey(null)}
              className="inline-flex items-center gap-1 rounded-full border border-sky-400/30 bg-sky-500/10 px-2.5 py-0.5 text-[11px] font-mono text-sky-300 hover:bg-sky-500/20 cursor-pointer"
            >
              <span>Domain: {focusedHubKey}</span>
              <X size={11} />
            </button>
          )}
        </div>

        <div className="flex items-center gap-2 w-full sm:w-auto">
          <div className="relative flex items-center flex-1 sm:w-80 rounded-xl border border-white/[0.1] bg-black/50 px-3 h-9 focus-within:border-white/[0.25] transition-colors">
            <Search size={13.5} className="text-muted-foreground shrink-0 mr-2" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Search memories, entities, or relationships..."
              className="w-full bg-transparent text-[12px] text-foreground placeholder:text-muted-foreground focus:outline-none"
            />
            {searchActive && (
              <div className="flex items-center gap-1.5 ml-2 shrink-0">
                <span className="font-mono text-[10.5px] text-[#f5a623] tabular-nums">
                  {filteredLeafNodes.length} hit{filteredLeafNodes.length === 1 ? '' : 's'}
                </span>
                <button
                  type="button"
                  onClick={() => onSearchChange('')}
                  aria-label="Clear memory search"
                  className="text-muted-foreground hover:text-foreground cursor-pointer"
                >
                  <X size={13} />
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Primary Bklit Visualization Grid */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        {/* Bklit Composable Sunburst */}
        <div
          data-testid="bklit-sunburst"
          className="obsidian-card rounded-2xl p-4 xl:col-span-6 flex flex-col justify-between relative"
        >
          <div className="flex items-center justify-between gap-2 mb-2">
            <div>
              <h3 className="text-[13.5px] font-semibold tracking-[-0.01em] text-foreground">
                Memory Sunburst
              </h3>
              <p className="text-[11.5px] text-muted-foreground">
                Inner domains · outer memories (click any slice to inspect)
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                setFocusedHubKey(null)
                onSelectNode(rootNode.id)
              }}
              className="px-2.5 py-1 rounded-lg border border-white/[0.1] bg-white/[0.04] hover:bg-white/[0.08] text-[11px] font-mono text-foreground cursor-pointer sunday-press"
            >
              Core: {rootNode.label}
            </button>
          </div>

          <div className="relative flex items-center justify-center my-1">
            <svg viewBox="0 0 360 320" className="w-full max-w-[360px] h-[270px] overflow-visible select-none">
              {/* Outer Ring: Individual Memory Nodes */}
              {sunburstData.leavesOut.map(({ node, color, start, end, matched }) => {
                const isSelected = selectedId === node.id
                const isHovered = hoveredSlice?.id === node.id
                const outerR = isHovered || isSelected ? 142 : 134
                return (
                  <path
                    key={node.id}
                    data-testid={`sunburst-leaf-${node.id}`}
                    d={ringSectorPath(180, 160, 96, outerR, start, end)}
                    fill={color}
                    fillOpacity={
                      searchActive && !matched ? 0.14 : isSelected || isHovered ? 0.92 : 0.52
                    }
                    stroke="#09090b"
                    strokeWidth={1.5}
                    className="transition-[fill-opacity,d] duration-150 cursor-pointer"
                    onMouseEnter={() => {
                      const conf = Math.round((node.confidence ?? 0.9) * 100)
                      setHoveredSlice({
                        id: node.id,
                        label: String(node.label || 'Memory'),
                        sub: `${node.hub_key || 'General'} · ${node.memory_type || 'semantic'} · ${conf}% conf`,
                        centerText: `${conf}%`,
                        color,
                      })
                    }}
                    onMouseLeave={() => setHoveredSlice(null)}
                    onClick={() => onSelectNode(node.id)}
                  />
                )
              })}

              {/* Inner Ring: Domain Hubs */}
              {sunburstData.hubsOut.map((h) => {
                const isSelected = selectedId === h.id || focusedHubKey === h.key
                const isHovered = hoveredSlice?.id === h.id
                const outerR = isHovered || isSelected ? 91 : 88
                return (
                  <path
                    key={h.id}
                    data-testid={`sunburst-hub-${h.id}`}
                    d={ringSectorPath(180, 160, 56, outerR, h.start, h.end)}
                    fill={h.color}
                    fillOpacity={isSelected || isHovered ? 0.88 : 0.36}
                    stroke="#09090b"
                    strokeWidth={1.5}
                    className="transition-[fill-opacity,d] duration-150 cursor-pointer"
                    onMouseEnter={() =>
                      setHoveredSlice({
                        id: h.id,
                        label: String(h.key || 'Domain'),
                        sub: `${h.count} memories · ${h.sharePct}% of total`,
                        centerText: `${h.sharePct}%`,
                        color: h.color,
                      })
                    }
                    onMouseLeave={() => setHoveredSlice(null)}
                    onClick={() => {
                      setFocusedHubKey((cur) => (cur === h.key ? null : h.key))
                      onSelectNode(h.id)
                    }}
                  />
                )
              })}

              {/* Bklit PieCenter */}
              <circle
                cx={180}
                cy={160}
                r={50}
                fill="rgba(12, 13, 18, 0.92)"
                stroke="rgba(255,255,255,0.1)"
                strokeWidth={1}
                className="cursor-pointer"
                onClick={() => onSelectNode(rootNode.id)}
              />
              <text
                data-testid="sunburst-center-value"
                x={180}
                y={154}
                textAnchor="middle"
                className="fill-[#f4f4f6] text-[18px] font-semibold font-mono tabular-nums pointer-events-none"
              >
                {hoveredSlice ? hoveredSlice.centerText : totalMemories}
              </text>
              <text
                x={180}
                y={173}
                textAnchor="middle"
                className="fill-[#7e808a] text-[9.5px] font-mono uppercase tracking-[0.1em] pointer-events-none"
              >
                {hoveredSlice ? String(hoveredSlice.label || '').slice(0, 14) : 'MEMORIES'}
              </text>
            </svg>

            {/* Floating Bklit Tooltip */}
            {hoveredSlice && (
              <div className="pointer-events-none absolute top-2 right-2 rounded-xl border border-white/[0.12] bg-[#0b0c10]/95 backdrop-blur-xl px-3 py-2 shadow-xl max-w-[210px]">
                <div className="flex items-center gap-1.5">
                  <span className="size-2 rounded-full shrink-0" style={{ background: hoveredSlice.color }} />
                  <span className="text-[12px] font-medium text-foreground truncate">{hoveredSlice.label}</span>
                </div>
                <div className="mt-0.5 font-mono text-[10.5px] text-muted-foreground truncate">
                  {hoveredSlice.sub}
                </div>
              </div>
            )}
          </div>

          {/* Domain Legend */}
          <div className="flex flex-wrap gap-1.5 pt-2 border-t border-white/[0.07]">
            {sunburstData.hubsOut.map((h) => (
              <button
                key={h.id}
                type="button"
                onClick={() => {
                  setFocusedHubKey((cur) => (cur === h.key ? null : h.key))
                  onSelectNode(h.id)
                }}
                className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] border transition-colors cursor-pointer ${
                  focusedHubKey === h.key
                    ? 'border-white/[0.22] bg-white/[0.09] text-foreground'
                    : 'border-white/[0.08] bg-white/[0.03] text-muted-foreground hover:text-foreground'
                }`}
              >
                <span className="size-1.5 rounded-full" style={{ background: h.color }} />
                <span>{h.key}</span>
                <span className="font-mono text-[10px] opacity-70">{h.count}</span>
              </button>
            ))}
          </div>
        </div>

        {/* Bklit Radar Chart + Type Donut Column */}
        <div className="xl:col-span-6 flex flex-col gap-4">
          {/* Radar Chart */}
          <div data-testid="bklit-radar" className="obsidian-card rounded-2xl p-4">
            <div className="flex items-center justify-between gap-2 mb-1">
              <div>
                <h3 className="text-[13.5px] font-semibold tracking-[-0.01em] text-foreground">
                  Domain Balance Radar
                </h3>
                <p className="text-[11.5px] text-muted-foreground">
                  Memory volume vs average confidence per domain
                </p>
              </div>
              <div className="flex items-center gap-3 text-[10.5px] font-mono">
                <span className="inline-flex items-center gap-1 text-[#f5a623]">
                  <span className="size-2 rounded-full bg-[#f5a623]" /> Volume
                </span>
                <span className="inline-flex items-center gap-1 text-sky-300">
                  <span className="size-2 rounded-full bg-sky-400" /> Confidence
                </span>
              </div>
            </div>

            <div className="flex items-center justify-center">
              <svg viewBox="0 0 300 268" className="w-full max-w-[320px] h-[220px] overflow-visible select-none">
                {/* Concentric Radar Grid */}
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

                {/* Spokes + Axis Labels */}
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
                      onClick={() => {
                        setFocusedHubKey((cur) => (cur === p.key ? null : p.key))
                        onSelectNode(p.id)
                      }}
                      className="fill-[#a1a1aa] hover:fill-[#f4f4f6] text-[10px] font-mono cursor-pointer transition-colors"
                    >
                      {p.key}
                    </text>
                  </g>
                ))}

                {/* Confidence Polygon (Sky) */}
                <polygon
                  points={radarData.confPoly}
                  fill="rgba(56, 189, 248, 0.14)"
                  stroke="#38bdf8"
                  strokeWidth={1.6}
                />
                {/* Volume Polygon (Amber) */}
                <polygon
                  points={radarData.volPoly}
                  fill="rgba(245, 166, 35, 0.18)"
                  stroke="#f5a623"
                  strokeWidth={1.75}
                />

                {/* Interactive Vertices */}
                {radarData.points.map((p) => (
                  <circle
                    key={`dot-${p.id}`}
                    cx={p.volPt.x}
                    cy={p.volPt.y}
                    r={3.5}
                    fill="#f5a623"
                    stroke="#09090b"
                    strokeWidth={1.2}
                    className="cursor-pointer"
                    onClick={() => onSelectNode(p.id)}
                  />
                ))}
              </svg>
            </div>
          </div>

          {/* Composable Memory Type Ring */}
          <div data-testid="bklit-ring" className="obsidian-card rounded-2xl p-4 flex items-center gap-4">
            <svg viewBox="0 0 120 120" className="w-[104px] h-[104px] shrink-0 select-none">
              {typeRingData.map((s) => (
                <path
                  key={s.type}
                  d={ringSectorPath(60, 60, 34, hoveredType === s.type ? 54 : 50, s.start, s.end)}
                  fill={s.color}
                  fillOpacity={!hoveredType || hoveredType === s.type ? 0.88 : 0.3}
                  stroke="#09090b"
                  strokeWidth={1.2}
                  className="transition-[fill-opacity,d] duration-150 cursor-pointer"
                  onMouseEnter={() => setHoveredType(s.type)}
                  onMouseLeave={() => setHoveredType(null)}
                />
              ))}
              <text x={60} y={58} textAnchor="middle" className="fill-[#f4f4f6] text-[14px] font-mono font-semibold">
                {hoveredType
                  ? `${typeRingData.find((x) => x.type === hoveredType)?.pct ?? 0}%`
                  : typeRingData.length}
              </text>
              <text x={60} y={72} textAnchor="middle" className="fill-[#7e808a] text-[8.5px] font-mono uppercase">
                {hoveredType || 'TYPES'}
              </text>
            </svg>

            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="text-[13px] font-semibold text-foreground">Memory Composition</div>
              <div className="flex flex-wrap gap-1.5">
                {typeRingData.map((s) => (
                  <span
                    key={s.type}
                    onMouseEnter={() => setHoveredType(s.type)}
                    onMouseLeave={() => setHoveredType(null)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 text-[11px] font-mono text-muted-foreground"
                  >
                    <span className="size-1.5 rounded-full" style={{ background: s.color }} />
                    <span className="capitalize text-foreground/90">{s.type}</span>
                    <span>{s.count}</span>
                  </span>
                ))}
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Bottom Interactive Bklit Confidence Bars (Click any item to inspect & edit) */}
      <div className="obsidian-card rounded-2xl p-4 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="text-[13.5px] font-semibold tracking-[-0.01em] text-foreground">
              Ranked Memory Strength &amp; Confidence ({displayMemories.length})
            </h3>
            <p className="text-[11.5px] text-muted-foreground">
              Select any record to edit content, inspect triples, or delete
            </p>
          </div>
        </div>

        {rankedMemories.length === 0 ? (
          <div className="rounded-xl border border-dashed border-white/[0.1] bg-black/30 py-6 text-center text-[12px] text-muted-foreground">
            No matching memories found. Try clearing your filter or search query.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {rankedMemories.map((n) => {
              const confPct = Math.round((n.confidence ?? 0.9) * 100)
              const color = HUB_COLORS[n.hub_key] || '#38bdf8'
              const isSelected = selectedId === n.id
              return (
                <button
                  key={n.id}
                  type="button"
                  onClick={() => onSelectNode(n.id)}
                  className={`sunday-press text-left rounded-xl border p-3 transition-colors cursor-pointer ${
                    isSelected
                      ? 'border-white/[0.22] bg-white/[0.08]'
                      : 'border-white/[0.08] bg-white/[0.025] hover:bg-white/[0.05] hover:border-white/[0.14]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-[12.5px] font-medium text-foreground truncate">
                      <span className="size-2 rounded-full shrink-0" style={{ background: color }} />
                      <span className="truncate">{n.label}</span>
                    </span>
                    <span className="font-mono text-[11px] tabular-nums text-muted-foreground shrink-0">
                      {n.hub_key} · {confPct}%
                    </span>
                  </div>
                  <p className="text-[11.5px] text-muted-foreground truncate mt-1">{n.content}</p>
                  <div className="mt-2 h-1.5 w-full rounded-full bg-black/50 overflow-hidden">
                    <div
                      className="h-full rounded-full transition-[width] duration-300"
                      style={{ width: `${Math.min(100, Math.max(8, confPct))}%`, background: color }}
                    />
                  </div>
                </button>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
