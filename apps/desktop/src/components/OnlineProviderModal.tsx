import React, { useEffect, useRef, useState } from 'react'
import { CheckCircle2, Eye, EyeOff, KeyRound, Lock, Plus, ShieldAlert, Star, Trash2, X } from 'lucide-react'
import { useSpringEntrance } from '../lib/animeMotion'
import { BorderTrail, TextShimmer } from './motion-primitives'
import type { OnlineProviderInfo, ProviderConfigStatus } from '../types'

interface OnlineProviderModalProps {
  open: boolean
  offlineLocked: boolean
  providerConfig: ProviderConfigStatus | null
  connecting: boolean
  removing: boolean
  error: string | null
  onClose: () => void
  onConnect: (providerId: string, apiKey: string, preferredModel?: string, appendKey?: boolean) => Promise<void>
  onActivateExisting: (providerId: string, preferredModel?: string, keyId?: string) => Promise<void>
  onRemoveKey: (providerId: string, keyId?: string) => Promise<void>
}

const getProviderMeta = (providerId: string) => {
  switch (providerId) {
    case 'deepseek':
      return {
        placeholder: 'Enter sk-... DeepSeek API key',
        endpointLabel: 'DeepSeek (api.deepseek.com)',
        validatingText: 'Validating API credentials with DeepSeek…',
      }
    case 'gemini':
      return {
        placeholder: 'Enter AIza... Google Gemini API key',
        endpointLabel: 'Google Gemini (generativelanguage.googleapis.com)',
        validatingText: 'Validating API credentials with Google Gemini…',
      }
    case 'nvidia':
      return {
        placeholder: 'Enter nvapi-... NVIDIA NIM API key',
        endpointLabel: 'NVIDIA NIM (integrate.api.nvidia.com)',
        validatingText: 'Validating API credentials with NVIDIA NIM…',
      }
    default:
      return {
        placeholder: 'Enter xai-... API key',
        endpointLabel: 'xAI (api.x.ai)',
        validatingText: 'Validating API credentials with xAI and discovering available Grok models…',
      }
  }
}

const formatModelOptionLabel = (providerId: string, modelName: string): string => {
  if (providerId === 'deepseek') {
    if (modelName === 'deepseek-chat') return 'Flash (deepseek-chat — General & Reasoning)'
    if (modelName === 'deepseek-reasoner') return 'Pro (deepseek-reasoner — DeepSeek-R1)'
  }
  if (providerId === 'gemini') {
    if (modelName === 'gemini-3.5-flash-lite') return 'Flash Lite (gemini-3.5-flash-lite)'
    if (modelName === 'gemini-3.5-flash') return 'Flash 3.5 (gemini-3.5-flash)'
    if (modelName === 'gemini-2.5-flash') return 'Flash (gemini-2.5-flash)'
    if (modelName === 'gemini-2.5-pro') return 'Pro (gemini-2.5-pro)'
  }
  return modelName
}

