import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowDownLeft,
  ArrowUpRight,
  AudioLines,
  BookOpen,
  Box,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Command,
  Cpu,
  Focus,
  FolderKanban,
  GitBranch,
  Heart,
  Layers,
  List,
  Maximize2,
  MessageCircle,
  Minus,
  Network,
  Plus,
  RefreshCw,
  Search,
  Share2,
  Shield,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  User,
  X,
} from 'lucide-react'
import { apiClient } from '../services/apiClient'
import { parseUtcDate } from '../types'
import type { MemoryGraphNode, MemoryGraphResponse } from '../types'
import {
  computeActiveBranchState,
  computeKnowledgeGraphLayout,
  type LayoutNode3D,
  type VirtualClusterInfo,
} from './memory/memoryGraphLayout'
import { MemoryGraph3DScene, type DimensionMode } from './memory/MemoryGraph3DScene'
import { MemoryBklitAtlas } from './memory/MemoryBklitAtlas'

interface MemoryGraphPanelProps {
  authenticated: boolean
  backendUrl: string
  userName?: string
  syncNonce?: number
}

type CategoryFilter = 'All' | 'Person' | 'Project' | 'Topic' | 'Goal'
type ViewMode = 'atlas' | 'graph' | 'list' | 'hermes'

const HUB_DESCRIPTIONS: Record<string, string> = {
  Projects: 'Ideas in motion. Architecture, active builds, roadmaps, and system links for Sunday.',
  Interests: 'The things that spark your curiosity. Topics you return to, explore, and make your own.',
  'Tech & Tools': 'The tools, systems, models, and technologies that help you think and create.',
  Preferences: 'Your own way of doing things. The principles that help Sunday understand you better.',
  Personal: 'The core identity, people, values, and moments that make you who you are.',
  Academics: 'Knowledge you are gathering. Studies, discoveries, and questions leading forward.',
}

const HUB_CATEGORY_MATCH: Record<CategoryFilter, string[] | null> = {
  All: null,
  Person: ['Personal', 'Preferences'],
  Project: ['Projects'],
  Topic: ['Interests', 'Tech & Tools', 'Academics'],
  Goal: ['Preferences', 'Projects'],
}

const HUB_ACCENT_COLORS: Record<string, string> = {
  Root: '#f5a623',
  Interests: '#38bdf8',
  Projects: '#4cc38a',
  'Tech & Tools': '#818cf8',
  Personal: '#f472b6',
  Academics: '#2dd4bf',
  Preferences: '#fbbf24',
}

function HubGlyph({ hubKey, size = 18 }: { hubKey: string; size?: number }) {
  if (hubKey === 'Interests') return <Heart size={size} strokeWidth={1.5} className="text-[#38bdf8]" />
  if (hubKey === 'Projects') return <FolderKanban size={size} strokeWidth={1.5} className="text-[#4cc38a]" />
  if (hubKey === 'Preferences') return <SlidersHorizontal size={size} strokeWidth={1.5} className="text-[#fbbf24]" />
  if (hubKey === 'Tech & Tools') return <Cpu size={size} strokeWidth={1.5} className="text-[#818cf8]" />
  if (hubKey === 'Personal' || hubKey === 'Root') return <User size={size} strokeWidth={1.5} className="text-[#f472b6]" />
  return <GitBranch size={size} strokeWidth={1.5} className="text-[#2dd4bf]" />
}

