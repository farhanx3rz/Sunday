import * as THREE from 'three'
import type { MemoryGraphEdge, MemoryGraphNode } from '../../types'

export interface VirtualClusterInfo {
  id: string
  label: string
  hubKey: string
  category: string
  theme: string
  childNodes: MemoryGraphNode[]
}

export type LayoutNodeKind = 'root' | 'hub' | 'cluster' | 'memory' | 'profile'

export interface LayoutNode3D {
  id: string
  parentId?: string
  kind: LayoutNodeKind
  label: string
  x: number
  y: number
  z: number
  radius3D: number
  accent: 'orange' | 'blue' | 'neutral'
  hubKey: string
  category: string
  childCount: number
  connectionCount: number
  active: boolean
  subdued: boolean
  selected: boolean
  seed: number
  index: number
  node?: MemoryGraphNode
  cluster?: VirtualClusterInfo
}

export interface LayoutEdge3D {
  id: string
  sourceId: string
  targetId: string
  x1: number
  y1: number
  z1: number
  x2: number
  y2: number
  z2: number
  kind: 'hub_spoke' | 'cluster_branch' | 'leaf_tendril' | 'relation'
  accent: 'orange' | 'blue' | 'neutral'
  active: boolean
  subdued: boolean
  seed: number
  label?: string
}

export interface ScreenProjectedNode {
  id: string
  kind: LayoutNodeKind
  label: string
  x: number
  y: number
  zDepth: number
  screenRadius: number
  accent: 'orange' | 'blue' | 'neutral'
  hubKey: string
  category: string
  childCount: number
  connectionCount: number
  active: boolean
  subdued: boolean
  selected: boolean
  visible: boolean
  labelVisible: boolean
  node?: MemoryGraphNode
  cluster?: VirtualClusterInfo
}

export interface GraphLayoutInput {
  rootNode: MemoryGraphNode
  hubNodes: MemoryGraphNode[]
  clustersByHub: Map<string, VirtualClusterInfo[]>
  allEdges: MemoryGraphEdge[]
  expandedHubs: Record<string, boolean>
  expandedClusters: Record<string, boolean>
  expandedClusterOverflow: Record<string, boolean>
  expandAllActive: boolean
  isSearchActive: boolean
  isCategoryActive: boolean
  showCobwebLinks: boolean
}

export interface GraphLayoutResult {
  nodes: LayoutNode3D[]
  nodeMap: Map<string, LayoutNode3D>
  edges: LayoutEdge3D[]
  boundingRadius: number
}

// Figma Make constellation coordinates around origin (-0.35, 0.1, 0.4) at z~15.8 camera distance
const HUB_POSITIONS_3D: Record<string, [number, number, number]> = {
  Projects: [-2.4, 2.8, -0.5],
  'Tech & Tools': [-4.0, 0.5, 0.3],
  Interests: [3.1, 1.0, 0.7],
  Academics: [2.6, -2.5, -0.5],
  Personal: [-0.4, -3.0, 0.6],
  Preferences: [-3.6, -1.9, -0.2],
}

function hashSeed(str: string): number {
  let h = 2166136261
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return ((h >>> 0) % 10000) / 10000
}

interface SolverEntry {
  node: LayoutNode3D
  anchorX: number
  anchorY: number
  anchorZ: number
  fixed: boolean
}

