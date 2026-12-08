import React, { useState } from 'react'
import {
  CheckCircle2,
  RefreshCw,
  Search,
  XCircle,
  Zap,
} from 'lucide-react'
import { Spotlight } from './motion-primitives'
import type {
  CatalogModel,
  ModelHealthResponse,
  ModelRoutingInfo,
  ProviderConfigStatus,
  ProviderDetail,
  RoutingHistoryEntry,
  RoutingPreferences,
} from '../types'

interface ModelsRoutingPanelProps {
  authenticated: boolean
  backendUrl?: string
  intelligenceMode?: 'local' | 'online'
  providerConfig?: ProviderConfigStatus | null
  modelInfo: ModelRoutingInfo | null
  routingPrefs: RoutingPreferences
  providers: ProviderDetail[]
  catalogModels: CatalogModel[]
  modelHealth: ModelHealthResponse | null
  routingHistory: RoutingHistoryEntry[]
  previewResult: ModelRoutingInfo | null
  previewLoading: boolean
  healthRefreshing: boolean
  onTogglePref: (key: keyof RoutingPreferences) => void
  onRefreshHealth: () => void
  onRunPreview: (prompt: string, category?: string) => void
  onOpenProviderModal?: () => void
  onToggleCatalogModel?: (modelId: string, enabled: boolean) => void
}

