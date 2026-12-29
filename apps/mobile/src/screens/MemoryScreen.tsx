import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Brain, Check, Cpu, Database, Download, History, List, Pencil, Plus, RefreshCw, Search, Trash2, X } from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import type { MemoryGraphNode, MemoryGraphResponse, MemoryItem } from '../api/types'
import { MemoryBklitAtlas } from '../components/MemoryBklitAtlas'
import { Skeleton } from '../components/ui/skeleton'

interface MemoryScreenProps {
  onClose: () => void
}

interface ProfileResponse {
  available: boolean
  unfinished_goals?: string[]
  project_summaries?: Record<string, string>
}

type MemoryViewMode = 'atlas' | 'list' | 'hermes' | 'sessions'

interface SessionRecallHit {
  session_id?: string
  role?: string
  content?: string
  summary?: string
  created_at?: string
}

function inferHubForType(memType: string): string {
  const t = memType.toLowerCase()
  if (t === 'preference') return 'Preferences'
  if (t === 'goal') return 'Projects'
  if (t === 'procedural') return 'Tech & Tools'
  if (t === 'episodic') return 'Personal'
  return 'Interests'
}

export const MemoryScreen: React.FC<MemoryScreenProps> = ({ onClose }) => {
  const { tokenName } = useSession()
  const [items, setItems] = useState<MemoryItem[]>([])
  const [graph, setGraph] = useState<MemoryGraphResponse | null>(null)
  const [goals, setGoals] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [typeFilter, setTypeFilter] = useState<string>('all')
  const [focusedHubKey, setFocusedHubKey] = useState<string | null>(null)
  const [viewMode, setViewMode] = useState<MemoryViewMode>('atlas')
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [cognifying, setCognifying] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [newContent, setNewContent] = useState('')
  const [newType, setNewType] = useState('semantic')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editContent, setEditContent] = useState('')

  const [hermesBlocks, setHermesBlocks] = useState<Record<string, string>>({
    human: '',
    active_goals: '',
    persona: '',
    scratchpad: '',
  })
  const [hermesSavingKey, setHermesSavingKey] = useState<string | null>(null)
  const [sessionQuery, setSessionQuery] = useState('')
  const [sessionHits, setSessionHits] = useState<SessionRecallHit[]>([])
  const [sessionSearching, setSessionSearching] = useState(false)
  const [sessionSummaries, setSessionSummaries] = useState<Record<string, string>>({})
  const [exportingMd, setExportingMd] = useState(false)
  const [exportFeedback, setExportFeedback] = useState<string | null>(null)

  const loadMemory = useCallback(
    async (search = query, memType = typeFilter) => {
      setLoading(true)
      setError(null)
      try {
        const params = new URLSearchParams({ limit: '50' })
        if (search.trim()) params.set('q', search.trim())
        if (memType !== 'all') params.set('memory_type', memType)

        const [itemsRes, profRes, graphRes] = await Promise.all([
          apiClient.getJson<{ available: boolean; items: MemoryItem[] }>(
            `/memory/items?${params.toString()}`,
          ),
          apiClient
            .getJson<ProfileResponse>('/memory/profile')
            .catch((): ProfileResponse => ({ available: false })),
          apiClient
            .getJson<MemoryGraphResponse>('/memory/graph')
            .catch((): null => null),
        ])
        setItems(itemsRes.items ?? [])
        setGoals(profRes.unfinished_goals ?? [])
        if (graphRes) {
          setGraph(graphRes)
          if (graphRes.core_memory_blocks) {
            setHermesBlocks({
              human: graphRes.core_memory_blocks.human || '',
              active_goals: graphRes.core_memory_blocks.active_goals || '',
              persona: graphRes.core_memory_blocks.persona || '',
              scratchpad: graphRes.core_memory_blocks.scratchpad || '',
            })
          }
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Unable to load shared memory.')
      } finally {
        setLoading(false)
      }
    },
    [query, typeFilter],
  )

  useEffect(() => {
    void loadMemory('', 'all')
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const handleCognify = async () => {
    if (cognifying) return
    setCognifying(true)
    setError(null)
    try {
      await apiClient.postJson('/memory/cognify', {})
      await loadMemory()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Graph synthesis failed.')
    } finally {
      setCognifying(false)
    }
  }

  const handleSaveHermesBlock = async (blockKey: string) => {
    setHermesSavingKey(blockKey)
    setError(null)
    try {
      await apiClient.postJson('/memory/core-blocks', {
        block: blockKey,
        action: 'overwrite',
        content: hermesBlocks[blockKey] ?? '',
      })
      await loadMemory()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Working memory update failed.')
    } finally {
      setHermesSavingKey(null)
    }
  }

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = newContent.trim()
    if (!clean) return
    setError(null)
    try {
      await apiClient.postJson('/memory/items', {
        content: clean,
        memory_type: newType,
      })
      setNewContent('')
      await loadMemory()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to store memory.')
    }
  }

  const handleSaveEdit = async (item: MemoryItem) => {
    const clean = editContent.trim()
    if (!clean) return
    setError(null)
    try {
      await apiClient.patchJson(`/memory/items/${item.id}`, {
        content: clean,
        memory_type: item.memory_type,
        ...(item.version !== undefined ? { expected_version: item.version } : {}),
      })
      setEditingId(null)
      await loadMemory()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update memory.')
    }
  }

  const handleDelete = async (id: string) => {
    setError(null)
    try {
      await apiClient.deleteJson(`/memory/items/${id}`)
      setItems((prev) => prev.filter((m) => m.id !== id))
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to delete memory.')
    }
  }

  const handleSearchSessions = async (e?: React.FormEvent) => {
    e?.preventDefault()
    const clean = sessionQuery.trim()
    if (!clean) return
    setSessionSearching(true)
    setError(null)
    try {
      const res = await apiClient.getJson<{ results?: SessionRecallHit[] }>(
        `/memory/sessions/search?q=${encodeURIComponent(clean)}&limit=15`,
      )
      setSessionHits(res.results ?? [])
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Session search failed.')
    } finally {
      setSessionSearching(false)
    }
  }

  const handleSummarizeSession = async (sessionId: string) => {
    setError(null)
    try {
      const res = await apiClient.getJson<{ summary?: string }>(
        `/memory/sessions/${encodeURIComponent(sessionId)}/summary`,
      )
      setSessionSummaries((prev) => ({
        ...prev,
        [sessionId]: res.summary || 'No summary available.',
      }))
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to summarize session.')
    }
  }

  const handleExportMarkdown = async () => {
    setExportingMd(true)
    setExportFeedback(null)
    setError(null)
    try {
      const res = await apiClient.getJson<{
        available?: boolean
        user_md?: string
        memory_md?: string
        daily_md?: string
      }>('/memory/export/markdown')
      const md = [
        res.user_md ? `# USER.md\n${res.user_md}` : '',
        res.memory_md ? `# MEMORY.md\n${res.memory_md}` : '',
        res.daily_md ? `# DAILY.md\n${res.daily_md}` : '',
      ]
        .filter(Boolean)
        .join('\n\n')
      if (!md) {
        setExportFeedback('No memory content to export yet.')
        return
      }
      if (typeof navigator !== 'undefined' && typeof navigator.share === 'function') {
        await navigator.share({ title: 'Sunday Memory Export', text: md }).catch(() => undefined)
        setExportFeedback('Memory Markdown shared.')
      } else if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(md)
        setExportFeedback('Memory Markdown copied to clipboard.')
      } else {
        setExportFeedback('Memory Markdown exported.')
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to export Markdown.')
    } finally {
      setExportingMd(false)
    }
  }

  const atlasModel = useMemo(() => {
    const resolvedName = graph?.user_name || tokenName || 'Sunday'
    const allNodes = graph?.nodes ?? []
    const rootNode: MemoryGraphNode =
      allNodes.find((n) => n.kind === 'root') ?? {
        id: 'root:user',
        label: resolvedName,
        kind: 'root',
        hub_key: 'Root',
        category: 'Person',
        theme: 'orange',
        content: `Primary owner profile for ${resolvedName}`,
        memory_type: 'profile',
        confidence: 1,
        importance: 1,
      }

    const leafNodes: MemoryGraphNode[] =
      allNodes.some((n) => n.kind === 'memory' || n.kind === 'profile')
        ? allNodes.filter((n) => n.kind === 'memory' || n.kind === 'profile')
        : items.map((it) => ({
            id: it.id,
            memory_id: it.id,
            label: it.content.slice(0, 26),
            kind: 'memory',
            hub_key: inferHubForType(it.memory_type),
            category: it.memory_type,
            theme: it.memory_type === 'preference' ? 'orange' : 'cyan',
            content: it.content,
            memory_type: it.memory_type,
            confidence: it.confidence ?? 0.9,
            importance: it.importance ?? 0.78,
            version: it.version,
          }))

    const hubNodes: MemoryGraphNode[] =
      allNodes.some((n) => n.kind === 'hub')
        ? allNodes.filter((n) => n.kind === 'hub')
        : (['Projects', 'Interests', 'Tech & Tools', 'Personal', 'Preferences'] as const).map((hKey) => ({
            id: `hub:${hKey.toLowerCase()}`,
            label: hKey,
            kind: 'hub',
            hub_key: hKey,
            category: hKey,
            theme: hKey === 'Preferences' ? 'orange' : 'cyan',
            content: `${hKey} hub`,
            memory_type: 'hub',
            confidence: 1,
            importance: 0.9,
          }))

    return {
      userName: resolvedName,
      rootNode,
      hubNodes,
      leafNodes,
      totalMemories: graph?.stats?.total_memories ?? Math.max(items.length, leafNodes.length),
      totalConnections: graph?.stats?.total_connections ?? Math.max(hubNodes.length, leafNodes.length * 2),
    }
  }, [graph, items, tokenName])

  const displayedItems = useMemo(() => {
    if (!focusedHubKey) return items
    return items.filter((it) => inferHubForType(it.memory_type) === focusedHubKey)
  }, [items, focusedHubKey])

  return (
    <div className="space-y-4 pb-6" data-testid="mobile-memory-view">
      {/* Header */}
      <div className="space-y-2.5 pt-1">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="size-10 rounded-xl border border-border bg-card text-accent flex items-center justify-center shrink-0">
              <Database size={17} strokeWidth={1.5} />
            </div>
            <div className="min-w-0">
              <h1 className="text-[18px] font-medium text-foreground leading-tight truncate">
                Memory Atlas
              </h1>
              <span className="font-mono text-[10.5px] text-muted-foreground block truncate">
                Visual store · canonical sync
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="sunday-btn-secondary min-h-[44px] px-3.5 rounded-xl font-mono text-[11px] shrink-0"
          >
            Back
          </button>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <button
            type="button"
            onClick={() => void handleExportMarkdown()}
            disabled={exportingMd}
            aria-label="Export memory markdown"
            className="sunday-btn-secondary min-h-[44px] px-3 rounded-xl font-mono text-[11px] inline-flex items-center justify-center gap-1.5 disabled:opacity-50"
          >
            <Download size={13} className="text-online" />
            <span>Export</span>
          </button>
          <button
            type="button"
            onClick={() => void handleCognify()}
            disabled={cognifying}
            className="sunday-btn-secondary min-h-[44px] px-3 rounded-xl font-mono text-[11px] inline-flex items-center justify-center gap-1.5 disabled:opacity-50"
          >
            <RefreshCw size={13} className={cognifying ? 'animate-spin motion-reduce:animate-none text-accent' : 'text-accent'} />
            <span>{cognifying ? 'Syncing' : 'Cognify'}</span>
          </button>
        </div>
      </div>

      {exportFeedback && (
        <div className="rounded-xl border border-[#4cc38a]/35 bg-[#4cc38a]/12 px-3 py-2 text-xs text-[#4cc38a]">
          {exportFeedback}
        </div>
      )}

      {/* View Mode Segmented Control: Atlas | List | Hermes | Sessions */}
      <div className="rounded-xl border border-border bg-card p-1 grid grid-cols-4 gap-1" role="group" aria-label="Memory view mode">
        <button
          type="button"
          onClick={() => setViewMode('atlas')}
          className={`min-h-[44px] rounded-lg font-mono text-[11px] flex items-center justify-center gap-1.5 transition-colors ${
            viewMode === 'atlas'
              ? 'bg-secondary border border-white/[0.14] text-foreground font-medium'
              : 'text-muted-foreground'
          }`}
        >
          <Database size={12} className={viewMode === 'atlas' ? 'text-accent' : ''} />
          <span>Atlas</span>
        </button>
        <button
          type="button"
          onClick={() => setViewMode('list')}
          className={`min-h-[44px] rounded-lg font-mono text-[11px] flex items-center justify-center gap-1.5 transition-colors ${
            viewMode === 'list'
              ? 'bg-secondary border border-white/[0.14] text-foreground font-medium'
              : 'text-muted-foreground'
          }`}
        >
          <List size={12} />
          <span>List</span>
        </button>
        <button
          type="button"
          onClick={() => setViewMode('hermes')}
          className={`min-h-[44px] rounded-lg font-mono text-[11px] flex items-center justify-center gap-1.5 transition-colors ${
            viewMode === 'hermes'
              ? 'bg-secondary border border-white/[0.14] text-foreground font-medium'
              : 'text-muted-foreground'
          }`}
        >
          <Brain size={12} className={viewMode === 'hermes' ? 'text-online' : ''} />
          <span>Hermes</span>
        </button>
        <button
          type="button"
          onClick={() => setViewMode('sessions')}
          className={`min-h-[44px] rounded-lg font-mono text-[11px] flex items-center justify-center gap-1.5 transition-colors ${
            viewMode === 'sessions'
              ? 'bg-secondary border border-white/[0.14] text-foreground font-medium'
              : 'text-muted-foreground'
          }`}
        >
          <History size={12} className={viewMode === 'sessions' ? 'text-accent' : ''} />
          <span>Sessions</span>
        </button>
      </div>

      {viewMode === 'sessions' ? (
        <div className="space-y-3" data-testid="mobile-session-recall">
          <form onSubmit={(e) => void handleSearchSessions(e)} className="flex items-center gap-2 min-w-0">
            <input
              type="text"
              value={sessionQuery}
              onChange={(e) => setSessionQuery(e.target.value)}
              placeholder="Search past conversations..."
              aria-label="Search past conversations"
              className="flex-1 min-w-0 w-full min-h-[42px] rounded-xl border border-white/[0.1] bg-black/45 px-3 text-sm text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
            />
            <button
              type="submit"
              disabled={sessionSearching || !sessionQuery.trim()}
              className="sunday-btn-secondary min-h-[42px] px-4 rounded-xl font-mono text-xs shrink-0 whitespace-nowrap disabled:opacity-45"
            >
              {sessionSearching ? 'Searching…' : 'Recall'}
            </button>
          </form>

          {sessionHits.length === 0 ? (
            <div className="rounded-2xl border border-border bg-card p-6 text-center text-xs text-muted-foreground">
              {sessionSearching ? 'Searching session recall…' : 'Search past conversation turns by topic or keyword.'}
            </div>
          ) : (
            <div className="space-y-2.5">
              {sessionHits.map((hit, idx) => {
                const sid = hit.session_id || `session-${idx}`
                return (
                  <div key={`${sid}-${idx}`} className="rounded-2xl border border-border bg-card p-3.5 space-y-2">
                    <div className="flex items-center justify-between gap-2 text-[11px]">
                      <span className="font-mono text-online uppercase">{hit.role || 'turn'}</span>
                      {hit.session_id && (
                        <button
                          type="button"
                          onClick={() => void handleSummarizeSession(hit.session_id!)}
                          className="font-mono text-[10.5px] text-accent hover:underline"
                        >
                          Summarize
                        </button>
                      )}
                    </div>
                    <div className="text-[13px] text-foreground/90 leading-relaxed break-words">
                      {hit.content || hit.summary || ''}
                    </div>
                    {hit.session_id && sessionSummaries[hit.session_id] && (
                      <div className="rounded-lg border border-border bg-background p-2 text-[11.5px] text-muted-foreground">
                        <span className="font-mono text-[10px] text-foreground block mb-0.5">Session Summary</span>
                        {sessionSummaries[hit.session_id]}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </div>
      ) : viewMode === 'hermes' ? (
        <div className="space-y-3" data-testid="mobile-hermes-blocks">
          {[
            { key: 'human', title: 'Human Block', desc: 'Core owner identity & facts.' },
            { key: 'active_goals', title: 'Active Goals Block', desc: 'Ongoing multi-session goals.' },
            { key: 'persona', title: 'Persona Block', desc: 'Style & workflow preferences.' },
            { key: 'scratchpad', title: 'Working Scratchpad', desc: 'Short-term working context.' },
          ].map((blk) => (
            <div key={blk.key} className="rounded-2xl border border-border bg-card p-3.5 space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h2 className="text-[13.5px] font-medium text-foreground flex items-center gap-1.5">
                    <Cpu size={14} className="text-[#f5a623]" />
                    <span>{blk.title}</span>
                  </h2>
                  <p className="text-[11px] text-muted-foreground">{blk.desc}</p>
                </div>
                <button
                  type="button"
                  onClick={() => void handleSaveHermesBlock(blk.key)}
                  disabled={hermesSavingKey === blk.key}
                  className="sunday-btn-secondary px-2.5 py-1 rounded-lg font-mono text-[11px] disabled:opacity-50"
                >
                  {hermesSavingKey === blk.key ? 'Saving...' : 'Save Block'}
                </button>
              </div>
              <textarea
                value={hermesBlocks[blk.key] ?? ''}
                onChange={(e) => setHermesBlocks((prev) => ({ ...prev, [blk.key]: e.target.value }))}
                rows={3}
                placeholder={`Empty <${blk.key}> block...`}
                className="w-full rounded-xl border border-white/[0.1] bg-black/45 p-2.5 font-mono text-[12px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
              />
            </div>
          ))}
        </div>
      ) : (
        <>
          {viewMode === 'atlas' && (
            <MemoryBklitAtlas
              userName={atlasModel.userName}
              rootNode={atlasModel.rootNode}
              hubNodes={atlasModel.hubNodes}
              leafNodes={atlasModel.leafNodes}
              totalMemories={atlasModel.totalMemories}
              totalConnections={atlasModel.totalConnections}
              selectedId={selectedNodeId}
              focusedHubKey={focusedHubKey}
              onFocusHubChange={setFocusedHubKey}
              onSelectNode={(node) => {
                setSelectedNodeId(node.id)
                const matchingItem = items.find((m) => m.id === node.id || m.id === node.memory_id)
                if (matchingItem) {
                  setEditingId(matchingItem.id)
                  setEditContent(matchingItem.content)
                }
              }}
            />
          )}

          {/* Search */}
          <form
            onSubmit={(e) => {
              e.preventDefault()
              void loadMemory(query, typeFilter)
            }}
            className="flex gap-2"
          >
            <div className="flex-1 relative min-w-0">
              <Search
                size={14}
                className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none"
              />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search Sunday memory..."
                className="w-full min-h-[44px] rounded-xl border border-white/[0.1] bg-black/45 pl-9 pr-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
              />
            </div>
            <button
              type="submit"
              className="sunday-btn-secondary min-h-[44px] px-4 rounded-xl font-mono text-xs shrink-0"
            >
              Search
            </button>
          </form>

          {/* Type filter */}
          <div className="flex gap-1.5 overflow-x-auto no-scrollbar pb-1">
            {['all', 'semantic', 'episodic', 'procedural', 'preference', 'goal'].map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => {
                  setTypeFilter(cat)
                  void loadMemory(query, cat)
                }}
                className={`shrink-0 rounded-xl px-3 py-1.5 min-h-[44px] font-mono text-[11px] capitalize transition-colors border sunday-press ${
                  typeFilter === cat
                    ? 'bg-secondary border-white/[0.16] text-accent font-medium'
                    : 'bg-card border-border text-muted-foreground'
                }`}
              >
                {cat}
              </button>
            ))}
          </div>

          {goals.length > 0 && (
            <div className="rounded-2xl border border-border bg-card p-3.5 flex flex-col gap-1.5">
              <div className="font-mono text-[11px] font-medium text-online">
                Active goals
              </div>
              <ul className="flex flex-col gap-1 text-xs text-secondary-foreground">
                {goals.slice(0, 4).map((g, idx) => (
                  <li key={idx}>• {g}</li>
                ))}
              </ul>
            </div>
          )}

          {/* Add Memory Form */}
          <form
            onSubmit={handleCreate}
            className="rounded-2xl border border-border bg-card p-3.5 flex flex-col gap-2.5"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[11.5px] font-medium text-foreground">
                Add canonical memory
              </span>
              <select
                value={newType}
                onChange={(e) => setNewType(e.target.value)}
                aria-label="Memory type"
                className="min-h-[44px] rounded-xl border border-border bg-background px-2.5 py-1.5 font-mono text-[16px] text-foreground"
              >
                <option value="semantic">semantic</option>
                <option value="preference">preference</option>
                <option value="goal">goal</option>
                <option value="procedural">procedural</option>
              </select>
            </div>
            <div className="flex gap-2">
              <input
                type="text"
                value={newContent}
                onChange={(e) => setNewContent(e.target.value)}
                placeholder="Remember fact, preference, or project note..."
                className="flex-1 min-w-0 min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
              />
              <button
                type="submit"
                disabled={!newContent.trim()}
                aria-label="Save memory"
                className="sunday-btn-primary min-h-[44px] px-4 rounded-xl text-[13px] flex items-center gap-1 disabled:opacity-40 shrink-0"
              >
                <Plus size={14} strokeWidth={1.75} />
                <span>Add</span>
              </button>
            </div>
          </form>

          {error && <div className="text-xs text-destructive">{error}</div>}

          {loading ? (
            <div className="space-y-2.5" aria-label="Loading shared memory">
              <Skeleton className="h-20 w-full rounded-2xl" />
              <Skeleton className="h-20 w-full rounded-2xl" />
            </div>
          ) : displayedItems.length === 0 ? (
            <div className="rounded-2xl border border-border bg-card p-6 text-center text-xs text-muted-foreground">
              No memories found.
            </div>
          ) : (
            <div className="flex flex-col gap-2.5">
              {displayedItems.map((item) => {
                const isEditing = editingId === item.id
                return (
                  <div
                    key={item.id}
                    className="rounded-2xl border border-border bg-card p-3.5 flex flex-col gap-2"
                  >
                    <div className="flex items-center justify-between gap-2 text-[11px]">
                      <span className="rounded-md bg-secondary px-2 py-0.5 font-mono capitalize text-online border border-border">
                        {item.memory_type}
                      </span>
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => {
                            setEditingId(item.id)
                            setEditContent(item.content)
                          }}
                          aria-label={`Edit memory ${item.id}`}
                          className="size-11 rounded-xl flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-secondary sunday-press"
                        >
                          <Pencil size={14} />
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleDelete(item.id)}
                          aria-label={`Delete memory ${item.id}`}
                          className="size-11 rounded-xl flex items-center justify-center text-destructive-foreground hover:bg-destructive/20 sunday-press"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    </div>

                    {isEditing ? (
                      <div className="space-y-2">
                        <textarea
                          value={editContent}
                          onChange={(e) => setEditContent(e.target.value)}
                          rows={2}
                          className="w-full rounded-xl border border-sky-400/50 bg-black/50 p-2.5 text-[16px] text-foreground focus:outline-none"
                        />
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => void handleSaveEdit(item)}
                            className="sunday-btn-primary min-h-[44px] px-3.5 rounded-xl text-xs inline-flex items-center gap-1"
                          >
                            <Check size={12} /> Save
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingId(null)}
                            className="sunday-btn-secondary min-h-[44px] px-3.5 rounded-xl text-xs inline-flex items-center gap-1"
                          >
                            <X size={12} /> Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div className="text-[13px] text-[#e3e2e5]/90 leading-relaxed break-words">
                        {item.content}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </>
      )}
    </div>
  )
}