export function computeKnowledgeGraphLayout(input: GraphLayoutInput): GraphLayoutResult {
  const {
    rootNode,
    hubNodes,
    clustersByHub,
    allEdges,
    expandedHubs,
    expandedClusters,
    expandedClusterOverflow,
    expandAllActive,
    isSearchActive,
    showCobwebLinks,
  } = input

  const entries: SolverEntry[] = []
  const nodeMap = new Map<string, LayoutNode3D>()
  const rawEdges: Array<{
    id: string
    sourceId: string
    targetId: string
    kind: LayoutEdge3D['kind']
    accent: LayoutEdge3D['accent']
    seed: number
    label?: string
  }> = []

  const edgeDegree = new Map<string, number>()
  for (const e of allEdges) {
    edgeDegree.set(e.source, (edgeDegree.get(e.source) ?? 0) + 1)
    edgeDegree.set(e.target, (edgeDegree.get(e.target) ?? 0) + 1)
  }

  const rootLayout: LayoutNode3D = {
    id: rootNode.id,
    kind: 'root',
    label: rootNode.label,
    x: -0.35,
    y: 0.1,
    z: 0.4,
    radius3D: 0.24,
    accent: 'orange',
    hubKey: 'Root',
    category: 'Person',
    childCount: hubNodes.length,
    connectionCount: Math.max(hubNodes.length, edgeDegree.get(rootNode.id) ?? 0),
    active: true,
    subdued: false,
    selected: false,
    seed: 0.13,
    index: 0,
    node: rootNode,
  }
  entries.push({ node: rootLayout, anchorX: rootLayout.x, anchorY: rootLayout.y, anchorZ: rootLayout.z, fixed: true })
  nodeMap.set(rootLayout.id, rootLayout)

  // Level 1: Domain Spheres
  hubNodes.forEach((h, hIdx) => {
    const fallbackAngle = (hIdx / Math.max(1, hubNodes.length)) * Math.PI * 2
    const base = HUB_POSITIONS_3D[h.label] ?? [
      Math.cos(fallbackAngle) * 3.4,
      Math.sin(fallbackAngle) * 2.8,
      (hIdx % 2 === 0 ? 1 : -1) * 0.45,
    ]
    const hubClusters = clustersByHub.get(h.label) ?? []
    const isExpanded = Boolean(expandedHubs[h.label])
    const leafTotal = hubClusters.reduce((acc, c) => acc + c.childNodes.length, 0)
    const expansionPush = expandAllActive ? 1.24 : isExpanded ? 1.06 : 1.0
    const hx = base[0] * expansionPush
    const hy = base[1] * expansionPush
    const hz = base[2] * (expandAllActive ? 1.15 : 1.0)
    const accent: LayoutNode3D['accent'] = h.theme === 'orange' ? 'orange' : 'blue'

    const hubLayout: LayoutNode3D = {
      id: h.id,
      parentId: rootNode.id,
      kind: 'hub',
      label: h.label,
      x: hx,
      y: hy,
      z: hz,
      radius3D: 0.135,
      accent,
      hubKey: h.label,
      category: h.category,
      childCount: leafTotal,
      connectionCount: Math.max(leafTotal, hubClusters.length, edgeDegree.get(h.id) ?? 0),
      active: isExpanded,
      subdued: false,
      selected: false,
      seed: hashSeed(h.id),
      index: entries.length,
      node: h,
    }
    entries.push({ node: hubLayout, anchorX: hx, anchorY: hy, anchorZ: hz, fixed: false })
    nodeMap.set(hubLayout.id, hubLayout)

    rawEdges.push({
      id: `spoke:${rootNode.id}->${h.id}`,
      sourceId: rootNode.id,
      targetId: h.id,
      kind: 'hub_spoke',
      accent,
      seed: hubLayout.seed,
    })

    if (!isExpanded || hubClusters.length === 0) return

    // Level 2: Outward-hemisphere fan for subtopics (never folding inward toward root)
    const baseAngle = Math.atan2(hy - rootLayout.y, hx - rootLayout.x)
    const clusterCount = hubClusters.length
    const clusterSpread = Math.min(1.85, 0.54 * Math.max(1, clusterCount - 1) + 0.14)
    const clusterStart = baseAngle + clusterSpread / 2

    hubClusters.forEach((cl, cIdx) => {
      const cAngle =
        clusterCount === 1
          ? baseAngle
          : clusterStart - (clusterSpread * cIdx) / Math.max(1, clusterCount - 1)
      const cDist = (expandAllActive ? 2.45 : 2.05) + (cIdx % 2) * 0.28
      const zStep = clusterCount === 1 ? 0 : (cIdx / (clusterCount - 1) - 0.5) * 1.4
      const cx = hx + cDist * Math.cos(cAngle)
      const cy = hy + cDist * Math.sin(cAngle)
      const cz = hz + zStep * 0.65
      const clExpanded = Boolean(expandedClusters[cl.id])
      const clAccent: LayoutNode3D['accent'] = cl.theme === 'orange' ? 'orange' : 'blue'

      const clusterLayout: LayoutNode3D = {
        id: cl.id,
        parentId: h.id,
        kind: 'cluster',
        label: cl.label,
        x: cx,
        y: cy,
        z: cz,
        radius3D: 0.068,
        accent: clAccent,
        hubKey: h.label,
        category: cl.category,
        childCount: cl.childNodes.length,
        connectionCount: cl.childNodes.length,
        active: clExpanded || cIdx === 0,
        subdued: false,
        selected: false,
        seed: hashSeed(cl.id),
        index: entries.length,
        cluster: cl,
      }
      entries.push({ node: clusterLayout, anchorX: cx, anchorY: cy, anchorZ: cz, fixed: false })
      nodeMap.set(clusterLayout.id, clusterLayout)

      rawEdges.push({
        id: `cluster-edge:${h.id}->${cl.id}`,
        sourceId: h.id,
        targetId: cl.id,
        kind: 'cluster_branch',
        accent: clAccent,
        seed: clusterLayout.seed,
      })

      if (!clExpanded || cl.childNodes.length === 0) return

      // Level 3: Outward multi-shell fan for leaf memories (max spread 1.65 rad so siblings never wrap into hub)
      const showAllLeaves = expandAllActive || isSearchActive || Boolean(expandedClusterOverflow[cl.id])
      const maxPerCluster = showAllLeaves ? cl.childNodes.length : 8
      const visibleLeaves = cl.childNodes.slice(0, maxPerCluster)
      const leafCount = visibleLeaves.length
      const perShell = 6
      const leafSpread = Math.min(1.65, 0.32 * Math.min(perShell, Math.max(1, leafCount - 1)) + 0.14)

      visibleLeaves.forEach((leaf, lIdx) => {
        const ringIdx = Math.floor(lIdx / perShell)
        const inRingCount = Math.min(perShell, leafCount - ringIdx * perShell)
        const inRingPos = lIdx % perShell
        const ringOffset = ringIdx % 2 === 1 ? 0.12 : 0
        const lAngle =
          inRingCount === 1
            ? cAngle + ringOffset
            : cAngle + leafSpread / 2 - (leafSpread * inRingPos) / Math.max(1, inRingCount - 1) + ringOffset
        const lDist = 1.28 + ringIdx * 0.68 + (inRingPos % 2) * 0.22
        const lz = cz + Math.sin((lIdx + 1) * 2.39996) * (0.55 + ringIdx * 0.2)
        const lx = cx + lDist * Math.cos(lAngle)
        const ly = cy + lDist * Math.sin(lAngle)

        const imp = Math.max(0, Math.min(1, leaf.importance ?? 0.75))
        const radius3D = 0.036 + imp * 0.018
        const leafAccent: LayoutNode3D['accent'] = leaf.theme === 'orange' ? 'orange' : 'blue'
        const deg = Math.max(1, (edgeDegree.get(leaf.id) ?? 0) + 1)

        const leafLayout: LayoutNode3D = {
          id: leaf.id,
          parentId: cl.id,
          kind: leaf.kind,
          label: leaf.label,
          x: lx,
          y: ly,
          z: lz,
          radius3D,
          accent: leafAccent,
          hubKey: leaf.hub_key,
          category: leaf.category,
          childCount: 0,
          connectionCount: deg,
          active: false,
          subdued: false,
          selected: false,
          seed: hashSeed(leaf.id),
          index: entries.length,
          node: leaf,
        }
        entries.push({ node: leafLayout, anchorX: lx, anchorY: ly, anchorZ: lz, fixed: false })
        nodeMap.set(leafLayout.id, leafLayout)

        rawEdges.push({
          id: `leaf-edge:${cl.id}->${leaf.id}`,
          sourceId: cl.id,
          targetId: leaf.id,
          kind: 'leaf_tendril',
          accent: leafAccent,
          seed: leafLayout.seed,
        })
      })
    })
  })

  // 40-Iteration 3D + Anisotropic Label-Band Repulsion Solver (zero overlapping when extended)
  const nLen = entries.length
  const ITERS = 40
  for (let iter = 0; iter < ITERS; iter++) {
    const springStrength = iter < ITERS - 8 ? 0.05 : 0.012
    for (let i = 0; i < nLen; i++) {
      const a = entries[i]
      if (!a.fixed) {
        a.node.x += (a.anchorX - a.node.x) * springStrength
        a.node.y += (a.anchorY - a.node.y) * springStrength
        a.node.z += (a.anchorZ - a.node.z) * springStrength
      }
    }

    for (let i = 0; i < nLen; i++) {
      const a = entries[i]
      for (let j = i + 1; j < nLen; j++) {
        const b = entries[j]
        const dx = b.node.x - a.node.x
        const dy = b.node.y - a.node.y
        const dz = b.node.z - a.node.z

        const isRootPair = a.node.kind === 'root' || b.node.kind === 'root'
        const isHubPair = a.node.kind === 'hub' || b.node.kind === 'hub'
        const isClusterPair = a.node.kind === 'cluster' && b.node.kind === 'cluster'
        const minDist3D = isRootPair
          ? 1.75
          : isHubPair
          ? 1.32
          : isClusterPair
          ? 1.02
          : 0.72

        const distSq3D = dx * dx + dy * dy + dz * dz + 1e-6
        const dist3D = Math.sqrt(distSq3D)
        if (dist3D < minDist3D) {
          const push = ((minDist3D - dist3D) / dist3D) * 0.44
          const px = dx * push
          const py = dy * push
          const pz = dz * push
          if (!a.fixed && !b.fixed) {
            const wa = b.node.kind === 'hub' ? 0.76 : 0.5
            const wb = 1 - wa
            a.node.x -= px * wa
            a.node.y -= py * wa
            a.node.z -= pz * wa
            b.node.x += px * wb
            b.node.y += py * wb
            b.node.z += pz * wb
          } else if (a.fixed) {
            b.node.x += px
            b.node.y += py
            b.node.z += pz
          } else if (b.fixed) {
            a.node.x -= px
            a.node.y -= py
            a.node.z -= pz
          }
        }

        // Anisotropic XY clearance for labels placed beneath spheres
        if (a.node.kind !== 'root' && b.node.kind !== 'root') {
          const bandX = a.node.kind === 'hub' || b.node.kind === 'hub' ? 1.45 : 1.18
          const bandY = 0.44
          if (Math.abs(dx) < bandX && Math.abs(dy) < bandY) {
            const signY = dy >= 0 ? 1 : -1
            const yOverlap = (bandY - Math.abs(dy)) * 0.38
            const xNudge = (dx >= 0 ? 1 : -1) * (bandX - Math.abs(dx)) * 0.1
            if (!a.fixed) {
              a.node.y -= signY * yOverlap * 0.5
              a.node.x -= xNudge * 0.5
            }
            if (!b.fixed) {
              b.node.y += signY * yOverlap * 0.5
              b.node.x += xNudge * 0.5
            }
          }
        }
      }
    }
  }

  // Subtle cross-domain Cognee links
  if (showCobwebLinks) {
    for (const rel of allEdges) {
      if (rel.kind !== 'relation' && rel.kind !== 'cobweb') continue
      const src = nodeMap.get(rel.source)
      const tgt = nodeMap.get(rel.target)
      if (!src || !tgt) continue
      rawEdges.push({
        id: rel.id,
        sourceId: src.id,
        targetId: tgt.id,
        kind: 'relation',
        accent: rel.kind === 'relation' ? 'orange' : 'blue',
        seed: (src.seed + tgt.seed) * 0.5,
        label: rel.relation_type,
      })
    }
  }

  let boundingRadius = 4.6
  for (const n of nodeMap.values()) {
    const r = Math.hypot(n.x, n.y, n.z) + n.radius3D + 0.85
    if (r > boundingRadius) boundingRadius = r
  }

  const edges: LayoutEdge3D[] = []
  for (const e of rawEdges) {
    const s = nodeMap.get(e.sourceId)
    const t = nodeMap.get(e.targetId)
    if (!s || !t) continue
    edges.push({
      id: e.id,
      sourceId: s.id,
      targetId: t.id,
      x1: s.x,
      y1: s.y,
      z1: s.z,
      x2: t.x,
      y2: t.y,
      z2: t.z,
      kind: e.kind,
      accent: e.accent,
      active: e.kind !== 'relation',
      subdued: e.kind === 'relation',
      seed: e.seed,
      label: e.label,
    })
  }

  return {
    nodes: Array.from(nodeMap.values()),
    nodeMap,
    edges,
    boundingRadius,
  }
}

