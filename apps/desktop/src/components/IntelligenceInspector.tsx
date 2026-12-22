import React, { useCallback, useEffect, useState } from 'react'
import { Activity, Check, Edit3, RefreshCw, Search, Trash2, X } from 'lucide-react'
import { cn } from '../lib/utils'
import { apiClient } from '../services/apiClient'
import { Alert } from './ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from './ui/alert-dialog'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Empty } from './ui/empty'
import { Input } from './ui/input'
import { Switch } from './ui/switch'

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
  competence?: {
    competence_state: string
    sample_count: number
    success_rate?: number | null
    failure_categories?: Record<string, number>
  }
}

interface DiagnosticIssueDTO {
  issue_id: string
  severity: string
  category: string
  component: string
  affected_capabilities: string[]
  symptom: string
  root_cause: string
  recommended_fixes: string[]
}

interface DiagnosticsReportDTO {
  overall_health: string
  health_score: number
  operational_count: number
  degraded_count: number
  unavailable_count: number
  unreliable_count: number
  issues: DiagnosticIssueDTO[]
  top_fixes: string[]
}

interface ExperienceLessonDTO {
  lesson_id: string
  lesson_type: string
  status: string
  capability_id: string
  title: string
  guidance: string
  occurrence_count: number
  reinforcement_count: number
}

