import React, { useEffect, useState } from 'react'
import { Capacitor } from '@capacitor/core'
import { CapacitorUpdater } from '@capgo/capacitor-updater'
import {
  Activity,
  Bell,
  CheckCircle2,
  Copy,
  Fingerprint,
  Info,
  KeyRound,
  LogOut,
  Mic,
  OctagonAlert,
  Play,
  Radio,
  RefreshCw,
  Shield,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Square,
  Trash2,
  Unlock,
  WifiOff,
  X,
} from 'lucide-react'
import { ApiError, apiClient, apiRequest } from '../api/apiClient'
import { useSession } from '../api/session'
import type {
  AutonomyMode,
  Mode,
  ModelHealthResponse,
  OfflineLock,
  PasswordUpdateResponse,
  QuickPinResponse,
  SystemStatus,
} from '../api/types'
import {
  encodeWavBlob,
  getVoicePreferences,
  sampleTtsWaveBars,
  setVoicePreferences,
  speakText,
  stopSpeaking,
} from '../components/VoiceSheet'
import {
  authenticateFingerprint,
  isFingerprintAvailable,
  isFingerprintForSensitiveActionsEnabled,
  isFingerprintLockEnabled,
  setFingerprintForSensitiveActionsEnabled,
  setFingerprintLockEnabled,
  triggerHaptic,
  type FingerprintAvailability,
} from '../lib/nativeBridge'
import { buildPairingUri, QrCodeSvg } from '../lib/qrCode'
import { pushBackHandler } from '../lib/backStack'
import { Portal } from '../components/ui/portal'
import { Skeleton } from '../components/ui/skeleton'
import { useSundayStore } from '../state/store'

const APP_BUNDLE_VERSION = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '1.1.0'

interface SettingsScreenProps {
  notificationsEnabled: boolean
  onToggleNotifications: () => void
  onOpenMemory: () => void
  onOpenApprovals: () => void
}

interface CatalogModelItem {
  id: string
  name: string
  provider: string
  is_local?: boolean
  enabled?: boolean
}

interface ProviderItemConfig {
  id: string
  name: string
  configured: boolean
  healthy: boolean
  health_status: string
  status_detail: string
  models: string[]
  active_model: string | null
  base_url?: string | null
  requires_base_url?: boolean
}

interface RoutingPrefsData {
  prefer_local: boolean
  allow_cloud_fallback: boolean
  enable_collaborative_stacking: boolean
  local_preferred_provider?: string | null
  local_preferred_model?: string | null
  online_preferred_provider?: string | null
  online_preferred_model?: string | null
  auto_preferred_provider?: string | null
  auto_preferred_model?: string | null
}

interface VoiceStatusResponse {
  stt?: {
    available?: boolean
    engine?: string
    model?: string
    languages?: string[]
    detail?: string | null
  }
  tts?: {
    available?: boolean
    engine?: string
    model?: string
    provider?: string
    voice?: string
    detail?: string | null
  }
}

interface SelfModelCapability {
  id: string
  name: string
  description: string
  category: string
  available: boolean
  operational: boolean
  status: string
  tools: string[]
  limitations: string[]
}

const VOICE_WAVE_HEIGHTS = [7, 10, 14, 19, 23, 17, 11, 16, 22, 24, 18, 12, 8, 15, 21, 17, 11, 14, 9, 7]