export const OnlineProviderModal: React.FC<OnlineProviderModalProps> = ({
  open,
  offlineLocked,
  providerConfig,
  connecting,
  removing,
  error,
  onClose,
  onConnect,
  onActivateExisting,
  onRemoveKey,
}) => {
  const providers: OnlineProviderInfo[] = providerConfig?.providers ?? [
    {
      id: 'grok',
      name: 'Grok (xAI)',
      description: 'xAI frontier reasoning and real-time online intelligence.',
      implemented: true,
      configured: false,
      masked_key: null,
      healthy: false,
      health_status: 'unconfigured',
      status_detail: 'API key not configured',
      models: [],
      active_model: null,
    },
    {
      id: 'deepseek',
      name: 'DeepSeek',
      description: 'DeepSeek cloud intelligence (Flash: deepseek-chat, Pro: deepseek-reasoner).',
      implemented: true,
      configured: false,
      masked_key: null,
      healthy: false,
      health_status: 'unconfigured',
      status_detail: 'API key not configured',
      models: ['deepseek-chat', 'deepseek-reasoner'],
      active_model: null,
    },
    {
      id: 'gemini',
      name: 'Google Gemini',
      description: 'Google Gemini multimodal & reasoning cloud models (Flash & Pro).',
      implemented: true,
      configured: false,
      masked_key: null,
      healthy: false,
      health_status: 'unconfigured',
      status_detail: 'API key not configured',
      models: ['gemini-3.5-flash-lite', 'gemini-3.5-flash', 'gemini-2.5-flash', 'gemini-2.5-pro'],
      active_model: null,
    },
    {
      id: 'nvidia',
      name: 'NVIDIA NIM',
      description: 'NVIDIA Nemotron 3.5 & MiniMax cloud endpoints.',
      implemented: true,
      configured: false,
      masked_key: null,
      healthy: false,
      health_status: 'unconfigured',
      status_detail: 'API key not configured',
      models: [
        'nvidia/nemotron-3.5-super-vl-120b-a12b',
        'nvidia/nemotron-3.5-lightning-30b-a3b',
        'nvidia/nemotron-3.5-bolt-e4b',
        'minimaxai/minimax-m3.1-flash',
      ],
      active_model: null,
    },
  ]

  const [selectedId, setSelectedId] = useState<string>('grok')
  const [apiKey, setApiKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [replacing, setReplacing] = useState(false)
  const [addingKeyToStack, setAddingKeyToStack] = useState(false)
  const [selectedModel, setSelectedModel] = useState<string>('')
  const [localError, setLocalError] = useState<string | null>(null)
  const modalRef = useRef<HTMLDivElement>(null)

  useSpringEntrance(modalRef, open, { fromScale: 0.95, fromY: 12, duration: 360, bounce: 0.22 })

  const selectedProvider = providers.find((p) => p.id === selectedId) ?? providers[0]
  const providerMeta = getProviderMeta(selectedProvider?.id || 'grok')
  const configuredProviders = providers.filter((p) => p.configured)
  const isSelectedPrimary = providerConfig?.active_provider === selectedProvider?.id

  const stackedKeys =
    selectedProvider?.stacked_keys && selectedProvider.stacked_keys.length > 0
      ? selectedProvider.stacked_keys
      : selectedProvider?.configured
      ? [
          {
            id: 'key-1',
            masked_key: selectedProvider.masked_key || '••••••••',
            is_primary: true,
            index: 0,
          },
        ]
      : []

  useEffect(() => {
    if (!open) {
      setApiKey('')
      setShowKey(false)
      setReplacing(false)
      setAddingKeyToStack(false)
      setLocalError(null)
      return
    }
    const initialId = providerConfig?.active_provider || providers.find((p) => p.configured)?.id || 'grok'
    setSelectedId(initialId)
    const initial = providers.find((p) => p.id === initialId) ?? providers[0]
    setSelectedModel(initial?.active_model || initial?.models[0] || '')
    setReplacing(!initial?.configured)
    setAddingKeyToStack(false)
    setLocalError(null)
  }, [open])

  if (!open) return null

  const needsKeyEntry = !selectedProvider?.configured || replacing || addingKeyToStack
  const displayError = localError || error

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setLocalError(null)
    if (!selectedProvider?.implemented) {
      setLocalError(`${selectedProvider?.name || 'This provider'} integration is coming soon.`)
      return
    }
    if (offlineLocked) {
      setLocalError('Offline Lock is active. Disengage Offline Lock before enabling Online Mode.')
      return
    }
    if (needsKeyEntry) {
      if (!apiKey.trim()) {
        setLocalError('Please enter an API key to validate and connect.')
        return
      }
      const append = addingKeyToStack && Boolean(selectedProvider.configured)
      await onConnect(selectedProvider.id, apiKey.trim(), selectedModel || undefined, append)
      setApiKey('')
      setShowKey(false)
      setAddingKeyToStack(false)
      setReplacing(false)
    } else {
      await onActivateExisting(selectedProvider.id, selectedModel || undefined)
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="online-provider-modal-title"
    >
      <div ref={modalRef} className="relative w-full max-w-lg max-h-[92vh] overflow-y-auto rounded-xl border border-border bg-card p-6 shadow-xl">
        {connecting && (
          <BorderTrail
            size={70}
            className="bg-gradient-to-l from-sky-300 via-sky-500 to-transparent"
            transition={{ repeat: Infinity, duration: 2.6, ease: 'linear' }}
          />
        )}
        <div className="flex items-start justify-between gap-3 mb-4">
          <div>
            <h2 id="online-provider-modal-title" className="text-[16px] font-medium tracking-[-0.01em] text-foreground">
              Connect Online Intelligence
            </h2>
            <p className="text-[12.5px] text-muted-foreground mt-0.5 leading-relaxed">
              Stack multiple keys per provider and combine external providers for resilient auto-fallback and capability routing.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="sunday-icon-btn"
            aria-label="Close Connect Online Intelligence dialog"
          >
            <X size={16} strokeWidth={1.5} />
          </button>
        </div>

        {/* Provider Selector (only implemented, actionable providers) */}
        <div className="mb-4">
          <div className="text-[12px] font-medium text-muted-foreground mb-2">
            Provider
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {providers.map((p) => {
              const active = selectedId === p.id
              const disabled = !p.implemented
              const isPrimary = providerConfig?.active_provider === p.id
              const keyCount = p.key_count ?? p.stacked_keys?.length ?? (p.configured ? 1 : 0)
              return (
                <button
                  key={p.id}
                  type="button"
                  disabled={disabled}
                  onClick={() => {
                    setSelectedId(p.id)
                    setSelectedModel(p.active_model || p.models[0] || '')
                    setLocalError(null)
                    setReplacing(!p.configured)
                    setAddingKeyToStack(false)
                  }}
                  className={`p-3.5 rounded-lg border text-left transition-colors duration-150 ${
                    disabled
                      ? 'border-border bg-background/60 opacity-50 cursor-not-allowed'
                      : active
                      ? 'border-[rgba(237,237,237,0.28)] bg-secondary'
                      : 'border-border bg-background hover:border-[rgba(237,237,237,0.16)] hover:bg-secondary/60'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[13.5px] font-medium text-foreground">{p.name}</span>
                    {disabled ? (
                      <span className="px-2 py-0.5 rounded-md text-[11px] font-mono bg-secondary text-muted-foreground border border-border">
                        Coming soon
                      </span>
                    ) : p.configured ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-mono bg-[#4cc38a]/12 text-[#4cc38a] border border-[#4cc38a]/25">
                        <CheckCircle2 size={11} strokeWidth={1.5} />
                        {isPrimary ? 'Primary' : keyCount > 1 ? `${keyCount} keys` : 'Saved'}
                      </span>
                    ) : (
                      <span className="px-2 py-0.5 rounded-md text-[11px] font-mono bg-secondary text-muted-foreground border border-border">
                        Ready
                      </span>
                    )}
                  </div>
                  <p className="text-[12px] text-muted-foreground mt-1.5 leading-snug">{p.description}</p>
                </button>
              )
            })}
          </div>
        </div>

        {/* Stacked Providers Bar (click any configured provider to switch Primary) */}
        {configuredProviders.length > 0 && (
          <div className="mb-4 rounded-lg border border-border bg-background px-3.5 py-2.5">
            <div className="flex items-center justify-between gap-2 mb-1.5">
              <span className="text-[11.5px] font-medium text-muted-foreground">
                Active Provider Stack (Click to Set Primary)
              </span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {configuredProviders.map((cp) => {
                const isPrimary = providerConfig?.active_provider === cp.id
                const count = cp.key_count ?? cp.stacked_keys?.length ?? 1
                return (
                  <button
                    key={cp.id}
                    type="button"
                    disabled={connecting || removing}
                    onClick={() => {
                      setSelectedId(cp.id)
                      setSelectedModel(cp.active_model || cp.models[0] || '')
                      setReplacing(false)
                      setAddingKeyToStack(false)
                      if (!isPrimary) {
                        void onActivateExisting(cp.id, cp.active_model || cp.models[0] || undefined, cp.stacked_keys?.find((k) => k.is_primary)?.id)
                      }
                    }}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-mono border transition ${
                      isPrimary
                        ? 'border-white/[0.35] bg-white/[0.14] text-white font-semibold'
                        : 'border-white/[0.1] bg-white/[0.03] text-white/65 hover:border-white/[0.22] hover:text-white'
                    }`}
                  >
                    {isPrimary && <Star size={10} className="fill-white/80 text-white" />}
                    {cp.name}
                    {count > 1 ? ` (${count} keys)` : ''}
                    {isPrimary ? ' · Primary' : ' · Set Primary'}
                  </button>
                )
              })}
            </div>
          </div>
        )}

        {offlineLocked && (
          <div className="mb-4 rounded-lg border border-white/[0.14] bg-white/[0.04] px-3.5 py-2.5 text-[12px] text-white/80 flex items-start gap-2">
            <Lock size={14} className="shrink-0 mt-0.5 text-white/70" />
            <span>Offline Lock is currently engaged. Unlock Sunday before connecting or activating online mode.</span>
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          {selectedProvider?.configured && !replacing && !addingKeyToStack ? (
            <div className="rounded-lg border border-white/[0.12] bg-white/[0.03] p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[11.5px] text-white/50">
                    {selectedProvider.name} · {isSelectedPrimary ? 'Primary Provider' : 'Stacked Fallback Provider'}
                  </div>
                  <div className="text-[12px] font-mono text-white/80 mt-0.5">
                    {stackedKeys.length} {stackedKeys.length === 1 ? 'key' : 'keys'} encrypted on backend
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {!isSelectedPrimary && (
                    <button
                      type="button"
                      onClick={() => void onActivateExisting(selectedProvider.id, selectedModel || undefined, stackedKeys.find((k) => k.is_primary)?.id)}
                      disabled={connecting || removing}
                      className="px-2.5 py-1.5 rounded-lg text-[11.5px] font-medium border border-white/[0.25] bg-white/[0.1] text-white hover:bg-white/[0.16] transition disabled:opacity-40"
                    >
                      Set as Primary
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => {
                      setAddingKeyToStack(true)
                      setReplacing(false)
                      setApiKey('')
                      setLocalError(null)
                    }}
                    disabled={connecting || removing}
                    className="px-2.5 py-1.5 rounded-lg text-[11.5px] font-medium border border-white/[0.16] bg-white/[0.05] text-white/90 hover:bg-white/[0.1] transition flex items-center gap-1 disabled:opacity-40"
                  >
                    <Plus size={12} />
                    Stack Key
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setReplacing(true)
                      setAddingKeyToStack(false)
                      setApiKey('')
                      setLocalError(null)
                    }}
                    disabled={connecting || removing}
                    className="sunday-btn-secondary px-2.5 py-1.5 rounded-lg text-[11.5px] font-medium"
                  >
                    Replace key
                  </button>
                  <button
                    type="button"
                    onClick={() => void onRemoveKey(selectedProvider.id)}
                    disabled={connecting || removing}
                    className="px-2.5 py-1.5 rounded-lg text-[11.5px] font-medium border border-white/[0.14] bg-white/[0.03] text-white/70 hover:bg-white/[0.08] hover:text-white transition flex items-center gap-1 disabled:opacity-40"
                  >
                    <Trash2 size={12} />
                    Remove
                  </button>
                </div>
              </div>

              {/* Stacked API Keys within this provider */}
              <div className="space-y-1.5">
                {stackedKeys.map((sk, idx) => (
                  <div
                    key={sk.id}
                    className={`flex items-center justify-between gap-2 rounded-md border px-3 py-2 text-[12px] ${
                      sk.is_primary
                        ? 'border-white/[0.2] bg-white/[0.06]'
                        : 'border-white/[0.08] bg-white/[0.02]'
                    }`}
                  >
                    <div className="flex items-center gap-2 font-mono text-white/85">
                      <KeyRound size={12} className="text-white/55" />
                      <span className="text-white/45">#{idx + 1}</span>
                      <span>{sk.masked_key}</span>
                      <span className="px-1.5 py-0.5 rounded text-[10px] border border-white/[0.12] bg-white/[0.05] text-white/70">
                        {sk.is_primary ? 'Active' : 'Stacked'}
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {!sk.is_primary && (
                        <button
                          type="button"
                          onClick={() => void onActivateExisting(selectedProvider.id, selectedModel || undefined, sk.id)}
                          disabled={connecting || removing}
                          className="px-2 py-0.5 rounded text-[11px] border border-white/[0.16] bg-white/[0.05] text-white/80 hover:bg-white/[0.12] transition disabled:opacity-40"
                        >
                          Use Key
                        </button>
                      )}
                      {stackedKeys.length > 1 && (
                        <button
                          type="button"
                          onClick={() => void onRemoveKey(selectedProvider.id, sk.id)}
                          disabled={connecting || removing}
                          aria-label={`Remove stacked key ${sk.masked_key}`}
                          className="p-1 rounded text-white/45 hover:text-white hover:bg-white/[0.08] transition disabled:opacity-40"
                        >
                          <Trash2 size={11} />
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>

              {selectedProvider.models.length > 0 && (
                <div>
                  <label htmlFor="online-model-select" className="block text-[11.5px] text-white/50 mb-1">
                    Preferred online model
                  </label>
                  <select
                    id="online-model-select"
                    value={selectedModel || selectedProvider.active_model || selectedProvider.models[0]}
                    onChange={(e) => setSelectedModel(e.target.value)}
                    className="sunday-input w-full px-3 py-2 rounded-lg text-[12.5px] bg-[#141418] text-white"
                  >
                    {selectedProvider.models.map((m) => (
                      <option key={m} value={m} className="bg-[#141418] text-white">
                        {formatModelOptionLabel(selectedProvider.id, m)}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              {selectedProvider && selectedProvider.models.length > 0 && (
                <div>
                  <label htmlFor="online-model-select-connect" className="block text-[12px] font-medium text-white/80 mb-1.5">
                    Selected Model
                  </label>
                  <select
                    id="online-model-select-connect"
                    value={selectedModel || selectedProvider.active_model || selectedProvider.models[0]}
                    onChange={(e) => setSelectedModel(e.target.value)}
                    disabled={!selectedProvider?.implemented || connecting}
                    className="sunday-input w-full px-3 py-2 rounded-lg text-[12.5px] bg-[#141418] text-white"
                  >
                    {selectedProvider.models.map((m) => (
                      <option key={m} value={m} className="bg-[#141418] text-white">
                        {formatModelOptionLabel(selectedProvider.id, m)}
                      </option>
                    ))}
                  </select>
                </div>
              )}
              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <label htmlFor="provider-api-key" className="text-[12.5px] font-medium text-white/85">
                    {addingKeyToStack
                      ? `Stack Key #${stackedKeys.length + 1} for ${selectedProvider?.name}`
                      : `${selectedProvider?.name} API Key`}
                  </label>
                  {selectedProvider?.configured && (
                    <button
                      type="button"
                      onClick={() => {
                        setReplacing(false)
                        setAddingKeyToStack(false)
                        setApiKey('')
                        setLocalError(null)
                      }}
                      className="text-[11.5px] text-white/70 hover:text-white underline underline-offset-2"
                    >
                      Keep existing keys
                    </button>
                  )}
                </div>
                <div className="relative">
                  <input
                    id="provider-api-key"
                    type={showKey ? 'text' : 'password'}
                    value={apiKey}
                    onChange={(e) => {
                      setApiKey(e.target.value)
                      setLocalError(null)
                    }}
                    autoComplete="off"
                    spellCheck={false}
                    disabled={!selectedProvider?.implemented || connecting}
                    placeholder={providerMeta.placeholder}
                    className="sunday-input w-full pl-3.5 pr-10 py-2 rounded-lg text-[13px] font-mono"
                  />
                  <button
                    type="button"
                    onClick={() => setShowKey((s) => !s)}
                    aria-label={showKey ? 'Hide API key' : 'Show API key'}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-white/45 hover:text-white/85 transition p-1"
                  >
                    {showKey ? <EyeOff size={15} /> : <Eye size={15} />}
                  </button>
                </div>
                <p className="text-[11.5px] text-white/40 mt-1.5">
                  Validated directly against {providerMeta.endpointLabel} and encrypted at rest on the Sunday backend. Never stored in browser storage.
                </p>
              </div>
            </div>
          )}

          {displayError && (
            <div className="rounded-lg border border-white/[0.18] bg-white/[0.05] px-3.5 py-2.5 text-[12px] text-white/90 flex items-start gap-2">
              <ShieldAlert size={14} className="shrink-0 mt-0.5 text-white/75" />
              <span>{displayError}</span>
            </div>
          )}

          {connecting && (
            <div className="rounded-lg border border-white/[0.14] bg-white/[0.04] px-3.5 py-2 text-[12px] text-white/80">
              <TextShimmer as="span" duration={1.6}>
                {providerMeta.validatingText}
              </TextShimmer>
            </div>
          )}

          <div className="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              onClick={onClose}
              disabled={connecting || removing}
              className="sunday-btn-secondary px-4 py-2 rounded-lg text-[12.5px] font-medium"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={!selectedProvider?.implemented || offlineLocked || connecting || removing}
              className="sunday-btn-primary px-4 py-2 rounded-lg text-[12.5px] font-semibold disabled:opacity-40"
            >
              {connecting
                ? 'Validating…'
                : addingKeyToStack
                ? 'Add Key to Stack'
                : needsKeyEntry
                ? 'Connect'
                : 'Activate Online Mode'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