interface TaskConfidenceDTO {
  task_description: string
  confidence_score: number
  confidence_band: string
  expected_quality: string
  can_execute: boolean
  epistemic_status: string
  strengths: string[]
  risks: string[]
  blockers: string[]
  recommended_fixes: string[]
  routing_recommendation: string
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
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [typeFilter, setTypeFilter] = useState<string>('all')
  const [profile, setProfile] = useState<PersonalProfileDTO>({})
  const [projectSummaries, setProjectSummaries] = useState<Record<string, string>>({})
  const [unfinishedGoals, setUnfinishedGoals] = useState<string[]>([])
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingText, setEditingText] = useState('')
  const [pendingDeleteItem, setPendingDeleteItem] = useState<MemoryItemDTO | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const [capabilities, setCapabilities] = useState<CapabilityDTO[]>([])
  const [opState, setOpState] = useState<Record<string, unknown>>({})
  const [systemProfile, setSystemProfile] = useState<Record<string, any> | null>(null)
  const [limitations, setLimitations] = useState<string[]>([])
  const [capHistory, setCapHistory] = useState<CapabilityEventDTO[]>([])
  const [diagnostics, setDiagnostics] = useState<DiagnosticsReportDTO | null>(null)
  const [lessons, setLessons] = useState<ExperienceLessonDTO[]>([])
  const [learningSummary, setLearningSummary] = useState<Record<string, any> | null>(null)
  const [assessInput, setAssessInput] = useState('')
  const [taskAssessment, setTaskAssessment] = useState<TaskConfidenceDTO | null>(null)
  const [assessing, setAssessing] = useState(false)
  const [obsData, setObsData] = useState<Record<string, any> | null>(null)
  const [loading, setLoading] = useState(false)
  const [recallQuery, setRecallQuery] = useState('')
  const [recallHits, setRecallHits] = useState<Array<{ session_id: string; role: string; snippet: string; content: string; bm25_score: number }>>([])
  const [userModel, setUserModel] = useState<Record<string, any> | null>(null)

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchQuery.trim())
    }, 300)
    return () => window.clearTimeout(timer)
  }, [searchQuery])

  const loadMemoryAndProfile = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    setErrorMsg(null)
    try {
      const params = new URLSearchParams()
      if (debouncedSearch) params.set('q', debouncedSearch)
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
      setErrorMsg('Unable to load memory inspector.')
    } finally {
      setLoading(false)
    }
  }, [authenticated, backendUrl, debouncedSearch, typeFilter])

  const loadSystemIntelligence = useCallback(
    async (refresh = false) => {
      if (!authenticated) return
      setLoading(true)
      setErrorMsg(null)
      try {
        const [res, lessonsRes] = await Promise.all([
          apiClient.request(`/system/intelligence?refresh=${refresh}`, { baseUrl: backendUrl }),
          apiClient.request('/system/intelligence/lessons?limit=12', {
            baseUrl: backendUrl,
            skipUnauthorizedHandler: true,
          }),
        ])
        if (res.ok) {
          const data = await res.json()
          const sm = data.self_model || {}
          setCapabilities(Array.isArray(sm.capabilities) ? sm.capabilities : [])
          setOpState(sm.operational_state || {})
          setSystemProfile(sm.system_profile || null)
          setLimitations(Array.isArray(sm.limitations) ? sm.limitations : [])
          setCapHistory(Array.isArray(data.history) ? data.history : [])
          setDiagnostics(data.diagnostics || sm.diagnostics || null)
          setLearningSummary(data.learning_summary || sm.learning_summary || null)
        }
        if (lessonsRes.ok) {
          const lData = await lessonsRes.json()
          setLessons(Array.isArray(lData.lessons) ? lData.lessons : [])
        }
      } catch {
        setErrorMsg('Unable to load system intelligence.')
      } finally {
        setLoading(false)
      }
    },
    [authenticated, backendUrl],
  )

  const loadObservability = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    setErrorMsg(null)
    try {
      const res = await apiClient.request('/system/observability', { baseUrl: backendUrl })
      if (res.ok) {
        setObsData(await res.json())
      }
    } catch {
      setErrorMsg('Unable to load observability data.')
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
    } else {
      setErrorMsg(`Failed to save memory (HTTP ${res.status}).`)
    }
  }

  const handleDeleteMemory = async (id: string) => {
    const res = await apiClient.request(`/memory/items/${id}`, {
      baseUrl: backendUrl,
      method: 'DELETE',
    })
    if (res.ok) {
      setMemories((prev) => prev.filter((m) => m.id !== id))
      setPendingDeleteItem(null)
    } else {
      setErrorMsg(`Failed to delete memory (HTTP ${res.status}).`)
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

  const handleAssessTask = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!authenticated || assessInput.trim().length < 2) return
    setAssessing(true)
    try {
      const res = await apiClient.request('/system/intelligence/assess-task', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ task: assessInput.trim() }),
      })
      if (res.ok) {
        setTaskAssessment(await res.json())
      }
    } catch {
      setErrorMsg('Unable to assess task confidence.')
    } finally {
      setAssessing(false)
    }
  }

  const emotionalEnabled = profile.settings?.emotional_inference_enabled ?? true
  const proactiveEnabled = profile.settings?.proactive_enabled ?? true

  return (
    <Card className="p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <h3 className="text-[14.5px] font-medium tracking-[-0.01em] text-foreground">
          Personal Memory &amp; Sunday System Intelligence
        </h3>
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex items-center gap-1 p-1 rounded-lg bg-background border border-border">
            {([
              ['memory', 'Living Memory'],
              ['system', 'System Intelligence'],
              ['observability', 'Live Observability'],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                type="button"
                aria-pressed={subTab === key}
                onClick={() => setSubTab(key)}
                className={cn(
                  'px-3 py-1 rounded-md text-[12px] font-medium transition-colors cursor-pointer',
                  subTab === key
                    ? 'bg-secondary text-foreground border border-white/[0.12]'
                    : 'text-muted-foreground hover:text-foreground border border-transparent',
                )}
              >
                {label}
              </button>
            ))}
          </div>
          <Button
            variant="secondary"
            size="sm"
            onClick={() =>
              subTab === 'memory'
                ? void loadMemoryAndProfile()
                : subTab === 'observability'
                  ? void loadObservability()
                  : void loadSystemIntelligence(true)
            }
          >
            <RefreshCw size={12} strokeWidth={1.5} className={loading ? 'animate-spin' : ''} />
            Refresh
          </Button>
        </div>
      </div>

      {errorMsg && (
        <Alert variant="destructive" className="mb-3 text-[12px]">
          {errorMsg}
        </Alert>
      )}

      <div className="min-h-[340px]">
        {subTab === 'memory' ? (
          <div className="flex flex-col gap-4">
            {/* Controls & Toggles */}
            <div className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-lg bg-background border border-border">
              <div className="flex flex-wrap items-center gap-4 text-[12px]">
                <label className="inline-flex items-center gap-2 cursor-pointer text-foreground">
                  <Switch
                    checked={emotionalEnabled}
                    onCheckedChange={() => void handleToggleSetting('emotional_inference_enabled', emotionalEnabled)}
                    aria-label="Emotional adaptation"
                  />
                  <span>Emotional adaptation</span>
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer text-foreground">
                  <Switch
                    checked={proactiveEnabled}
                    onCheckedChange={() => void handleToggleSetting('proactive_enabled', proactiveEnabled)}
                    aria-label="Proactive continuity"
                  />
                  <span>Proactive continuity</span>
                </label>
              </div>
              <div className="flex items-center gap-2">
                <div className="relative">
                  <Search size={13} strokeWidth={1.5} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none" />
                  <Input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search memories..."
                    aria-label="Search memories"
                    className="h-8 pl-8 w-44 text-[12px]"
                  />
                </div>
                <select
                  value={typeFilter}
                  onChange={(e) => setTypeFilter(e.target.value)}
                  aria-label="Filter memory category"
                  className="h-8 rounded-lg px-2.5 text-[12px] text-foreground bg-card border border-border focus:outline-none"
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
                  <div className="p-3 rounded-lg bg-background border border-border">
                    <div className="text-[12px] font-medium text-accent mb-1.5">Active Project Context</div>
                    <div className="flex flex-col gap-1.5 text-[12px] text-muted-foreground">
                      {Object.entries(projectSummaries).map(([proj, summary]) => (
                        <div key={proj}>
                          <span className="font-medium text-foreground">{proj}:</span> {summary}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
                {unfinishedGoals.length > 0 && (
                  <div className="p-3 rounded-lg bg-background border border-border">
                    <div className="text-[12px] font-medium text-online mb-1.5">Unfinished Goals &amp; Threads</div>
                    <ul className="flex flex-col gap-1 text-[12px] text-muted-foreground list-disc list-inside">
                      {unfinishedGoals.map((g, i) => (
                        <li key={i} className="truncate">{g}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}

            {/* Memory Items List */}
            <div className="flex flex-col gap-2 max-h-[320px] overflow-y-auto pr-1">
              {memories.length === 0 ? (
                <Empty
                  title="No durable memories recorded"
                  description="As you talk with Sunday, preferences, facts, and project context will appear here."
                  className="py-5"
                />
              ) : (
                memories.map((m) => (
                  <div
                    key={m.id}
                    className="p-3 rounded-lg bg-background border border-border flex items-start justify-between gap-3"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2 mb-1">
                        <Badge variant="outline" className="font-mono capitalize text-[11px]">
                          {m.memory_type}
                        </Badge>
                        {m.project_tag && (
                          <Badge variant="accent" className="font-mono text-[11px]">
                            {m.project_tag}
                          </Badge>
                        )}
                        <span className="text-[11.5px] text-muted-foreground tabular-nums">
                          conf {(m.confidence * 100).toFixed(0)}% · {m.source_type}
                        </span>
                      </div>
                      {editingId === m.id ? (
                        <div className="flex items-center gap-2 mt-1">
                          <Input
                            type="text"
                            value={editingText}
                            onChange={(e) => setEditingText(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') {
                                e.preventDefault()
                                void handleSaveMemory(m.id)
                              } else if (e.key === 'Escape') {
                                setEditingId(null)
                              }
                            }}
                            aria-label="Edit memory content"
                            className="h-8 flex-1 text-[12.5px]"
                          />
                          <Button
                            variant="positive"
                            size="icon-sm"
                            onClick={() => void handleSaveMemory(m.id)}
                            aria-label="Save memory"
                          >
                            <Check size={13} strokeWidth={1.5} />
                          </Button>
                          <Button
                            variant="secondary"
                            size="icon-sm"
                            onClick={() => setEditingId(null)}
                            aria-label="Cancel edit"
                          >
                            <X size={13} strokeWidth={1.5} />
                          </Button>
                        </div>
                      ) : (
                        <p className="text-[12.5px] text-foreground leading-relaxed">{m.content}</p>
                      )}
                    </div>
                    {editingId !== m.id && (
                      <div className="flex items-center gap-1 shrink-0">
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          onClick={() => {
                            setEditingId(m.id)
                            setEditingText(m.content)
                          }}
                          aria-label={`Edit memory ${m.id}`}
                          title="Edit memory"
                        >
                          <Edit3 size={13} strokeWidth={1.5} />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          onClick={() => setPendingDeleteItem(m)}
                          aria-label={`Delete memory ${m.id}`}
                          className="hover:text-destructive"
                          title="Delete memory"
                        >
                          <Trash2 size={13} strokeWidth={1.5} />
                        </Button>
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>

            {/* FTS5 Cross-Session Recall & Dialectic User Model */}
            <div className="rounded-lg border border-border bg-background p-3.5 flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[12.5px] font-medium text-foreground">Cross-Session Recall (FTS5 BM25)</div>
                  <div className="text-[11.5px] text-muted-foreground">
                    Search past session transcripts &amp; inspect your dialectic user model.
                  </div>
                </div>
                <form
                  onSubmit={async (e) => {
                    e.preventDefault()
                    if (!authenticated || !recallQuery.trim()) return
                    const r = await apiClient.request(
                      `/memory/sessions/search?q=${encodeURIComponent(recallQuery.trim())}`,
                      { baseUrl: backendUrl, skipUnauthorizedHandler: true },
                    )
                    if (r.ok) {
                      const d = await r.json()
                      setRecallHits(Array.isArray(d.results) ? d.results : [])
                    }
                  }}
                  className="flex items-center gap-1.5"
                >
                  <Input
                    type="text"
                    value={recallQuery}
                    onChange={(e) => setRecallQuery(e.target.value)}
                    placeholder="Recall past sessions..."
                    aria-label="Recall past sessions"
                    className="h-8 w-44 text-[12px]"
                  />
                  <Button type="submit" variant="secondary" size="sm">
                    Recall
                  </Button>
                </form>
              </div>
              {recallHits.length > 0 && (
                <div className="flex flex-col gap-1.5 max-h-36 overflow-y-auto">
                  {recallHits.map((hit, idx) => (
                    <div
                      key={`${hit.session_id}-${idx}`}
                      className="rounded-md border border-border bg-sidebar px-2.5 py-1.5 text-[11.5px] font-mono text-foreground"
                    >
                      <span className="text-online">{hit.session_id}</span> [{hit.role}]: {hit.snippet || hit.content}
                    </div>
                  ))}
                </div>
              )}
              {userModel && (
                <div className="text-[11.5px] font-mono text-muted-foreground flex flex-wrap gap-3 pt-2 border-t border-border tabular-nums">
                  <span>Expertise: {Object.keys(userModel.expertise || {}).length}</span>
                  <span>Preferences: {Object.keys(userModel.preferences || {}).length}</span>
                  <span>Projects: {Object.keys(userModel.active_projects || {}).length}</span>
                </div>
              )}
            </div>
          </div>
        ) : subTab === 'system' ? (
          <div className="flex flex-col gap-4">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-[12px]">
              <div className="p-3 rounded-lg bg-background border border-border">
                <div className="text-muted-foreground text-[11px]">Active Model</div>
                <div className="text-foreground font-medium truncate mt-0.5">
                  {String(opState.active_model || 'none')}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-background border border-border">
                <div className="text-muted-foreground text-[11px]">Memory Store</div>
                <div className="text-foreground font-medium mt-0.5">
                  {String((opState.memory as { status?: string } | undefined)?.status || 'unknown')}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-background border border-border">
                <div className="text-muted-foreground text-[11px]">PC Worker</div>
                <div className="text-foreground font-medium mt-0.5">
                  {String((opState.pc_worker as { status?: string } | undefined)?.status || 'unknown')}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-background border border-border">
                <div className="text-muted-foreground text-[11px]">Voice STT / TTS</div>
                <div className="text-foreground font-medium mt-0.5">
                  {String((opState.voice_stt as { status?: string } | undefined)?.status || 'unknown')} /{' '}
                  {String((opState.voice_tts as { status?: string } | undefined)?.status || 'unknown')}
                </div>
              </div>
            </div>

            {systemProfile && (
              <div className="p-3.5 rounded-lg bg-background border border-border flex flex-col gap-2 text-[12px]">
                <div className="text-[11.5px] font-medium text-muted-foreground">Host System &amp; Hardware</div>
                <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2">
                  <div>
                    <span className="text-muted-foreground">OS: </span>
                    <span className="text-foreground">
                      {String(systemProfile.os_name || '')} {String(systemProfile.os_release || '')} (
                      {String(systemProfile.architecture || '')})
                    </span>
                  </div>
                  <div>
                    <span className="text-muted-foreground">CPU: </span>
                    <span className="text-foreground">
                      {String(systemProfile.cpu_name || 'Unknown')} ({String(systemProfile.cpu_cores_physical || 0)}C/
                      {String(systemProfile.cpu_cores_logical || 0)}T)
                    </span>
                  </div>
                  <div>
                    <span className="text-muted-foreground">RAM: </span>
                    <span className="text-foreground tabular-nums">
                      {Number(systemProfile.ram_available_gb || 0).toFixed(1)} /{' '}
                      {Number(systemProfile.ram_total_gb || 0).toFixed(1)} GB free
                    </span>
                  </div>
                  <div>
                    <span className="text-muted-foreground">GPU: </span>
                    <span className="text-foreground">
                      {Array.isArray(systemProfile.gpus) && systemProfile.gpus.length > 0
                        ? systemProfile.gpus
                            .map((g: any) =>
                              g.vram_total_mb ? `${g.name} (${g.vram_total_mb} MB)` : String(g.name || 'GPU'),
                            )
                            .join(', ')
                        : 'None detected'}
                    </span>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Storage: </span>
                    <span className="text-foreground tabular-nums">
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
                    <span className="text-foreground tabular-nums">
                      {Array.isArray(systemProfile.displays) && systemProfile.displays.length > 0
                        ? systemProfile.displays.map((d: any) => `${d.width}x${d.height}`).join(', ')
                        : 'Unknown'}
                    </span>
                  </div>
                </div>
                <div className="flex flex-wrap gap-3 pt-1.5 border-t border-border text-[11.5px] font-mono text-muted-foreground">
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

            {diagnostics && (
              <div className="p-3.5 rounded-lg bg-background border border-border flex flex-col gap-2 text-[12px]">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[12px] font-medium text-foreground">
                    Self-Diagnostics &amp; Recommended Fixes
                  </span>
                  <Badge
                    variant={diagnostics.overall_health === 'healthy' ? 'positive' : 'accent'}
                    className="font-mono uppercase"
                  >
                    {diagnostics.overall_health} · {Math.round((diagnostics.health_score || 0) * 100)}%
                  </Badge>
                </div>
                {diagnostics.issues.length === 0 ? (
                  <div className="text-[11.5px] text-muted-foreground">
                    All {diagnostics.operational_count} operational capabilities are healthy with zero detected issues.
                  </div>
                ) : (
                  <div className="flex flex-col gap-1.5 max-h-[160px] overflow-y-auto pr-1">
                    {diagnostics.issues.slice(0, 6).map((iss) => (
                      <div key={iss.issue_id} className="rounded-md border border-border bg-sidebar p-2">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-foreground">
                            [{iss.severity.toUpperCase()}] {iss.component}
                          </span>
                          <span className="text-[11px] font-mono text-muted-foreground">{iss.category}</span>
                        </div>
                        <div className="text-[11.5px] text-muted-foreground mt-0.5">{iss.symptom}</div>
                        {iss.recommended_fixes.length > 0 && (
                          <div className="text-[11.5px] text-accent mt-0.5">Fix: {iss.recommended_fixes[0]}</div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="p-3.5 rounded-lg bg-background border border-border flex flex-col gap-2 text-[12px]">
              <div className="text-[12px] font-medium text-foreground">Task Confidence &amp; Readiness Judge</div>
              <form onSubmit={handleAssessTask} className="flex items-center gap-2">
                <Input
                  type="text"
                  value={assessInput}
                  onChange={(e) => setAssessInput(e.target.value)}
                  placeholder="Describe a task to judge confidence (e.g. run pytest on backend)..."
                  aria-label="Describe a task to judge confidence"
                  className="h-8 text-[12px]"
                />
                <Button type="submit" size="sm" variant="secondary" disabled={assessing || assessInput.trim().length < 2}>
                  {assessing ? 'Assessing...' : 'Judge'}
                </Button>
              </form>
              {taskAssessment && (
                <div className="rounded-md border border-border bg-sidebar p-2.5 flex flex-col gap-1 text-[11.5px]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium text-foreground">
                      Confidence: {Math.round(taskAssessment.confidence_score * 100)}% ({taskAssessment.confidence_band})
                    </span>
                    <span className="font-mono text-muted-foreground">
                      {taskAssessment.epistemic_status} · {taskAssessment.routing_recommendation}
                    </span>
                  </div>
                  {taskAssessment.blockers.length > 0 && (
                    <div className="text-destructive">Blockers: {taskAssessment.blockers.join('; ')}</div>
                  )}
                  {taskAssessment.risks.length > 0 && (
                    <div className="text-muted-foreground">Risks: {taskAssessment.risks.slice(0, 2).join('; ')}</div>
                  )}
                  {taskAssessment.recommended_fixes.length > 0 && (
                    <div className="text-accent">Fixes: {taskAssessment.recommended_fixes.slice(0, 2).join('; ')}</div>
                  )}
                </div>
              )}
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 max-h-[260px] overflow-y-auto pr-1">
              {capabilities.map((cap) => (
                <div key={cap.id} className="p-3 rounded-lg bg-background border border-border">
                  <div className="flex items-center justify-between gap-2 mb-1">
                    <span className="text-[12.5px] font-medium text-foreground">{cap.name}</span>
                    <div className="flex items-center gap-1">
                      {cap.competence && cap.competence.sample_count > 0 && cap.competence.success_rate != null ? (
                        <Badge variant="outline" className="font-mono text-[10.5px] tabular-nums">
                          {Math.round(cap.competence.success_rate * 100)}% · {cap.competence.sample_count}r
                        </Badge>
                      ) : (
                        <Badge variant="outline" className="font-mono text-[10.5px]">
                          untested
                        </Badge>
                      )}
                      <Badge variant={cap.operational ? 'positive' : 'accent'} className="font-mono capitalize">
                        {cap.status}
                      </Badge>
                    </div>
                  </div>
                  <p className="text-[12px] text-muted-foreground mb-1.5">{cap.description}</p>
                  {cap.limitations.length > 0 && (
                    <div className="text-[11.5px] text-accent">Limitation: {cap.limitations.join('; ')}</div>
                  )}
                </div>
              ))}
            </div>

            {(learningSummary || lessons.length > 0) && (
              <div className="p-3.5 rounded-lg bg-background border border-border flex flex-col gap-2 text-[12px]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[12px] font-medium text-foreground">
                    Learned Experience (Mistakes &amp; Successes)
                  </span>
                  {learningSummary && (
                    <span className="text-[11px] font-mono text-muted-foreground tabular-nums">
                      active={learningSummary.active_mistakes ?? 0} · resolved={learningSummary.resolved_mistakes ?? 0} · proven={learningSummary.proven_successes ?? 0}
                    </span>
                  )}
                </div>
                {lessons.length === 0 ? (
                  <div className="text-[11.5px] text-muted-foreground">No execution lessons recorded yet.</div>
                ) : (
                  <div className="flex flex-col gap-1.5 max-h-[150px] overflow-y-auto pr-1">
                    {lessons.slice(0, 6).map((l) => (
                      <div key={l.lesson_id} className="rounded-md border border-border bg-sidebar p-2 text-[11.5px]">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-foreground">{l.title}</span>
                          <Badge variant={l.lesson_type === 'success' ? 'positive' : 'accent'} className="font-mono">
                            {l.lesson_type}:{l.status} (x{l.lesson_type === 'success' ? l.reinforcement_count : l.occurrence_count})
                          </Badge>
                        </div>
                        <div className="text-muted-foreground mt-0.5">{l.guidance}</div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {limitations.length > 0 && (
              <Alert variant="accent" className="text-[12px]">
                <div className="font-medium mb-1 flex items-center gap-1.5">
                  <Activity size={13} strokeWidth={1.5} /> Known Limitations
                </div>
                <ul className="list-disc list-inside flex flex-col gap-0.5 text-[11.5px] text-muted-foreground">
                  {limitations.map((l, idx) => (
                    <li key={idx}>{l}</li>
                  ))}
                </ul>
              </Alert>
            )}

            {capHistory.length > 0 && (
              <div className="p-3 rounded-lg bg-background border border-border">
                <div className="text-[12px] font-medium text-foreground mb-1.5">Recent Capability Changes</div>
                <div className="flex flex-col gap-1 text-[11.5px] text-muted-foreground max-h-[110px] overflow-y-auto">
                  {capHistory.slice(0, 8).map((ev, i) => (
                    <div key={i} className="flex items-center justify-between gap-2">
                      <span>
                        <code className="text-accent">{ev.event}</code> · {ev.capability_id} (v{ev.version})
                      </span>
                      <span className="text-muted-foreground">{ev.status}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="flex flex-col gap-3 text-[12px]">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              <div className="p-2.5 rounded-lg bg-background border border-border">
                <div className="text-[11px] text-muted-foreground">Active Tasks</div>
                <div className="font-mono font-medium text-foreground tabular-nums">
                  {obsData?.active_tasks?.length ?? 0}
                </div>
              </div>
              <div className="p-2.5 rounded-lg bg-background border border-border">
                <div className="text-[11px] text-muted-foreground">Routing Traces</div>
                <div className="font-mono font-medium text-foreground tabular-nums">
                  {obsData?.routing_decisions?.length ?? 0}
                </div>
              </div>
              <div className="p-2.5 rounded-lg bg-background border border-border">
                <div className="text-[11px] text-muted-foreground">Memory Recalls</div>
                <div className="font-mono font-medium text-foreground tabular-nums">
                  {obsData?.memory_recalls?.length ?? 0}
                </div>
              </div>
              <div className="p-2.5 rounded-lg bg-background border border-border">
                <div className="text-[11px] text-muted-foreground">Invariant WAL / Lock</div>
                <div className="font-mono font-medium text-positive">
                  {obsData?.invariant_checker?.offline_lock ?? 'unknown'}
                </div>
              </div>
            </div>
            {Array.isArray(obsData?.routing_decisions) && obsData.routing_decisions.length > 0 ? (
              <div className="p-3 rounded-lg bg-background border border-border flex flex-col gap-1">
                <div className="text-[12px] font-medium text-foreground">Model Routing Decisions</div>
                {obsData.routing_decisions.slice(0, 5).map((r: any, idx: number) => (
                  <div key={idx} className="text-[11.5px] font-mono text-muted-foreground truncate">
                    {r.selected_provider}:{r.selected_model} — {r.reason}
                  </div>
                ))}
              </div>
            ) : (
              <div className="p-4 rounded-lg bg-background border border-border text-[12px] text-muted-foreground">
                {loading ? 'Loading live observability telemetry...' : 'No routing decisions recorded yet in this window.'}
              </div>
            )}
          </div>
        )}
      </div>

      <AlertDialog
        open={Boolean(pendingDeleteItem)}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) setPendingDeleteItem(null)
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete memory?</AlertDialogTitle>
            <AlertDialogDescription>
              {pendingDeleteItem
                ? `Remove "${pendingDeleteItem.content.slice(0, 96)}${pendingDeleteItem.content.length > 96 ? '…' : ''}" from durable memory.`
                : 'Remove this item from durable memory.'}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                if (pendingDeleteItem) void handleDeleteMemory(pendingDeleteItem.id)
              }}
              className="bg-destructive text-white hover:bg-destructive/90"
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  )
}
