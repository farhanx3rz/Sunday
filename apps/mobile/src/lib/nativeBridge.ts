import { Capacitor, registerPlugin } from '@capacitor/core'

export interface FingerprintAvailability {
  available: boolean
  hardwareDetected: boolean
  hasEnrolledFingerprints: boolean
  biometryType: 'fingerprint'
  reason: string
}

export interface NativeSharePayload {
  text?: string
  subject?: string
  mimeType?: string
  imageBase64?: string
}

export interface PendingNativeIntent {
  share?: NativeSharePayload
  action?: string
  pairUrl?: string
  pairPin?: string
}

interface FingerprintAuthPluginInterface {
  isAvailable(): Promise<FingerprintAvailability>
  authenticate(options?: {
    title?: string
    subtitle?: string
    negativeText?: string
  }): Promise<{ authenticated: boolean; biometryType: 'fingerprint' }>
}

interface SundayNativePluginInterface {
  getPendingIntent(): Promise<{ pending: PendingNativeIntent | null }>
  requestNotificationPermission(): Promise<{ granted: boolean }>
  requestCameraPermission(): Promise<{ granted: boolean }>
  showLocalNotification(options: { id?: number; title: string; body: string }): Promise<void>
  haptic(options: { style: 'light' | 'medium' | 'heavy' | 'success' | 'warning' | 'error' }): Promise<void>
  updateWidgetState(options: {
    mode: string
    offlineLock: string
    activeProvider: string
    pendingApprovals: number
  }): Promise<void>
  isSpeechRecognitionAvailable(): Promise<{ available: boolean }>
  startSpeechRecognition(options?: { language?: string }): Promise<{ started: boolean }>
  stopSpeechRecognition(): Promise<{ stopped: boolean }>
  cancelSpeechRecognition(): Promise<{ cancelled: boolean }>
  setOrientation?(options: { orientation: 'portrait' | 'landscape' | 'auto' }): Promise<{ orientation: string }>
  addListener(
    eventName: 'sharedContent' | 'deepLinkAction' | 'pairPayload',
    listenerFunc: (data: PendingNativeIntent) => void,
  ): Promise<{ remove: () => Promise<void> }>
  addListener(
    eventName: 'speechPartial' | 'speechResult',
    listenerFunc: (data: { text: string; final?: boolean }) => void,
  ): Promise<{ remove: () => Promise<void> }>
  addListener(
    eventName: 'speechRms',
    listenerFunc: (data: { level: number }) => void,
  ): Promise<{ remove: () => Promise<void> }>
  addListener(
    eventName: 'speechError',
    listenerFunc: (data: { code: number; message: string }) => void,
  ): Promise<{ remove: () => Promise<void> }>
  addListener(
    eventName: 'speechState',
    listenerFunc: (data: { listening: boolean }) => void,
  ): Promise<{ remove: () => Promise<void> }>
}

const FingerprintAuth = registerPlugin<FingerprintAuthPluginInterface>('FingerprintAuth')
const SundayNative = registerPlugin<SundayNativePluginInterface>('SundayNative')

const FINGERPRINT_LOCK_KEY = 'sunday_mobile_fingerprint_lock_enabled'
const FINGERPRINT_SENSITIVE_KEY = 'sunday_mobile_fingerprint_sensitive_enabled'

export function isNativeAndroid(): boolean {
  try {
    return Capacitor.isNativePlatform()
  } catch {
    return false
  }
}

export function isFingerprintLockEnabled(): boolean {
  try {
    return window.localStorage?.getItem(FINGERPRINT_LOCK_KEY) === '1'
  } catch {
    return false
  }
}

export function setFingerprintLockEnabled(enabled: boolean): void {
  try {
    if (enabled) {
      window.localStorage?.setItem(FINGERPRINT_LOCK_KEY, '1')
    } else {
      window.localStorage?.removeItem(FINGERPRINT_LOCK_KEY)
    }
  } catch {
    // ignore storage restriction
  }
}

export function isFingerprintForSensitiveActionsEnabled(): boolean {
  try {
    return window.localStorage?.getItem(FINGERPRINT_SENSITIVE_KEY) === '1'
  } catch {
    return false
  }
}

export function setFingerprintForSensitiveActionsEnabled(enabled: boolean): void {
  try {
    if (enabled) {
      window.localStorage?.setItem(FINGERPRINT_SENSITIVE_KEY, '1')
    } else {
      window.localStorage?.removeItem(FINGERPRINT_SENSITIVE_KEY)
    }
  } catch {
    // ignore storage restriction
  }
}

export async function isFingerprintAvailable(): Promise<FingerprintAvailability> {
  if (!isNativeAndroid()) {
    return {
      available: false,
      hardwareDetected: false,
      hasEnrolledFingerprints: false,
      biometryType: 'fingerprint',
      reason: 'Fingerprint unlock requires Android device hardware',
    }
  }
  try {
    return await FingerprintAuth.isAvailable()
  } catch (err) {
    return {
      available: false,
      hardwareDetected: false,
      hasEnrolledFingerprints: false,
      biometryType: 'fingerprint',
      reason: err instanceof Error ? err.message : 'Fingerprint sensor unavailable',
    }
  }
}

export async function authenticateFingerprint(
  subtitle = 'Touch the fingerprint sensor to continue',
): Promise<{ ok: boolean; error?: string }> {
  if (!isNativeAndroid()) {
    return { ok: true }
  }
  try {
    const res = await FingerprintAuth.authenticate({
      title: 'Sunday Fingerprint Unlock',
      subtitle,
      negativeText: 'Cancel',
    })
    return { ok: Boolean(res?.authenticated) }
  } catch (err) {
    return {
      ok: false,
      error: err instanceof Error ? err.message : 'Fingerprint authentication failed',
    }
  }
}