export const MemoryGraphPanel: React.FC<MemoryGraphPanelProps> = ({
  authenticated,
  backendUrl,
  userName = 'Farhan',
  syncNonce = 0,
}) => {
  const [graph, setGraph] = useState<MemoryGraphResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [cognifying, setCognifying] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>('All')
  const [filterDropdownOpen, setFilterDropdownOpen] = useState(false)
  const [viewMode, setViewMode] = useState<ViewMode>('atlas')
  const lastMainViewRef = useRef<'atlas' | 'graph' | 'list'>('atlas')
  const selectMainView = useCallback((next: 'atlas' | 'graph' | 'list') => {
    lastMainViewRef.current = next
    setViewMode(next)
  }, [])
  const [dimensionMode, setDimensionMode] = useState<DimensionMode>('3d')
  const [expandedHubs, setExpandedHubs] = useState<Record<string, boolean>>({})
  const [expandedClusters, setExpandedClusters] = useState<Record<string, boolean>>({})
  const [expandedClusterOverflow, setExpandedClusterOverflow] = useState<Record<string, boolean>>({})
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [inspectorOpen, setInspectorOpen] = useState(true)
  const [hoveredId, setHoveredId] = useState<string | null>(null)
  const [showCobwebLinks, setShowCobwebLinks] = useState(true)
  const [expandAllActive, setExpandAllActive] = useState(false)
  const [motionPaused, setMotionPaused] = useState(false)
  const [zoomPct, setZoomPct] = useState(100)
  const [webglActive, setWebglActive] = useState(true)
  const [viewportSize, setViewportSize] = useState({ width: 760, height: 560 })

  // Modal & Edit state
  const [addModalOpen, setAddModalOpen] = useState(false)
  const [newContent, setNewContent] = useState('')
  const [newMemoryType, setNewMemoryType] = useState('semantic')
  const [newProjectTag, setNewProjectTag] = useState('')
  const [newRelationTarget, setNewRelationTarget] = useState('')
  const [saving, setSaving] = useState(false)
  const [editingContent, setEditingContent] = useState('')
  const [editingSaving, setEditingSaving] = useState(false)

  // Hermes block editor state
  const [hermesBlocks, setHermesBlocks] = useState<Record<string, string>>({
    human: '',
    active_goals: '',
    persona: '',
    scratchpad: '',
  })
  const [hermesSavingKey, setHermesSavingKey] = useState<string | null>(null)

  const didAutoExpandRef = useRef(false)
  const stageWrapRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const sceneRef = useRef<MemoryGraph3DScene | null>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const filterDropdownRef = useRef<HTMLDivElement>(null)
  const nodeElementsRef = useRef(new Map<string, HTMLElement>())
  const edgeElementsRef = useRef(new Map<string, SVGPathElement>())
  const handleSelectByIdRef = useRef<(id: string) => void>(() => { })
  const handleExpandByIdRef = useRef<(id: string) => void>(() => { })

  const registerNodeRef = useCallback((id: string, el: HTMLElement | null) => {
    if (el) nodeElementsRef.current.set(id, el)
    else nodeElementsRef.current.delete(id)
    sceneRef.current?.registerNodeElement(id, el)
  }, [])

  const registerEdgeRef = useCallback((id: string, el: SVGPathElement | null) => {
    if (el) edgeElementsRef.current.set(id, el)
    else edgeElementsRef.current.delete(id)
    sceneRef.current?.registerFallbackEdgeElement(id, el)
  }, [])

  const fetchGraph = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    setError(null)
    try {
      const res = await apiClient.request('/memory/graph', { baseUrl: backendUrl })
      if (!res.ok) throw new Error(`Failed to fetch memory graph (${res.status})`)
      const data: MemoryGraphResponse = await res.json()
      setGraph(data)
      sceneRef.current?.triggerActivityPulse(0.85)
      if (data.core_memory_blocks) {
        setHermesBlocks({
          human: data.core_memory_blocks.human ?? '',
          active_goals: data.core_memory_blocks.active_goals ?? '',
          persona: data.core_memory_blocks.persona ?? '',
          scratchpad: data.core_memory_blocks.scratchpad ?? '',
        })
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load memory graph')
    } finally {
      setLoading(false)
    }
  }, [authenticated, backendUrl])

  useEffect(() => {
    void fetchGraph()
  }, [fetchGraph, syncNonce])

  // Keyboard shortcut Cmd/Ctrl + K -> focus search, Escape -> close modal/dropdown
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === 'k') {
        ev.preventDefault()
        searchInputRef.current?.focus()
      } else if (ev.key === 'Escape') {
        setAddModalOpen(false)
        setFilterDropdownOpen(false)
      }
    }
    const onPointerDown = (ev: MouseEvent) => {
      if (filterDropdownRef.current && !filterDropdownRef.current.contains(ev.target as Node)) {
        setFilterDropdownOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    window.addEventListener('mousedown', onPointerDown)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('mousedown', onPointerDown)
    }
  }, [])

  const allNodes = graph?.nodes ?? []
  const allEdges = graph?.edges ?? []
  const allNodesById = useMemo(() => new Map(allNodes.map((n) => [n.id, n])), [allNodes])
  const allLeafNodes = useMemo(
    () => allNodes.filter((n) => n.kind === 'memory' || n.kind === 'profile'),
    [allNodes],
  )
  const hubNodes = useMemo(() => allNodes.filter((n) => n.kind === 'hub'), [allNodes])
  const rootNode = useMemo<MemoryGraphNode>(
    () =>
      allNodes.find((n) => n.kind === 'root') ?? {
        id: 'root:user',
        label: graph?.user_name || userName,
        kind: 'root',
        hub_key: 'Root',
        category: 'Person',
        theme: 'orange',
        content: `Primary owner profile for ${userName}`,
        memory_type: 'profile',
        confidence: 1,
        importance: 1,
      },
    [allNodes, graph?.user_name, userName],
  )

  const matchingLeafSet = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    const allowedHubs = HUB_CATEGORY_MATCH[categoryFilter]
    const set = new Set<string>()
    for (const n of allLeafNodes) {
      if (allowedHubs && !allowedHubs.includes(n.hub_key)) {
        if (categoryFilter === 'Goal' && n.category.toLowerCase() !== 'goal' && !n.content.toLowerCase().includes('goal')) {
          continue
        }
        if (categoryFilter !== 'Goal') continue
      }
      if (categoryFilter === 'Goal' && allowedHubs) {
        const isGoalOrPref =
          n.category.toLowerCase() === 'goal' ||
          n.hub_key === 'Preferences' ||
          n.content.toLowerCase().includes('goal')
        if (!isGoalOrPref) continue
      }
      if (q) {
        const tripleText = (n.triples || []).map((t) => `${t.subject} ${t.predicate} ${t.object}`).join(' ')
        const entText = (n.entities || []).join(' ')
        const hay = `${n.label} ${n.content} ${n.hub_key} ${n.sub_cluster || ''} ${n.project_tag || ''} ${entText} ${tripleText}`.toLowerCase()
        if (!hay.includes(q)) continue
      }
      set.add(n.id)
    }
    return set
  }, [allLeafNodes, searchQuery, categoryFilter])

  const filteredLeafNodes = useMemo(
    () => allLeafNodes.filter((n) => matchingLeafSet.has(n.id)),
    [allLeafNodes, matchingLeafSet],
  )

  const clustersByHub = useMemo(() => {
    const map = new Map<string, VirtualClusterInfo[]>()
    const bucket = new Map<string, Map<string, MemoryGraphNode[]>>()

    for (const h of hubNodes) bucket.set(h.label, new Map())
    for (const n of filteredLeafNodes) {
      if (!bucket.has(n.hub_key)) bucket.set(n.hub_key, new Map())
      const subMap = bucket.get(n.hub_key)!
      const cLabel = (n.sub_cluster || 'General').trim()
      const list = subMap.get(cLabel) ?? []
      list.push(n)
      subMap.set(cLabel, list)
    }

    for (const [hubKey, subMap] of bucket.entries()) {
      const clusters: VirtualClusterInfo[] = []
      const isOrange = hubKey === 'Preferences'
      for (const [cLabel, children] of subMap.entries()) {
        clusters.push({
          id: `cluster:${hubKey}:${cLabel}`,
          label: cLabel,
          hubKey,
          category: children[0]?.category || 'Topic',
          theme: isOrange ? 'orange' : 'blue',
          childNodes: children,
        })
      }
      map.set(hubKey, clusters)
    }
    return map
  }, [hubNodes, filteredLeafNodes])

  // Initial progressive expansion (Interests -> subtopic -> sample leaves) matching Figma Make default focus
  useEffect(() => {
    if (didAutoExpandRef.current || hubNodes.length === 0 || allLeafNodes.length === 0) return
    didAutoExpandRef.current = true
    const preferredOrder = ['Interests', 'Personal', 'Projects', 'Tech & Tools', 'Preferences', 'Academics']
    const firstPopulated = preferredOrder.find((hk) => (clustersByHub.get(hk)?.length ?? 0) > 0)
    if (firstPopulated) {
      setExpandedHubs({ [firstPopulated]: true })
      const firstCluster = clustersByHub.get(firstPopulated)?.[0]
      if (firstCluster) {
        setExpandedClusters({ [firstCluster.id]: true })
      }
      const hubMatch = hubNodes.find((h) => h.label === firstPopulated)
      setSelectedId(hubMatch?.id ?? rootNode.id)
    } else {
      setSelectedId(rootNode.id)
    }
  }, [hubNodes, allLeafNodes.length, clustersByHub, rootNode.id])

  const activeQueryTrimmed = searchQuery.trim()
  const isSearchActive = activeQueryTrimmed.length > 0
  const isCategoryActive = categoryFilter !== 'All'

  const effectiveExpandedHubs = useMemo(() => {
    if (expandAllActive || isSearchActive || isCategoryActive) {
      const auto: Record<string, boolean> = {}
      for (const h of hubNodes) {
        if ((clustersByHub.get(h.label)?.length ?? 0) > 0) auto[h.label] = true
      }
      return auto
    }
    return expandedHubs
  }, [expandAllActive, isSearchActive, isCategoryActive, hubNodes, clustersByHub, expandedHubs])

  const effectiveExpandedClusters = useMemo(() => {
    if (expandAllActive || isSearchActive) {
      const auto: Record<string, boolean> = {}
      for (const clusters of clustersByHub.values()) {
        for (const cl of clusters) auto[cl.id] = true
      }
      return auto
    }
    if (isCategoryActive) {
      const auto: Record<string, boolean> = {}
      for (const clusters of clustersByHub.values()) {
        if (clusters[0]) auto[clusters[0].id] = true
      }
      return { ...auto, ...expandedClusters }
    }
    return expandedClusters
  }, [expandAllActive, isSearchActive, isCategoryActive, clustersByHub, expandedClusters])

  const layout = useMemo(
    () =>
      computeKnowledgeGraphLayout({
        rootNode,
        hubNodes,
        clustersByHub,
        allEdges,
        expandedHubs: effectiveExpandedHubs,
        expandedClusters: effectiveExpandedClusters,
        expandedClusterOverflow,
        expandAllActive,
        isSearchActive,
        isCategoryActive,
        showCobwebLinks,
      }),
    [
      rootNode,
      hubNodes,
      clustersByHub,
      allEdges,
      effectiveExpandedHubs,
      effectiveExpandedClusters,
      expandedClusterOverflow,
      expandAllActive,
      isSearchActive,
      isCategoryActive,
      showCobwebLinks,
    ],
  )

  const branchState = useMemo(
    () =>
      computeActiveBranchState({
        layout,
        clustersByHub,
        hubNodes,
        expandedHubs: effectiveExpandedHubs,
        expandedClusters: effectiveExpandedClusters,
        rootId: rootNode.id,
        selectedId,
        hoveredId,
        isSearchActive,
        isCategoryActive,
      }),
    [
      layout,
      clustersByHub,
      hubNodes,
      effectiveExpandedHubs,
      effectiveExpandedClusters,
      rootNode.id,
      selectedId,
      hoveredId,
      isSearchActive,
      isCategoryActive,
    ],
  )

  const handleNodeInteraction = useCallback(
    (n: LayoutNode3D) => {
      setSelectedId(n.id)
      setInspectorOpen(true)
      sceneRef.current?.triggerActivityPulse(0.8)

      if (n.kind === 'root') {
        sceneRef.current?.setFocusTarget(n.x, n.y, n.z, 12.2)
        return
      }
      sceneRef.current?.setFocusTarget(n.x, n.y, n.z, n.kind === 'hub' ? 11.2 : 9.4)

      if (n.kind === 'hub') {
        const nextOpen = !effectiveExpandedHubs[n.hubKey]
        if (!expandAllActive) {
          setExpandedHubs(nextOpen ? { [n.hubKey]: true } : {})
          setExpandedClusters({})
        } else {
          setExpandedHubs((prev) => ({ ...prev, [n.hubKey]: nextOpen }))
        }
      } else if (n.kind === 'cluster') {
        const nextOpen = !effectiveExpandedClusters[n.id]
        if (!expandAllActive && nextOpen) {
          setExpandedClusters({ [n.id]: true })
        } else {
          setExpandedClusters((prev) => ({ ...prev, [n.id]: nextOpen }))
        }
        if (nextOpen) {
          setExpandedClusterOverflow((prev) => ({ ...prev, [n.id]: true }))
        }
      }
    },
    [effectiveExpandedHubs, effectiveExpandedClusters, expandAllActive],
  )

  useEffect(() => {
    handleSelectByIdRef.current = (id: string) => {
      const node = layout.nodeMap.get(id)
      if (node) handleNodeInteraction(node)
    }
    handleExpandByIdRef.current = (id: string) => {
      const node = layout.nodeMap.get(id)
      if (!node) return
      if (node.kind === 'hub') {
        setExpandedHubs((prev) => ({ ...prev, [node.hubKey]: !prev[node.hubKey] }))
      } else if (node.kind === 'cluster') {
        setExpandedClusters((prev) => ({ ...prev, [node.id]: !prev[node.id] }))
      }
    }
  }, [layout.nodeMap, handleNodeInteraction])

  useEffect(() => {
    if (viewMode !== 'graph') return
    const wrap = stageWrapRef.current
    const canvas = canvasRef.current
    if (!wrap) return

    const reducedMotion =
      typeof window !== 'undefined' && window.matchMedia
        ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
        : false

    const scene = new MemoryGraph3DScene(canvas, {
      reducedMotion,
      onContextLost: () => setWebglActive(false),
      onNodeSelect: (id) => handleSelectByIdRef.current(id),
      onNodeExpand: (id) => handleExpandByIdRef.current(id),
      onZoomChange: (pct) => setZoomPct(pct),
    })
    sceneRef.current = scene
    setWebglActive(scene.isWebGLEnabled())

    const applySize = () => {
      const rect = wrap.getBoundingClientRect()
      const w = Math.max(320, rect.width > 10 ? rect.width : wrap.clientWidth || 760)
      const h = Math.max(360, rect.height > 10 ? rect.height : wrap.clientHeight || 560)
      setViewportSize({ width: Math.round(w), height: Math.round(h) })
      scene.resize(w, h)
    }

    applySize()
    for (const [id, el] of nodeElementsRef.current.entries()) {
      scene.registerNodeElement(id, el)
    }
    for (const [id, el] of edgeElementsRef.current.entries()) {
      scene.registerFallbackEdgeElement(id, el)
    }
    scene.setDimensionMode(dimensionMode)
    scene.setPaused(motionPaused)
    scene.setInteractionState(branchState.activeIds, selectedId, hoveredId)
    scene.setGraphLayout(layout.nodes, layout.edges, layout.boundingRadius)
    scene.start()

    let ro: ResizeObserver | null = null
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(applySize)
      ro.observe(wrap)
    } else if (typeof window !== 'undefined') {
      window.addEventListener('resize', applySize)
    }

    return () => {
      if (ro) ro.disconnect()
      else if (typeof window !== 'undefined') window.removeEventListener('resize', applySize)
      scene.dispose()
      sceneRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewMode])

  useEffect(() => {
    sceneRef.current?.setInteractionState(branchState.activeIds, selectedId, hoveredId)
  }, [branchState.activeIds, selectedId, hoveredId])

  useEffect(() => {
    sceneRef.current?.setGraphLayout(layout.nodes, layout.edges, layout.boundingRadius)
  }, [layout])

  useEffect(() => {
    sceneRef.current?.setDimensionMode(dimensionMode)
  }, [dimensionMode])

  useEffect(() => {
    sceneRef.current?.setPaused(motionPaused)
  }, [motionPaused])

  useEffect(() => {
    if (isSearchActive) {
      sceneRef.current?.triggerActivityPulse(0.95)
    }
  }, [searchQuery, isSearchActive])

  const selectedLayoutNode = selectedId ? layout.nodeMap.get(selectedId) ?? null : null
  const activeLeafForInspect =
    selectedLayoutNode?.node ?? (selectedId ? allNodesById.get(selectedId) ?? null : null)

  useEffect(() => {
    if (activeLeafForInspect) {
      setEditingContent(activeLeafForInspect.content)
    }
  }, [activeLeafForInspect])

  const inspectorConnections = useMemo(() => {
    if (!selectedId) return []
    const item = layout.nodeMap.get(selectedId)
    if (item?.kind === 'hub') {
      const clusters = clustersByHub.get(item.hubKey) ?? []
      return clusters.map((c) => ({
        id: c.id,
        label: c.label,
        tag: c.category.toLowerCase(),
        count: c.childNodes.length,
        hubKey: c.hubKey,
      }))
    }
    if (item?.kind === 'cluster' && item.cluster) {
      return item.cluster.childNodes.map((n) => ({
        id: n.id,
        label: n.label,
        tag: n.memory_type,
        hubKey: n.hub_key,
      }))
    }
    if (selectedId === rootNode.id) {
      return hubNodes.map((h) => ({
        id: h.id,
        label: h.label,
        tag: h.category.toLowerCase(),
        count: (clustersByHub.get(h.label) ?? []).reduce((acc, c) => acc + c.childNodes.length, 0),
        hubKey: h.label,
      }))
    }
    const out: Array<{ id: string; label: string; tag: string; hubKey: string }> = []
    for (const e of allEdges) {
      if (e.source !== selectedId && e.target !== selectedId) continue
      const otherId = e.source === selectedId ? e.target : e.source
      const otherNode = allNodesById.get(otherId)
      if (otherNode) {
        out.push({
          id: otherNode.id,
          label: otherNode.label,
          tag: e.relation_type,
          hubKey: otherNode.hub_key,
        })
      }
    }
    return out
  }, [selectedId, layout.nodeMap, clustersByHub, rootNode.id, hubNodes, allEdges, allNodesById])

  const handleSelectConnected = (target: { id: string; hubKey: string }) => {
    if (target.id.startsWith('cluster:')) {
      setExpandedHubs(expandAllActive ? (prev) => ({ ...prev, [target.hubKey]: true }) : { [target.hubKey]: true })
      setExpandedClusters({ [target.id]: true })
      setExpandedClusterOverflow((prev) => ({ ...prev, [target.id]: true }))
    } else if (target.id.startsWith('hub:')) {
      setExpandedHubs(expandAllActive ? (prev) => ({ ...prev, [target.hubKey]: true }) : { [target.hubKey]: true })
    } else if (target.id.startsWith('mem:') || target.id.startsWith('profile:')) {
      const node = allNodesById.get(target.id)
      if (node) {
        setExpandedHubs(expandAllActive ? (prev) => ({ ...prev, [node.hub_key]: true }) : { [node.hub_key]: true })
        const clId = `cluster:${node.hub_key}:${(node.sub_cluster || 'General').trim()}`
        setExpandedClusters({ [clId]: true })
        setExpandedClusterOverflow((prev) => ({ ...prev, [clId]: true }))
      }
    }
    setSelectedId(target.id)
    setInspectorOpen(true)
    const ln = layout.nodeMap.get(target.id)
    if (ln) sceneRef.current?.setFocusTarget(ln.x, ln.y, ln.z, 9.5)
  }

  const handleCognify = async () => {
    setCognifying(true)
    setError(null)
    try {
      const res = await apiClient.request('/memory/cognify', { baseUrl: backendUrl, method: 'POST' })
      if (!res.ok) throw new Error(`Graph synthesis failed (${res.status})`)
      sceneRef.current?.triggerActivityPulse(1.2)
      await fetchGraph()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Graph synthesis failed')
    } finally {
      setCognifying(false)
    }
  }

  const handleCreateMemory = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!newContent.trim()) return
    setSaving(true)
    try {
      const res = await apiClient.request('/memory/items', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          content: newContent.trim(),
          memory_type: newMemoryType,
          project_tag: newProjectTag.trim() || null,
          relation_target: newRelationTarget.trim() || null,
          relation_type: 'relates_to',
        }),
      })
      if (!res.ok) throw new Error('Failed to store memory')
      setNewContent('')
      setNewProjectTag('')
      setNewRelationTarget('')
      setAddModalOpen(false)
      sceneRef.current?.triggerActivityPulse(1.15)
      await fetchGraph()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to store memory')
    } finally {
      setSaving(false)
    }
  }

  const handleUpdateMemoryNode = async (node: MemoryGraphNode) => {
    if (!node.memory_id || !editingContent.trim()) return
    setEditingSaving(true)
    try {
      const res = await apiClient.request(`/memory/items/${node.memory_id}`, {
        baseUrl: backendUrl,
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          content: editingContent.trim(),
          expected_version: node.version,
        }),
      })
      if (!res.ok) throw new Error('Failed to update memory')
      sceneRef.current?.triggerActivityPulse(0.9)
      await fetchGraph()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Memory update failed')
    } finally {
      setEditingSaving(false)
    }
  }

  const handleDeleteMemoryNode = async (node: MemoryGraphNode) => {
    if (!node.memory_id) return
    setError(null)
    try {
      const res = await apiClient.request(`/memory/items/${node.memory_id}`, {
        baseUrl: backendUrl,
        method: 'DELETE',
      })
      if (!res.ok) throw new Error(`Failed to delete memory (${res.status})`)
      setSelectedId(rootNode.id)
      await fetchGraph()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Memory delete failed')
    }
  }

  const handleSaveHermesBlock = async (blockKey: string) => {
    setHermesSavingKey(blockKey)
    try {
      const res = await apiClient.request('/memory/core-blocks', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          block: blockKey,
          action: 'overwrite',
          content: hermesBlocks[blockKey] ?? '',
        }),
      })
      if (!res.ok) throw new Error('Failed to update working memory block')
      await fetchGraph()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Working memory update failed')
    } finally {
      setHermesSavingKey(null)
    }
  }

  const totalMemories = graph?.stats?.total_memories ?? allLeafNodes.length
  const totalConnections = graph?.stats?.total_connections ?? allEdges.length
  const lastSyncStr = useMemo(() => {
    if (!graph?.stats?.last_sync) return 'Last memory a moment ago'
    try {
      return `Last sync: ${parseUtcDate(graph.stats.last_sync).toLocaleTimeString([], {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      })}`
    } catch {
      return 'Synced'
    }
  }, [graph?.stats?.last_sync])

  const inspectorMeta = useMemo(() => {
    if (selectedLayoutNode) {
      if (selectedLayoutNode.kind === 'cluster' && selectedLayoutNode.cluster) {
        return {
          kindLabel: 'Topic',
          nodeCode: '#008',
          title: selectedLayoutNode.label,
          hubKey: selectedLayoutNode.hubKey,
          summary: `${selectedLayoutNode.cluster.childNodes.length} stored memories connected under ${selectedLayoutNode.hubKey} → ${selectedLayoutNode.label}.`,
          connections: selectedLayoutNode.cluster.childNodes.length,
          memoriesCount: selectedLayoutNode.cluster.childNodes.length,
          confidence: 100,
          importance: 85,
          isEditableSql: false,
        }
      }
      if (selectedLayoutNode.kind === 'hub') {
        return {
          kindLabel: 'Domain',
          nodeCode: '#004',
          title: selectedLayoutNode.label,
          hubKey: selectedLayoutNode.label,
          summary:
            HUB_DESCRIPTIONS[selectedLayoutNode.label] ||
            `Thoughts, discoveries, and moments connected to ${selectedLayoutNode.label}.`,
          connections: selectedLayoutNode.connectionCount,
          memoriesCount: selectedLayoutNode.childCount,
          confidence: 100,
          importance: 90,
          isEditableSql: false,
        }
      }
      if (selectedLayoutNode.kind === 'root') {
        return {
          kindLabel: 'Core memory',
          nodeCode: '#001',
          title: selectedLayoutNode.label,
          hubKey: 'Root',
          summary:
            (graph?.core_memory_blocks?.human || '').trim() ||
            `Primary owner profile for ${selectedLayoutNode.label}. ${totalMemories} memories connected across ${hubNodes.length} domains.`,
          connections: totalConnections,
          memoriesCount: totalMemories,
          confidence: 100,
          importance: 100,
          isEditableSql: false,
        }
      }
      const n = selectedLayoutNode.node!
      return {
        kindLabel: `Memory · ${n.memory_type}`,
        nodeCode: '#012',
        title: n.label,
        hubKey: n.hub_key,
        summary: n.content,
        connections: selectedLayoutNode.connectionCount,
        memoriesCount: 1,
        confidence: Math.round((n.confidence ?? 0.9) * 100),
        importance: Math.round((n.importance ?? 0.75) * 100),
        isEditableSql: Boolean(n.memory_id && n.kind === 'memory'),
      }
    }

    if (!activeLeafForInspect) return null
    const n = activeLeafForInspect
    if (n.kind === 'root') {
      return {
        kindLabel: 'Core memory',
        nodeCode: '#001',
        title: n.label,
        hubKey: 'Root',
        summary:
          (graph?.core_memory_blocks?.human || '').trim() ||
          `Primary owner profile for ${n.label}. ${totalMemories} memories connected across ${hubNodes.length} domains.`,
        connections: totalConnections,
        memoriesCount: totalMemories,
        confidence: 100,
        importance: 100,
        isEditableSql: false,
      }
    }
    return {
      kindLabel: `Memory · ${n.memory_type}`,
      nodeCode: '#012',
      title: n.label,
      hubKey: n.hub_key,
      summary: n.content,
      connections: inspectorConnections.length,
      memoriesCount: 1,
      confidence: Math.round((n.confidence ?? 0.9) * 100),
      importance: Math.round((n.importance ?? 0.75) * 100),
      isEditableSql: Boolean(n.memory_id && n.kind === 'memory'),
    }
  }, [
    selectedLayoutNode,
    activeLeafForInspect,
    inspectorConnections.length,
    graph?.core_memory_blocks?.human,
    totalMemories,
    totalConnections,
    hubNodes.length,
  ])

  const recentMemoriesForDomain = useMemo(() => {
    const activeHubKey = inspectorMeta?.hubKey
    const matches = allLeafNodes.filter((n) =>
      activeHubKey && activeHubKey !== 'Root' ? n.hub_key === activeHubKey : true,
    )
    return matches.slice(-2).reverse()
  }, [allLeafNodes, inspectorMeta?.hubKey])

  return (
    <div className="space-y-4">
      {/* Page Heading & Top Utility Row inspired by Figma Make */}
      <div className="flex flex-col md:flex-row md:items-end justify-between gap-4 px-1">
        <div>
          <div className="text-[10px] font-semibold tracking-[0.2em] uppercase text-[#777c7e]">
            YOUR SECOND MIND
          </div>
          <h2 className="text-[28px] font-medium tracking-[-0.03em] text-[#e6e6e2] leading-tight mt-0.5">
            Memory graph<span className="text-[#a88a73]">.</span>
          </h2>
          <p className="text-[12px] text-[#7f8385] mt-1">A little more connected. A little more you.</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleCognify}
            disabled={cognifying}
            className="sunday-btn-secondary px-3 py-1.5 h-8 rounded-md text-[12px] flex items-center gap-2 disabled:opacity-50 cursor-pointer"
            title="Run Cognee entity & relationship synthesis over all stored memories"
          >
            <RefreshCw size={14} strokeWidth={1.5} className={cognifying ? 'animate-spin text-muted-foreground' : 'text-muted-foreground'} />
            <span>{cognifying ? 'Cognifying...' : 'Cognify Graph'}</span>
          </button>

          <button
            type="button"
            onClick={() => setViewMode((m) => (m === 'hermes' ? lastMainViewRef.current : 'hermes'))}
            className={`sunday-btn-secondary px-3 py-1.5 h-8 rounded-md text-[12px] flex items-center gap-2 cursor-pointer ${viewMode === 'hermes'
              ? '!border-[#f5a623]/40 !bg-[#f5a623]/10 text-[#f4f4f6]'
              : ''
              }`}
          >
            <Brain size={14} strokeWidth={1.5} className={viewMode === 'hermes' ? 'text-[#f5a623]' : 'text-muted-foreground'} />
            <span>Hermes Working Memory</span>
          </button>

          <button
            type="button"
            onClick={() => setAddModalOpen(true)}
            className="sunday-btn-primary px-3.5 py-1.5 h-8 rounded-md text-[12px] flex items-center gap-1.5 cursor-pointer"
          >
            <Plus size={14} strokeWidth={1.5} />
            <span>Add Node</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-[12px] text-rose-200 flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="text-rose-200/70 hover:text-white">
            <X size={14} />
          </button>
        </div>
      )}

      {viewMode === 'hermes' ? (
        <section className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {[
            { key: 'human', title: 'Human Block (Hermes Core)', desc: 'Core identity & facts Sunday curates in real time.' },
            { key: 'active_goals', title: 'Active Goals Block', desc: 'Ongoing objectives maintained across sessions.' },
            { key: 'persona', title: 'Persona Block', desc: 'Communication tone, design standards & workflow rules.' },
            { key: 'scratchpad', title: 'Working Scratchpad', desc: 'Short-term working context editable via memory tools.' },
          ].map((blk) => (
            <div key={blk.key} className="rounded-[9px] border border-[#2a2c2d] bg-[#151718] p-5 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="text-[14px] font-medium text-[#e1e4e5] flex items-center gap-2">
                    <Cpu size={15} className="text-[#b79277]" />
                    <span>{blk.title}</span>
                  </h3>
                  <p className="text-[11.5px] text-[#7f8385] mt-0.5">{blk.desc}</p>
                </div>
                <button
                  type="button"
                  onClick={() => handleSaveHermesBlock(blk.key)}
                  disabled={hermesSavingKey === blk.key}
                  className="px-3 py-1 rounded-[5px] border border-[#333c42] bg-[#202528] hover:bg-[#2b343a] text-[11.5px] font-medium text-[#c4d6e2] transition disabled:opacity-50"
                >
                  {hermesSavingKey === blk.key ? 'Saving...' : 'Save Block'}
                </button>
              </div>
              <textarea
                value={hermesBlocks[blk.key] ?? ''}
                onChange={(e) => setHermesBlocks((prev) => ({ ...prev, [blk.key]: e.target.value }))}
                rows={4}
                placeholder={`Empty <${blk.key}> block...`}
                className="w-full rounded-[6px] border border-[#2a2d2f] bg-[#111314] p-3 text-[12px] font-mono text-[#d4d5d6] placeholder:text-[#555e63] focus:border-[#8daabc]/60"
              />
            </div>
          ))}
        </section>
      ) : (
        /* Obsidian Memory Atlas & Knowledge Workspace */
        <section className="obsidian-card rounded-xl overflow-hidden">
          {/* Workspace Toolbar */}
          <div className="min-h-[52px] flex flex-wrap items-center justify-between gap-3 px-5 py-2 border-b border-white/[0.08] bg-black/35">
            <div className="flex items-center gap-2.5 text-[13px] font-medium text-foreground">
              <Network size={16} strokeWidth={1.5} className="text-muted-foreground" />
              <span>{viewMode === 'atlas' ? 'Memory atlas' : 'Knowledge graph'}</span>
              <span className="inline-flex items-center gap-1.5 text-[11.5px] font-mono font-normal text-muted-foreground">
                <span className="size-1.5 rounded-full bg-[#4cc38a]" />
                Live
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {/* Primary View Switcher: Atlas | Graph | List */}
              <div className="flex items-center gap-0.5 rounded-md bg-black/45 border border-white/[0.08] p-0.5" role="group" aria-label="Memory workspace view">
                <button
                  type="button"
                  onClick={() => selectMainView('atlas')}
                  className={`flex items-center gap-1.5 text-[12px] px-2.5 py-1 rounded-[4px] transition-colors cursor-pointer ${
                    viewMode === 'atlas'
                      ? 'bg-white/[0.09] text-foreground border border-white/[0.1] font-medium'
                      : 'text-muted-foreground hover:text-foreground border border-transparent'
                  }`}
                >
                  <Layers size={13} strokeWidth={1.5} className={viewMode === 'atlas' ? 'text-foreground' : 'text-muted-foreground'} />
                  <span>Atlas</span>
                </button>
                <button
                  type="button"
                  onClick={() => selectMainView('graph')}
                  className={`flex items-center gap-1.5 text-[12px] px-2.5 py-1 rounded-[4px] transition-colors cursor-pointer ${
                    viewMode === 'graph'
                      ? 'bg-white/[0.09] text-foreground border border-white/[0.1] font-medium'
                      : 'text-muted-foreground hover:text-foreground border border-transparent'
                  }`}
                >
                  <Share2 size={13} strokeWidth={1.5} />
                  <span>Graph</span>
                </button>
                <button
                  type="button"
                  onClick={() => selectMainView('list')}
                  className={`flex items-center gap-1.5 text-[12px] px-2.5 py-1 rounded-[4px] transition-colors cursor-pointer ${
                    viewMode === 'list'
                      ? 'bg-white/[0.09] text-foreground border border-white/[0.1] font-medium'
                      : 'text-muted-foreground hover:text-foreground border border-transparent'
                  }`}
                >
                  <List size={13} strokeWidth={1.5} />
                  <span>List</span>
                </button>
              </div>

              <div className="hidden sm:flex items-center gap-0.5 p-0.5 rounded-md bg-black/45 border border-white/[0.08]">
                {(['All', 'Person', 'Project', 'Topic', 'Goal'] as CategoryFilter[]).map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    onClick={() => setCategoryFilter(cat)}
                    className={`px-2.5 py-1 rounded-[4px] text-[12px] font-medium transition-colors cursor-pointer ${categoryFilter === cat
                      ? 'bg-white/[0.09] text-foreground border border-white/[0.1]'
                      : 'text-muted-foreground hover:text-foreground border border-transparent'
                      }`}
                  >
                    {cat}
                  </button>
                ))}
              </div>

              <span className="hidden md:flex items-center gap-1.5 text-[11px] text-muted-foreground">
                <Check size={12} strokeWidth={1.5} className="text-[#4cc38a]" />
                All changes synced
              </span>

              <button
                type="button"
                onClick={() => setInspectorOpen((v) => !v)}
                className={`p-1.5 rounded-lg border transition-colors cursor-pointer ${inspectorOpen
                  ? 'bg-white/[0.08] border-white/[0.14] text-foreground'
                  : 'border-transparent text-muted-foreground hover:text-foreground hover:bg-white/[0.05]'
                  }`}
                title="Toggle inspector"
                aria-label="Toggle inspector"
              >
                <SlidersHorizontal size={15} strokeWidth={1.5} />
              </button>
            </div>
          </div>

          <div className="relative flex flex-col lg:flex-row">
            {viewMode === 'atlas' ? (
              <MemoryBklitAtlas
                userName={rootNode.label || userName}
                rootNode={rootNode}
                hubNodes={hubNodes}
                leafNodes={allLeafNodes}
                filteredLeafNodes={filteredLeafNodes}
                edges={allEdges}
                totalMemories={totalMemories}
                totalConnections={totalConnections}
                selectedId={selectedId}
                searchQuery={searchQuery}
                onSearchChange={setSearchQuery}
                onSelectNode={(id) => {
                  setSelectedId(id)
                  setInspectorOpen(true)
                }}
              />
            ) : viewMode === 'graph' ? (
              <div
                ref={stageWrapRef}
                data-testid="memory-graph-stage"
                data-dimension-mode={dimensionMode}
                className="relative flex-1 h-[580px] select-none overflow-hidden bg-background"
              >
                {/* Floating Top Glass Search & Controls */}
                <div className="absolute top-[18px] left-[18px] right-[18px] z-10 flex flex-wrap items-center gap-2.5 pointer-events-none">
                  <div className="pointer-events-auto flex items-center gap-2 bg-card/90 border border-border rounded-lg px-2.5 h-[36px] w-full sm:w-[320px] backdrop-blur-md">
                    <Search size={14} strokeWidth={1.5} className="text-muted-foreground shrink-0" />
                    <input
                      ref={searchInputRef}
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Search memories, entities, or relationships..."
                      className="w-full min-w-0 bg-transparent text-[12px] text-foreground placeholder:text-muted-foreground focus:outline-none"
                    />
                    {isSearchActive && (
                      <span className="text-[11px] font-medium text-[#38bdf8] shrink-0 tabular-nums">
                        {filteredLeafNodes.length} hit{filteredLeafNodes.length === 1 ? '' : 's'}
                      </span>
                    )}
                    {searchQuery ? (
                      <button
                        type="button"
                        onClick={() => setSearchQuery('')}
                        aria-label="Clear memory search"
                        className="text-muted-foreground hover:text-foreground cursor-pointer"
                      >
                        <X size={13} strokeWidth={1.5} />
                      </button>
                    ) : (
                      <kbd className="sunday-kbd hidden sm:inline-flex shrink-0">
                        ⌘K
                      </kbd>
                    )}
                  </div>

                  {/* Category Dropdown Filter + Expand All + Relationship Toggle */}
                  <div className="pointer-events-auto relative flex items-center gap-2">
                    <div className="relative" ref={filterDropdownRef}>
                      <button
                        type="button"
                        onClick={() => setFilterDropdownOpen((v) => !v)}
                        className="flex items-center gap-2 bg-card/90 border border-border rounded-lg px-3 h-[36px] text-[12px] text-muted-foreground hover:text-foreground backdrop-blur-md cursor-pointer transition-colors"
                      >
                        <span className="size-1.5 rounded-full bg-[#38bdf8]" />
                        <span>{categoryFilter === 'All' ? 'All nodes' : categoryFilter}</span>
                        <ChevronDown size={12} strokeWidth={1.5} />
                      </button>
                      {filterDropdownOpen && (
                        <div className="absolute top-[40px] left-0 w-[144px] bg-popover border border-border rounded-lg p-1 shadow-xl z-20 animate-fade-in">
                          {(['All', 'Person', 'Project', 'Topic', 'Goal'] as CategoryFilter[]).map((cat) => (
                            <button
                              key={cat}
                              type="button"
                              onClick={() => {
                                setCategoryFilter(cat)
                                setFilterDropdownOpen(false)
                              }}
                              className="flex items-center justify-between w-full px-2.5 py-1.5 rounded-md text-[12px] text-foreground/85 hover:bg-secondary cursor-pointer"
                            >
                              <span>{cat === 'All' ? 'All nodes' : cat}</span>
                              {categoryFilter === cat && <Check size={12} strokeWidth={1.5} className="text-[#4cc38a]" />}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>

                    <button
                      type="button"
                      onClick={() => {
                        setExpandAllActive((v) => !v)
                        sceneRef.current?.triggerActivityPulse(1.0)
                      }}
                      className={`h-[36px] px-3 rounded-lg border text-[12px] font-medium flex items-center gap-1.5 backdrop-blur-md transition-colors cursor-pointer ${expandAllActive
                        ? 'border-[#38bdf8]/40 bg-[#38bdf8]/12 text-[#38bdf8]'
                        : 'border-border bg-card/90 text-muted-foreground hover:text-foreground'
                        }`}
                    >
                      <Network size={13} strokeWidth={1.5} />
                      <span>{expandAllActive ? 'Collapse' : 'Expand All'}</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => setShowCobwebLinks((v) => !v)}
                      className={`h-[36px] w-[36px] rounded-lg border flex items-center justify-center backdrop-blur-md transition-colors cursor-pointer ${showCobwebLinks
                        ? 'border-[#f5a623]/40 bg-[#f5a623]/12 text-[#f5a623]'
                        : 'border-border bg-card/90 text-muted-foreground hover:text-foreground'
                        }`}
                      title={showCobwebLinks ? 'Hide cross-branch relationship arcs' : 'Show cross-branch relationship arcs'}
                      aria-label="Toggle relationship arcs"
                    >
                      <Share2 size={13} strokeWidth={1.5} />
                    </button>
                  </div>
                </div>

                {/* Three.js 3D WebGL Canvas */}
                <canvas
                  ref={canvasRef}
                  role="img"
                  aria-label="Interactive 3D knowledge graph"
                  className="block w-full h-full touch-none"
                />

                {/* Fallback SVG Edges + Spheres when WebGL is unavailable (e.g. headless JSDOM) */}
                {!webglActive && (
                  <svg
                    viewBox={`0 0 ${viewportSize.width} ${viewportSize.height}`}
                    className="absolute inset-0 w-full h-full pointer-events-none"
                  >
                    {layout.edges.map((e) => {
                      const isAct =
                        branchState.activeIds.has(e.sourceId) && branchState.activeIds.has(e.targetId)
                      return (
                        <path
                          key={e.id}
                          ref={(el) => registerEdgeRef(e.id, el)}
                          fill="none"
                          stroke={isAct ? '#526d7e' : '#41464a'}
                          strokeOpacity={e.kind === 'relation' ? 0.14 : isAct ? 0.52 : 0.28}
                          strokeWidth={isAct ? 1.3 : 1}
                        />
                      )
                    })}
                  </svg>
                )}

                {/* Projected .graph-label Pills beneath 3D Spheres */}
                <div className="absolute inset-0 overflow-hidden pointer-events-none">
                  {layout.nodes.map((n) => {
                    const isRoot = n.kind === 'root'
                    const isHub = n.kind === 'hub'
                    const isCluster = n.kind === 'cluster'
                    const isSel = selectedId === n.id
                    const isAct = branchState.activeIds.has(n.id)

                    return (
                      <button
                        key={n.id}
                        ref={(el) => registerNodeRef(n.id, el)}
                        type="button"
                        data-node-id={n.id}
                        onPointerEnter={() => setHoveredId(n.id)}
                        onPointerLeave={() => setHoveredId((c) => (c === n.id ? null : c))}
                        onClick={(ev) => {
                          ev.stopPropagation()
                          handleNodeInteraction(n)
                        }}
                        style={{
                          left: 0,
                          top: 0,
                          transform: isRoot
                            ? 'translate(-50%, 20px)'
                            : isHub
                              ? 'translate(-50%, 14px)'
                              : 'translate(-50%, 10px)',
                          textShadow: '0 1px 6px #111314, 0 0 5px #111314',
                        }}
                        className={`pointer-events-auto absolute whitespace-nowrap rounded-[4px] px-1.5 py-0.5 transition-colors hover:bg-[#242a2ece] hover:text-[#e8edf0] ${isRoot
                          ? 'text-[15px] font-semibold tracking-[-0.02em] text-[#dfd9d1]'
                          : isHub
                            ? `text-[11.5px] font-medium ${isSel ? 'text-[#c4d6e2]' : isAct ? 'text-[#94adbf]' : 'text-[#9b9ea1]'}`
                            : isCluster
                              ? `text-[10.5px] font-medium ${isSel ? 'text-[#c4d6e2]' : isAct ? 'text-[#94adbf]' : 'text-[#7e858a]'}`
                              : `text-[9.5px] ${isSel ? 'text-[#c4d6e2]' : isAct ? 'text-[#8daabc]' : 'text-[#70777c]'}`
                          }`}
                      >
                        {!webglActive && (
                          <span
                            style={{
                              backgroundColor: HUB_ACCENT_COLORS[n.hubKey] || (isAct ? '#38bdf8' : '#8a9bb0'),
                              boxShadow: isAct || isRoot || isHub ? `0 0 8px ${HUB_ACCENT_COLORS[n.hubKey] || '#38bdf8'}88` : undefined,
                            }}
                            className={`mx-auto mb-1 block rounded-full ${isRoot
                              ? 'w-3.5 h-3.5'
                              : isHub
                                ? 'w-2.5 h-2.5'
                                : 'w-1.5 h-1.5'
                              }`}
                            aria-hidden="true"
                          />
                        )}
                        <span>{isCluster ? `${n.label} (${n.childCount})` : n.label}</span>
                        {isRoot && (
                          <span className="block text-[7.5px] font-normal tracking-[0.2em] text-[#796c61] uppercase mt-0.5">
                            YOU
                          </span>
                        )}
                      </button>
                    )
                  })}
                </div>

                {loading && (
                  <div className="absolute top-[64px] left-1/2 -translate-x-1/2 px-3 py-1 rounded-[5px] border border-[#2a2d2f] bg-[#191b1de8] text-[11px] text-[#929ba1] flex items-center gap-1.5">
                    <RefreshCw size={12} className="animate-spin text-[#8daabc]" />
                    <span>Syncing knowledge graph...</span>
                  </div>
                )}

                {totalMemories === 0 && !loading && (
                  <div className="absolute top-[68px] left-1/2 -translate-x-1/2 px-4 py-2 rounded-[6px] border border-[#2a2d2f] bg-[#191b1de8] text-[12px] text-[#a2a7aa]">
                    No saved memories on this account yet. Chat with Sunday or click <strong>Add Node</strong>.
                  </div>
                )}

                {/* Bottom-Left Universe Counter */}
                <div className="absolute bottom-[68px] left-5 right-5 flex items-center gap-2 pointer-events-none text-[10.5px] tracking-[0.12em] text-muted-foreground">
                  <span className="size-2 rounded-full border border-[#f5a623]/70 bg-[#f5a623]/25 shrink-0" />
                  <span className="truncate">{(rootNode.label || userName).toUpperCase()}&apos;S UNIVERSE</span>
                  <span className="tracking-normal text-muted-foreground/70 ml-1 tabular-nums shrink-0">
                    {totalMemories} memories · {totalConnections} connections
                  </span>
                </div>

                {/* Bottom Controls Strip */}
                <div className="absolute bottom-[18px] left-[18px] right-[18px] z-10 flex items-center justify-between gap-3">
                  {/* Zoom Capsule */}
                  <div className="flex items-center h-[32px] border border-border rounded-lg bg-card/90 text-muted-foreground backdrop-blur-md px-0.5">
                    <button
                      type="button"
                      onClick={() => sceneRef.current?.zoomBy(-1)}
                      aria-label="Zoom out"
                      title="Zoom out"
                      className="w-[28px] h-[28px] grid place-items-center rounded-md hover:bg-secondary hover:text-foreground cursor-pointer"
                    >
                      <Minus size={13} strokeWidth={1.5} />
                    </button>
                    <span className="text-[11px] min-w-[40px] text-center text-foreground tabular-nums">
                      {zoomPct}%
                    </span>
                    <button
                      type="button"
                      onClick={() => sceneRef.current?.zoomBy(1)}
                      aria-label="Zoom in"
                      title="Zoom in"
                      className="w-[28px] h-[28px] grid place-items-center rounded-md hover:bg-secondary hover:text-foreground cursor-pointer"
                    >
                      <Plus size={13} strokeWidth={1.5} />
                    </button>
                    <span className="w-px h-[13px] bg-border mx-1" />
                    <button
                      type="button"
                      onClick={() => sceneRef.current?.resetCamera()}
                      aria-label="Reset view"
                      title="Reset view"
                      className="w-[28px] h-[28px] grid place-items-center rounded-md hover:bg-secondary hover:text-foreground cursor-pointer"
                    >
                      <Maximize2 size={13} strokeWidth={1.5} />
                    </button>
                  </div>

                  <span className="hidden md:inline-block text-[11px] text-muted-foreground/70">
                    Drag to orbit <span className="px-1">·</span> Scroll to explore
                  </span>

                  {/* Right Bottom Controls: [2D | 3D] & [Graph | List] */}
                  <div className="flex items-center gap-2">
                    <div
                      className="flex items-center gap-0.5 bg-card/90 border border-border rounded-lg p-[3px] backdrop-blur-md"
                      role="group"
                      aria-label="Graph dimension mode"
                    >
                      {(['2d', '3d'] as DimensionMode[]).map((m) => (
                        <button
                          key={m}
                          type="button"
                          onClick={() => setDimensionMode(m)}
                          aria-pressed={dimensionMode === m}
                          className={`flex items-center gap-1 text-[11px] h-[24px] px-2 rounded-md uppercase transition-colors cursor-pointer ${dimensionMode === m
                            ? 'bg-secondary text-foreground border border-border'
                            : 'text-muted-foreground hover:text-foreground border border-transparent'
                            }`}
                        >
                          {m === '3d' && <Box size={11} strokeWidth={1.5} />}
                          <span>{m.toUpperCase()}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            ) : (
              /* Searchable List View */
              <div className="relative flex-1 h-[580px] overflow-y-auto p-5 space-y-3 bg-[#111314]">
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2 bg-[#191b1d] border border-[#2a2d2f] rounded-[5px] px-2.5 h-[34px] w-72">
                    <Search size={13} className="text-[#787f84]" />
                    <input
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Filter saved memories..."
                      className="w-full bg-transparent text-[11.5px] text-[#d5d9db] placeholder:text-[#71777a]"
                    />
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-[12px] text-[#858c90]">
                      Showing <strong className="text-[#e1e4e5]">{filteredLeafNodes.length}</strong> of {totalMemories}
                    </span>
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                  {filteredLeafNodes.map((n) => (
                    <button
                      key={n.id}
                      type="button"
                      onClick={() => {
                        setSelectedId(n.id)
                        setInspectorOpen(true)
                      }}
                      className={`text-left rounded-[6px] border p-3 transition ${selectedId === n.id
                        ? 'border-[#526d7e] bg-[#1e252a]'
                        : 'border-[#292c2d] bg-[#151718] hover:border-[#3c4347]'
                        }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[12.5px] font-medium text-[#e1e4e5] truncate">{n.label}</span>
                        <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#22292e] text-[#9aafbe] shrink-0">
                          {n.hub_key} · {n.sub_cluster || n.memory_type}
                        </span>
                      </div>
                      <p className="text-[11.5px] text-[#858c90] mt-1 line-clamp-2">{n.content}</p>
                    </button>
                  ))}
                  {filteredLeafNodes.length === 0 && (
                    <div className="col-span-full text-center py-12 text-[12px] text-[#777f85]">
                      No matching memories found for &ldquo;{searchQuery || categoryFilter}&rdquo;.
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* Right-Hand NODE DETAILS Inspector */}
            {inspectorOpen && inspectorMeta && (
              <aside className="w-full lg:w-[310px] border-t lg:border-t-0 lg:border-l border-border bg-card p-5 flex flex-col justify-between gap-4 max-h-[580px] overflow-y-auto shrink-0">
                <div className="space-y-4">
                  <div className="flex items-center justify-between text-muted-foreground text-[11px] font-medium">
                    <span>Node Details</span>
                    <button
                      type="button"
                      onClick={() => setInspectorOpen(false)}
                      aria-label="Close inspector"
                      className="text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      <X size={15} strokeWidth={1.5} />
                    </button>
                  </div>

                  <div>
                    <div className="flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
                      <span
                        className="size-1.5 rounded-full"
                        style={{ backgroundColor: HUB_ACCENT_COLORS[inspectorMeta.hubKey] || '#38bdf8' }}
                      />
                      <span>{inspectorMeta.kindLabel}</span>
                      <span className="ml-auto text-[10.5px] text-muted-foreground/70 font-mono tabular-nums">
                        {inspectorMeta.nodeCode}
                      </span>
                    </div>

                    <div className="flex items-center gap-3 mt-3">
                      <div className="w-9 h-9 rounded-lg bg-secondary border border-border grid place-items-center shrink-0">
                        <HubGlyph hubKey={inspectorMeta.hubKey} size={18} />
                      </div>
                      <h3 className="text-[19px] font-semibold tracking-[-0.02em] text-foreground">
                        {inspectorMeta.title}
                      </h3>
                    </div>

                    {inspectorMeta.isEditableSql && activeLeafForInspect ? (
                      <div className="mt-3 space-y-2">
                        <textarea
                          value={editingContent}
                          onChange={(e) => setEditingContent(e.target.value)}
                          rows={4}
                          className="w-full rounded-[5px] border border-[#343c41] bg-[#111314] p-2.5 text-[12px] text-[#d4d5d6] leading-relaxed focus:border-[#8daabc]"
                        />
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => handleUpdateMemoryNode(activeLeafForInspect)}
                            disabled={editingSaving || editingContent.trim() === activeLeafForInspect.content}
                            className="flex-1 py-1.5 rounded-[5px] border border-[#333c42] bg-[#202528] hover:bg-[#2b343a] text-[#b0c0cb] text-[11.5px] font-medium disabled:opacity-40 transition"
                          >
                            {editingSaving ? 'Saving...' : 'Save Edit'}
                          </button>
                          <button
                            type="button"
                            onClick={() => handleDeleteMemoryNode(activeLeafForInspect)}
                            className="p-1.5 rounded-[5px] border border-rose-500/30 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20"
                            title="Delete memory"
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      </div>
                    ) : (
                      <p className="text-[11.5px] text-[#858c90] leading-[1.7] mt-3">
                        {inspectorMeta.summary}
                      </p>
                    )}

                    <div className="flex items-center gap-4 mt-3 text-[10.5px] text-[#777f85]">
                      <span className="flex items-center gap-1.5">
                        <GitBranch size={12} />
                        {inspectorMeta.connections} connections
                      </span>
                      <span className="flex items-center gap-1.5">
                        <BookOpen size={12} />
                        {inspectorMeta.memoriesCount} memories
                      </span>
                    </div>

                    <button
                      type="button"
                      onClick={() => {
                        if (selectedLayoutNode) {
                          sceneRef.current?.setFocusTarget(
                            selectedLayoutNode.x,
                            selectedLayoutNode.y,
                            selectedLayoutNode.z,
                            9.2,
                          )
                        }
                      }}
                      className="mt-4 w-full flex items-center justify-between px-3 py-2 rounded-[5px] border border-[#333c42] bg-[#202528] hover:bg-[#2b343a] text-[11.5px] text-[#b0c0cb] transition"
                    >
                      <span className="flex items-center gap-2">
                        <Focus size={13} />
                        <span>Focus on node</span>
                      </span>
                      <ArrowUpRight size={13} />
                    </button>
                  </div>

                  {/* Cognee Triples if available */}
                  {activeLeafForInspect?.triples && activeLeafForInspect.triples.length > 0 && (
                    <div className="space-y-1.5 pt-2">
                      <div className="flex items-center justify-between text-[10px] tracking-[0.12em] uppercase text-[#777f84]">
                        <span>RELATIONSHIP TRIPLES ({activeLeafForInspect.triples.length})</span>
                      </div>
                      <div className="space-y-1.5">
                        {activeLeafForInspect.triples.slice(0, 4).map((t, i) => (
                          <div
                            key={i}
                            className="rounded-[5px] border border-[#2d3235] bg-[#191c1e] px-2.5 py-1.5 text-[11px] text-[#b0b8bd] flex flex-wrap items-center gap-1"
                          >
                            <span className="text-[#9bb6c8] font-medium">{t.subject}</span>
                            <span className="text-[#5e6870]">→</span>
                            <span className="px-1.5 py-0.5 rounded bg-[#27221f] text-[#b79277] font-mono text-[10px]">
                              {t.predicate}
                            </span>
                            <span className="text-[#5e6870]">→</span>
                            <span className="text-[#d5d9db] font-medium">{t.object}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Connected Nodes */}
                  <div className="space-y-1.5 pt-1">
                    <div className="flex items-center justify-between text-[10px] tracking-[0.12em] uppercase text-[#777f84]">
                      <span>CONNECTED NODES ({inspectorConnections.length})</span>
                      <span className="text-[#555e63]">
                        {String(inspectorConnections.length).padStart(2, '0')}
                      </span>
                    </div>
                    <div className="max-h-44 overflow-y-auto divide-y divide-[#25292b]">
                      {inspectorConnections.slice(0, 12).map((cn, idx) => (
                        <button
                          key={cn.id}
                          type="button"
                          onClick={() => handleSelectConnected({ id: cn.id, hubKey: cn.hubKey })}
                          className="w-full text-left py-2.5 px-2 hover:bg-secondary text-[12px] text-[#b0b8be] flex items-center gap-2 transition-colors rounded-md"
                        >
                          <span
                            className={`w-[5px] h-[5px] rounded-full shrink-0 ${idx === 0 ? 'bg-[#8a9fae]' : idx === 1 ? 'bg-[#88929b]' : 'bg-[#69737a]'
                              }`}
                          />
                          <span className="truncate">{cn.label}</span>
                          <span className="ml-auto text-[10px] text-[#626c73] shrink-0">
                            {'count' in cn && typeof cn.count === 'number' ? cn.count : cn.tag}
                          </span>
                          <ChevronRight size={12} className="text-[#5e6870] shrink-0" />
                        </button>
                      ))}
                      {inspectorConnections.length === 0 && (
                        <div className="text-[11px] text-[#6e7477] py-2">No linked nodes in this scope.</div>
                      )}
                    </div>
                  </div>

                  {/* Recent Memories cards matching Figma Make */}
                  {recentMemoriesForDomain.length > 0 && (
                    <div className="space-y-2 pt-1">
                      <div className="flex items-center justify-between text-[10px] tracking-[0.12em] uppercase text-[#777f84]">
                        <span>RECENT MEMORIES</span>
                        <ArrowDownLeft size={12} />
                      </div>
                      {recentMemoriesForDomain.map((rm) => (
                        <button
                          key={rm.id}
                          type="button"
                          onClick={() => handleSelectConnected({ id: rm.id, hubKey: rm.hub_key })}
                          className="w-full text-left border border-[#2d3235] bg-[#191c1e] hover:bg-[#21272b] hover:border-[#434e55] rounded-[5px] p-2.5 transition"
                        >
                          <div className="flex items-center gap-1.5 text-[9.5px] text-[#747d83]">
                            <span className="w-1 h-1 rounded-full bg-[#ae8b70]" />
                            <span>{rm.hub_key}</span>
                          </div>
                          <p className="text-[11px] text-[#b0b8bd] mt-1 line-clamp-2">{rm.content}</p>
                          <span className="flex items-center gap-1 text-[9.5px] text-[#69747b] mt-1.5">
                            <MessageCircle size={10} />
                            <span>{rm.memory_type}</span>
                          </span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                {/* Confidence / Importance Metrics */}
                <div className="pt-3 border-t border-[#25292b] space-y-2">
                  <div className="grid grid-cols-2 gap-4">
                    <div>
                      <div className="text-[10px] text-[#777f84]">Confidence</div>
                      <div className="text-[14px] font-medium text-[#d4d5d6] tabular-nums">
                        {inspectorMeta.confidence}%
                      </div>
                    </div>
                    <div>
                      <div className="text-[10px] text-[#777f84]">Importance</div>
                      <div className="text-[14px] font-medium text-[#d4d5d6] tabular-nums">
                        {inspectorMeta.importance}%
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 text-[10px] text-[#5f6a71] pt-1">
                    <Sparkles size={11} className="text-[#7b8286]" />
                    <span>Connected with care, by Sunday.</span>
                  </div>
                </div>
              </aside>
            )}
          </div>

          {/* Figma Make Workspace Footer */}
          <footer className="min-h-[36px] bg-[#161819] border-t border-[#2a2c2d] px-[17px] py-1.5 flex flex-wrap items-center justify-between gap-3 text-[10.5px] text-[#6b7479]">
            <div className="flex items-center gap-2">
              <span className="w-1 h-1 rounded-full bg-[#8b9b8e]" />
              <span>All systems quiet</span>
              <span className="text-[#51585d]">·</span>
              <button
                type="button"
                onClick={() => void fetchGraph()}
                className="hover:text-[#b5bbbe] transition"
                title="Refresh Knowledge Graph"
              >
                {lastSyncStr}
              </button>
              <span className="text-[#51585d] hidden sm:inline">·</span>
              <span className="hidden sm:inline text-[#6b7479]">
                {branchState.activeEdgeCount} active connections
              </span>
            </div>

            <button
              type="button"
              onClick={() => setMotionPaused((p) => !p)}
              className="flex items-center gap-2 text-[#85939c] hover:text-[#d9dcdd] transition"
            >
              <AudioLines size={12} />
              <span>{motionPaused ? 'Motion paused' : 'A living, growing mind'}</span>
              <span className="flex items-center gap-[2px] h-3 ml-1" aria-hidden="true">
                {[6, 11, 13, 8, 5].map((h, i) => (
                  <span
                    key={i}
                    style={{ height: `${h}px` }}
                    className={`w-[1.5px] rounded-full transition-opacity ${motionPaused ? 'bg-[#59656e] opacity-40' : 'bg-[#879aa7] opacity-85'
                      }`}
                  />
                ))}
              </span>
            </button>
          </footer>
        </section>
      )}

      {/* Subtle Bottom Hint Row */}
      <div className="flex items-center justify-between px-1 text-[10.5px] text-[#535b60]">
        <span>Nothing exists in isolation.</span>
        <span className="hidden sm:inline-flex items-center gap-3">
          <span>Select a node to discover what connects it.</span>
          <span className="inline-flex items-center gap-1 text-[#626b71]">
            <Command size={10} /> K to search
          </span>
        </span>
      </div>

      {/* Add Memory Node Modal */}
      {addModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-md p-4"
          onClick={() => setAddModalOpen(false)}
        >
          <form
            onSubmit={handleCreateMemory}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-[430px] rounded-[12px] border border-[#343c41] bg-[#191d1f] p-7 space-y-4 shadow-2xl relative"
          >
            <button
              type="button"
              onClick={() => setAddModalOpen(false)}
              aria-label="Close dialog"
              className="absolute top-3.5 right-3.5 text-[#7d8a93] hover:text-white"
            >
              <X size={16} />
            </button>

            <div>
              <span className="text-[11px] font-medium text-muted-foreground">
                Make a connection
              </span>
              <h3 className="text-[20px] font-medium text-foreground mt-1.5">A thought worth keeping.</h3>
              <p className="text-[11.5px] text-[#929ea6] mt-1">
                Add a memory to your graph. Sunday will extract entities and link related nodes.
              </p>
            </div>

            <div className="space-y-1.5">
              <label className="text-[11px] text-[#9cabb6]">Fact, Preference, or Goal</label>
              <textarea
                required
                autoFocus
                rows={3}
                value={newContent}
                onChange={(e) => setNewContent(e.target.value)}
                placeholder="e.g., Building Sunday using FastAPI, Ollama, and Playwright on RX 9060 XT"
                className="w-full rounded-[5px] border border-[#35434b] bg-[#111618] p-2.5 text-[12px] text-[#d0dbe1] focus:border-[#8daabc]"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="text-[11px] text-[#9cabb6]">Type</label>
                <select
                  value={newMemoryType}
                  onChange={(e) => setNewMemoryType(e.target.value)}
                  className="w-full h-9 rounded-[5px] border border-[#35434b] bg-[#111618] px-2 text-[12px] text-[#d0dbe1]"
                >
                  <option value="semantic">Semantic Fact</option>
                  <option value="preference">Preference</option>
                  <option value="working">Active Goal</option>
                  <option value="procedural">Workflow / Rule</option>
                  <option value="episodic">Milestone / Event</option>
                </select>
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#9cabb6]">Project Tag (Optional)</label>
                <input
                  type="text"
                  value={newProjectTag}
                  onChange={(e) => setNewProjectTag(e.target.value)}
                  placeholder="Sunday"
                  className="w-full h-9 rounded-[5px] border border-[#35434b] bg-[#111618] px-2.5 text-[12px] text-[#d0dbe1]"
                />
              </div>
            </div>

            <div className="space-y-1">
              <label className="text-[11px] text-[#9cabb6]">Link To Existing Concept/Entity (Optional)</label>
              <input
                type="text"
                value={newRelationTarget}
                onChange={(e) => setNewRelationTarget(e.target.value)}
                placeholder="e.g., Sunday or FastAPI"
                className="w-full h-9 rounded-[5px] border border-[#35434b] bg-[#111618] px-2.5 text-[12px] text-[#d0dbe1]"
              />
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setAddModalOpen(false)}
                className="px-3.5 py-2 rounded-[6px] border border-[#2c3439] bg-transparent hover:bg-[#22272a] text-[#9cabb6] text-[11.5px]"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={saving}
                className="px-4 py-2 rounded-[6px] border border-[#f0f0e7] bg-[#dedfd9] hover:bg-[#f4f4ed] text-[#222525] text-[11.5px] font-semibold disabled:opacity-50"
              >
                {saving ? 'Cognifying...' : 'Save & Link'}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