export const SettingsScreen: React.FC<SettingsScreenProps> = ({
  notificationsEnabled,
  onToggleNotifications,
  onOpenMemory,
  onOpenApprovals,
}) => {
  const { tokenName, backendUrl, connectionState, busy, refreshToken, logout } = useSession()
  const { systemStatus, pendingApprovals, reconcile, patchSystemStatus, queueOfflineMode } = useSundayStore()

  const [openPopup, setOpenPopup] = useState<'routing' | 'voice' | 'features' | null>(null)
  const [routingTab, setRoutingTab] = useState<Mode>('local')
  const [error, setError] = useState<string | null>(null)

  // Routing state
  const [catalogModels, setCatalogModels] = useState<CatalogModelItem[]>([])
  const [providers, setProviders] = useState<ProviderItemConfig[]>([])
  const [routingPrefs, setRoutingPrefs] = useState<RoutingPrefsData | null>(null)
  const [providerKeys, setProviderKeys] = useState<Record<string, string>>({})
  const [providerUrls, setProviderUrls] = useState<Record<string, string>>({})
  const [providerBusyId, setProviderBusyId] = useState<string | null>(null)

  // Mobile Password & Quick PIN state
  const [newPassword, setNewPassword] = useState('')
  const [savingPassword, setSavingPassword] = useState(false)
  const [passwordFeedback, setPasswordFeedback] = useState<string | null>(null)
  const [quickPinInfo, setQuickPinInfo] = useState<QuickPinResponse | null>(null)
  const [generatingPin, setGeneratingPin] = useState(false)

  // Voice & Acoustic state
  const [voiceStatus, setVoiceStatus] = useState<VoiceStatusResponse | null>(null)
  const [voicePrefs, setLocalVoicePrefs] = useState(() => getVoicePreferences())
  const [testPhrase, setTestPhrase] = useState('Sunday neural voice unit is online and ready.')
  const [testingTts, setTestingTts] = useState(false)
  const [ttsWaveBars, setTtsWaveBars] = useState<number[]>(() => VOICE_WAVE_HEIGHTS)
  const [testingStt, setTestingStt] = useState(false)
  const [sttResult, setSttResult] = useState<string | null>(null)
  const [sttError, setSttError] = useState<string | null>(null)

  // System Features & Health state
  const [capabilities, setCapabilities] = useState<SelfModelCapability[]>([])
  const [limitations, setLimitations] = useState<string[]>([])
  const [health, setHealth] = useState<ModelHealthResponse | null>(null)
  const [featureFilter, setFeatureFilter] = useState<'all' | 'available' | 'degraded'>('all')
  const [loadingFeatures, setLoadingFeatures] = useState(false)
  const [otaVersion, setOtaVersion] = useState<string>(APP_BUNDLE_VERSION)
  const [checkingOta, setCheckingOta] = useState(false)
  const [otaFeedback, setOtaFeedback] = useState<string | null>(null)

  // Fingerprint App Lock state (strictly fingerprint-only)
  const [fpAvail, setFpAvail] = useState<FingerprintAvailability | null>(null)
  const [fpLockEnabled, setFpLockEnabledState] = useState(() => isFingerprintLockEnabled())
  const [fpSensitiveEnabled, setFpSensitiveEnabledState] = useState(() =>
    isFingerprintForSensitiveActionsEnabled(),
  )
  const [fpError, setFpError] = useState<string | null>(null)

  // Emergency Kill-Switch state
  const [killPreview, setKillPreview] = useState<{
    running_tasks: number
    pending_approvals: number
    active_leases: number
    cloud_connected: boolean
    confirmation_text: string
  } | null>(null)
  const [killBusy, setKillBusy] = useState(false)
  const [killFeedback, setKillFeedback] = useState<string | null>(null)

  // Routing Preview & History + Efficiency Telemetry + Voice Watches
  const [previewPrompt, setPreviewPrompt] = useState('')
  const [previewResult, setPreviewResult] = useState<{
    provider?: string
    model?: string
    mode?: string
    reason?: string
  } | null>(null)
  const [routingHistory, setRoutingHistory] = useState<
    Array<{ provider?: string; model?: string; mode?: string; timestamp?: string }>
  >([])
  const [efficiencyStats, setEfficiencyStats] = useState<{
    avg_ttft_ms?: number
    avg_tokens_per_sec?: number
    total_energy_joules?: number
    intelligence_per_watt?: number
  } | null>(null)
  const [voiceWatches, setVoiceWatches] = useState<Array<{ id?: string; target?: string; interval_s?: number }>>([])
  const [copiedPairLink, setCopiedPairLink] = useState(false)

  const mode: Mode = systemStatus?.mode ?? 'local'
  const autonomy: AutonomyMode = systemStatus?.autonomy_mode ?? 'restricted'
  const offlineLock: OfflineLock = systemStatus?.offline_lock ?? 'unlocked'

  useEffect(() => {
    void loadRoutingModalData()
    void loadVoiceModalData()
    void isFingerprintAvailable().then(setFpAvail).catch(() => undefined)
    if (Capacitor.isNativePlatform()) {
      CapacitorUpdater.current()
        .then((cur) => {
          const isOta = Boolean(cur?.bundle?.id && cur.bundle.id !== 'builtin')
          const v = cur?.bundle?.version
          if (isOta && v && v !== 'builtin') setOtaVersion(v)
        })
        .catch(() => undefined)
    }
    apiClient
      .getJson<{
        self_model?: { capabilities?: SelfModelCapability[]; limitations?: string[] }
      }>('/system/intelligence')
      .then((res) => {
        setCapabilities(res.self_model?.capabilities ?? [])
        setLimitations(res.self_model?.limitations ?? [])
      })
      .catch(() => undefined)
  }, [])

  useEffect(() => {
    apiClient
      .getJson<ModelHealthResponse>('/models/health')
      .then(setHealth)
      .catch(() => undefined)
  }, [mode, offlineLock])

  useEffect(() => {
    if (!testingTts) {
      setTtsWaveBars(VOICE_WAVE_HEIGHTS)
      return
    }
    let tick = 1
    setTtsWaveBars(sampleTtsWaveBars(VOICE_WAVE_HEIGHTS.length, tick))
    const timer = window.setInterval(() => {
      tick += 1
      setTtsWaveBars(sampleTtsWaveBars(VOICE_WAVE_HEIGHTS.length, tick))
    }, 55)
    return () => window.clearInterval(timer)
  }, [testingTts])

  const loadRoutingModalData = async () => {
    setError(null)
    try {
      const [modelsRes, provRes, prefsRes, histRes] = await Promise.all([
        apiClient.getJson<{ models: CatalogModelItem[] }>('/models'),
        apiClient.getJson<{ providers: ProviderItemConfig[] }>('/models/providers/config'),
        apiClient.getJson<RoutingPrefsData>('/models/routing/preferences'),
        apiClient
          .getJson<{ history?: Array<{ provider?: string; model?: string; mode?: string; timestamp?: string }> }>(
            '/models/routing/history?limit=8',
          )
          .catch(() => ({ history: [] })),
      ])
      setCatalogModels(modelsRes.models ?? [])
      const loadedProviders = provRes.providers ?? []
      setProviders(loadedProviders)
      setProviderUrls((prev) => {
        const next = { ...prev }
        for (const p of loadedProviders) {
          if (p.base_url && !next[p.id]) {
            next[p.id] = p.base_url
          }
        }
        return next
      })
      setRoutingPrefs(prefsRes)
      setRoutingHistory(histRes.history ?? [])
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load routing configuration.')
    }
  }

  const loadVoiceModalData = async () => {
    try {
      const [res, watchesRes] = await Promise.all([
        apiClient.getJson<VoiceStatusResponse>('/voice/status'),
        apiClient
          .getJson<{ watches?: Array<{ id?: string; target?: string; interval_s?: number }> }>(
            '/voice/watches',
          )
          .catch(() => ({ watches: [] })),
      ])
      setVoiceStatus(res)
      setVoiceWatches(watchesRes.watches ?? [])
    } catch {
      // keep existing
    }
  }

  const loadFeaturesModalData = async () => {
    setLoadingFeatures(true)
    try {
      const [intelRes, healthRes, effRes] = await Promise.all([
        apiClient.getJson<{
          self_model?: { capabilities?: SelfModelCapability[]; limitations?: string[] }
        }>('/system/intelligence?refresh=true'),
        apiClient.getJson<ModelHealthResponse>('/models/health'),
        apiClient
          .getJson<{
            avg_ttft_ms?: number
            avg_tokens_per_sec?: number
            total_energy_joules?: number
            intelligence_per_watt?: number
          }>('/system/telemetry/efficiency')
          .catch(() => null),
      ])
      setCapabilities(intelRes.self_model?.capabilities ?? [])
      setLimitations(intelRes.self_model?.limitations ?? [])
      setHealth(healthRes)
      setEfficiencyStats(effRes)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load system capabilities.')
    } finally {
      setLoadingFeatures(false)
    }
  }

  const openModal = (which: 'routing' | 'voice' | 'features') => {
    setOpenPopup(which)
    if (which === 'routing') {
      setRoutingTab(mode)
      void loadRoutingModalData()
    } else if (which === 'voice') {
      void loadVoiceModalData()
    } else if (which === 'features') {
      void loadFeaturesModalData()
    }
  }

  useEffect(() => {
    if (!openPopup && !killPreview) return
    const removeBack = pushBackHandler(() => {
      if (killPreview) {
        setKillPreview(null)
        return true
      }
      if (openPopup) {
        setOpenPopup(null)
        return true
      }
      return false
    })
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      if (killPreview) {
        setKillPreview(null)
      } else if (openPopup) {
        setOpenPopup(null)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      removeBack()
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [openPopup, killPreview])

  const updateSystem = async (payload: { mode?: Mode; autonomy_mode?: AutonomyMode }) => {
    setError(null)
    const prevMode = mode
    const prevAutonomy = autonomy
    const prevProvider = systemStatus?.active_provider
    const prevModel = systemStatus?.active_model
    const targetRoute = payload.mode ? systemStatus?.mode_routing?.[payload.mode] : undefined
    patchSystemStatus({
      ...payload,
      ...(targetRoute?.provider ? { active_provider: targetRoute.provider } : {}),
      ...(targetRoute?.model ? { active_model: targetRoute.model } : {}),
    })
    try {
      const res = await apiClient.putJson<{
        mode?: Mode
        autonomy_mode?: AutonomyMode
        offline_lock?: OfflineLock
        active_provider?: string
        active_model?: string
        mode_routing?: SystemStatus['mode_routing']
      }>('/system/modes', payload)
      if (payload.mode) queueOfflineMode(null)
      patchSystemStatus({
        mode: res.mode ?? payload.mode ?? mode,
        autonomy_mode: res.autonomy_mode ?? payload.autonomy_mode ?? autonomy,
        offline_lock: res.offline_lock ?? offlineLock,
        active_provider: res.active_provider ?? targetRoute?.provider ?? prevProvider,
        active_model: res.active_model ?? targetRoute?.model ?? prevModel,
        mode_routing: res.mode_routing ?? systemStatus?.mode_routing,
      })
      void reconcile()
    } catch (err) {
      if (payload.mode && !(err instanceof ApiError)) {
        queueOfflineMode(payload.mode)
      } else {
        patchSystemStatus({
          mode: prevMode,
          autonomy_mode: prevAutonomy,
          active_provider: prevProvider,
          active_model: prevModel,
        })
        setError(err instanceof Error ? err.message : 'Failed to update system mode.')
      }
    }
  }

  const updateRoutingPrefs = async (patch: Partial<RoutingPrefsData>) => {
    setError(null)
    const previous = routingPrefs
    setRoutingPrefs((prev) => ({
      prefer_local: true,
      allow_cloud_fallback: true,
      enable_collaborative_stacking: true,
      ...(prev ?? {}),
      ...patch,
    }))
    if (patch.local_preferred_provider && mode === 'local') {
      patchSystemStatus({
        active_provider: patch.local_preferred_provider,
        active_model: patch.local_preferred_model ?? systemStatus?.active_model,
      })
    } else if (patch.online_preferred_provider && mode === 'online') {
      patchSystemStatus({
        active_provider: patch.online_preferred_provider,
        active_model: patch.online_preferred_model ?? systemStatus?.active_model,
      })
    }
    try {
      const updated = await apiClient.putJson<
        RoutingPrefsData & {
          active_provider?: string
          active_model?: string
          mode_routing?: SystemStatus['mode_routing']
        }
      >('/models/routing/preferences', patch)
      setRoutingPrefs(updated)
      patchSystemStatus({
        active_provider: updated.active_provider ?? systemStatus?.active_provider,
        active_model: updated.active_model ?? systemStatus?.active_model,
        mode_routing: updated.mode_routing ?? systemStatus?.mode_routing,
      })
      void reconcile()
    } catch (err) {
      setRoutingPrefs(previous)
      setError(err instanceof Error ? err.message : 'Failed to update routing preferences.')
    }
  }

  const toggleCatalogModel = async (modelId: string, enabled: boolean) => {
    setError(null)
    setCatalogModels((prev) => prev.map((m) => (m.id === modelId ? { ...m, enabled } : m)))
    try {
      const res = await apiClient.putJson<{ models: CatalogModelItem[] }>('/models/catalog/toggle', {
        model_id: modelId,
        enabled,
      })
      setCatalogModels(res.models ?? [])
      void reconcile()
    } catch (err) {
      setCatalogModels((prev) => prev.map((m) => (m.id === modelId ? { ...m, enabled: !enabled } : m)))
      setError(err instanceof Error ? err.message : 'Failed to toggle model.')
    }
  }

  const toggleOfflineLock = async () => {
    setError(null)
    const prevLock = offlineLock
    const nextLock: OfflineLock = offlineLock === 'locked' ? 'unlocked' : 'locked'
    patchSystemStatus({ offline_lock: nextLock })
    triggerHaptic('medium')
    try {
      await apiClient.postJson('/security/offline-lock', {
        offline_lock: nextLock,
        reason: 'Sunday Mobile toggle',
      })
      void reconcile()
    } catch (err) {
      patchSystemStatus({ offline_lock: prevLock })
      setError(err instanceof Error ? err.message : 'Failed to toggle Offline Lock.')
    }
  }

  const handleToggleFingerprintLock = async () => {
    setFpError(null)
    if (!fpLockEnabled) {
      const avail = await isFingerprintAvailable()
      setFpAvail(avail)
      if (avail.available) {
        const res = await authenticateFingerprint('Verify fingerprint to enable Fingerprint Lock')
        if (!res.ok) {
          setFpError(res.error || 'Fingerprint verification cancelled.')
          return
        }
      }
      setFingerprintLockEnabled(true)
      setFpLockEnabledState(true)
      triggerHaptic('success')
    } else {
      setFingerprintLockEnabled(false)
      setFpLockEnabledState(false)
      triggerHaptic('light')
    }
  }

  const handleToggleFingerprintSensitive = () => {
    const next = !fpSensitiveEnabled
    setFingerprintForSensitiveActionsEnabled(next)
    setFpSensitiveEnabledState(next)
    triggerHaptic('light')
  }

  const handlePreviewKillSwitch = async () => {
    setError(null)
    setKillFeedback(null)
    setKillBusy(true)
    try {
      const preview = await apiClient.getJson<{
        running_tasks: number
        pending_approvals: number
        active_leases: number
        cloud_connected: boolean
        confirmation_text: string
      }>('/system/kill-switch/preview')
      setKillPreview(preview)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to preview kill-switch.')
    } finally {
      setKillBusy(false)
    }
  }

  const handleEngageKillSwitch = async () => {
    if (fpLockEnabled && fpSensitiveEnabled) {
      const fp = await authenticateFingerprint('Verify fingerprint to engage Kill-Switch')
      if (!fp.ok) {
        setError(fp.error || 'Fingerprint verification cancelled.')
        return
      }
    }
    setKillBusy(true)
    setError(null)
    try {
      await apiClient.postJson('/system/kill-switch/engage', {})
      triggerHaptic('heavy')
      setKillPreview(null)
      setKillFeedback('Emergency Kill-Switch engaged: active tasks stopped & Offline Lock enabled.')
      void reconcile()
    } catch (err) {
      triggerHaptic('error')
      setError(err instanceof Error ? err.message : 'Failed to engage kill-switch.')
    } finally {
      setKillBusy(false)
    }
  }

  const handlePreviewRouting = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!previewPrompt.trim()) return
    try {
      const res = await apiClient.postJson<{
        provider?: string
        model?: string
        mode?: string
        reason?: string
      }>('/models/routing/preview', { prompt: previewPrompt.trim(), mode: routingTab })
      setPreviewResult(res)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Routing preview failed.')
    }
  }

  const handleStopWatches = async () => {
    try {
      await apiClient.postJson('/voice/watches/stop', {})
      setVoiceWatches([])
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to stop screen watches.')
    }
  }

  const handleSavePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = newPassword.trim()
    if (clean.length < 8) {
      setError('Password must be at least 8 characters long.')
      return
    }
    setSavingPassword(true)
    setError(null)
    setPasswordFeedback(null)
    try {
      const res = await apiClient.postJson<PasswordUpdateResponse>('/auth/password', {
        new_password: clean,
      })
      setNewPassword('')
      setPasswordFeedback(res.message || 'Sunday password updated.')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update password.')
    } finally {
      setSavingPassword(false)
    }
  }

  const handleGenerateQuickPin = async () => {
    setGeneratingPin(true)
    setError(null)
    try {
      const res = await apiClient.postJson<QuickPinResponse>('/auth/quick-pin', {})
      setQuickPinInfo(res)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to generate Quick PIN.')
    } finally {
      setGeneratingPin(false)
    }
  }

  const handleConnectProviderKey = async (providerId: string) => {
    const apiKey = (providerKeys[providerId] || '').trim()
    if (!apiKey) return
    const targetProv = providers.find((p) => p.id === providerId)
    const needsUrl = providerId === 'my_gpu' || Boolean(targetProv?.requires_base_url)
    const baseUrl = (providerUrls[providerId] || targetProv?.base_url || '').trim()
    if (needsUrl && !baseUrl.startsWith('https://')) {
      setError('My GPU URL must start with https://')
      return
    }
    setProviderBusyId(providerId)
    setError(null)
    try {
      await apiClient.postJson('/models/providers/config', {
        provider: providerId,
        api_key: apiKey,
        ...(needsUrl ? { base_url: baseUrl } : {}),
        activate_online: mode === 'online',
      })
      setProviderKeys((prev) => ({ ...prev, [providerId]: '' }))
      await loadRoutingModalData()
      void reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to connect ${providerId} API key.`)
    } finally {
      setProviderBusyId(null)
    }
  }

  const handleRemoveProviderKey = async (providerId: string) => {
    setProviderBusyId(providerId)
    setError(null)
    try {
      await apiClient.deleteJson(`/models/providers/config/${encodeURIComponent(providerId)}`)
      await loadRoutingModalData()
      void reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to remove ${providerId} API key.`)
    } finally {
      setProviderBusyId(null)
    }
  }

  const handleVoiceTtsTest = () => {
    if (testingTts) {
      stopSpeaking()
      setTestingTts(false)
      return
    }
    const clean = testPhrase.trim() || 'Sunday neural voice unit online.'
    setTestingTts(true)
    void speakText(clean, (active) => setTestingTts(active)).finally(() => setTestingTts(false))
  }

  const handleVoiceSttTest = async () => {
    if (testingStt) return
    setTestingStt(true)
    setSttError(null)
    setSttResult('Listening for 3 seconds… speak now.')
    const lang = voicePrefs.language || 'en'

    try {
      const startRes = await apiRequest(`/voice/live/start?language=${encodeURIComponent(lang)}`, {
        method: 'POST',
      })
      const startData = startRes.ok
        ? ((await startRes.json()) as { started?: boolean; available?: boolean })
        : { started: false }

      if (startData.started && startData.available) {
        await new Promise((r) => setTimeout(r, 3000))
        const stopRes = await apiRequest(`/voice/live/stop?language=${encodeURIComponent(lang)}`, {
          method: 'POST',
        })
        if (stopRes.ok) {
          const data = (await stopRes.json()) as { text?: string; engine?: string }
          setSttResult(
            data.text?.trim()
              ? `"${data.text.trim()}"`
              : `No speech detected (${data.engine || 'Whistle'}).`,
          )
          setTestingStt(false)
          return
        }
      }

      if (!navigator.mediaDevices?.getUserMedia) {
        setSttError('Host microphone and browser getUserMedia are unavailable.')
        setSttResult(null)
        setTestingStt(false)
        return
      }

      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } })
      const ctx = new AudioContext()
      const src = ctx.createMediaStreamSource(stream)
      const proc = ctx.createScriptProcessor(4096, 1, 1)
      const gain = ctx.createGain()
      gain.gain.value = 0
      const bufs: Float32Array[] = []
      proc.onaudioprocess = (ev) => bufs.push(new Float32Array(ev.inputBuffer.getChannelData(0)))
      src.connect(proc)
      proc.connect(gain)
      gain.connect(ctx.destination)

      await new Promise((r) => setTimeout(r, 3000))
      proc.disconnect()
      gain.disconnect()
      src.disconnect()
      stream.getTracks().forEach((t) => t.stop())
      const sr = ctx.sampleRate || 16000
      void ctx.close()

      const wav = encodeWavBlob(bufs, sr)
      const res = await apiRequest(`/voice/transcriptions?language=${encodeURIComponent(lang)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'audio/wav' },
        body: wav,
      })
      if (res.ok) {
        const d = (await res.json()) as { text?: string }
        setSttResult(d.text?.trim() ? `"${d.text.trim()}"` : 'No speech detected.')
      } else {
        setSttError(`STT test failed (${res.status}).`)
        setSttResult(null)
      }
    } catch (err) {
      setSttError(err instanceof Error ? err.message : 'Microphone test failed.')
      setSttResult(null)
    } finally {
      setTestingStt(false)
    }
  }

  const localModels = catalogModels.filter(
    (m) => (m.is_local || ['ollama', 'sensenova', 'llamacpp', 'bonsai_local'].includes(m.provider)) && m.id !== 'ollama:default',
  )
  const configuredOnlineProviders = providers.filter((p) => p.configured)
  const operationalCaps = capabilities.filter((c) => c.operational)
  const degradedCaps = capabilities.filter((c) => !c.operational)
  const displayedCaps =
    featureFilter === 'available'
      ? operationalCaps
      : featureFilter === 'degraded'
        ? degradedCaps
        : capabilities

  const handleCheckOtaUpdate = async () => {
    if (checkingOta) return
    setCheckingOta(true)
    setOtaFeedback('Checking for updates...')
    try {
      const cleanBase = backendUrl.replace(/\/+$/, '') || 'http://127.0.0.1:8000'
      const res = await fetch(`${cleanBase}/ota/version.json?t=${Date.now()}`, { cache: 'no-store' })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const manifest = (await res.json()) as { version?: string; url?: string; checksum?: string }
      if (!manifest?.version || !manifest?.url || !manifest?.checksum) throw new Error('Invalid OTA manifest')
      if (manifest.version === otaVersion) {
        setOtaFeedback(`Up to date (v${otaVersion})`)
        return
      }
      if (!Capacitor.isNativePlatform()) {
        setOtaFeedback(`v${manifest.version} available on server`)
        return
      }
      setOtaFeedback(`Downloading v${manifest.version}...`)
      const bundle = await CapacitorUpdater.download({
        url: manifest.url,
        version: manifest.version,
        checksum: manifest.checksum,
      })
      if (bundle?.id) {
        setOtaFeedback(`Applying v${manifest.version}...`)
        await CapacitorUpdater.set(bundle)
      }
    } catch (err) {
      setOtaFeedback(err instanceof Error ? err.message : 'Update check failed')
    } finally {
      setCheckingOta(false)
    }
  }

  return (
    <div className="space-y-4 pb-8">
      {/* Compact Header */}
      <div className="flex items-center justify-between pt-1 gap-2">
        <div className="flex flex-col min-w-0">
          <h1 className="font-display text-[22px] font-semibold tracking-tight text-foreground">
            Configuration
          </h1>
          <span className="font-mono text-[10.5px] text-muted-foreground flex items-center gap-1.5 mt-0.5 truncate">
            <span className="w-1.5 h-1.5 rounded-full bg-positive shrink-0" />
            {mode.toUpperCase()} · {systemStatus?.active_provider || 'ollama'}
            {systemStatus?.active_model ? ` · ${systemStatus.active_model}` : ''}
          </span>
        </div>
        <span className="px-2.5 py-1 rounded-full bg-secondary border border-border font-mono text-[10px] text-foreground uppercase whitespace-nowrap shrink-0">
          {autonomy === 'full_autonomy' ? 'Full Auto' : 'Restricted'}
        </span>
      </div>

      {error && (
        <div className="rounded-xl border border-destructive/35 bg-destructive/15 p-3 text-xs text-destructive-foreground">
          {error}
        </div>
      )}

      {/* Compact Pop-up Feature Launchers (No Long Scrolling) */}
      <section className="grid grid-cols-1 gap-2.5">
        <button
          type="button"
          onClick={() => openModal('routing')}
          className="rounded-2xl border border-border bg-card sunday-press w-full text-left flex items-center justify-between gap-3 p-3.5 min-h-[64px] hover:bg-secondary transition-colors"
        >
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-lg bg-secondary border border-border text-online flex items-center justify-center shrink-0">
              <SlidersHorizontal size={17} />
            </div>
            <div className="min-w-0">
              <div className="text-[14px] font-medium text-foreground">Mode &amp; Model Routing</div>
              <div className="font-mono text-[10.5px] text-muted-foreground truncate">
                Configure Local ({systemStatus?.mode_routing?.local?.model || 'Ollama'}), Online (
                {systemStatus?.mode_routing?.online?.provider || 'Cloud'}), &amp; Auto rules
              </div>
            </div>
          </div>
          <span className="px-2.5 py-1 rounded-lg bg-secondary border border-border font-mono text-[10px] text-foreground shrink-0">
            Configure
          </span>
        </button>

        <button
          type="button"
          onClick={() => openModal('voice')}
          className="rounded-2xl border border-border bg-card sunday-press w-full text-left flex items-center justify-between gap-3 p-3.5 hover:bg-secondary transition-colors"
        >
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-lg bg-secondary border border-border text-online flex items-center justify-center shrink-0">
              <Radio size={17} />
            </div>
            <div className="min-w-0">
              <div className="text-[14px] font-medium text-foreground">Acoustic &amp; Voice Unit</div>
              <div className="font-mono text-[10.5px] text-muted-foreground truncate">
                Whistle STT · Kokoro TTS · Auto-speak {voicePrefs.autoSpeak ? 'ON' : 'OFF'} · Mic &amp; Speech Test
              </div>
            </div>
          </div>
          <span className="px-2.5 py-1 rounded-lg bg-secondary border border-border font-mono text-[10.5px] text-foreground shrink-0">
            Open
          </span>
        </button>

        <button
          type="button"
          onClick={() => openModal('features')}
          className="rounded-2xl border border-border bg-card sunday-press w-full text-left flex items-center justify-between gap-3 p-3.5 hover:bg-secondary transition-colors"
        >
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-lg bg-secondary border border-border text-positive flex items-center justify-center shrink-0">
              <Activity size={17} />
            </div>
            <div className="min-w-0">
              <div className="text-[14px] font-medium text-foreground">
                System Features &amp; Health
              </div>
              <div className="font-mono text-[10.5px] text-muted-foreground truncate">
                View all available &amp; degraded capabilities, tools &amp; providers
              </div>
            </div>
          </div>
          <span className="px-2.5 py-1 rounded-lg bg-secondary border border-border font-mono text-[10.5px] text-foreground shrink-0">
            Inspect
          </span>
        </button>
      </section>

      {/* Autonomy, Air-Gap Lock, & Quick Links */}
      <section className="rounded-2xl border border-border bg-card flex flex-col p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[15px] font-medium text-foreground flex items-center gap-2 min-w-0">
            <Shield size={16} className="text-online shrink-0" />
            <span>Policy &amp; Shortcuts</span>
          </span>
          <div className="flex gap-1.5 shrink-0">
            {(['restricted', 'full_autonomy'] as const).map((tier) => (
              <button
                key={tier}
                type="button"
                onClick={() => void updateSystem({ autonomy_mode: tier })}
                className={`min-h-[44px] px-3 py-1 rounded-xl font-mono text-[11px] border whitespace-nowrap transition-colors sunday-press ${autonomy === tier
                  ? 'bg-secondary border-white/[0.16] text-foreground font-medium'
                  : 'bg-background border-border text-muted-foreground'
                  }`}
              >
                {tier === 'full_autonomy' ? 'Full Auto' : 'Restricted'}
              </button>
            ))}
          </div>
        </div>

        <div className="space-y-1.5 pt-1 border-t border-border/60">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
              Online Provider
            </span>
            <span className="font-mono text-[10px] text-muted-foreground">
              {configuredOnlineProviders.length} configured
            </span>
          </div>
          {configuredOnlineProviders.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {configuredOnlineProviders.map((cp) => {
                const activeOnlineProv =
                  routingPrefs?.online_preferred_provider ||
                  systemStatus?.mode_routing?.online?.provider ||
                  (mode === 'online' ? systemStatus?.active_provider : undefined)
                const isSelected = activeOnlineProv === cp.id
                return (
                  <button
                    key={cp.id}
                    type="button"
                    onClick={() => {
                      const nextModel = cp.active_model || cp.models[0] || null
                      void updateRoutingPrefs({
                        online_preferred_provider: cp.id,
                        online_preferred_model: nextModel,
                        ...(mode === 'online'
                          ? {
                              preferred_provider: cp.id,
                              preferred_model: nextModel,
                            }
                          : {}),
                      })
                    }}
                    className={`min-h-[32px] px-2.5 py-1 rounded-lg font-mono text-[10.5px] border transition-colors ${
                      isSelected
                        ? 'bg-secondary border-white/[0.18] text-foreground font-medium'
                        : 'bg-background border-border text-muted-foreground hover:text-foreground'
                    }`}
                  >
                    {cp.name}
                  </button>
                )
              })}
            </div>
          ) : (
            <div className="font-mono text-[10.5px] text-muted-foreground">
              No online providers configured
            </div>
          )}
        </div>

        <div className="grid grid-cols-2 gap-2">
          <button
            type="button"
            onClick={() => void toggleOfflineLock()}
            aria-label={offlineLock === 'locked' ? 'Unlock Offline Lock' : 'Lock Offline Lock'}
            className={`min-h-[44px] px-2.5 rounded-xl border text-xs font-medium flex items-center justify-between gap-1.5 min-w-0 sunday-press ${offlineLock === 'locked'
              ? 'bg-accent/15 border-accent/40 text-accent'
              : 'bg-background border-border text-foreground hover:bg-secondary'
              }`}
          >
            <span className="inline-flex items-center gap-1.5 min-w-0 truncate">
              {offlineLock === 'locked' ? <WifiOff size={13} className="shrink-0" /> : <Unlock size={13} className="shrink-0" />}
              <span className="truncate">Offline Lock</span>
            </span>
            <span className="font-mono text-[10px] uppercase shrink-0 whitespace-nowrap">
              {offlineLock === 'locked' ? 'Locked' : 'Off'}
            </span>
          </button>

          <button
            type="button"
            onClick={onToggleNotifications}
            aria-label="Toggle task alerts"
            className="min-h-[44px] px-2.5 rounded-xl border border-border bg-background hover:bg-secondary text-xs font-medium text-foreground flex items-center justify-between gap-1.5 min-w-0 sunday-press"
          >
            <span className="inline-flex items-center gap-1.5 min-w-0 truncate">
              <Bell size={13} className="shrink-0" />
              <span className="truncate">Alerts</span>
            </span>
            <span className="font-mono text-[10px] uppercase text-muted-foreground shrink-0 whitespace-nowrap">
              {notificationsEnabled ? 'On' : 'Off'}
            </span>
          </button>

          <button
            type="button"
            onClick={onOpenMemory}
            className="min-h-[44px] rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-xs font-medium text-foreground sunday-press"
          >
            Shared Memory
          </button>
          <button
            type="button"
            onClick={onOpenApprovals}
            className="min-h-[44px] rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-xs font-medium text-foreground sunday-press"
          >
            Approvals ({pendingApprovals.length})
          </button>
        </div>

        {/* Fingerprint App Lock (strictly fingerprint-only) */}
        <div className="pt-2 border-t border-border space-y-2">
          <div className="flex items-center justify-between gap-3">
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium text-foreground flex items-center gap-1.5">
                <Fingerprint size={14} className="text-positive shrink-0" /> Fingerprint App Lock
              </div>
              <div className="font-mono text-[10px] text-muted-foreground leading-snug">
                {fpAvail?.available
                  ? 'Hardware fingerprint sensor ready'
                  : fpAvail?.reason || 'Require enrolled fingerprint on app unlock'}
              </div>
            </div>
            <button
              type="button"
              onClick={() => void handleToggleFingerprintLock()}
              aria-label="Toggle Fingerprint App Lock"
              className={`min-h-[44px] min-w-[52px] px-3 rounded-xl font-mono text-[11px] border shrink-0 whitespace-nowrap transition-colors sunday-press ${
                fpLockEnabled
                  ? 'bg-positive/15 border-positive/40 text-positive'
                  : 'bg-background border-border text-muted-foreground'
              }`}
            >
              {fpLockEnabled ? 'ON' : 'OFF'}
            </button>
          </div>
          {fpLockEnabled && (
            <button
              type="button"
              onClick={handleToggleFingerprintSensitive}
              className="w-full min-h-[44px] flex items-center justify-between gap-2 rounded-xl border border-border bg-background px-3 py-2 text-[11.5px] sunday-press"
            >
              <span className="text-secondary-foreground text-left min-w-0">Require fingerprint for Approvals &amp; Kill-Switch</span>
              <span className={`font-mono shrink-0 ${fpSensitiveEnabled ? 'text-positive' : 'text-muted-foreground'}`}>
                {fpSensitiveEnabled ? 'ON' : 'OFF'}
              </span>
            </button>
          )}
          {fpError && <div className="text-[11px] text-destructive-foreground">{fpError}</div>}
        </div>

        {/* Emergency Kill-Switch */}
        <div className="pt-2 border-t border-border space-y-2">
          <div className="flex items-center justify-between gap-3">
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium text-destructive-foreground flex items-center gap-1.5">
                <OctagonAlert size={14} className="text-destructive shrink-0" /> Emergency Kill-Switch
              </div>
              <div className="font-mono text-[10px] text-muted-foreground leading-snug">
                Stop running tasks, cancel approvals &amp; engage Offline Lock
              </div>
            </div>
            <button
              type="button"
              disabled={killBusy}
              onClick={() => void handlePreviewKillSwitch()}
              className="min-h-[44px] px-3.5 rounded-xl border border-destructive/40 bg-destructive/15 hover:bg-destructive/25 text-destructive-foreground font-mono text-[11px] shrink-0 whitespace-nowrap disabled:opacity-50 sunday-press"
            >
              {killBusy ? 'Checking…' : 'Kill-Switch'}
            </button>
          </div>
          {killFeedback && <div className="text-[11px] text-positive">{killFeedback}</div>}
        </div>
      </section>

      {/* Compact Session & Credentials */}
      <section className="flex flex-col bg-card border border-border rounded-2xl p-4 space-y-2.5">
        <div className="flex items-center justify-between">
          <span className="font-display text-[15px] font-medium text-foreground flex items-center gap-2">
            <Info size={16} className="text-muted-foreground" /> Session &amp; Credentials
          </span>
          <span className="font-mono text-[10.5px] text-positive inline-flex items-center gap-1">
            <ShieldCheck size={12} /> {connectionState}
          </span>
        </div>

        <div className="divide-y divide-border text-xs">
          <div className="flex items-center justify-between py-2 gap-2">
            <span className="text-muted-foreground shrink-0">Core URL</span>
            <span className="font-mono text-foreground truncate">{backendUrl}</span>
          </div>
          <div className="flex items-center justify-between py-2 gap-2">
            <span className="text-muted-foreground">Token Label</span>
            <span className="font-mono text-foreground">{tokenName || 'mobile'}</span>
          </div>
          <div className="flex items-center justify-between py-1.5 gap-2">
            <span className="text-muted-foreground shrink-0">App Version</span>
            <div className="flex items-center gap-2 min-w-0">
              <span className="font-mono text-foreground shrink-0">v{otaVersion}</span>
              <button
                type="button"
                onClick={() => void handleCheckOtaUpdate()}
                disabled={checkingOta}
                className="min-h-[44px] px-3 rounded-xl border border-border bg-secondary hover:bg-[#2a2a2d] font-mono text-[11px] text-online whitespace-nowrap shrink-0 sunday-press"
              >
                {checkingOta ? 'Checking...' : 'Check Update'}
              </button>
            </div>
          </div>
        </div>
        {otaFeedback && (
          <div className="font-mono text-[10.5px] text-online">{otaFeedback}</div>
        )}

        <div className="flex gap-2 pt-1">
          <button
            type="button"
            onClick={() => void refreshToken()}
            disabled={busy}
            className="flex-1 min-h-[44px] rounded-xl border border-border bg-secondary hover:bg-[#2a2a2d] text-xs font-medium text-foreground flex items-center justify-center gap-1.5 sunday-press"
          >
            <RefreshCw size={14} /> Rotate Token
          </button>
          <button
            type="button"
            onClick={() => void logout()}
            disabled={busy}
            className="flex-1 min-h-[44px] rounded-xl border border-destructive/40 bg-destructive/15 hover:bg-destructive/25 text-xs font-medium text-destructive-foreground flex items-center justify-center gap-1.5 sunday-press"
          >
            <LogOut size={14} /> Sign Out
          </button>
        </div>

        <form onSubmit={handleSavePassword} className="pt-2 border-t border-border space-y-2">
          <div className="font-mono text-[10.5px] uppercase text-muted-foreground flex items-center gap-1.5">
            <KeyRound size={12} /> Phone Password Login
          </div>
          <div className="flex items-center gap-2 min-w-0">
            <input
              type="password"
              value={newPassword}
              onChange={(e) => {
                setPasswordFeedback(null)
                setNewPassword(e.target.value)
              }}
              placeholder="Set or change Sunday password (min 8 chars)"
              aria-label="New Sunday password"
              className="flex-1 min-w-0 w-full min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
            />
            <button
              type="submit"
              disabled={savingPassword || newPassword.trim().length < 8}
              className="min-h-[44px] px-3 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground disabled:opacity-45 shrink-0 whitespace-nowrap sunday-press"
            >
              {savingPassword ? 'Saving…' : 'Save Password'}
            </button>
          </div>
          {passwordFeedback && <div className="text-[11px] text-positive">{passwordFeedback}</div>}
        </form>

        <div className="pt-2 border-t border-border space-y-2">
          <div className="space-y-2">
            <div>
              <div className="text-xs font-medium text-foreground">8-Digit Quick PIN</div>
              <div className="font-mono text-[10px] text-muted-foreground">
                One-time 5m code to sign in another device fast
              </div>
            </div>
            <button
              type="button"
              disabled={generatingPin}
              onClick={() => void handleGenerateQuickPin()}
              className="w-full min-h-[44px] px-3 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-online whitespace-nowrap disabled:opacity-50 sunday-press"
            >
              {generatingPin ? 'Generating…' : 'Generate 8-Digit PIN'}
            </button>
          </div>

          {quickPinInfo && (
            <div className="rounded-xl border border-online/30 bg-background p-3 space-y-2.5 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-mono text-[10px] text-muted-foreground">
                  Expires in {Math.round(quickPinInfo.expires_in_seconds / 60)} min
                </span>
                <span className="font-mono text-base font-bold tracking-[0.2em] text-positive">
                  {quickPinInfo.pin}
                </span>
              </div>
              {(() => {
                const pairUrl = quickPinInfo.lan_urls?.[0] || backendUrl || 'http://127.0.0.1:8000'
                const uri = buildPairingUri(pairUrl, quickPinInfo.pin)
                return (
                  <div className="flex flex-col items-center gap-2 pt-1">
                    <QrCodeSvg value={uri} size={136} label="Quick PIN QR Code" />
                    <button
                      type="button"
                      onClick={() => {
                        void navigator.clipboard?.writeText(uri)
                        setCopiedPairLink(true)
                        window.setTimeout(() => setCopiedPairLink(false), 1500)
                      }}
                      className="inline-flex items-center gap-1.5 min-h-[44px] px-3.5 py-1 rounded-xl border border-border bg-card font-mono text-[11px] text-online sunday-press"
                    >
                      <Copy size={12} />
                      {copiedPairLink ? 'Copied Pairing Link' : 'Copy Pairing Link'}
                    </button>
                  </div>
                )
              })()}
              {quickPinInfo.lan_urls?.length > 0 && (
                <div className="font-mono text-[10px] text-[#94a3b8] break-all">
                  Phone URLs: {quickPinInfo.lan_urls.join(' · ')}
                </div>
              )}
            </div>
          )}
        </div>
      </section>

      {/* POPUP 1: Mode & Model Routing */}
      {openPopup === 'routing' && (
        <Portal>
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Mode & Model Routing"
            className="fixed inset-0 z-[70] bg-background flex flex-col sunday-modal-enter"
          >
          <div className="w-full h-full max-w-md mx-auto flex flex-col bg-background pt-safe pb-safe">
            <div className="px-4 py-3.5 border-b border-border flex items-center justify-between bg-sidebar shrink-0">
              <div>
                <h2 className="text-[17px] font-medium text-foreground">
                  Mode &amp; Model Routing
                </h2>
                <p className="font-mono text-[10.5px] text-muted-foreground">
                  Independent model selection per operating mode
                </p>
              </div>
              <button
                type="button"
                onClick={() => setOpenPopup(null)}
                aria-label="Close routing modal"
                className="size-11 shrink-0 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors sunday-press"
              >
                <X size={17} />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto overscroll-contain px-4 py-4 space-y-4">
              {/* Active Operating Mode Quick Switch */}
              <div className="grid grid-cols-3 gap-1 p-1 rounded-xl bg-card border border-border">
                {(['local', 'online', 'auto'] as const).map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => setRoutingTab(t)}
                    className={`min-h-[44px] py-2 rounded-lg font-mono text-[11.5px] capitalize transition-colors sunday-press ${routingTab === t
                      ? 'bg-secondary text-foreground border border-[rgba(237,237,237,0.18)] font-medium'
                      : 'text-muted-foreground hover:text-foreground'
                      }`}
                  >
                    {t}
                  </button>
                ))}
              </div>

              {routingTab === 'local' && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[10px] uppercase text-muted-foreground min-w-0 truncate">
                      Local Models (PC Ollama / SenseNova)
                    </span>
                    {mode !== 'local' && (
                      <button
                        type="button"
                        onClick={() => void updateSystem({ mode: 'local' })}
                        className="min-h-[44px] px-3 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground shrink-0 whitespace-nowrap transition-colors sunday-press"
                      >
                        Activate Local
                      </button>
                    )}
                  </div>

                  {localModels.length === 0 ? (
                    <div className="p-3.5 rounded-xl bg-card border border-border text-xs text-muted-foreground">
                      No local catalog models discovered yet. Ensure Ollama is running on PC.
                    </div>
                  ) : (
                    <div className="space-y-2">
                      {localModels.map((m) => {
                        const isSelected =
                          (routingPrefs?.local_preferred_model || systemStatus?.mode_routing?.local?.model) === m.name
                        const isEnabled = m.enabled !== false
                        const isEmbeddingOnly = m.name.toLowerCase().includes('embed')
                        return (
                          <div
                            key={m.id}
                            className={`p-3 rounded-xl border flex items-center justify-between gap-2 transition-colors ${isSelected
                              ? 'bg-secondary border-white/[0.18]'
                              : 'bg-card border-border'
                              }`}
                          >
                            <button
                              type="button"
                              disabled={!isEnabled || isEmbeddingOnly}
                              onClick={() =>
                                void updateRoutingPrefs({
                                  local_preferred_provider: m.provider,
                                  local_preferred_model: m.name,
                                })
                              }
                              className="flex-1 min-h-[44px] text-left min-w-0 disabled:opacity-45"
                            >
                              <div className="text-[13px] font-medium text-foreground truncate">
                                {m.name}
                              </div>
                              <div className="font-mono text-[10px] text-muted-foreground">
                                {m.provider}{' '}
                                {isEmbeddingOnly
                                  ? '· Embedding Index Only'
                                  : isSelected
                                    ? '· Selected Default'
                                    : ''}
                              </div>
                            </button>
                            <button
                              type="button"
                              onClick={() => void toggleCatalogModel(m.id, !isEnabled)}
                              className="min-h-[44px] px-3 rounded-xl bg-background hover:bg-secondary border border-border font-mono text-[11px] text-secondary-foreground transition-colors sunday-press"
                            >
                              {isEnabled ? 'Enabled' : 'Disabled'}
                            </button>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>
              )}

              {routingTab === 'online' && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[10px] uppercase text-muted-foreground min-w-0 truncate">
                      Online Frontier Providers
                    </span>
                    {mode !== 'online' && (
                      <button
                        type="button"
                        onClick={() => void updateSystem({ mode: 'online' })}
                        className="min-h-[44px] px-3 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground shrink-0 whitespace-nowrap transition-colors sunday-press"
                      >
                        Activate Online
                      </button>
                    )}
                  </div>

                  {providers.map((prov) => {
                    const selectedProv =
                      routingPrefs?.online_preferred_provider || systemStatus?.mode_routing?.online?.provider
                    const isActiveProv = selectedProv === prov.id
                    const keyDraft = providerKeys[prov.id] ?? ''
                    const urlDraft = providerUrls[prov.id] ?? prov.base_url ?? ''
                    const needsUrl = prov.id === 'my_gpu' || Boolean(prov.requires_base_url)
                    const provBusy = providerBusyId === prov.id
                    return (
                      <div
                        key={prov.id}
                        className={`p-3.5 rounded-2xl border space-y-2.5 transition-colors ${isActiveProv ? 'bg-secondary/70 border-white/[0.18]' : 'bg-card border-border'
                          }`}
                      >
                        <div className="space-y-1.5">
                          <div className="flex items-center justify-between gap-2">
                            <div className="text-[14px] font-medium text-foreground min-w-0 truncate">
                              {prov.name}
                            </div>
                            <div className="flex items-center gap-1.5 shrink-0">
                              {prov.configured && (
                                <button
                                  type="button"
                                  disabled={provBusy}
                                  onClick={() => void handleRemoveProviderKey(prov.id)}
                                  aria-label={`Remove ${prov.name} API key`}
                                  className="min-h-[40px] px-2.5 rounded-xl bg-destructive/15 hover:bg-destructive/25 border border-destructive/35 font-mono text-[11px] text-destructive-foreground inline-flex items-center gap-1 whitespace-nowrap disabled:opacity-45 transition-colors sunday-press"
                                >
                                  <Trash2 size={12} /> Remove
                                </button>
                              )}
                              <button
                                type="button"
                                disabled={!prov.configured || provBusy}
                                onClick={() =>
                                  void updateRoutingPrefs({
                                    online_preferred_provider: prov.id,
                                    online_preferred_model: prov.active_model || prov.models[0] || null,
                                  })
                                }
                                className="min-h-[40px] px-3 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground whitespace-nowrap disabled:opacity-40 transition-colors sunday-press"
                              >
                                {isActiveProv ? 'Primary' : 'Use'}
                              </button>
                            </div>
                          </div>
                          <div className="font-mono text-[10.5px] leading-snug text-muted-foreground break-words">
                            {prov.status_detail}
                          </div>
                        </div>

                        {prov.configured && prov.models.length > 0 && (
                          <div className="flex flex-wrap gap-1.5 pt-1">
                            {prov.models.slice(0, 4).map((modelName) => {
                              const activeMod =
                                isActiveProv &&
                                (routingPrefs?.online_preferred_model || prov.active_model) === modelName
                              return (
                                <button
                                  key={modelName}
                                  type="button"
                                  onClick={() =>
                                    void updateRoutingPrefs({
                                      online_preferred_provider: prov.id,
                                      online_preferred_model: modelName,
                                    })
                                  }
                                  className={`min-h-[44px] px-3 rounded-xl font-mono text-[11px] border transition-colors sunday-press ${activeMod
                                    ? 'bg-secondary border-white/[0.22] text-foreground font-medium'
                                    : 'bg-background border-border text-muted-foreground'
                                    }`}
                                >
                                  {modelName}
                                </button>
                              )
                            })}
                          </div>
                        )}

                        {needsUrl && (
                          <input
                            type="url"
                            value={urlDraft}
                            onChange={(e) =>
                              setProviderUrls((prev) => ({ ...prev, [prov.id]: e.target.value }))
                            }
                            placeholder="https://...modal.run"
                            aria-label={`${prov.name} URL`}
                            className="w-full min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] font-mono text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
                          />
                        )}

                        <div className="flex items-center gap-2 pt-1 min-w-0">
                          <input
                            type="password"
                            value={keyDraft}
                            onChange={(e) =>
                              setProviderKeys((prev) => ({ ...prev, [prov.id]: e.target.value }))
                            }
                            placeholder={
                              prov.configured ? 'Update API key...' : 'Paste provider API key...'
                            }
                            aria-label={`${prov.name} API key`}
                            className="flex-1 min-w-0 w-full min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
                          />
                          <button
                            type="button"
                            disabled={provBusy || !keyDraft.trim() || (needsUrl && !urlDraft.trim())}
                            onClick={() => void handleConnectProviderKey(prov.id)}
                            className="min-h-[44px] px-3 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground disabled:opacity-45 shrink-0 whitespace-nowrap transition-colors sunday-press"
                          >
                            {provBusy ? (needsUrl ? 'Starting GPU…' : 'Saving…') : needsUrl ? 'Connect' : 'Connect Key'}
                          </button>
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}

              {routingTab === 'auto' && (
                <div className="space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[10px] uppercase text-muted-foreground min-w-0 truncate">
                      Auto Intelligent Routing Policy
                    </span>
                    {mode !== 'auto' && (
                      <button
                        type="button"
                        onClick={() => void updateSystem({ mode: 'auto' })}
                        className="min-h-[44px] px-3 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground shrink-0 whitespace-nowrap transition-colors sunday-press"
                      >
                        Activate Auto
                      </button>
                    )}
                  </div>

                  {[
                    {
                      key: 'prefer_local' as const,
                      title: 'Prefer Local Models First',
                      desc: 'Use local Ollama for routine/private prompts before escalating.',
                    },
                    {
                      key: 'allow_cloud_fallback' as const,
                      title: 'Allow Cloud Escalation',
                      desc: 'Escalate complex reasoning to Online Frontier APIs.',
                    },
                    {
                      key: 'enable_collaborative_stacking' as const,
                      title: 'Collaborative Team Stacking',
                      desc: 'Let local analyst pre-scan complex debugging tasks.',
                    },
                  ].map((opt) => {
                    const activeVal = Boolean(routingPrefs?.[opt.key])
                    return (
                      <button
                        key={opt.key}
                        type="button"
                        onClick={() => void updateRoutingPrefs({ [opt.key]: !activeVal })}
                        className="w-full min-h-[56px] p-3.5 rounded-2xl bg-card border border-border flex items-center justify-between gap-2 text-left transition-colors sunday-press"
                      >
                        <div>
                          <div className="text-[13px] font-medium text-foreground">{opt.title}</div>
                          <div className="text-[11px] text-muted-foreground">{opt.desc}</div>
                        </div>
                        <span
                          className={`px-2.5 py-1 rounded-lg font-mono text-[10.5px] border transition-colors shrink-0 ${activeVal
                            ? 'bg-secondary border-white/[0.18] text-positive'
                            : 'bg-background border-border text-muted-foreground'
                            }`}
                        >
                          {activeVal ? 'ON' : 'OFF'}
                        </span>
                      </button>
                    )
                  })}

                  <div className="p-3.5 rounded-2xl bg-card border border-border space-y-2">
                    <div className="font-mono text-[10px] uppercase text-muted-foreground">
                      Auto Default Target
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      <button
                        type="button"
                        onClick={() =>
                          void updateRoutingPrefs({
                            auto_preferred_provider: '',
                            auto_preferred_model: '',
                          })
                        }
                        className={`min-h-[44px] px-3 rounded-xl font-mono text-[11px] border transition-colors sunday-press ${!routingPrefs?.auto_preferred_provider
                          ? 'bg-secondary border-white/[0.2] text-foreground'
                          : 'bg-background border-border text-muted-foreground'
                          }`}
                      >
                        Dynamic Policy
                      </button>
                      {configuredOnlineProviders.map((cp) => (
                        <button
                          key={cp.id}
                          type="button"
                          onClick={() =>
                            void updateRoutingPrefs({
                              auto_preferred_provider: cp.id,
                              auto_preferred_model: cp.active_model || cp.models[0] || '',
                            })
                          }
                          className={`min-h-[44px] px-3 rounded-xl font-mono text-[11px] border transition-colors sunday-press ${routingPrefs?.auto_preferred_provider === cp.id
                            ? 'bg-secondary border-white/[0.2] text-foreground'
                            : 'bg-background border-border text-muted-foreground'
                            }`}
                        >
                          Prefer {cp.id}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {/* Routing Preview & Recent History */}
              <div className="p-3.5 rounded-2xl bg-card border border-border space-y-2.5">
                <div className="font-mono text-[10px] uppercase text-muted-foreground">
                  Routing Preview &amp; History
                </div>
                <form onSubmit={(e) => void handlePreviewRouting(e)} className="flex gap-2">
                  <input
                    type="text"
                    value={previewPrompt}
                    onChange={(e) => setPreviewPrompt(e.target.value)}
                    placeholder="Test prompt routing..."
                    aria-label="Test prompt routing"
                    className="flex-1 min-w-0 min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
                  />
                  <button
                    type="submit"
                    disabled={!previewPrompt.trim()}
                    className="min-h-[44px] px-3.5 shrink-0 rounded-xl bg-secondary border border-border font-mono text-[11px] text-foreground disabled:opacity-45 sunday-press"
                  >
                    Preview
                  </button>
                </form>
                {previewResult && (
                  <div className="rounded-xl border border-online/30 bg-background p-2.5 text-[11.5px] text-foreground">
                    Target: <span className="font-mono text-online">{previewResult.provider || 'auto'}</span>{' '}
                    {previewResult.model ? `(${previewResult.model})` : ''}
                    {previewResult.reason ? ` — ${previewResult.reason}` : ''}
                  </div>
                )}
                {routingHistory.length > 0 && (
                  <div className="space-y-1 pt-1 border-t border-border">
                    {routingHistory.slice(0, 4).map((h, i) => (
                      <div key={i} className="flex items-center justify-between text-[10.5px] font-mono text-muted-foreground">
                        <span className="truncate">{h.provider || 'local'} · {h.model || 'default'}</span>
                        <span>{h.mode || ''}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
          </div>
        </Portal>
      )}

      {/* POPUP 2: Acoustic & Voice Unit */}
      {openPopup === 'voice' && (
        <Portal>
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Acoustic & Voice Unit"
            className="fixed inset-0 z-[70] bg-background flex flex-col sunday-modal-enter"
          >
          <div className="w-full h-full max-w-md mx-auto flex flex-col bg-background pt-safe pb-safe">
            <div className="px-4 py-3.5 border-b border-border flex items-center justify-between bg-sidebar shrink-0">
              <div>
                <h2 className="text-[17px] font-medium text-foreground">
                  Acoustic &amp; Voice Unit
                </h2>
                <p className="font-mono text-[10.5px] text-muted-foreground">
                  Local Whistle STT &amp; Kokoro TTS runtime
                </p>
              </div>
              <button
                type="button"
                onClick={() => setOpenPopup(null)}
                aria-label="Close voice modal"
                className="size-11 shrink-0 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors sunday-press"
              >
                <X size={17} />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto overscroll-contain px-4 py-4 space-y-4">
              {/* Engine Status Cards */}
              <div className="grid grid-cols-2 gap-2">
                <div className="p-3 rounded-xl bg-card border border-border space-y-1">
                  <span className="font-mono text-[10px] uppercase text-muted-foreground">STT Engine</span>
                  <div className="text-xs font-medium text-foreground truncate">
                    {voiceStatus?.stt?.engine || 'Faster-Whisper'}
                  </div>
                  <span
                    className={`font-mono text-[10px] ${voiceStatus?.stt?.available ? 'text-positive' : 'text-destructive-foreground'
                      }`}
                  >
                    {voiceStatus?.stt?.available ? 'Ready' : 'Checking…'}
                  </span>
                </div>
                <div className="p-3 rounded-xl bg-card border border-border space-y-1">
                  <span className="font-mono text-[10px] uppercase text-muted-foreground">TTS Engine</span>
                  <div className="text-xs font-medium text-foreground truncate">
                    {voiceStatus?.tts?.engine || 'Kokoro 82M'}
                  </div>
                  <span
                    className={`font-mono text-[10px] ${voiceStatus?.tts?.available ? 'text-positive' : 'text-destructive-foreground'
                      }`}
                  >
                    {voiceStatus?.tts?.voice || 'am_onyx'}
                  </span>
                </div>
              </div>

              {/* Auto-Speak & Language */}
              <div className="space-y-2">
                <button
                  type="button"
                  onClick={() =>
                    setLocalVoicePrefs(setVoicePreferences({ autoSpeak: !voicePrefs.autoSpeak }))
                  }
                  className="w-full min-h-[56px] p-3.5 rounded-2xl bg-card border border-border flex items-center justify-between gap-3 text-left sunday-press"
                >
                  <div className="min-w-0 flex-1">
                    <div className="text-[13px] font-medium text-foreground">
                      Auto-Speak Assistant Replies
                    </div>
                    <div className="text-[11px] text-muted-foreground leading-snug">
                      Automatically read completed responses aloud via Kokoro TTS
                    </div>
                  </div>
                  <span className="px-2.5 py-1 rounded-lg bg-secondary border border-border font-mono text-[10.5px] text-foreground shrink-0 whitespace-nowrap">
                    {voicePrefs.autoSpeak ? 'ON' : 'OFF'}
                  </span>
                </button>

                <div className="p-3.5 rounded-2xl bg-card border border-border flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-foreground">STT Language</span>
                  <select
                    value={voicePrefs.language}
                    onChange={(e) =>
                      setLocalVoicePrefs(setVoicePreferences({ language: e.target.value }))
                    }
                    aria-label="STT language"
                    className="min-h-[44px] rounded-xl border border-border bg-background px-3 font-mono text-[16px] text-foreground"
                  >
                    {(voiceStatus?.stt?.languages ?? ['en', 'de', 'fr', 'es', 'it', 'nl', 'pl']).map(
                      (lang) => (
                        <option key={lang} value={lang}>
                          {lang.toUpperCase()}
                        </option>
                      ),
                    )}
                  </select>
                </div>
              </div>

              {/* Functional TTS Test */}
              <div className="p-3.5 rounded-2xl bg-card border border-border space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[10px] uppercase text-muted-foreground">
                    Text-to-Speech Test
                  </span>
                  <button
                    type="button"
                    onClick={handleVoiceTtsTest}
                    className="min-h-[44px] px-3.5 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground inline-flex items-center gap-1.5 shrink-0 whitespace-nowrap transition-colors sunday-press"
                  >
                    {testingTts ? <Square size={12} /> : <Play size={12} />}
                    {testingTts ? 'Stop' : 'Speak Phrase'}
                  </button>
                </div>
                <input
                  type="text"
                  value={testPhrase}
                  onChange={(e) => setTestPhrase(e.target.value)}
                  aria-label="TTS test phrase"
                  className="w-full min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] text-foreground focus:border-white/[0.25] focus:outline-none"
                />
                <div className="flex items-center gap-1 h-9 px-3 rounded-xl justify-center bg-background border border-border">
                  {ttsWaveBars.map((h, i) => (
                    <div
                      key={i}
                      className="w-1 rounded-full transition-[height,background-color] duration-75 ease-out"
                      style={{
                        height: `${testingTts ? h : Math.max(4, Math.round(h * 0.5))}px`,
                        backgroundColor: testingTts ? '#ededed' : '#3f3f46',
                      }}
                    />
                  ))}
                </div>
              </div>

              {/* Functional Microphone / STT Test */}
              <div className="p-3.5 rounded-2xl bg-card border border-border space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[10px] uppercase text-muted-foreground">
                    Speech-to-Text Live Mic Test
                  </span>
                  <button
                    type="button"
                    disabled={testingStt}
                    onClick={() => void handleVoiceSttTest()}
                    className="min-h-[44px] px-3.5 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-mono text-[11px] text-foreground inline-flex items-center gap-1.5 disabled:opacity-50 transition-colors sunday-press"
                  >
                    <Mic size={12} /> {testingStt ? 'Recording (3s)…' : 'Test Mic (3s)'}
                  </button>
                </div>
                {sttResult && <div className="text-xs text-positive">{sttResult}</div>}
                {sttError && <div className="text-xs text-destructive-foreground">{sttError}</div>}
              </div>

              {/* Phone Mic Preference & Active Screen Watches */}
              <div className="p-3.5 rounded-2xl bg-card border border-border space-y-2.5">
                <div className="flex items-center justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium text-foreground">Prefer Phone Microphone</div>
                    <div className="font-mono text-[10px] text-muted-foreground leading-snug">
                      Record from phone mic first before host fallback
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      const next = setVoicePreferences({ preferPhoneMic: !voicePrefs.preferPhoneMic })
                      setLocalVoicePrefs(next)
                    }}
                    className={`min-h-[44px] min-w-[52px] px-3 rounded-xl font-mono text-[11px] border shrink-0 whitespace-nowrap sunday-press ${
                      voicePrefs.preferPhoneMic
                        ? 'bg-secondary border-white/[0.18] text-positive'
                        : 'bg-background border-border text-muted-foreground'
                    }`}
                  >
                    {voicePrefs.preferPhoneMic ? 'ON' : 'OFF'}
                  </button>
                </div>

                <div className="pt-2 border-t border-border flex items-center justify-between">
                  <span className="font-mono text-[10px] uppercase text-muted-foreground">
                    Active Screen Watches ({voiceWatches.length})
                  </span>
                  {voiceWatches.length > 0 && (
                    <button
                      type="button"
                      onClick={() => void handleStopWatches()}
                      className="min-h-[44px] px-3 rounded-xl bg-destructive/20 border border-destructive/35 font-mono text-[11px] text-destructive-foreground sunday-press"
                    >
                      Stop All Watches
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
          </div>
        </Portal>
      )}

      {/* POPUP 3: System Features & Health */}
      {openPopup === 'features' && (
        <Portal>
          <div
            role="dialog"
            aria-modal="true"
            aria-label="System Features & Health"
            className="fixed inset-0 z-[70] bg-background flex flex-col sunday-modal-enter"
          >
          <div className="w-full h-full max-w-md mx-auto flex flex-col bg-background pt-safe pb-safe">
            <div className="px-4 py-3.5 border-b border-border flex items-center justify-between bg-sidebar shrink-0">
              <div>
                <h2 className="text-[17px] font-medium text-foreground">
                  System Features &amp; Health
                </h2>
                <p className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
                  {operationalCaps.length} operational · {degradedCaps.length} degraded
                </p>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void loadFeaturesModalData()}
                  aria-label="Refresh capabilities"
                  className="size-11 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors"
                >
                  <RefreshCw size={15} className={loadingFeatures ? 'animate-spin' : ''} />
                </button>
                <button
                  type="button"
                  onClick={() => setOpenPopup(null)}
                  aria-label="Close features modal"
                  className="size-11 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors"
                >
                  <X size={17} />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto overscroll-contain px-4 py-4 space-y-3.5">
              <div className="flex gap-1.5">
                {(
                  [
                    ['all', `All (${capabilities.length})`],
                    ['available', `Available (${operationalCaps.length})`],
                    ['degraded', `Degraded (${degradedCaps.length})`],
                  ] as const
                ).map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setFeatureFilter(k)}
                    className={`flex-1 min-h-[44px] py-1.5 rounded-xl font-mono text-[11px] border transition-colors sunday-press ${featureFilter === k
                      ? 'bg-secondary border-white/[0.16] text-foreground font-medium'
                      : 'bg-card border-border text-muted-foreground'
                      }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>

              {efficiencyStats && (
                <div className="grid grid-cols-2 gap-2">
                  <div className="rounded-xl bg-card border border-border px-3 py-2.5 text-[11px]">
                    <span className="font-mono text-[9.5px] text-muted-foreground block">Avg TTFT</span>
                    <span className="font-mono text-foreground tabular-nums">
                      {efficiencyStats.avg_ttft_ms != null ? `${Math.round(efficiencyStats.avg_ttft_ms)} ms` : '—'}
                    </span>
                  </div>
                  <div className="rounded-xl bg-card border border-border px-3 py-2.5 text-[11px]">
                    <span className="font-mono text-[9.5px] text-muted-foreground block">Throughput</span>
                    <span className="font-mono text-positive tabular-nums">
                      {efficiencyStats.avg_tokens_per_sec != null
                        ? `${efficiencyStats.avg_tokens_per_sec.toFixed(1)} tok/s`
                        : '—'}
                    </span>
                  </div>
                </div>
              )}

              {limitations.length > 0 && (
                <div className="p-3 rounded-xl bg-destructive/15 border border-destructive/30 space-y-1">
                  <div className="font-mono text-[10px] uppercase text-destructive-foreground flex items-center gap-1">
                    <ShieldAlert size={12} /> Active System Limitations
                  </div>
                  {limitations.map((lim, i) => (
                    <div key={i} className="text-[11px] text-destructive-foreground">
                      • {lim}
                    </div>
                  ))}
                </div>
              )}

              {health?.providers && (
                <div className="grid grid-cols-2 gap-1.5">
                  {Object.entries(health.providers).map(([name, entry]) => (
                    <div
                      key={name}
                      className="flex items-center justify-between rounded-xl bg-card border border-border px-3 py-2 text-[11px]"
                    >
                      <span className="capitalize text-foreground truncate">{name}</span>
                      <span
                        className={`font-mono text-[10px] ${entry.healthy ? 'text-positive' : 'text-muted-foreground'
                          }`}
                      >
                        {entry.status}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              <div className="space-y-2">
                {loadingFeatures && capabilities.length === 0 ? (
                  <div className="space-y-2" aria-label="Loading capabilities">
                    <Skeleton className="h-20 w-full rounded-xl" />
                    <Skeleton className="h-20 w-full rounded-xl" />
                    <Skeleton className="h-20 w-full rounded-xl" />
                  </div>
                ) : displayedCaps.length === 0 ? (
                  <div className="text-center font-mono text-xs text-muted-foreground py-4">
                    No capabilities in this category.
                  </div>
                ) : (
                  displayedCaps.map((cap) => (
                    <div
                      key={cap.id}
                      className="p-3 rounded-2xl bg-card border border-border space-y-1.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 min-w-0">
                          {cap.operational ? (
                            <CheckCircle2 size={14} className="text-positive shrink-0" />
                          ) : (
                            <ShieldAlert size={14} className="text-destructive shrink-0" />
                          )}
                          <span className="text-[13px] font-medium text-foreground truncate">
                            {cap.name}
                          </span>
                        </div>
                        <span
                          className={`font-mono text-[9.5px] uppercase px-2 py-0.5 rounded-md shrink-0 ${cap.operational
                            ? 'bg-positive/15 text-positive'
                            : 'bg-destructive/20 text-destructive-foreground'
                            }`}
                        >
                          {cap.status}
                        </span>
                      </div>
                      <p className="text-[11.5px] text-muted-foreground leading-snug">{cap.description}</p>
                      {cap.limitations.length > 0 && (
                        <div className="font-mono text-[10px] text-destructive-foreground">
                          {cap.limitations.join(' · ')}
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
          </div>
        </Portal>
      )}

      {/* Emergency Kill-Switch Confirmation Modal */}
      {killPreview && (
        <Portal>
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Confirm Emergency Kill-Switch"
            className="fixed inset-0 z-[80] bg-background/90 backdrop-blur-sm flex items-center justify-center p-4"
          >
          <div className="w-full max-w-sm rounded-2xl border border-[#ffb4ab]/40 bg-card p-5 space-y-3.5">
            <div className="flex items-center gap-2 text-[#ffb4ab]">
              <OctagonAlert size={20} />
              <h2 className="text-base font-medium text-foreground">Confirm Emergency Kill-Switch</h2>
            </div>
            <p className="text-xs text-secondary-foreground leading-relaxed">
              {killPreview.confirmation_text}
            </p>
            <div className="grid grid-cols-3 gap-1.5 text-center font-mono text-[10.5px]">
              <div className="rounded-lg border border-border bg-background p-2">
                <div className="text-foreground font-semibold">{killPreview.running_tasks}</div>
                <div className="text-muted-foreground">Tasks</div>
              </div>
              <div className="rounded-lg border border-border bg-background p-2">
                <div className="text-foreground font-semibold">{killPreview.pending_approvals}</div>
                <div className="text-muted-foreground">Approvals</div>
              </div>
              <div className="rounded-lg border border-border bg-background p-2">
                <div className="text-foreground font-semibold">{killPreview.active_leases}</div>
                <div className="text-muted-foreground">Leases</div>
              </div>
            </div>
            <div className="flex gap-2 pt-1">
              <button
                type="button"
                onClick={() => setKillPreview(null)}
                className="flex-1 min-h-[44px] rounded-xl border border-border bg-secondary text-xs font-medium text-foreground sunday-press"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={killBusy}
                onClick={() => void handleEngageKillSwitch()}
                className="flex-1 min-h-[44px] rounded-xl bg-destructive text-destructive-foreground text-xs font-medium disabled:opacity-50 sunday-press"
              >
                {killBusy ? 'Engaging…' : 'Engage Kill-Switch'}
              </button>
            </div>
          </div>
          </div>
        </Portal>
      )}
    </div>
  )
}
