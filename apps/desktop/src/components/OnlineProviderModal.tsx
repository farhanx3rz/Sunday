import React, { useEffect, useState } from 'react'
import { CheckCircle2, Eye, EyeOff, KeyRound, Lock, Plus, ShieldAlert, Star, Trash2 } from 'lucide-react'
import { cn } from '../lib/utils'
import { Alert } from './ui/alert'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from './ui/dialog'
import { Field, FieldDescription, FieldLabel } from './ui/field'
import { Input } from './ui/input'
import type { OnlineProviderInfo, ProviderConfigStatus } from '../types'

interface OnlineProviderModalProps {
  open: boolean
  offlineLocked: boolean
  providerConfig: ProviderConfigStatus | null
  connecting: boolean
  removing: boolean
  error: string | null
  onClose: () => void
  onConnect: (
    providerId: string,
    apiKey: string,
    preferredModel?: string,
    appendKey?: boolean,
    baseUrl?: string,
  ) => Promise<void>
  onActivateExisting: (
    providerId: string,
    preferredModel?: string,
    keyId?: string,
  ) => Promise<void>
  onRemoveKey: (providerId: string, keyId?: string) => Promise<void>
}

const DEFAULT_PROVIDERS: OnlineProviderInfo[] = [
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
  {
    id: 'my_gpu',
    name: 'My GPU',
    description: 'Private serverless GPU endpoint (Modal / OpenAI-compatible HTTPS).',
    implemented: true,
    requires_base_url: true,
    base_url: null,
    configured: false,
    masked_key: null,
    healthy: false,
    health_status: 'unconfigured',
    status_detail: 'URL and API key not configured',
    models: [],
    active_model: null,
  },
]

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
    case 'my_gpu':
      return {
        placeholder: 'Enter My GPU Bearer key',
        endpointLabel: 'your Modal HTTPS endpoint',
        validatingText: 'Starting GPU…',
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
  const providers: OnlineProviderInfo[] = providerConfig?.providers ?? DEFAULT_PROVIDERS

  const [selectedId, setSelectedId] = useState<string>('grok')
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [replacing, setReplacing] = useState(false)
  const [addingKeyToStack, setAddingKeyToStack] = useState(false)
  const [confirmRemoveAll, setConfirmRemoveAll] = useState(false)
  const [selectedModel, setSelectedModel] = useState<string>('')
  const [localError, setLocalError] = useState<string | null>(null)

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

  const wasOpenRef = React.useRef(false)
  const hadConfigRef = React.useRef(false)

  useEffect(() => {
    if (!open) {
      wasOpenRef.current = false
      hadConfigRef.current = false
      setApiKey('')
      setBaseUrl('')
      setShowKey(false)
      setReplacing(false)
      setAddingKeyToStack(false)
      setConfirmRemoveAll(false)
      setLocalError(null)
      return
    }
    const justOpened = !wasOpenRef.current
    const configJustLoaded = !hadConfigRef.current && Boolean(providerConfig)
    wasOpenRef.current = true
    hadConfigRef.current = Boolean(providerConfig)
    if (!justOpened && !configJustLoaded) {
      return
    }
    const list = providerConfig?.providers ?? DEFAULT_PROVIDERS
    const initialId =
      providerConfig?.active_provider || list.find((p) => p.configured)?.id || 'grok'
    setSelectedId(initialId)
    const initial = list.find((p) => p.id === initialId) ?? list[0]
    setSelectedModel(initial?.active_model || initial?.models[0] || '')
    setBaseUrl(initial?.base_url || '')
    setReplacing(!initial?.configured)
    setAddingKeyToStack(false)
    setConfirmRemoveAll(false)
    setLocalError(null)
  }, [open, providerConfig])

  const needsUrlEntry =
    selectedProvider?.id === 'my_gpu' || Boolean(selectedProvider?.requires_base_url)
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
      const trimmedUrl = (baseUrl || selectedProvider.base_url || '').trim()
      if (needsUrlEntry && !trimmedUrl.startsWith('https://')) {
        setLocalError('My GPU URL must start with https://')
        return
      }
      if (!apiKey.trim()) {
        setLocalError('Please enter an API key to validate and connect.')
        return
      }
      const append = addingKeyToStack && Boolean(selectedProvider.configured)
      await onConnect(
        selectedProvider.id,
        apiKey.trim(),
        selectedModel || undefined,
        append,
        needsUrlEntry ? trimmedUrl : undefined,
      )
      setApiKey('')
      setShowKey(false)
      setAddingKeyToStack(false)
      setReplacing(false)
    } else {
      await onActivateExisting(selectedProvider.id, selectedModel || undefined)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => (!next ? onClose() : undefined)}>
      <DialogContent className="max-w-lg max-h-[92vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle id="online-provider-modal-title">Connect Online Intelligence</DialogTitle>
          <DialogDescription>
            Configure external provider keys for online routing and fallback. Keys are encrypted on
            the Sunday backend.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-4">
          {/* Provider Grid */}
          <div className="flex flex-col gap-2">
            <span className="text-[12.5px] font-medium text-muted-foreground">Provider</span>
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
                    aria-pressed={active}
                    onClick={() => {
                      setSelectedId(p.id)
                      setSelectedModel(p.active_model || p.models[0] || '')
                      setBaseUrl(p.base_url || '')
                      setLocalError(null)
                      setReplacing(!p.configured)
                      setAddingKeyToStack(false)
                      setConfirmRemoveAll(false)
                    }}
                    className={cn(
                      'p-3 rounded-lg border text-left transition-[background-color,border-color] duration-150 ease-sunday cursor-pointer',
                      disabled
                        ? 'border-border bg-sidebar opacity-50 cursor-not-allowed'
                        : active
                          ? 'border-white/[0.24] bg-secondary'
                          : 'border-border bg-sidebar hover:border-white/[0.16] hover:bg-secondary/60',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[13.5px] font-medium text-foreground">{p.name}</span>
                      {disabled ? (
                        <Badge variant="outline">Coming soon</Badge>
                      ) : p.configured ? (
                        <Badge variant="positive">
                          <CheckCircle2 size={12} strokeWidth={1.5} />
                          {isPrimary ? 'Primary' : keyCount > 1 ? `${keyCount} keys` : 'Saved'}
                        </Badge>
                      ) : (
                        <Badge variant="secondary">Ready</Badge>
                      )}
                    </div>
                    <p className="text-[12px] text-muted-foreground mt-1.5 leading-snug">
                      {p.description}
                    </p>
                  </button>
                )
              })}
            </div>
          </div>

          {/* Active Primary Switcher */}
          {configuredProviders.length > 0 && (
            <div className="rounded-lg border border-border bg-sidebar px-3.5 py-3 flex flex-col gap-2">
              <span className="text-[12px] font-medium text-muted-foreground">
                Active Primary Provider
              </span>
              <div className="flex flex-wrap gap-1.5">
                {configuredProviders.map((cp) => {
                  const isPrimary = providerConfig?.active_provider === cp.id
                  const count = cp.key_count ?? cp.stacked_keys?.length ?? 1
                  return (
                    <Button
                      key={cp.id}
                      type="button"
                      size="sm"
                      variant={isPrimary ? 'default' : 'secondary'}
                      aria-pressed={isPrimary}
                      disabled={connecting || removing}
                      onClick={() => {
                        setSelectedId(cp.id)
                        setSelectedModel(cp.active_model || cp.models[0] || '')
                        setReplacing(false)
                        setAddingKeyToStack(false)
                        setConfirmRemoveAll(false)
                        if (!isPrimary) {
                          void onActivateExisting(
                            cp.id,
                            cp.active_model || cp.models[0] || undefined,
                            cp.stacked_keys?.find((k) => k.is_primary)?.id,
                          )
                        }
                      }}
                      className="h-7 px-2.5 text-[12px] font-mono"
                    >
                      {isPrimary && <Star size={12} strokeWidth={1.5} />}
                      <span>{cp.name}</span>
                      {count > 1 && <span>({count})</span>}
                    </Button>
                  )
                })}
              </div>
            </div>
          )}

          {offlineLocked && (
            <Alert variant="warning">
              <Lock size={16} strokeWidth={1.5} className="shrink-0 mt-0.5 text-accent" />
              <span>
                Offline Lock is currently engaged. Unlock Sunday before connecting or activating
                online mode.
              </span>
            </Alert>
          )}

          <form onSubmit={handleSubmit} className="flex flex-col gap-4">
            {selectedProvider?.configured && !replacing && !addingKeyToStack ? (
              <div className="rounded-lg border border-border bg-sidebar p-4 flex flex-col gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="text-[12px] text-muted-foreground">
                      {selectedProvider.name} ·{' '}
                      {isSelectedPrimary ? 'Primary provider' : 'Fallback provider'}
                    </div>
                    <div className="text-[12.5px] font-mono text-foreground mt-0.5 tabular-nums">
                      {stackedKeys.length} {stackedKeys.length === 1 ? 'key' : 'keys'} encrypted on
                      backend
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {!isSelectedPrimary && (
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() =>
                          void onActivateExisting(
                            selectedProvider.id,
                            selectedModel || undefined,
                            stackedKeys.find((k) => k.is_primary)?.id,
                          )
                        }
                        disabled={connecting || removing}
                      >
                        Set as Primary
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setAddingKeyToStack(true)
                        setReplacing(false)
                        setConfirmRemoveAll(false)
                        setApiKey('')
                        setLocalError(null)
                      }}
                      disabled={connecting || removing}
                    >
                      <Plus size={14} strokeWidth={1.5} />
                      Stack Key
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setReplacing(true)
                        setAddingKeyToStack(false)
                        setConfirmRemoveAll(false)
                        setApiKey('')
                        setLocalError(null)
                      }}
                      disabled={connecting || removing}
                    >
                      Replace key
                    </Button>
                    {!confirmRemoveAll ? (
                      <Button
                        size="sm"
                        variant="destructive"
                        onClick={() => setConfirmRemoveAll(true)}
                        disabled={connecting || removing}
                      >
                        <Trash2 size={14} strokeWidth={1.5} />
                        Remove
                      </Button>
                    ) : (
                      <div className="flex items-center gap-1.5">
                        <Button
                          size="sm"
                          variant="destructive"
                          onClick={() => {
                            setConfirmRemoveAll(false)
                            void onRemoveKey(selectedProvider.id)
                          }}
                          disabled={connecting || removing}
                        >
                          Confirm remove
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setConfirmRemoveAll(false)}
                          disabled={connecting || removing}
                        >
                          Cancel
                        </Button>
                      </div>
                    )}
                  </div>
                </div>

                {/* Stacked keys */}
                <div className="flex flex-col gap-1.5">
                  {stackedKeys.map((sk, idx) => (
                    <div
                      key={sk.id}
                      className={cn(
                        'flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-[12px]',
                        sk.is_primary ? 'border-white/[0.16] bg-card' : 'border-border bg-card/50',
                      )}
                    >
                      <div className="flex items-center gap-2 font-mono text-foreground">
                        <KeyRound size={14} strokeWidth={1.5} className="text-muted-foreground" />
                        <span className="text-muted-foreground">#{idx + 1}</span>
                        <span>{sk.masked_key}</span>
                        <Badge variant={sk.is_primary ? 'positive' : 'outline'}>
                          {sk.is_primary ? 'Active' : 'Stacked'}
                        </Badge>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {!sk.is_primary && (
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-7 px-2 text-[11.5px]"
                            onClick={() =>
                              void onActivateExisting(
                                selectedProvider.id,
                                selectedModel || undefined,
                                sk.id,
                              )
                            }
                            disabled={connecting || removing}
                          >
                            Use Key
                          </Button>
                        )}
                        {stackedKeys.length > 1 && (
                          <Button
                            size="icon-sm"
                            variant="ghost"
                            onClick={() => void onRemoveKey(selectedProvider.id, sk.id)}
                            disabled={connecting || removing}
                            aria-label={`Remove stacked key ${sk.masked_key}`}
                          >
                            <Trash2 size={14} strokeWidth={1.5} />
                          </Button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <div className="flex flex-col gap-3">
                {needsUrlEntry && (
                  <Field>
                    <FieldLabel htmlFor="provider-base-url">
                      {selectedProvider?.name} HTTPS URL
                    </FieldLabel>
                    <Input
                      id="provider-base-url"
                      type="url"
                      value={baseUrl}
                      onChange={(e) => {
                        setBaseUrl(e.target.value)
                        setLocalError(null)
                      }}
                      autoComplete="off"
                      spellCheck={false}
                      disabled={!selectedProvider?.implemented || connecting}
                      placeholder="https://your-user--sunday-my-gpu-modelserver-serve.modal.run"
                      className="font-mono"
                    />
                    <FieldDescription>
                      Must use https://. Stored encrypted on the Sunday server.
                    </FieldDescription>
                  </Field>
                )}
                <Field>
                  <div className="flex items-center justify-between">
                    <FieldLabel htmlFor="provider-api-key">
                      {addingKeyToStack
                        ? `Stack Key #${stackedKeys.length + 1} for ${selectedProvider?.name}`
                        : `${selectedProvider?.name} API Key`}
                    </FieldLabel>
                  {selectedProvider?.configured && (
                    <button
                      type="button"
                      onClick={() => {
                        setReplacing(false)
                        setAddingKeyToStack(false)
                        setApiKey('')
                        setLocalError(null)
                      }}
                      className="text-[12px] text-muted-foreground hover:text-foreground underline underline-offset-2 cursor-pointer"
                    >
                      Keep existing keys
                    </button>
                  )}
                </div>
                <div className="relative">
                  <Input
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
                    className="pr-10 font-mono"
                  />
                  <button
                    type="button"
                    onClick={() => setShowKey((s) => !s)}
                    aria-label={showKey ? 'Hide API key' : 'Show API key'}
                    className="sunday-icon-btn absolute right-1 top-1/2 -translate-y-1/2"
                  >
                    {showKey ? (
                      <EyeOff size={15} strokeWidth={1.5} />
                    ) : (
                      <Eye size={15} strokeWidth={1.5} />
                    )}
                  </button>
                </div>
                <FieldDescription>
                  Validated directly against {providerMeta.endpointLabel} and encrypted at rest on
                  the Sunday backend.
                </FieldDescription>
              </Field>
              </div>
            )}

            {/* Single deduplicated model selector */}
            {selectedProvider && selectedProvider.models.length > 0 && (
              <Field>
                <FieldLabel htmlFor="online-model-select">Preferred online model</FieldLabel>
                <select
                  id="online-model-select"
                  value={selectedModel || selectedProvider.active_model || selectedProvider.models[0]}
                  onChange={(e) => setSelectedModel(e.target.value)}
                  disabled={!selectedProvider?.implemented || connecting}
                  className="sunday-input h-9 w-full px-3 rounded-lg text-[13px]"
                >
                  {selectedProvider.models.map((m) => (
                    <option key={m} value={m}>
                      {formatModelOptionLabel(selectedProvider.id, m)}
                    </option>
                  ))}
                </select>
              </Field>
            )}

            {displayError && (
              <Alert variant="destructive">
                <ShieldAlert size={16} strokeWidth={1.5} className="shrink-0 mt-0.5" />
                <span>{displayError}</span>
              </Alert>
            )}

            {connecting && (
              <Alert variant="online" aria-live="polite">
                <span>{providerMeta.validatingText}</span>
              </Alert>
            )}

            <div className="flex items-center justify-end gap-2 pt-2">
              <Button
                type="button"
                variant="secondary"
                onClick={onClose}
                disabled={connecting || removing}
              >
                Cancel
              </Button>
              <Button
                type="submit"
                disabled={!selectedProvider?.implemented || offlineLocked || connecting || removing}
              >
                {connecting
                  ? selectedProvider?.id === 'my_gpu'
                    ? 'Starting GPU…'
                    : 'Validating…'
                  : addingKeyToStack
                    ? 'Add Key to Stack'
                    : needsKeyEntry
                      ? 'Connect'
                      : isSelectedPrimary && selectedModel && selectedModel !== selectedProvider?.active_model
                        ? 'Save Primary Model'
                        : 'Activate Online Mode'}
              </Button>
            </div>
          </form>
        </div>
      </DialogContent>
    </Dialog>
  )
}
