import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Brain, Check, Cpu, Database, List, Pencil, Plus, Search, Sparkles, Trash2, X } from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import type { MemoryGraphNode, MemoryGraphResponse, MemoryItem } from '../api/types'
import { MemoryBklitAtlas } from '../components/MemoryBklitAtlas'

interface MemoryScreenProps {
  onClose: () => void
}

interface ProfileResponse {
  available: boolean
  unfinished_goals?: string[]
  project_summaries?: Record<string, string>
}

type MemoryViewMode = 'atlas' | 'list' | 'hermes'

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
      <div className="flex items-center justify-between pt-1 gap-2">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="size-9 rounded-xl obsidian-card text-[#f5a623] flex items-center justify-center shrink-0">
            <Database size={17} />
          </div>
          <div className="min-w-0">
            <h1 className="font-display text-[19px] font-semibold text-foreground leading-tight truncate">
              Memory Atlas
            </h1>
            <span className="font-mono text-[10px] text-muted-foreground block truncate">
              Bklit visual store · canonical sync
            </span>
          </div>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            onClick={() => void handleCognify()}
            disabled={cognifying}
            className="sunday-btn-secondary min-h-[36px] px-2.5 rounded-xl font-mono text-[11px] inline-flex items-center gap-1 disabled:opacity-50"
          >
            <Sparkles size={12} className={cognifying ? 'animate-spin text-[#f5a623]' : 'text-[#f5a623]'} />
            <span>{cognifying ? 'Syncing' : 'Cognify'}</span>
          </button>
          <button
            type="button"
            onClick={onClose}
            className="sunday-btn-secondary min-h-[36px] px-3 rounded-xl font-mono text-[11px]"
          >
            Back
          </button>
        </div>
      </div>

      {/* View Mode Segmented Control: Atlas | List | Hermes */}
      <div className="obsidian-card rounded-xl p-1 grid grid-cols-3 gap-1" role="group" aria-label="Memory view mode">
        <button
          type="button"
          onClick={() => setViewMode('atlas')}
          className={`min-h-[38px] rounded-lg font-mono text-[11px] flex items-center justify-center gap-1.5 transition-colors ${
            viewMode === 'atlas'
              ? 'bg-white/[0.1] border border-white/[0.14] text-foreground font-medium'
              : 'text-muted-foreground'
          }`}
        >
          <Sparkles size={12} className={viewMode === 'atlas' ? 'text-[#f5a623]' : ''} />
          <span>Atlas</span>
        </button>
        <button
          type="button"
          onClick={() => setViewMode('list')}
          className={`min-h-[38px] rounded-lg font-mono text-[11px] flex items-center justify-center gap-1.5 transition-colors ${
            viewMode === 'list'
              ? 'bg-white/[0.1] border border-white/[0.14] text-foreground font-medium'
              : 'text-muted-foreground'
          }`}
        >
          <List size={12} />
          <span>List</span>
        </button>
        <button
          type="button"
          onClick={() => setViewMode('hermes')}
          className={`min-h-[38px] rounded-lg font-mono text-[11px] flex items-center justify-center gap-1.5 transition-colors ${
            viewMode === 'hermes'
              ? 'bg-white/[0.1] border border-white/[0.14] text-foreground font-medium'
              : 'text-muted-foreground'
          }`}
        >
          <Brain size={12} className={viewMode === 'hermes' ? 'text-sky-300' : ''} />
          <span>Hermes</span>
        </button>
      </div>

      {viewMode === 'hermes' ? (
        <div className="space-y-3" data-testid="mobile-hermes-blocks">
          {[
            { key: 'human', title: 'Human Block', desc: 'Core owner identity & facts.' },
            { key: 'active_goals', title: 'Active Goals Block', desc: 'Ongoing multi-session goals.' },
            { key: 'persona', title: 'Persona Block', desc: 'Style & workflow preferences.' },
            { key: 'scratchpad', title: 'Working Scratchpad', desc: 'Short-term working context.' },
          ].map((blk) => (
            <div key={blk.key} className="obsidian-card rounded-2xl p-3.5 space-y-2.5">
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
            <div className="flex-1 relative">
              <Search
                size={14}
                className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground"
              />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search Sunday memory..."
                className="w-full min-h-[42px] rounded-xl border border-white/[0.1] bg-black/45 pl-9 pr-3 text-sm text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
              />
            </div>
            <button
              type="submit"
              className="sunday-btn-secondary min-h-[42px] px-4 rounded-xl font-mono text-xs"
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
                className={`shrink-0 rounded-lg px-3 py-1 font-mono text-[11px] capitalize transition-colors ${
                  typeFilter === cat
                    ? 'bg-white/[0.1] border border-white/[0.16] text-[#f5a623] font-medium'
                    : 'obsidian-card text-muted-foreground'
                }`}
              >
                {cat}
              </button>
            ))}
          </div>

          {goals.length > 0 && (
            <div className="obsidian-card rounded-2xl p-3.5 flex flex-col gap-1.5">
              <div className="font-mono text-[11px] font-medium text-sky-400">
                Active goals
              </div>
              <ul className="flex flex-col gap-1 text-xs text-secondary-foreground">
                {goals.slice(0, 4).map((g, idx) => (
                  <li key={idx}>• {g}</li>
                ))}
              </ul>
            </div>
          )}

          {/* Watermelon Double-Bezel Add Memory */}
          <div className="rounded-[20px] p-[1px] bg-gradient-to-b from-white/[0.15] via-white/[0.08] to-white/[0.03]">
            <form
              onSubmit={handleCreate}
              className="obsidian-card rounded-[19px] p-3.5 flex flex-col gap-2.5"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-[11.5px] font-medium text-foreground">
                  Add canonical memory
                </span>
                <select
                  value={newType}
                  onChange={(e) => setNewType(e.target.value)}
                  aria-label="Memory type"
                  className="rounded-lg border border-white/[0.1] bg-black/50 px-2.5 py-1 font-mono text-[11px] text-foreground"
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
                  className="flex-1 h-10 rounded-xl border border-white/[0.1] bg-black/45 px-3 text-[13px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={!newContent.trim()}
                  aria-label="Save memory"
                  className="sunday-btn-primary h-10 px-3.5 rounded-xl text-[13px] flex items-center gap-1 disabled:opacity-40"
                >
                  <Plus size={14} strokeWidth={1.75} />
                  <span className="kokonut-slide-text" data-label="Add"><span>Add</span></span>
                </button>
              </div>
            </form>
          </div>

          {error && <div className="text-xs text-[#f28b8f]">{error}</div>}

          {loading ? (
            <div className="font-mono text-xs text-muted-foreground text-center py-4">
              Loading shared memory…
            </div>
          ) : displayedItems.length === 0 ? (
            <div className="obsidian-card rounded-2xl p-6 text-center text-xs text-muted-foreground">
              No memories found.
            </div>
          ) : (
            <div className="flex flex-col gap-2.5">
              {displayedItems.map((item) => {
                const isEditing = editingId === item.id
                return (
                  <div
                    key={item.id}
                    className="obsidian-card rounded-2xl p-3.5 flex flex-col gap-2"
                  >
                    <div className="flex items-center justify-between gap-2 text-[11px]">
                      <span className="rounded-md bg-white/[0.06] px-2 py-0.5 font-mono capitalize text-sky-400 border border-white/[0.09]">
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
                          className="p-1.5 rounded-lg text-[#94a3b8] hover:text-[#e3e2e5]"
                        >
                          <Pencil size={13} />
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleDelete(item.id)}
                          aria-label={`Delete memory ${item.id}`}
                          className="p-1.5 rounded-lg text-[#ffb4ab] hover:bg-[#93000a]/30"
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </div>

                    {isEditing ? (
                      <div className="space-y-2">
                        <textarea
                          value={editContent}
                          onChange={(e) => setEditContent(e.target.value)}
                          rows={2}
                          className="w-full rounded-xl border border-sky-400/50 bg-black/50 p-2.5 text-xs text-foreground focus:outline-none"
                        />
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => void handleSaveEdit(item)}
                            className="sunday-btn-primary min-h-[34px] px-3 rounded-lg text-xs inline-flex items-center gap-1"
                          >
                            <Check size={12} /> Save
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingId(null)}
                            className="sunday-btn-secondary min-h-[34px] px-3 rounded-lg text-xs inline-flex items-center gap-1"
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
