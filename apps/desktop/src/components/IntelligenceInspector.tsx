import React, { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  Check,
  Edit3,
  RefreshCw,
  Search,
  Trash2,
  X,
} from 'lucide-react'
import { apiClient } from '../services/apiClient'

interface MemoryItemDTO {
  id: string
  memory_type: string
  content: string
  confidence: number
  importance: number
  source_type: string
  project_tag?: string | null
  metadata?: Record<string, unknown>
  updated_at?: string | null
}

interface CapabilityDTO {
  id: string
  name: string
  description: string
  category: string
  version: string
  provider: string
  tools: string[]
  requires_approval: boolean
  offline_supported: boolean
  operational: boolean
  available: boolean
  authorized: boolean
  status: string
  limitations: string[]
  evidence: string[]
}

interface CapabilityEventDTO {
  event: string
  capability_id: string
  version: string
  source_module: string
  status: string
  timestamp: string
}

interface PersonalProfileDTO {
  active_projects?: string[]
  long_term_goals?: string[]
  communication_preferences?: string[]
  preferred_workflows?: string[]
  settings?: {
    emotional_inference_enabled?: boolean
    proactive_enabled?: boolean
    retention_days?: number
    disabled_categories?: string[]
  }
}

interface IntelligenceInspectorProps {
  backendUrl: string
  authenticated: boolean
}