export function computeActiveBranchState(params: {
  layout: GraphLayoutResult
  clustersByHub: Map<string, VirtualClusterInfo[]>
  hubNodes: MemoryGraphNode[]
  expandedHubs: Record<string, boolean>
  expandedClusters: Record<string, boolean>
  rootId: string
  selectedId: string | null
  hoveredId: string | null
  isSearchActive: boolean
  isCategoryActive: boolean
}): { activeIds: Set<string>; activeEdgeCount: number } {
  const {
    layout,
    clustersByHub,
    hubNodes,
    expandedHubs,
    expandedClusters,
    rootId,
    selectedId,
    hoveredId,
    isSearchActive,
    isCategoryActive,
  } = params

  const focusId = hoveredId || selectedId
  const activeIds = new Set<string>([rootId])

  if (isSearchActive || isCategoryActive) {
    for (const n of layout.nodes) activeIds.add(n.id)
  } else if (focusId && focusId !== rootId) {
    activeIds.add(focusId)
    const focusNode = layout.nodeMap.get(focusId)
    if (focusNode) {
      if (focusNode.kind === 'hub') {
        const clusters = clustersByHub.get(focusNode.hubKey) ?? []
        clusters.forEach((c) => {
          activeIds.add(c.id)
          if (expandedClusters[c.id]) {
            c.childNodes.forEach((leaf) => {
              if (layout.nodeMap.has(leaf.id)) activeIds.add(leaf.id)
            })
          }
        })
      } else if (focusNode.kind === 'cluster' && focusNode.cluster) {
        const hubId = hubNodes.find((h) => h.label === focusNode.hubKey)?.id
        if (hubId) activeIds.add(hubId)
        focusNode.cluster.childNodes.forEach((leaf) => {
          if (layout.nodeMap.has(leaf.id)) activeIds.add(leaf.id)
        })
      } else {
        const hubId = hubNodes.find((h) => h.label === focusNode.hubKey)?.id
        if (hubId) activeIds.add(hubId)
        const clId = `cluster:${focusNode.hubKey}:${(focusNode.node?.sub_cluster || 'General').trim()}`
        if (layout.nodeMap.has(clId)) activeIds.add(clId)
        for (const e of layout.edges) {
          if (e.sourceId === focusId) activeIds.add(e.targetId)
          if (e.targetId === focusId) activeIds.add(e.sourceId)
        }
      }
    }
  } else {
    for (const h of hubNodes) {
      if (expandedHubs[h.label]) {
        activeIds.add(h.id)
        const clusters = clustersByHub.get(h.label) ?? []
        clusters.forEach((c) => {
          if (layout.nodeMap.has(c.id)) activeIds.add(c.id)
          if (expandedClusters[c.id]) {
            c.childNodes.forEach((leaf) => {
              if (layout.nodeMap.has(leaf.id)) activeIds.add(leaf.id)
            })
          }
        })
      }
    }
  }

  let activeEdgeCount = 0
  for (const e of layout.edges) {
    if (activeIds.has(e.sourceId) && activeIds.has(e.targetId)) {
      activeEdgeCount++
    }
  }

  return { activeIds, activeEdgeCount: Math.max(1, activeEdgeCount) }
}

