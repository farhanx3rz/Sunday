import React, { useEffect, useState } from 'react'
import { Check, Cpu, Laptop, Radio, X } from 'lucide-react'
import { ApiError, apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import type { Mode, SystemStatus } from '../api/types'
import { triggerHaptic } from '../lib/nativeBridge'
import { useSundayStore } from '../state/store'
import { BottomSheet } from './ui/bottom-sheet'

interface CatalogModelItem {
  id: string
  name: string
  provider: string
  is_local?: boolean
  enabled?: boolean
}

interface RoutingPrefsResponse {
  active_provider?: string
  active_model?: string
  mode_routing?: SystemStatus['mode_routing']
}

interface ChatModelSheetProps {
  open: boolean
  onClose: () => void
}

const MODE_OPTIONS: Array<{ id: Mode; label: string }> = [
  { id: 'local', label: 'Local' },
  { id: 'online', label: 'Online' },
  { id: 'auto', label: 'Auto' },
]

export const ChatModelSheet: React.FC<ChatModelSheetProps> = ({ open, onClose }) => {
  const { connectionState } = useSession()
  const { systemStatus, devices, patchSystemStatus, queueOfflineMode, reconcile } = useSundayStore()

  const [models, setModels] = useState<CatalogModelItem[]>([])
  const [loadingModels, setLoadingModels] = useState(false)
  const [busyModelId, setBusyModelId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const mode: Mode = systemStatus?.mode ?? 'local'
  const onlineDevices = devices.filter((d) => !d.revoked && d.online)
  const pcOnline = onlineDevices.length > 0
  const activeProvider =
    systemStatus?.active_provider || (mode === 'online' ? 'Cloud API' : 'Ollama')
  const activeModel = systemStatus?.active_model || 'Auto'

  useEffect(() => {
    if (!open) return
    let cancelled = false
    setLoadingModels(true)
    setError(null)
    Promise.all([
      apiClient.getJson<{ models?: CatalogModelItem[] }>('/models').catch(() => ({ models: [] })),
      apiClient.getJson<Record<string, unknown>>('/models/routing/preferences').catch(() => null),
    ])
      .then(([modelsRes]) => {
        if (cancelled) return
        setModels(Array.isArray(modelsRes?.models) ? modelsRes.models : [])
      })
      .finally(() => {
        if (!cancelled) setLoadingModels(false)
      })
    return () => {
      cancelled = true
    }
  }, [open])

  const handleSelectMode = async (nextMode: Mode) => {
    if (nextMode === mode) return
    setError(null)
    triggerHaptic('light')
    const prevMode = mode
    const prevProvider = systemStatus?.active_provider
    const prevModel = systemStatus?.active_model
    const nextRoute = systemStatus?.mode_routing?.[nextMode]
    patchSystemStatus({
      mode: nextMode,
      active_provider: nextRoute?.provider ?? prevProvider,
      active_model: nextRoute?.model ?? prevModel,
    })
    try {
      const updated = await apiClient.putJson<{
        mode: Mode
        active_provider?: string
        active_model?: string
        mode_routing?: SystemStatus['mode_routing']
      }>('/system/modes', { mode: nextMode })
      queueOfflineMode(null)
      patchSystemStatus({
        mode: updated.mode,
        active_provider: updated.active_provider ?? systemStatus?.active_provider,
        active_model: updated.active_model ?? systemStatus?.active_model,
        mode_routing: updated.mode_routing ?? systemStatus?.mode_routing,
      })
      void reconcile()
    } catch (err) {
      if (!(err instanceof ApiError)) {
        queueOfflineMode(nextMode)
        setError('Offline — mode change queued for reconnect.')
      } else {
        patchSystemStatus({
          mode: prevMode,
          active_provider: prevProvider,
          active_model: prevModel,
        })
        setError(err.message || 'Failed to update mode.')
      }
    }
  }

  const handleSelectModel = async (model: CatalogModelItem) => {
    setError(null)
    setBusyModelId(model.id)
    triggerHaptic('light')
    const prefPatch =
      mode === 'online'
        ? { online_preferred_provider: model.provider, online_preferred_model: model.id }
        : mode === 'auto'
          ? { auto_preferred_provider: model.provider, auto_preferred_model: model.id }
          : { local_preferred_provider: model.provider, local_preferred_model: model.id }

    const prevProvider = systemStatus?.active_provider
    const prevModel = systemStatus?.active_model
    patchSystemStatus({
      active_provider: model.provider,
      active_model: model.id,
    })

    try {
      const updated = await apiClient.putJson<RoutingPrefsResponse>(
        '/models/routing/preferences',
        prefPatch,
      )
      patchSystemStatus({
        active_provider: updated.active_provider ?? model.provider,
        active_model: updated.active_model ?? model.id,
        mode_routing: updated.mode_routing ?? systemStatus?.mode_routing,
      })
      void reconcile()
      onClose()
    } catch (err) {
      patchSystemStatus({
        active_provider: prevProvider,
        active_model: prevModel,
      })
      setError(err instanceof Error ? err.message : 'Failed to switch model.')
    } finally {
      setBusyModelId(null)
    }
  }

  const enabledModels = models.filter((m) => m.enabled !== false)
  const filteredModels = enabledModels.filter((m) => {
    if (mode === 'local') return m.is_local !== false
    if (mode === 'online') return m.is_local === false
    return true
  })

  const connLabel =
    connectionState === 'connected'
      ? 'Connected'
      : connectionState === 'reconnecting'
        ? 'Syncing'
        : connectionState === 'connecting'
          ? 'Connecting'
          : 'Offline'

  return (
    <BottomSheet
      open={open}
      onClose={onClose}
      ariaLabel="Model and connection"
      zIndexClass="z-[70]"
    >
      <div className="flex items-center justify-between gap-2 pb-3 shrink-0">
        <div className="min-w-0">
          <h2 className="text-[16px] font-medium tracking-tight text-foreground">
            Model &amp; Connection
          </h2>
          <p className="text-[12px] text-muted-foreground truncate">
            Routing mode, PC link, and active model
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close model sheet"
          className="size-11 rounded-xl flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-secondary sunday-press shrink-0"
        >
          <X size={18} />
        </button>
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain space-y-4 pb-2">
            {/* PC Link & Provider Status */}
            <div className="rounded-2xl border border-border bg-background/70 p-3.5 space-y-2.5">
              <div className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-2 min-w-0">
                  <Laptop size={15} className="text-muted-foreground shrink-0" />
                  <span className="text-[13px] text-secondary-foreground">PC Link</span>
                </div>
                <div className="flex items-center gap-1.5 min-w-0">
                  <span
                    className={`size-2 rounded-full shrink-0 ${
                      pcOnline ? 'bg-positive' : 'bg-muted-foreground/60'
                    }`}
                  />
                  <span className="font-mono text-[12px] text-foreground truncate">
                    {pcOnline
                      ? onlineDevices.map((d) => d.name).filter(Boolean).join(', ') || 'Connected'
                      : 'Offline'}
                  </span>
                </div>
              </div>

              <div className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-2 min-w-0">
                  <Radio size={15} className="text-muted-foreground shrink-0" />
                  <span className="text-[13px] text-secondary-foreground">Provider</span>
                </div>
                <div className="flex items-center gap-2 min-w-0">
                  <span className="font-mono text-[12px] text-foreground truncate">
                    {activeProvider}
                  </span>
                  <span className="rounded-md border border-border bg-secondary px-1.5 py-0.5 font-mono text-[10.5px] text-muted-foreground shrink-0">
                    {connLabel}
                  </span>
                </div>
              </div>

              <div className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-2 min-w-0">
                  <Cpu size={15} className="text-muted-foreground shrink-0" />
                  <span className="text-[13px] text-secondary-foreground">Active Model</span>
                </div>
                <span className="font-mono text-[12px] text-foreground truncate max-w-[200px]">
                  {activeModel}
                </span>
              </div>
            </div>

            {/* Mode Segmented Control */}
            <div className="space-y-1.5">
              <span className="font-mono text-[11px] uppercase tracking-wider text-muted-foreground px-0.5">
                Routing Mode
              </span>
              <div
                role="radiogroup"
                aria-label="Routing mode"
                className="grid grid-cols-3 gap-1.5 rounded-2xl border border-border bg-background/70 p-1"
              >
                {MODE_OPTIONS.map((opt) => {
                  const selected = mode === opt.id
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="radio"
                      aria-checked={selected}
                      onClick={() => void handleSelectMode(opt.id)}
                      className={`min-h-[44px] rounded-xl text-[13px] font-medium transition-colors sunday-press ${
                        selected
                          ? 'bg-secondary text-foreground border border-white/[0.12]'
                          : 'text-muted-foreground hover:text-foreground border border-transparent'
                      }`}
                    >
                      {opt.label}
                    </button>
                  )
                })}
              </div>
            </div>

            {error && (
              <div className="rounded-xl border border-accent/40 bg-accent/10 px-3 py-2 text-[12px] text-accent">
                {error}
              </div>
            )}

            {/* Available Models */}
            <div className="space-y-1.5">
              <span className="font-mono text-[11px] uppercase tracking-wider text-muted-foreground px-0.5">
                Models
              </span>
              {loadingModels ? (
                <div className="rounded-2xl border border-border bg-background/60 px-3.5 py-4 text-[12.5px] text-muted-foreground">
                  Loading models…
                </div>
              ) : filteredModels.length > 0 ? (
                <div className="space-y-1.5">
                  {filteredModels.map((m) => {
                    const isActive =
                      activeModel === m.id ||
                      activeModel === m.name
                    const isBusy = busyModelId === m.id
                    return (
                      <button
                        key={`${m.provider}-${m.id}`}
                        type="button"
                        disabled={Boolean(busyModelId)}
                        onClick={() => void handleSelectModel(m)}
                        className={`w-full min-h-[44px] rounded-2xl border px-3.5 py-2.5 flex items-center justify-between gap-3 text-left transition-colors sunday-press ${
                          isActive
                            ? 'border-accent/45 bg-secondary/90 text-foreground'
                            : 'border-border bg-background/60 hover:bg-secondary/60 text-foreground'
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="text-[14px] font-medium truncate">
                            {m.name || m.id}
                          </div>
                          <div className="font-mono text-[11px] text-muted-foreground truncate">
                            {m.provider} · {m.is_local === false ? 'Online' : 'Local'}
                          </div>
                        </div>
                        {isActive && (
                          <Check size={16} className="text-accent shrink-0" />
                        )}
                        {isBusy && !isActive && (
                          <span className="font-mono text-[11px] text-muted-foreground shrink-0">
                            …
                          </span>
                        )}
                      </button>
                    )
                  })}
                </div>
              ) : (
                <div className="rounded-2xl border border-border bg-background/60 px-3.5 py-3 flex items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-[14px] font-medium text-foreground truncate">
                      {activeModel}
                    </div>
                    <div className="font-mono text-[11px] text-muted-foreground truncate">
                      {activeProvider} · {mode.toUpperCase()}
                    </div>
                  </div>
                  <Check size={16} className="text-accent shrink-0" />
                </div>
              )}
            </div>
          </div>
    </BottomSheet>
  )
}