export const IntelligenceInspector: React.FC<IntelligenceInspectorProps> = ({
  backendUrl,
  authenticated,
}) => {
  const [subTab, setSubTab] = useState<'memory' | 'system' | 'observability'>('memory')
  const [memories, setMemories] = useState<MemoryItemDTO[]>([])
  const [searchQuery, setSearchQuery] = useState('')
  const [typeFilter, setTypeFilter] = useState<string>('all')
  const [profile, setProfile] = useState<PersonalProfileDTO>({})
  const [projectSummaries, setProjectSummaries] = useState<Record<string, string>>({})
  const [unfinishedGoals, setUnfinishedGoals] = useState<string[]>([])
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingText, setEditingText] = useState('')

  const [capabilities, setCapabilities] = useState<CapabilityDTO[]>([])
  const [opState, setOpState] = useState<Record<string, unknown>>({})
  const [systemProfile, setSystemProfile] = useState<Record<string, any> | null>(null)
  const [limitations, setLimitations] = useState<string[]>([])
  const [capHistory, setCapHistory] = useState<CapabilityEventDTO[]>([])
  const [obsData, setObsData] = useState<Record<string, any> | null>(null)
  const [loading, setLoading] = useState(false)
  const [recallQuery, setRecallQuery] = useState('')
  const [recallHits, setRecallHits] = useState<Array<{ session_id: string; role: string; snippet: string; content: string; bm25_score: number }>>([])
  const [userModel, setUserModel] = useState<Record<string, any> | null>(null)

  const loadMemoryAndProfile = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    try {
      const params = new URLSearchParams()
      if (searchQuery.trim()) params.set('q', searchQuery.trim())
      if (typeFilter !== 'all') params.set('memory_type', typeFilter)

      const [memRes, profRes, umRes] = await Promise.all([
        apiClient.request(`/memory/items?${params.toString()}`, { baseUrl: backendUrl }),
        apiClient.request('/memory/profile', { baseUrl: backendUrl }),
        apiClient.request('/memory/user-model', { baseUrl: backendUrl, skipUnauthorizedHandler: true }),
      ])
      if (memRes.ok) {
        const data = await memRes.json()
        setMemories(Array.isArray(data.items) ? data.items : [])
      }
      if (profRes.ok) {
        const data = await profRes.json()
        setProfile(data.profile || {})
        setProjectSummaries(data.project_summaries || {})
        setUnfinishedGoals(Array.isArray(data.unfinished_goals) ? data.unfinished_goals : [])
      }
      if (umRes.ok) {
        const data = await umRes.json()
        setUserModel(data.user_model || null)
      }
    } catch {
      // ignore transient fetch errors
    } finally {
      setLoading(false)
    }
  }, [authenticated, backendUrl, searchQuery, typeFilter])

  const loadSystemIntelligence = useCallback(
    async (refresh = false) => {
      if (!authenticated) return
      setLoading(true)
      try {
        const res = await apiClient.request(`/system/intelligence?refresh=${refresh}`, { baseUrl: backendUrl })
        if (res.ok) {
          const data = await res.json()
          const sm = data.self_model || {}
          setCapabilities(Array.isArray(sm.capabilities) ? sm.capabilities : [])
          setOpState(sm.operational_state || {})
          setSystemProfile(sm.system_profile || null)
          setLimitations(Array.isArray(sm.limitations) ? sm.limitations : [])
          setCapHistory(Array.isArray(data.history) ? data.history : [])
        }
      } catch {
        // ignore transient fetch errors
      } finally {
        setLoading(false)
      }
    },
    [authenticated, backendUrl],
  )

  const loadObservability = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    try {
      const res = await apiClient.request('/system/observability', { baseUrl: backendUrl })
      if (res.ok) {
        setObsData(await res.json())
      }
    } catch {
      // ignore transient fetch errors
    } finally {
      setLoading(false)
    }
  }, [authenticated, backendUrl])

  useEffect(() => {
    if (!authenticated) return
    if (subTab === 'memory') {
      void loadMemoryAndProfile()
    } else if (subTab === 'observability') {
      void loadObservability()
    } else {
      void loadSystemIntelligence(false)
    }
  }, [authenticated, subTab, loadMemoryAndProfile, loadObservability, loadSystemIntelligence])

  const handleSaveMemory = async (id: string) => {
    if (!editingText.trim()) return
    const res = await apiClient.request(`/memory/items/${id}`, {
      baseUrl: backendUrl,
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: editingText.trim() }),
    })
    if (res.ok) {
      setEditingId(null)
      setEditingText('')
      void loadMemoryAndProfile()
    }
  }

  const handleDeleteMemory = async (id: string) => {
    const res = await apiClient.request(`/memory/items/${id}`, {
      baseUrl: backendUrl,
      method: 'DELETE',
    })
    if (res.ok) {
      setMemories((prev) => prev.filter((m) => m.id !== id))
    }
  }

  const handleToggleSetting = async (
    key: 'emotional_inference_enabled' | 'proactive_enabled',
    currentVal: boolean,
  ) => {
    const res = await apiClient.request('/memory/profile/settings', {
      baseUrl: backendUrl,
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ [key]: !currentVal }),
    })
    if (res.ok) {
      void loadMemoryAndProfile()
    }
  }

  const emotionalEnabled = profile.settings?.emotional_inference_enabled ?? true
  const proactiveEnabled = profile.settings?.proactive_enabled ?? true

  return (
    <section className="rounded-xl border border-border bg-card p-5 sm:p-6 mt-5 shadow-card">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-foreground">
          Personal Memory &amp; Sunday System Intelligence
        </h3>
        <div className="flex items-center gap-2">
          <div className="inline-flex items-center gap-1 p-1 rounded-lg bg-secondary/70 border border-border">
            <button
              type="button"
              onClick={() => setSubTab('memory')}
              className={`px-3 py-1 rounded-md text-[12px] font-medium transition-colors duration-150 ${
                subTab === 'memory'
                  ? 'bg-background text-foreground border border-border'
                  : 'text-muted-foreground hover:text-foreground border border-transparent'
              }`}
            >
              Living Memory
            </button>
            <button
              type="button"
              onClick={() => setSubTab('system')}
              className={`px-3 py-1 rounded-md text-[12px] font-medium transition-colors duration-150 ${
                subTab === 'system'
                  ? 'bg-background text-foreground border border-border'
                  : 'text-muted-foreground hover:text-foreground border border-transparent'
              }`}
            >
              System Intelligence
            </button>
            <button
              type="button"
              onClick={() => setSubTab('observability')}
              className={`px-3 py-1 rounded-md text-[12px] font-medium transition-colors duration-150 ${
                subTab === 'observability'
                  ? 'bg-background text-foreground border border-border'
                  : 'text-muted-foreground hover:text-foreground border border-transparent'
              }`}
            >
              Live Observability
            </button>
          </div>
          <button
            type="button"
            onClick={() =>
              subTab === 'memory'
                ? void loadMemoryAndProfile()
                : subTab === 'observability'
                  ? void loadObservability()
                  : void loadSystemIntelligence(true)
            }
            className="sunday-btn-subtle !py-1.5 !px-2.5 text-[12px] inline-flex items-center gap-1.5"
          >
            <RefreshCw size={12} strokeWidth={1.5} className={loading ? 'animate-spin' : ''} />
            Refresh
          </button>
        </div>
      </div>

      <div className="min-h-[360px]">
      {subTab === 'memory' ? (
        <div className="space-y-4">
          {/* Controls & Toggles */}
          <div className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-lg bg-secondary/40 border border-border">
            <div className="flex flex-wrap items-center gap-4 text-[12px]">
              <label className="inline-flex items-center gap-2 cursor-pointer text-white/80">
                <input
                  type="checkbox"
                  checked={emotionalEnabled}
                  onChange={() => void handleToggleSetting('emotional_inference_enabled', emotionalEnabled)}
                  className="rounded border-white/20 bg-black/40"
                />
                Emotional adaptation
              </label>
              <label className="inline-flex items-center gap-2 cursor-pointer text-white/80">
                <input
                  type="checkbox"
                  checked={proactiveEnabled}
                  onChange={() => void handleToggleSetting('proactive_enabled', proactiveEnabled)}
                  className="rounded border-white/20 bg-black/40"
                />
                Proactive continuity
              </label>
            </div>
            <div className="flex items-center gap-2">
              <div className="relative">
                <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-white/40 pointer-events-none" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Search memories..."
                  className="sunday-input pl-8 pr-3 py-1.5 rounded-lg text-[12px] text-white placeholder:text-white/35"
                />
              </div>
              <select
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
                className="sunday-input rounded-lg px-2.5 py-1.5 text-[12px] text-white"
              >
                <option value="all">All categories</option>
                <option value="preference">Preferences</option>
                <option value="procedural">Procedural</option>
                <option value="semantic">Semantic facts</option>
                <option value="episodic">Episodic events</option>
                <option value="working">Working / Goals</option>
              </select>
            </div>
          </div>

          {/* Active Goals & Project Context */}
          {(unfinishedGoals.length > 0 || Object.keys(projectSummaries).length > 0) && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {Object.keys(projectSummaries).length > 0 && (
                <div className="p-3 rounded-lg bg-white/[0.02] border border-white/[0.06]">
                  <div className="text-[11.5px] font-semibold text-amber-200/90 mb-1.5">
                    Active Project Context
                  </div>
                  <div className="space-y-1.5 text-[12px] text-white/75">
                    {Object.entries(projectSummaries).map(([proj, summary]) => (
                      <div key={proj}>
                        <span className="font-medium text-white">{proj}:</span> {summary}
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {unfinishedGoals.length > 0 && (
                <div className="p-3 rounded-lg bg-white/[0.02] border border-white/[0.06]">
                  <div className="text-[11.5px] font-semibold text-sky-200/90 mb-1.5">
                    Unfinished Goals &amp; Threads
                  </div>
                  <ul className="space-y-1 text-[12px] text-white/75 list-disc list-inside">
                    {unfinishedGoals.map((g, i) => (
                      <li key={i} className="truncate">{g}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}

          {/* Memory Items List */}
          <div className="space-y-2 max-h-[320px] overflow-y-auto pr-1">
            {memories.length === 0 ? (
              <div className="text-[12.5px] text-white/45 py-4 text-center">
                No durable memories recorded yet. As you talk with Sunday, preferences, facts, and project context will appear here.
              </div>
            ) : (
              memories.map((m) => (
                <div
                  key={m.id}
                  className="p-3 rounded-lg bg-white/[0.02] border border-white/[0.06] flex items-start justify-between gap-3"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2 mb-1">
                      <span className="text-[11px] font-mono capitalize px-2 py-0.5 rounded-md bg-secondary text-foreground border border-border">
                        {m.memory_type}
                      </span>
                      {m.project_tag && (
                        <span className="text-[11px] font-mono px-2 py-0.5 rounded-md bg-[#f5a623]/12 text-[#f5a623] border border-[#f5a623]/25">
                          {m.project_tag}
                        </span>
                      )}
                      <span className="text-[11.5px] text-muted-foreground tabular-nums">
                        conf {(m.confidence * 100).toFixed(0)}% · {m.source_type}
                      </span>
                    </div>
                    {editingId === m.id ? (
                      <div className="flex items-center gap-2 mt-1">
                        <input
                          type="text"
                          value={editingText}
                          onChange={(e) => setEditingText(e.target.value)}
                          className="flex-1 px-2.5 py-1 rounded-lg bg-black/40 border border-white/20 text-[12.5px] text-white"
                        />
                        <button
                          type="button"
                          onClick={() => void handleSaveMemory(m.id)}
                          className="p-1.5 rounded-lg bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30"
                          aria-label="Save memory"
                        >
                          <Check size={13} />
                        </button>
                        <button
                          type="button"
                          onClick={() => setEditingId(null)}
                          className="p-1.5 rounded-lg bg-white/10 text-white/70"
                          aria-label="Cancel edit"
                        >
                          <X size={13} />
                        </button>
                      </div>
                    ) : (
                      <p className="text-[12.5px] text-white/85 leading-relaxed">{m.content}</p>
                    )}
                  </div>
                  {editingId !== m.id && (
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => {
                          setEditingId(m.id)
                          setEditingText(m.content)
                        }}
                        className="p-1.5 rounded-lg text-white/45 hover:text-white hover:bg-white/[0.07]"
                        title="Edit memory"
                      >
                        <Edit3 size={13} />
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleDeleteMemory(m.id)}
                        className="p-1.5 rounded-lg text-white/45 hover:text-rose-300 hover:bg-rose-500/10"
                        title="Delete memory"
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>

          {/* FTS5 Cross-Session Recall & Dialectic User Model */}
          <div className="rounded-lg border border-white/[0.08] bg-white/[0.02] p-3.5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-[12.5px] font-semibold text-white/90">Cross-Session Recall (FTS5 BM25)</div>
                <div className="text-[11px] text-white/45">Search past session transcripts &amp; inspect your dialectic user model.</div>
              </div>
              <form
                onSubmit={async (e) => {
                  e.preventDefault()
                  if (!authenticated || !recallQuery.trim()) return
                  const r = await apiClient.request(`/memory/sessions/search?q=${encodeURIComponent(recallQuery.trim())}`, {
                    baseUrl: backendUrl,
                    skipUnauthorizedHandler: true,
                  })
                  if (r.ok) {
                    const d = await r.json()
                    setRecallHits(Array.isArray(d.results) ? d.results : [])
                  }
                }}
                className="flex items-center gap-1.5"
              >
                <input
                  type="text"
                  value={recallQuery}
                  onChange={(e) => setRecallQuery(e.target.value)}
                  placeholder="Recall past sessions..."
                  className="sunday-input px-2.5 py-1 rounded-md text-[11.5px] text-white"
                />
                <button type="submit" className="sunday-btn-secondary px-2.5 py-1 rounded-md text-[11.5px]">
                  Recall
                </button>
              </form>
            </div>
            {recallHits.length > 0 && (
              <div className="space-y-1.5 max-h-36 overflow-y-auto">
                {recallHits.map((hit, idx) => (
                  <div key={`${hit.session_id}-${idx}`} className="rounded bg-black/35 px-2.5 py-1.5 text-[11px] font-mono text-white/80">
                    <span className="text-sky-300">{hit.session_id}</span> [{hit.role}]: {hit.snippet || hit.content}
                  </div>
                ))}
              </div>
            )}
            {userModel && (
              <div className="text-[11px] font-mono text-white/60 flex flex-wrap gap-3 pt-1 border-t border-white/[0.06]">
                <span>Expertise: {Object.keys(userModel.expertise || {}).length}</span>
                <span>Preferences: {Object.keys(userModel.preferences || {}).length}</span>
                <span>Projects: {Object.keys(userModel.active_projects || {}).length}</span>
              </div>
            )}
          </div>
        </div>
      ) : subTab === 'system' ? (
        <div className="space-y-4">
          {/* Operational Summary */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-[12px]">
            <div className="p-3 rounded-lg bg-secondary/40 border border-border">
              <div className="text-muted-foreground text-[10.5px]">Active Model</div>
              <div className="text-foreground font-medium truncate mt-0.5">
                {String(opState.active_model || 'none')}
              </div>
            </div>
            <div className="p-3 rounded-lg bg-secondary/40 border border-border">
              <div className="text-muted-foreground text-[10.5px]">Memory Store</div>
              <div className="text-foreground font-medium mt-0.5">
                {String((opState.memory as { status?: string } | undefined)?.status || 'unknown')}
              </div>
            </div>
            <div className="p-3 rounded-lg bg-secondary/40 border border-border">
              <div className="text-muted-foreground text-[10.5px]">PC Worker</div>
              <div className="text-foreground font-medium mt-0.5">
                {String((opState.pc_worker as { status?: string } | undefined)?.status || 'unknown')}
              </div>
            </div>
            <div className="p-3 rounded-lg bg-secondary/40 border border-border">
              <div className="text-muted-foreground text-[10.5px]">Voice STT / TTS</div>
              <div className="text-foreground font-medium mt-0.5">
                {String((opState.voice_stt as { status?: string } | undefined)?.status || 'unknown')} /{' '}
                {String((opState.voice_tts as { status?: string } | undefined)?.status || 'unknown')}
              </div>
            </div>
          </div>

          {/* Host System & Hardware */}
          {systemProfile && (
            <div className="p-3 rounded-lg bg-secondary/30 border border-border space-y-2 text-[11.5px]">
              <div className="text-[11px] font-semibold text-foreground/90 uppercase tracking-wider">
                Host System &amp; Hardware
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2">
                <div>
                  <span className="text-muted-foreground">OS: </span>
                  <span className="text-foreground">
                    {String(systemProfile.os_name || '')} {String(systemProfile.os_release || '')} ({String(systemProfile.architecture || '')})
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground">CPU: </span>
                  <span className="text-foreground">
                    {String(systemProfile.cpu_name || 'Unknown')} ({String(systemProfile.cpu_cores_physical || 0)}C/{String(systemProfile.cpu_cores_logical || 0)}T)
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground">RAM: </span>
                  <span className="text-foreground">
                    {Number(systemProfile.ram_available_gb || 0).toFixed(1)} / {Number(systemProfile.ram_total_gb || 0).toFixed(1)} GB free
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground">GPU: </span>
                  <span className="text-foreground">
                    {Array.isArray(systemProfile.gpus) && systemProfile.gpus.length > 0
                      ? systemProfile.gpus
                          .map((g: any) =>
                            g.vram_total_mb ? `${g.name} (${g.vram_total_mb} MB)` : String(g.name || 'GPU')
                          )
                          .join(', ')
                      : 'None detected'}
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground">Storage: </span>
                  <span className="text-foreground">
                    {Array.isArray(systemProfile.disks) && systemProfile.disks.length > 0
                      ? systemProfile.disks
                          .slice(0, 3)
                          .map((d: any) => `${d.mount} ${Number(d.free_gb || 0).toFixed(0)}/${Number(d.total_gb || 0).toFixed(0)} GB`)
                          .join(', ')
                      : 'Unknown'}
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground">Displays: </span>
                  <span className="text-foreground">
                    {Array.isArray(systemProfile.displays) && systemProfile.displays.length > 0
                      ? systemProfile.displays.map((d: any) => `${d.width}x${d.height}`).join(', ')
                      : 'Unknown'}
                  </span>
                </div>
              </div>
              <div className="flex flex-wrap gap-3 pt-1 border-t border-border/60 text-[11px] font-mono text-muted-foreground">
                <span>
                  Runtimes:{' '}
                  {systemProfile.installed_runtimes
                    ? Object.keys(systemProfile.installed_runtimes).sort().join(', ') || 'none'
                    : 'none'}
                </span>
                <span>
                  Coding CLIs:{' '}
                  {Array.isArray(systemProfile.installed_coding_clis) && systemProfile.installed_coding_clis.length > 0
                    ? systemProfile.installed_coding_clis.join(', ')
                    : 'none'}
                </span>
              </div>
            </div>
          )}

          {/* Capabilities */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 max-h-[260px] overflow-y-auto pr-1">
            {capabilities.map((cap) => (
              <div
                key={cap.id}
                className="p-3 rounded-lg bg-secondary/40 border border-border"
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <span className="text-[12.5px] font-medium text-foreground">{cap.name}</span>
                  <span
                    className={`text-[11px] font-mono capitalize px-2 py-0.5 rounded-md ${
                      cap.operational
                        ? 'bg-[#4cc38a]/12 text-[#4cc38a] border border-[#4cc38a]/25'
                        : 'bg-[#f5a623]/12 text-[#f5a623] border border-[#f5a623]/25'
                    }`}
                  >
                    {cap.status}
                  </span>
                </div>
                <p className="text-[11.5px] text-muted-foreground mb-1.5">{cap.description}</p>
                {cap.limitations.length > 0 && (
                  <div className="text-[11px] text-[#f5a623]/90">
                    Limitation: {cap.limitations.join('; ')}
                  </div>
                )}
              </div>
            ))}
          </div>

          {/* Limitations & Change History */}
          {limitations.length > 0 && (
            <div className="p-3 rounded-lg bg-[#f5a623]/[0.06] border border-[#f5a623]/25 text-[12px] text-foreground">
              <div className="font-semibold text-[#f5a623] mb-1 flex items-center gap-1.5">
                <Activity size={13} strokeWidth={1.5} /> Known Limitations
              </div>
              <ul className="list-disc list-inside space-y-0.5 text-[11.5px] text-muted-foreground">
                {limitations.map((l, idx) => (
                  <li key={idx}>{l}</li>
                ))}
              </ul>
            </div>
          )}

          {capHistory.length > 0 && (
            <div className="p-3 rounded-lg bg-secondary/40 border border-border">
              <div className="text-[11.5px] font-semibold text-foreground mb-1.5">
                Recent Capability Changes
              </div>
              <div className="space-y-1 text-[11px] text-muted-foreground max-h-[110px] overflow-y-auto">
                {capHistory.slice(0, 8).map((ev, i) => (
                  <div key={i} className="flex items-center justify-between gap-2">
                    <span>
                      <code className="text-[#f5a623]">{ev.event}</code> · {ev.capability_id} (v{ev.version})
                    </span>
                    <span className="text-muted-foreground/75">{ev.status}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-3 text-[12px]">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <div className="p-2.5 rounded-lg bg-secondary/40 border border-border">
              <div className="text-[10.5px] text-muted-foreground">Active Tasks</div>
              <div className="font-mono font-semibold text-foreground tabular-nums">{obsData?.active_tasks?.length ?? 0}</div>
            </div>
            <div className="p-2.5 rounded-lg bg-secondary/40 border border-border">
              <div className="text-[10.5px] text-muted-foreground">Routing Traces</div>
              <div className="font-mono font-semibold text-foreground tabular-nums">{obsData?.routing_decisions?.length ?? 0}</div>
            </div>
            <div className="p-2.5 rounded-lg bg-secondary/40 border border-border">
              <div className="text-[10.5px] text-muted-foreground">Memory Recalls</div>
              <div className="font-mono font-semibold text-foreground tabular-nums">{obsData?.memory_recalls?.length ?? 0}</div>
            </div>
            <div className="p-2.5 rounded-lg bg-secondary/40 border border-border">
              <div className="text-[10.5px] text-muted-foreground">Invariant WAL / Lock</div>
              <div className="font-mono font-semibold text-[#4cc38a]">
                {obsData?.invariant_checker?.offline_lock ?? 'unknown'}
              </div>
            </div>
          </div>
          {Array.isArray(obsData?.routing_decisions) && obsData.routing_decisions.length > 0 ? (
            <div className="p-3 rounded-lg bg-secondary/40 border border-border space-y-1">
              <div className="text-[11.5px] font-semibold text-foreground">Model Routing Decisions</div>
              {obsData.routing_decisions.slice(0, 5).map((r: any, idx: number) => (
                <div key={idx} className="text-[11px] font-mono text-muted-foreground truncate">
                  {r.selected_provider}:{r.selected_model} — {r.reason}
                </div>
              ))}
            </div>
          ) : (
            <div className="p-4 rounded-lg bg-secondary/30 border border-border text-[12px] text-muted-foreground">
              {loading ? 'Loading live observability telemetry...' : 'No routing decisions recorded yet in this window.'}
            </div>
          )}
        </div>
      )}
      </div>
    </section>
  )
}