export const ModelsRoutingPanel: React.FC<ModelsRoutingPanelProps> = ({
  authenticated,
  backendUrl = 'http://127.0.0.1:8000',
  intelligenceMode = 'local',
  providerConfig = null,
  modelInfo,
  routingPrefs,
  providers,
  catalogModels,
  modelHealth,
  routingHistory,
  previewResult,
  previewLoading,
  healthRefreshing,
  onTogglePref,
  onRefreshHealth,
  onRunPreview,
  onOpenProviderModal,
  onToggleCatalogModel,
}) => {
  const [testPrompt, setTestPrompt] = useState('Analyze repository diagnostics and propose a safe patch')
  const [category, setCategory] = useState<string>('')

  const handlePreviewSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!testPrompt.trim() || !authenticated) return
    onRunPreview(testPrompt.trim(), category || undefined)
  }

  const displayedRoute = previewResult ?? modelInfo
  const ollamaProviderHealth = modelHealth?.providers?.ollama
  const localModelsList = catalogModels.filter((m) => m.is_local !== false)
  const enabledLocalCount = localModelsList.filter((m) => m.enabled !== false).length
  const showLocalDiagnostic = Boolean(
    displayedRoute &&
      !displayedRoute.eligible &&
      (ollamaProviderHealth?.healthy === false ||
        enabledLocalCount === 0 ||
        (displayedRoute.error || displayedRoute.reason || '').toLowerCase().includes('local')),
  )

  return (
    <div className="space-y-5">
      {/* Top Grid: Active Gateway Selection + Routing Preferences */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <section className="obsidian-card relative overflow-hidden rounded-2xl p-5 sm:p-6 lg:col-span-7">
          <Spotlight size={240} className="from-[#f5a623]/12 via-sky-400/8 to-transparent" />
          <div className="flex items-start justify-between gap-3 mb-4">
            <div>
              <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-foreground">ModelGateway Routing Preview</h2>
              <p className="text-[12.5px] text-muted-foreground mt-0.5">Inspect deterministic model selection without running inference</p>
            </div>
            {displayedRoute && (
              <span
                className={`px-2 py-0.5 rounded-md text-[11px] font-mono border shrink-0 ${
                  !displayedRoute.eligible
                    ? 'border-[#e5484d]/35 bg-[#e5484d]/10 text-[#e5484d]'
                    : displayedRoute.is_local
                    ? 'border-[#f5a623]/30 bg-[#f5a623]/10 text-[#f5a623]'
                    : 'border-sky-400/25 bg-sky-400/10 text-sky-300'
                }`}
              >
                {!displayedRoute.eligible ? 'Blocked' : displayedRoute.is_local ? 'Local route' : 'Cloud route'}
              </span>
            )}
          </div>

          <div className="rounded-lg border border-border bg-background/70 p-4 mb-5">
            <div className="text-[12px] text-muted-foreground">Selected model</div>
            <div className="text-[17px] font-mono font-medium text-[#f5a623] mt-1">
              {displayedRoute
                ? displayedRoute.eligible
                  ? `${displayedRoute.provider} / ${displayedRoute.model}`
                  : 'No eligible model'
                : 'Awaiting gateway telemetry…'}
            </div>
            {displayedRoute?.reason && (
              <p className="text-[12.5px] text-muted-foreground mt-1.5 leading-relaxed">{displayedRoute.reason}</p>
            )}
            {displayedRoute?.error && (
              <p className="text-[12px] text-[#e5484d] mt-1.5 font-mono">{displayedRoute.error}</p>
            )}
            {showLocalDiagnostic && (
              <div className="mt-3 pt-3 border-t border-border flex flex-wrap items-center justify-between gap-3">
                <p className="text-[12px] text-muted-foreground">
                  {localModelsList.length > 0 && enabledLocalCount === 0
                    ? `All ${localModelsList.length} discovered local models are currently disabled in your catalog.`
                    : 'Local Ollama runtime (127.0.0.1:11434) is offline or returned no healthy models. Start Ollama or check health below.'}
                </p>
                <button
                  type="button"
                  onClick={onRefreshHealth}
                  disabled={!authenticated || healthRefreshing}
                  className="sunday-btn-secondary px-2.5 py-1 rounded-md text-[11.5px] font-medium text-foreground inline-flex items-center gap-1.5 shrink-0 disabled:opacity-40 cursor-pointer"
                >
                  <RefreshCw size={11} strokeWidth={1.5} className={healthRefreshing ? 'animate-spin' : ''} />
                  Retry Health Check
                </button>
              </div>
            )}
          </div>

          <form onSubmit={handlePreviewSubmit} className="space-y-3">
            <div className="flex flex-col sm:flex-row gap-2">
              <div className="relative flex-1">
                <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-white/35 pointer-events-none" />
                <input
                  type="text"
                  value={testPrompt}
                  onChange={(e) => setTestPrompt(e.target.value)}
                  placeholder="Enter sample prompt to preview routing..."
                  className="sunday-input w-full pl-9 pr-3 py-2 rounded-lg text-[13.5px] text-white placeholder:text-white/30"
                  disabled={!authenticated}
                />
              </div>
              <select
                value={category}
                onChange={(e) => setCategory(e.target.value)}
                aria-label="Task category hint"
                className="sunday-input px-3 py-2 rounded-lg text-[13px] text-white/85"
                disabled={!authenticated}
              >
                <option value="" className="bg-[#141418] text-white">Auto Category</option>
                <option value="code" className="bg-[#141418] text-white">Code</option>
                <option value="reasoning" className="bg-[#141418] text-white">Reasoning</option>
                <option value="vision" className="bg-[#141418] text-white">Vision</option>
                <option value="chat" className="bg-[#141418] text-white">Chat</option>
              </select>
              <button
                type="submit"
                disabled={!authenticated || !testPrompt.trim() || previewLoading}
                className="sunday-btn-primary px-4 py-2 rounded-xl text-[13px] disabled:opacity-40 flex items-center justify-center shrink-0 cursor-pointer"
              >
                <span className="kokonut-slide-text" data-label={previewLoading ? 'Testing…' : 'Preview Route'}>
                  <span>{previewLoading ? 'Testing…' : 'Preview Route'}</span>
                </span>
              </button>
            </div>
          </form>
        </section>

        {/* Routing Preferences Card */}
        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-5">
          <div className="mb-4">
            <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-foreground">Routing Preferences</h2>
            <p className="text-[12.5px] text-muted-foreground mt-0.5">Global model scoring weights</p>
          </div>

          <div className="divide-y divide-border rounded-lg border border-border bg-background/60">
            {[
              {
                key: 'prefer_local' as const,
                label: 'Prefer Local Models',
                desc: 'Score local Ollama providers above remote endpoints',
                checked: routingPrefs.prefer_local,
              },
              {
                key: 'allow_cloud_fallback' as const,
                label: 'Allow Cloud Fallback',
                desc: 'Permit cloud routing when permitted by active mode',
                checked: routingPrefs.allow_cloud_fallback,
              },
              {
                key: 'prefer_fast' as const,
                label: 'Prefer Low-Latency Models',
                desc: 'Prioritize faster quantized runtimes when eligible',
                checked: Boolean(routingPrefs.prefer_fast),
              },
              {
                key: 'prefer_cost' as const,
                label: 'Prefer Zero/Low Cost',
                desc: 'Bias model scoring toward zero-marginal-cost weights',
                checked: Boolean(routingPrefs.prefer_cost),
              },
              {
                key: 'enable_collaborative_stacking' as const,
                label: 'Collaborative Multi-Model Stacking',
                desc: 'Chain scout/vision analysts with code/reasoning specialists across stacked providers',
                checked: routingPrefs.enable_collaborative_stacking ?? true,
              },
              {
                key: 'adaptive_complexity_routing' as const,
                label: 'Adaptive Local/Cloud Complexity Routing',
                desc: 'Keep routine & sensitive tasks local; escalate complex coding, vision & long-context tasks',
                checked: routingPrefs.adaptive_complexity_routing ?? true,
              },
            ].map((item) => (
              <label
                key={item.key}
                className="flex items-center justify-between gap-3 px-4 py-3 hover:bg-white/[0.02] transition-colors cursor-pointer"
              >
                <div className="min-w-0">
                  <div className="text-[13px] font-medium text-white/90">{item.label}</div>
                  <div className="text-[12px] text-white/40 truncate">{item.desc}</div>
                </div>
                <input
                  type="checkbox"
                  checked={item.checked}
                  onChange={() => onTogglePref(item.key)}
                  disabled={!authenticated}
                  className="w-4 h-4 accent-[#ffc35a] rounded cursor-pointer shrink-0"
                />
              </label>
            ))}
          </div>
        </section>
      </div>

      {/* Bottom Grid: Provider Health + Discovered Catalog & History */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-5">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-foreground">Providers &amp; Runtime Health</h3>
            <div className="flex items-center gap-2">
              {onOpenProviderModal && (
                <button
                  type="button"
                  onClick={onOpenProviderModal}
                  disabled={!authenticated}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium border transition-colors disabled:opacity-40 cursor-pointer ${
                    intelligenceMode === 'online'
                      ? 'border-sky-400/35 bg-sky-500/15 text-sky-200 hover:bg-sky-500/25'
                      : 'border-border bg-secondary text-foreground hover:bg-[#2a2a2d]'
                  }`}
                >
                  {providerConfig?.online_ready ? 'Manage Online' : 'Configure Online'}
                </button>
              )}
              <button
                type="button"
                onClick={onRefreshHealth}
                disabled={!authenticated || healthRefreshing}
                className="sunday-btn-secondary px-3 py-1.5 rounded-xl text-[12px] flex items-center gap-1.5 disabled:opacity-40 cursor-pointer"
              >
                <RefreshCw size={12} strokeWidth={1.5} className={healthRefreshing ? 'animate-spin' : ''} />
                <span className="kokonut-slide-text" data-label="Check Health"><span>Check Health</span></span>
              </button>
            </div>
          </div>

          <div className="space-y-2">
            {providers.length === 0 && (
              <p className="text-[13px] text-muted-foreground">No providers returned by backend catalog yet.</p>
            )}
            {providers.map((p) => {
              const healthEntry = modelHealth?.providers?.[p.name]
              const isHealthy = healthEntry?.healthy ?? (p.name === modelHealth?.provider ? modelHealth.healthy : false)
              return (
                <div
                  key={p.name}
                  className="p-3.5 rounded-lg border border-border bg-background/60 flex items-start justify-between gap-3"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="text-[13.5px] font-medium text-foreground">{p.display_name || p.name}</span>
                      <span className="text-[11px] font-mono px-1.5 py-0.5 rounded bg-secondary text-muted-foreground border border-border">
                        {p.is_local ? 'Local' : 'Remote'}
                      </span>
                    </div>
                    <div className="text-[12px] font-mono text-muted-foreground truncate mt-1">
                      {p.base_url || 'Configured provider'}
                    </div>
                    {healthEntry?.message && (
                      <div className="text-[12px] text-muted-foreground mt-1">{healthEntry.message}</div>
                    )}
                  </div>
                  <div className="text-right shrink-0">
                    <span
                      className={`inline-flex items-center gap-1.5 text-[12px] ${
                        isHealthy ? 'text-[#4cc38a]' : 'text-[#f5a623]'
                      }`}
                    >
                      {isHealthy ? <CheckCircle2 size={13} strokeWidth={1.5} /> : <XCircle size={13} strokeWidth={1.5} />}
                      {healthEntry?.status || (isHealthy ? 'Healthy' : 'Unchecked')}
                    </span>
                    {typeof healthEntry?.latency_ms === 'number' && (
                      <div className="text-[11.5px] tabular-nums text-muted-foreground mt-0.5">
                        {healthEntry.latency_ms.toFixed(1)} ms
                      </div>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        </section>

        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-7 space-y-5">
          <div>
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-white">
                Discovered Model Catalog ({catalogModels.filter((m) => (m.enabled !== false || (m.is_local !== false && m.provider === 'ollama')) && m.health !== 'unhealthy' && m.health_status !== 'unavailable').length})
              </h3>
              <span className="text-[12px] text-white/40">Local &amp; cloud endpoints</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 max-h-[360px] overflow-y-auto pr-1">
              {catalogModels
                .filter((m) => (m.enabled !== false || (m.is_local !== false && m.provider === 'ollama')) && m.health !== 'unhealthy' && m.health_status !== 'unavailable')
                .map((m) => {
                const isEnabled = m.enabled !== false
                const isLocalModel = m.is_local !== false && m.provider === 'ollama'
                return (
                  <div
                    key={`${m.provider}-${m.id}`}
                    className={`p-3 rounded-lg border transition ${
                      isEnabled
                        ? 'border-white/[0.06] bg-white/[0.015]'
                        : 'border-white/[0.04] bg-white/[0.008] opacity-55'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[12.5px] font-mono font-medium text-gold-200 truncate">{m.name || m.id}</span>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <span className="text-[11.5px] text-white/45">{m.provider}</span>
                        {!isEnabled && (
                          <span className="px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-400/25 text-[10px] text-rose-200">
                            Disabled
                          </span>
                        )}
                        {isLocalModel && onToggleCatalogModel && (
                          <button
                            type="button"
                            data-testid={`toggle-model-${m.name || m.id}`}
                            disabled={!authenticated}
                            onClick={() => onToggleCatalogModel(m.id || m.name, !isEnabled)}
                            className={`px-2 py-0.5 rounded text-[10.5px] font-medium border transition disabled:opacity-40 ${
                              isEnabled
                                ? 'border-white/[0.12] bg-white/[0.04] text-white/75 hover:border-rose-400/35 hover:text-rose-200'
                                : 'border-emerald-400/35 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25'
                            }`}
                          >
                            {isEnabled ? 'Disable' : 'Enable'}
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1.5 mt-2">
                      {(m.capabilities || []).slice(0, 4).map((cap) => (
                        <span
                          key={cap}
                          className="px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.06] text-[11px] text-white/60"
                        >
                          {cap}
                        </span>
                      ))}
                      {typeof m.estimated_vram_mb === 'number' && (
                        <span className="px-1.5 py-0.5 rounded bg-white/[0.03] text-[11px] tabular-nums text-white/45">
                          ~{(m.estimated_vram_mb / 1024).toFixed(1)} GB VRAM
                        </span>
                      )}
                    </div>
                  </div>
                )
              })}
              {catalogModels.length === 0 && (
                <p className="text-[13px] text-white/40 col-span-2">
                  No local or cloud models discovered yet. Ensure Ollama is running if using local inference.
                </p>
              )}
            </div>
          </div>

          <div className="pt-4 border-t border-white/[0.06]">
            <div className="flex items-center justify-between mb-2.5">
              <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-white">
                Recent Routing Decisions ({routingHistory.length})
              </h3>
              <span className="text-[12px] text-white/40">Session routing log</span>
            </div>
            <div className="max-h-40 overflow-y-auto space-y-1.5 pr-1">
              {routingHistory.slice(0, 8).map((entry, idx) => (
                <div
                  key={idx}
                  className="px-3 py-2 rounded-lg border border-white/[0.05] bg-white/[0.015] flex items-center justify-between gap-3 text-[12.5px]"
                >
                  <div className="min-w-0">
                    <div className="font-mono text-white/85 truncate">
                      {entry.selected_provider ? `${entry.selected_provider} / ${entry.selected_model}` : entry.reason || 'Decision'}
                    </div>
                    {entry.reason && <div className="text-[12px] text-white/40 truncate">{entry.reason}</div>}
                  </div>
                  {entry.operating_mode && (
                    <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-white/[0.05] text-gold-200 shrink-0">
                      {entry.operating_mode.toUpperCase()}
                    </span>
                  )}
                </div>
              ))}
              {routingHistory.length === 0 && (
                <p className="text-[13px] text-white/40">No gateway routing traces recorded in this session yet.</p>
              )}
            </div>
          </div>
        </section>
      </div>
    </div>
  )
}