export async function requestNotificationPermission(): Promise<boolean> {
  if (isNativeAndroid()) {
    try {
      const res = await SundayNative.requestNotificationPermission()
      return Boolean(res?.granted)
    } catch {
      return false
    }
  }
  if (typeof Notification === 'undefined') return false
  if (Notification.permission === 'granted') return true
  if (Notification.permission === 'default') {
    const perm = await Notification.requestPermission()
    return perm === 'granted'
  }
  return false
}

export async function showLocalNotification(title: string, body: string, id?: number): Promise<void> {
  if (isNativeAndroid()) {
    try {
      await SundayNative.showLocalNotification({ id, title, body })
    } catch {
      // ignore if notification permission was revoked
    }
    return
  }
  if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
    new Notification(title, { body })
  }
}

export function triggerHaptic(
  style: 'light' | 'medium' | 'heavy' | 'success' | 'warning' | 'error' = 'light',
): void {
  if (isNativeAndroid()) {
    void SundayNative.haptic({ style }).catch(() => undefined)
    return
  }
  if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
    const ms = style === 'heavy' || style === 'error' ? 35 : style === 'medium' ? 20 : 12
    try {
      navigator.vibrate(ms)
    } catch {
      // ignore
    }
  }
}

export async function requestCameraPermission(): Promise<boolean> {
  if (!isNativeAndroid()) return true
  try {
    const res = await SundayNative.requestCameraPermission()
    return Boolean(res?.granted)
  } catch {
    return false
  }
}

export async function getPendingNativeIntent(): Promise<PendingNativeIntent | null> {
  if (!isNativeAndroid()) return null
  try {
    const res = await SundayNative.getPendingIntent()
    return res?.pending ?? null
  } catch {
    return null
  }
}

export function subscribeNativeIntents(
  onIntent: (payload: PendingNativeIntent) => void,
): () => void {
  if (!isNativeAndroid()) return () => {}
  const removers: Array<Promise<{ remove: () => Promise<void> }>> = [
    SundayNative.addListener('sharedContent', onIntent),
    SundayNative.addListener('deepLinkAction', onIntent),
    SundayNative.addListener('pairPayload', onIntent),
  ]
  return () => {
    for (const p of removers) {
      void p.then((handle) => handle.remove()).catch(() => undefined)
    }
  }
}

export function syncWidgetState(state: {
  mode: string
  offlineLock: string
  activeProvider: string
  pendingApprovals: number
}): void {
  if (!isNativeAndroid()) return
  void SundayNative.updateWidgetState(state).catch(() => undefined)
}

export async function isNativeSpeechAvailable(): Promise<boolean> {
  if (!isNativeAndroid()) return false
  try {
    const res = await SundayNative.isSpeechRecognitionAvailable()
    return Boolean(res?.available)
  } catch {
    return false
  }
}

export async function startNativeSpeech(language?: string): Promise<boolean> {
  if (!isNativeAndroid()) return false
  try {
    const res = await SundayNative.startSpeechRecognition(language ? { language } : undefined)
    return Boolean(res?.started)
  } catch {
    return false
  }
}

export async function stopNativeSpeech(): Promise<void> {
  if (!isNativeAndroid()) return
  try {
    await SundayNative.stopSpeechRecognition()
  } catch {
    // ignore
  }
}

export async function cancelNativeSpeech(): Promise<void> {
  if (!isNativeAndroid()) return
  try {
    await SundayNative.cancelSpeechRecognition()
  } catch {
    // ignore
  }
}

export async function subscribeNativeSpeech(handlers: {
  onPartial?: (text: string) => void
  onResult?: (text: string) => void
  onRms?: (level: number) => void
  onError?: (code: number, message: string) => void
  onState?: (listening: boolean) => void
}): Promise<() => void> {
  if (!isNativeAndroid()) return () => {}
  const handles = await Promise.all([
    SundayNative.addListener('speechPartial', (d) => handlers.onPartial?.(d?.text ?? '')),
    SundayNative.addListener('speechResult', (d) => handlers.onResult?.(d?.text ?? '')),
    SundayNative.addListener('speechRms', (d) => handlers.onRms?.(typeof d?.level === 'number' ? d.level : 0.14)),
    SundayNative.addListener('speechError', (d) => handlers.onError?.(d?.code ?? -1, d?.message ?? 'Speech error')),
    SundayNative.addListener('speechState', (d) => handlers.onState?.(Boolean(d?.listening))),
  ])
  return () => {
    for (const h of handles) {
      void h.remove().catch(() => undefined)
    }
  }
}

export async function setScreenOrientation(
  orientation: 'portrait' | 'landscape' | 'auto',
): Promise<boolean> {
  if (isNativeAndroid()) {
    try {
      await SundayNative.setOrientation?.({ orientation })
      return true
    } catch {
      // Older APK without setOrientation plugin method; fall through to ScreenOrientation API
    }
  }
  try {
    const orient = (
      window.screen as unknown as {
        orientation?: { lock?: (m: string) => Promise<void>; unlock?: () => void }
      }
    )?.orientation
    if (orientation === 'auto') {
      orient?.unlock?.()
      return true
    }
    if (orient?.lock) {
      await orient.lock(orientation === 'landscape' ? 'landscape' : 'portrait')
      return true
    }
  } catch {
    // Browser/WebView orientation lock not supported; CSS rotation fallback handles it
  }
  return false
}