const _projTmp = new THREE.Vector3()

export function projectLayoutToScreen(
  nodes: LayoutNode3D[],
  camera: THREE.Camera,
  worldMatrix: THREE.Matrix4,
  width: number,
  height: number,
  flat2D = false,
  livePositions?: Map<string, THREE.Vector3>,
  activeIds?: Set<string>,
  selectedId?: string | null,
  hoveredId?: string | null,
): ScreenProjectedNode[] {
  const safeW = Math.max(1, width)
  const safeH = Math.max(1, height)
  const projected: ScreenProjectedNode[] = []

  const tanHalf =
    camera instanceof THREE.PerspectiveCamera
      ? Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))
      : 0.39

  for (const n of nodes) {
    const live = livePositions?.get(n.id)
    const wx = live ? live.x : n.x
    const wy = live ? live.y : n.y
    const wz = flat2D ? 0 : live ? live.z : n.z

    _projTmp.set(wx, wy, wz).applyMatrix4(worldMatrix)
    const camDist = Math.max(0.5, _projTmp.distanceTo(camera.position))
    _projTmp.project(camera)

    const visible = _projTmp.z >= -1 && _projTmp.z <= 1
    const sx = (_projTmp.x * 0.5 + 0.5) * safeW
    const sy = (-_projTmp.y * 0.5 + 0.5) * safeH
    const pxScale = safeH / (2 * camDist * Math.max(0.1, tanHalf))
    const screenRadius = Math.max(
      n.kind === 'root' ? 14 : n.kind === 'hub' ? 9 : n.kind === 'cluster' ? 5 : 3.5,
      n.radius3D * pxScale,
    )
    const isActive = activeIds ? activeIds.has(n.id) : n.active
    const isSelected = selectedId === n.id

    projected.push({
      id: n.id,
      kind: n.kind,
      label: n.label,
      x: sx,
      y: sy,
      zDepth: _projTmp.z,
      screenRadius,
      accent: n.accent,
      hubKey: n.hubKey,
      category: n.category,
      childCount: n.childCount,
      connectionCount: n.connectionCount,
      active: isActive,
      subdued: !isActive,
      selected: isSelected,
      visible,
      labelVisible: true,
      node: n.node,
      cluster: n.cluster,
    })
  }

  // Priority-based screen-space label de-overlapping + subtle vertical nudge
  const priorityScore = (p: ScreenProjectedNode) => {
    if (p.selected || p.id === hoveredId) return 5
    if (p.kind === 'root') return 4
    if (p.kind === 'hub') return 3
    if (p.kind === 'cluster') return 2
    return p.active ? 1 : 0
  }

  const labelOrder = [...projected].sort((a, b) => {
    const pa = priorityScore(a)
    const pb = priorityScore(b)
    if (pa !== pb) return pb - pa
    return a.zDepth - b.zDepth
  })

  const occupiedBoxes: Array<{ l: number; r: number; t: number; b: number }> = []
  for (const p of labelOrder) {
    if (!p.visible) {
      p.labelVisible = false
      continue
    }
    const isPriority =
      p.kind === 'root' || p.kind === 'hub' || p.kind === 'cluster' || p.selected || p.id === hoveredId
    const halfW = Math.max(36, Math.min(20, p.label.length) * 3.6 + 8)
    const labelYOffset = p.kind === 'root' ? 21 : p.kind === 'hub' ? 14 : 10
    const box = {
      l: p.x - halfW,
      r: p.x + halfW,
      t: p.y + labelYOffset - 7,
      b: p.y + labelYOffset + 9,
    }

    const collides = occupiedBoxes.some(
      (ob) => !(box.r < ob.l || box.l > ob.r || box.b < ob.t || box.t > ob.b),
    )
    if (collides && !isPriority) {
      p.labelVisible = false
      continue
    }
    occupiedBoxes.push(box)
  }

  return projected
}
