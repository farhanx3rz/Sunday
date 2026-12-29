import React, { useMemo, useState } from 'react'
import { CheckCircle2, RefreshCw, Search, XCircle } from 'lucide-react'
import { cn } from '../lib/utils'
import type {
  CatalogModel,
  ModelHealthResponse,
  ModelRoutingInfo,
  ProviderConfigStatus,
  ProviderDetail,
  RoutingHistoryEntry,
  RoutingPreferences,
} from '../types'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Empty } from './ui/empty'
import { Input } from './ui/input'
import { Switch } from './ui/switch'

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
  onConnectOnlineProvider?: (
    providerId: string,
    apiKey: string,
    preferredModel?: string,
    appendKey?: boolean,
    baseUrl?: string,
  ) => Promise<void>
  onActivateOnlineProvider?: (
    providerId: string,
    preferredModel?: string,
    keyId?: string,
  ) => Promise<void>
  onRemoveOnlineProvider?: (providerId: string, keyId?: string) => Promise<void>
  onlineBusy?: boolean
  onlineError?: string | null
}

export const ModelsRoutingPanel: React.FC<ModelsRoutingPanelProps> = ({
  authenticated,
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
  onConnectOnlineProvider,
  onActivateOnlineProvider,
  onRemoveOnlineProvider,
  onlineBusy = false,
  onlineError = null,
}) => {
  const [testPrompt, setTestPrompt] = useState('Analyze repository diagnostics and propose a safe patch')
  const [category, setCategory] = useState<string>('')
  const [cardUrls, setCardUrls] = useState<Record<string, string>>({})
  const [cardKeys, setCardKeys] = useState<Record<string, string>>({})
  const [cardModels, setCardModels] = useState<Record<string, string>>({})
  const [cardLocalError, setCardLocalError] = useState<string | null>(null)
  const [busyProviderId, setBusyProviderId] = useState<string | null>(null)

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

  const visibleCatalogModels = useMemo(
    () =>
      catalogModels.filter(
        (m) =>
          (m.enabled !== false || (m.is_local !== false && m.provider === 'ollama')) &&
          m.health !== 'unhealthy' &&
          m.health_status !== 'unavailable',
      ),
    [catalogModels],
  )

  return (
    <div className="flex flex-col gap-5 animate-fade-in">
      {/* Top Grid: Active Gateway Selection + Routing Preferences */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <Card className="p-5 sm:p-6 lg:col-span-7">
          <div className="flex items-start justify-between gap-3 mb-4">
            <div>
              <h2 className="text-[15px] font-medium tracking-[-0.01em] text-foreground">
                ModelGateway Routing Preview
              </h2>
              <p className="text-[12.5px] text-muted-foreground mt-0.5">
                Inspect deterministic model selection without running inference
              </p>
            </div>
            {displayedRoute && (
              <Badge
                variant={!displayedRoute.eligible ? 'destructive' : displayedRoute.is_local ? 'accent' : 'online'}
                className="font-mono shrink-0"
              >
                {!displayedRoute.eligible ? 'Blocked' : displayedRoute.is_local ? 'Local route' : 'Cloud route'}
              </Badge>
            )}
          </div>

          <div className="rounded-lg border border-border bg-background p-4 mb-5">
            <div className="text-[12px] text-muted-foreground">Selected model</div>
            <div className="text-[17px] font-mono font-medium text-accent mt-1">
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
              <p className="text-[12px] text-destructive mt-1.5 font-mono">{displayedRoute.error}</p>
            )}
            {showLocalDiagnostic && (
              <div className="mt-3 pt-3 border-t border-border flex flex-wrap items-center justify-between gap-3">
                <p className="text-[12px] text-muted-foreground">
                  {localModelsList.length > 0 && enabledLocalCount === 0
                    ? `All ${localModelsList.length} discovered local models are currently disabled in your catalog.`
                    : 'Local Ollama runtime (127.0.0.1:11434) is offline or returned no healthy models. Start Ollama or check health below.'}
                </p>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={onRefreshHealth}
                  disabled={!authenticated || healthRefreshing}
                >
                  <RefreshCw size={12} strokeWidth={1.5} className={healthRefreshing ? 'animate-spin' : ''} />
                  Retry Health Check
                </Button>
              </div>
            )}
          </div>

          <form onSubmit={handlePreviewSubmit} className="flex flex-col sm:flex-row gap-2">
            <div className="relative flex-1">
              <Search size={14} strokeWidth={1.5} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none" />
              <Input
                type="text"
                value={testPrompt}
                onChange={(e) => setTestPrompt(e.target.value)}
                placeholder="Enter sample prompt to preview routing..."
                className="pl-9"
                disabled={!authenticated}
              />
            </div>
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              aria-label="Task category hint"
              className="h-9 px-3 rounded-lg text-[13px] text-foreground bg-background border border-border focus:outline-none focus:border-white/[0.25]"
              disabled={!authenticated}
            >
              <option value="">Auto Category</option>
              <option value="code">Code</option>
              <option value="reasoning">Reasoning</option>
              <option value="vision">Vision</option>
              <option value="chat">Chat</option>
            </select>
            <Button
              type="submit"
              variant="default"
              disabled={!authenticated || !testPrompt.trim() || previewLoading}
              className="shrink-0"
            >
              {previewLoading ? 'Testing…' : 'Preview Route'}
            </Button>
          </form>
        </Card>

        {/* Routing Preferences Card */}
        <Card className="p-5 sm:p-6 lg:col-span-5">
          <div className="mb-4">
            <h2 className="text-[15px] font-medium tracking-[-0.01em] text-foreground">Routing Preferences</h2>
            <p className="text-[12.5px] text-muted-foreground mt-0.5">Global model scoring weights</p>
          </div>

          <div className="divide-y divide-border rounded-lg border border-border bg-background">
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
                className="flex items-center justify-between gap-3 px-4 py-3 hover:bg-secondary/40 transition-colors cursor-pointer"
              >
                <div className="min-w-0">
                  <div className="text-[13px] font-medium text-foreground">{item.label}</div>
                  <div className="text-[12px] text-muted-foreground leading-snug mt-0.5">{item.desc}</div>
                </div>
                <span className="relative inline-flex items-center shrink-0">
                  <input
                    type="checkbox"
                    checked={item.checked}
                    onChange={() => onTogglePref(item.key)}
                    disabled={!authenticated}
                    aria-label={item.label}
                    className="peer sr-only"
                  />
                  <span
                    aria-hidden="true"
                    className={cn(
                      'inline-flex h-6 w-11 items-center rounded-full border p-0.5 transition-colors peer-disabled:opacity-45',
                      item.checked
                        ? item.key === 'allow_cloud_fallback'
                          ? 'border-online/45 bg-online/25'
                          : 'border-accent/45 bg-accent/25'
                        : 'border-border bg-secondary',
                    )}
                  >
                    <span
                      className={cn(
                        'size-4 rounded-full transition-transform duration-150',
                        item.checked
                          ? item.key === 'allow_cloud_fallback'
                            ? 'translate-x-5 bg-online'
                            : 'translate-x-5 bg-accent'
                          : 'translate-x-0.5 bg-muted-foreground',
                      )}
                    />
                  </span>
                </span>
              </label>
            ))}
          </div>
        </Card>
      </div>

      {/* Bottom Grid: Provider Health + Discovered Catalog & History */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <Card className="p-5 sm:p-6 lg:col-span-5">
          <div className="flex items-center justify-between gap-2 mb-4">
            <h3 className="text-[14.5px] font-medium tracking-[-0.01em] text-foreground">
              Providers &amp; Runtime Health
            </h3>
            <div className="flex items-center gap-2">
              {onOpenProviderModal && (
                <Button
                  variant={intelligenceMode === 'online' ? 'online' : 'secondary'}
                  size="sm"
                  onClick={onOpenProviderModal}
                  disabled={!authenticated}
                >
                  {providerConfig?.online_ready ? 'Manage Online' : 'Configure Online'}
                </Button>
              )}
              <Button
                variant="secondary"
                size="sm"
                onClick={onRefreshHealth}
                disabled={!authenticated || healthRefreshing}
              >
                <RefreshCw size={12} strokeWidth={1.5} className={healthRefreshing ? 'animate-spin' : ''} />
                Check Health
              </Button>
            </div>
          </div>

          <div className="flex flex-col gap-2">
            {providers.length === 0 ? (
              <Empty
                title="No providers returned yet"
                description="Waiting for backend model provider catalog."
                className="py-6"
              />
            ) : (
              providers.map((p) => {
                const healthEntry = modelHealth?.providers?.[p.name]
                const isHealthy = healthEntry?.healthy ?? (p.name === modelHealth?.provider ? modelHealth.healthy : false)
                return (
                  <div
                    key={p.name}
                    className="p-3.5 rounded-lg border border-border bg-background flex items-start justify-between gap-3"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-[13.5px] font-medium text-foreground">{p.display_name || p.name}</span>
                        <Badge variant="outline" className="font-mono text-[10.5px]">
                          {p.is_local ? 'Local' : 'Remote'}
                        </Badge>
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
                        className={cn(
                          'inline-flex items-center gap-1.5 text-[12px]',
                          isHealthy ? 'text-positive' : 'text-accent',
                        )}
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
              })
            )}
          </div>
        </Card>

        <Card className="p-5 sm:p-6 lg:col-span-7 flex flex-col gap-5">
          <div>
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-[14.5px] font-medium tracking-[-0.01em] text-foreground">
                Discovered Model Catalog ({visibleCatalogModels.length})
              </h3>
              <span className="text-[12px] text-muted-foreground">Local &amp; cloud endpoints</span>
            </div>
            {visibleCatalogModels.length === 0 ? (
              <Empty
                title="No active models discovered"
                description="Ensure Ollama is running for local inference or configure an online provider."
                className="py-6"
              />
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 max-h-[360px] overflow-y-auto pr-1">
                {visibleCatalogModels.map((m) => {
                  const isEnabled = m.enabled !== false
                  const isLocalModel = m.is_local !== false && m.provider === 'ollama'
                  return (
                    <div
                      key={`${m.provider}-${m.id}`}
                      className={cn(
                        'p-3 rounded-lg border transition-colors bg-background',
                        isEnabled ? 'border-border' : 'border-border opacity-60',
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[12.5px] font-mono font-medium text-accent truncate">
                          {m.name || m.id}
                        </span>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <span className="text-[11.5px] text-muted-foreground">{m.provider}</span>
                          {!isEnabled && <Badge variant="destructive">Disabled</Badge>}
                          {isLocalModel && onToggleCatalogModel && (
                            <Button
                              variant={isEnabled ? 'secondary' : 'positive'}
                              size="sm"
                              data-testid={`toggle-model-${m.name || m.id}`}
                              disabled={!authenticated}
                              onClick={() => onToggleCatalogModel(m.id || m.name, !isEnabled)}
                              className="h-6 px-2 text-[11px]"
                            >
                              {isEnabled ? 'Disable' : 'Enable'}
                            </Button>
                          )}
                        </div>
                      </div>
                      <div className="flex flex-wrap gap-1.5 mt-2">
                        {(m.capabilities || []).slice(0, 4).map((cap) => (
                          <Badge key={cap} variant="secondary" className="text-[11px] font-normal">
                            {cap}
                          </Badge>
                        ))}
                        {typeof m.estimated_vram_mb === 'number' && (
                          <Badge variant="outline" className="text-[11px] tabular-nums font-normal">
                            ~{(m.estimated_vram_mb / 1024).toFixed(1)} GB VRAM
                          </Badge>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>

          <div className="pt-4 border-t border-border">
            <div className="flex items-center justify-between mb-2.5">
              <h3 className="text-[14.5px] font-medium tracking-[-0.01em] text-foreground">
                Recent Routing Decisions ({routingHistory.length})
              </h3>
              <span className="text-[12px] text-muted-foreground">Session routing log</span>
            </div>
            <div className="max-h-40 overflow-y-auto flex flex-col gap-1.5 pr-1">
              {routingHistory.slice(0, 8).map((entry, idx) => (
                <div
                  key={idx}
                  className="px-3 py-2 rounded-lg border border-border bg-background flex items-center justify-between gap-3 text-[12.5px]"
                >
                  <div className="min-w-0">
                    <div className="font-mono text-foreground truncate">
                      {entry.selected_provider
                        ? `${entry.selected_provider} / ${entry.selected_model}`
                        : entry.reason || 'Decision'}
                    </div>
                    {entry.reason && <div className="text-[12px] text-muted-foreground truncate">{entry.reason}</div>}
                  </div>
                  {entry.operating_mode && (
                    <Badge variant="accent" className="font-mono shrink-0">
                      {entry.operating_mode.toUpperCase()}
                    </Badge>
                  )}
                </div>
              ))}
              {routingHistory.length === 0 && (
                <p className="text-[12.5px] text-muted-foreground">
                  No gateway routing traces recorded in this session yet.
                </p>
              )}
            </div>
          </div>
        </Card>
      </div>

      {/* Online Providers Card (including My GPU) */}
      {providerConfig?.providers && providerConfig.providers.length > 0 && (
        <Card className="p-5 sm:p-6">
          <div className="flex items-center justify-between gap-2 mb-4">
            <div>
              <h3 className="text-[14.5px] font-medium tracking-[-0.01em] text-foreground">
                Online Providers
              </h3>
              <p className="text-[12.5px] text-muted-foreground mt-0.5">
                Configure cloud &amp; private serverless GPU endpoints (encrypted at rest)
              </p>
            </div>
            {onOpenProviderModal && (
              <Button variant="secondary" size="sm" onClick={onOpenProviderModal} disabled={!authenticated}>
                Open Provider Modal
              </Button>
            )}
          </div>

          {(cardLocalError || onlineError) && (
            <p className="text-[12px] text-destructive mb-3 font-mono">{cardLocalError || onlineError}</p>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {providerConfig.providers.map((prov) => {
              const needsUrl = prov.id === 'my_gpu' || Boolean(prov.requires_base_url)
              const urlVal = cardUrls[prov.id] ?? prov.base_url ?? ''
              const keyVal = cardKeys[prov.id] ?? ''
              const modelVal = cardModels[prov.id] ?? prov.active_model ?? prov.models[0] ?? ''
              const isPrimary = providerConfig.active_provider === prov.id
              const isBusy = onlineBusy && busyProviderId === prov.id

              return (
                <div
                  key={prov.id}
                  data-testid={`online-provider-card-${prov.id}`}
                  className={cn(
                    'p-4 rounded-lg border bg-background flex flex-col gap-2.5',
                    isPrimary ? 'border-white/[0.22]' : 'border-border',
                  )}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-[13.5px] font-medium text-foreground">{prov.name}</span>
                        <Badge variant={prov.configured ? (isPrimary ? 'positive' : 'secondary') : 'outline'}>
                          {prov.configured ? (isPrimary ? 'Primary' : 'Configured') : 'Unconfigured'}
                        </Badge>
                      </div>
                      <div className="text-[11.5px] font-mono text-muted-foreground truncate mt-0.5">
                        {prov.status_detail}
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      {prov.configured && onActivateOnlineProvider && (
                        <Button
                          size="sm"
                          variant={isPrimary ? 'default' : 'secondary'}
                          disabled={!authenticated || onlineBusy}
                          onClick={async () => {
                            setCardLocalError(null)
                            setBusyProviderId(prov.id)
                            try {
                              await onActivateOnlineProvider(prov.id, modelVal || undefined)
                            } finally {
                              setBusyProviderId(null)
                            }
                          }}
                        >
                          {isPrimary ? 'Primary' : 'Use'}
                        </Button>
                      )}
                      {prov.configured && onRemoveOnlineProvider && (
                        <Button
                          size="sm"
                          variant="destructive"
                          disabled={!authenticated || onlineBusy}
                          onClick={async () => {
                            setCardLocalError(null)
                            setBusyProviderId(prov.id)
                            try {
                              await onRemoveOnlineProvider(prov.id)
                            } finally {
                              setBusyProviderId(null)
                            }
                          }}
                        >
                          Remove
                        </Button>
                      )}
                    </div>
                  </div>

                  {prov.models.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {prov.models.slice(0, 4).map((m) => (
                        <button
                          key={m}
                          type="button"
                          onClick={() => {
                            setCardModels((prev) => ({ ...prev, [prov.id]: m }))
                            if (prov.configured && onActivateOnlineProvider) {
                              void onActivateOnlineProvider(prov.id, m)
                            }
                          }}
                          className={cn(
                            'px-2 py-0.5 rounded border text-[11px] font-mono cursor-pointer transition-colors',
                            modelVal === m
                              ? 'border-white/[0.24] bg-secondary text-foreground'
                              : 'border-border bg-sidebar text-muted-foreground hover:text-foreground',
                          )}
                        >
                          {m}
                        </button>
                      ))}
                    </div>
                  )}

                  {needsUrl && (
                    <Input
                      type="url"
                      value={urlVal}
                      onChange={(e) => {
                        setCardUrls((prev) => ({ ...prev, [prov.id]: e.target.value }))
                        setCardLocalError(null)
                      }}
                      placeholder="https://...modal.run"
                      aria-label={`${prov.name} URL`}
                      disabled={!authenticated || onlineBusy}
                      className="font-mono text-[12px]"
                    />
                  )}

                  <div className="flex gap-2">
                    <Input
                      type="password"
                      value={keyVal}
                      onChange={(e) => {
                        setCardKeys((prev) => ({ ...prev, [prov.id]: e.target.value }))
                        setCardLocalError(null)
                      }}
                      placeholder={prov.configured ? 'Update API key...' : 'Paste API key...'}
                      aria-label={`${prov.name} API key`}
                      disabled={!authenticated || onlineBusy}
                      className="font-mono text-[12px]"
                    />
                    {onConnectOnlineProvider && (
                      <Button
                        type="button"
                        size="sm"
                        disabled={!authenticated || onlineBusy || !keyVal.trim() || (needsUrl && !urlVal.trim())}
                        onClick={async () => {
                          setCardLocalError(null)
                          if (needsUrl && !urlVal.trim().startsWith('https://')) {
                            setCardLocalError('My GPU URL must start with https://')
                            return
                          }
                          setBusyProviderId(prov.id)
                          try {
                            await onConnectOnlineProvider(
                              prov.id,
                              keyVal.trim(),
                              modelVal || undefined,
                              false,
                              needsUrl ? urlVal.trim() : undefined,
                            )
                            setCardKeys((prev) => ({ ...prev, [prov.id]: '' }))
                          } finally {
                            setBusyProviderId(null)
                          }
                        }}
                      >
                        {isBusy ? (needsUrl ? 'Starting GPU…' : 'Connecting…') : 'Connect'}
                      </Button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        </Card>
      )}
    </div>
  )
}
