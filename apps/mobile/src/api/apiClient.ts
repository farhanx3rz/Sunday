/**
 * Unified HTTP API client for Sunday Mobile.
 *
 * Adapted from apps/desktop/src/services/apiClient.ts.
 * Uses pure browser fetch + sessionStorage by default (with opt-in localStorage
 * only when "Remember this phone" is enabled), centralized base URL resolution,
 * and 401 session expiration handling.
 */

import { Capacitor, registerPlugin } from '@capacitor/core'

interface SecureStoragePlugin {
  set(options: { key: string; value: string }): Promise<void>
  get(options: { key: string }): Promise<{ value: string | null }>
  remove(options: { key: string }): Promise<void>
}

const SecureStorage = registerPlugin<SecureStoragePlugin>('SecureStorage')

function isNativeAndroid(): boolean {
  try {
    return Capacitor.isNativePlatform()
  } catch {
    return false
  }
}

const CLOUD_BACKEND_URL = ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_CLOUD_BACKEND_URL || '').trim()
const SESSION_TOKEN_KEY = 'sunday_mobile_token'
const SESSION_TOKEN_NAME_KEY = 'sunday_mobile_token_name'
const SESSION_BACKEND_URL_KEY = 'sunday_mobile_backend_url'
const REMEMBERED_SESSION_KEY = 'sunday_mobile_remembered_session'
const CHAT_STATE_PREFIX = 'sunday_mobile_chat_state_'

function isPrivateLanHost(host: string): boolean {
  const h = host.toLowerCase()
  if (h === '127.0.0.1' || h === 'localhost' || h === '::1' || h === '[::1]' || h === '10.0.2.2' || h.endsWith('.local')) {
    return true
  }
  if (/^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(h)) return true
  if (/^192\.168\.\d{1,3}\.\d{1,3}$/.test(h)) return true
  const m172 = /^172\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/.exec(h)
  if (m172) {
    const second = Number(m172[1])
    if (second >= 16 && second <= 31) return true
  }
  return false
}

export function isValidMobileBackendUrl(raw: string): boolean {
  const clean = (raw || '').trim()
  if (!clean) return false
  if (clean.startsWith('/')) return true
  try {
    const parsed = new URL(clean)
    if (parsed.username || parsed.password) return false
    const host = parsed.hostname.toLowerCase()
    if (parsed.protocol === 'https:') return true
    if (parsed.protocol === 'http:' && isPrivateLanHost(host)) {
      return true
    }
    return false
  } catch {
    return false
  }
}

interface RememberedSessionPayload {
  token?: string
  tokenName?: string
  backendUrl?: string
}

function readRememberedSession(): RememberedSessionPayload | null {
  if (typeof window === 'undefined' || typeof window.localStorage?.getItem !== 'function') {
    return null
  }
  try {
    const raw = window.localStorage.getItem(REMEMBERED_SESSION_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as RememberedSessionPayload
    return parsed && typeof parsed === 'object' ? parsed : null
  } catch {
    return null
  }
}

let _nativeRememberedHydrated = false

export function isSessionRemembered(): boolean {
  if (_nativeRememberedHydrated) return true
  if (typeof window === 'undefined' || typeof window.localStorage?.getItem !== 'function') {
    return false
  }
  try {
    return window.localStorage.getItem(REMEMBERED_SESSION_KEY) !== null
  } catch {
    return false
  }
}

export async function hydrateRememberedSession(): Promise<boolean> {
  if (typeof window === 'undefined') return false
  try {
    const existing = window.sessionStorage?.getItem(SESSION_TOKEN_KEY)
    if (existing && existing.trim()) return true
  } catch {
    // ignore sessionStorage error
  }

  if (isNativeAndroid()) {
    try {
      const res = await SecureStorage.get({ key: REMEMBERED_SESSION_KEY })
      if (res?.value) {
        const parsed = JSON.parse(res.value) as RememberedSessionPayload
        if (parsed?.token && parsed.token.trim()) {
          const tok = parsed.token.trim()
          _nativeRememberedHydrated = true
          try {
            window.sessionStorage?.setItem(SESSION_TOKEN_KEY, tok)
            if (parsed.tokenName) {
              window.sessionStorage?.setItem(SESSION_TOKEN_NAME_KEY, parsed.tokenName)
            }
            if (parsed.backendUrl) {
              const cleanUrl = parsed.backendUrl.trim().replace(/\/+$/, '')
              window.sessionStorage?.setItem(SESSION_BACKEND_URL_KEY, cleanUrl)
              _defaultBaseUrl = cleanUrl
            }
          } catch {
            // ignore sessionStorage write failure
          }
          return true
        }
      }
    } catch {
      return false
    }
  }

  const remembered = readRememberedSession()
  if (remembered?.token && remembered.token.trim()) {
    return Boolean(getStoredToken())
  }
  return false
}

export class ApiError extends Error {
  status: number
  data: unknown

  constructor(message: string, status: number, data?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.data = data
  }
}

export interface ApiRequestOptions {
  method?: string
  headers?: Record<string, string>
  body?: BodyInit | null
  signal?: AbortSignal
  timeoutMs?: number
  baseUrl?: string
  token?: string | null
  skipAuth?: boolean
  skipUnauthorizedHandler?: boolean
}

type UnauthorizedHandler = () => void | Promise<void>

function defaultDevBaseUrl(): string {
  if (typeof import.meta !== 'undefined' && import.meta.env) {
    const envUrl = (import.meta.env as Record<string, string | undefined>).VITE_BACKEND_URL
    if (envUrl && envUrl.trim()) {
      return envUrl.trim().replace(/\/+$/, '')
    }
    if ((import.meta.env as Record<string, unknown>).DEV) {
      return CLOUD_BACKEND_URL || 'http://10.0.2.2:8000'
    }
  }
  return CLOUD_BACKEND_URL || 'http://127.0.0.1:8000'
}

let _defaultBaseUrl = defaultDevBaseUrl()
let _unauthorizedHandler: UnauthorizedHandler | null = null

export function getStoredToken(): string | null {
  if (typeof window === 'undefined') return null
  try {
    const val = window.sessionStorage?.getItem(SESSION_TOKEN_KEY)
    if (val && val.trim()) return val.trim()
    const remembered = readRememberedSession()
    if (remembered?.token && remembered.token.trim()) {
      const tok = remembered.token.trim()
      window.sessionStorage?.setItem(SESSION_TOKEN_KEY, tok)
      if (remembered.tokenName) {
        window.sessionStorage?.setItem(SESSION_TOKEN_NAME_KEY, remembered.tokenName)
      }
      if (remembered.backendUrl) {
        window.sessionStorage?.setItem(SESSION_BACKEND_URL_KEY, remembered.backendUrl)
        _defaultBaseUrl = remembered.backendUrl.replace(/\/+$/, '')
      }
      return tok
    }
    return null
  } catch {
    return null
  }
}

export function getStoredTokenName(): string | null {
  if (typeof window === 'undefined') return null
  try {
    const val = window.sessionStorage?.getItem(SESSION_TOKEN_NAME_KEY)
    if (val && val.trim()) return val.trim()
    const remembered = readRememberedSession()
    return remembered?.tokenName?.trim() || null
  } catch {
    return null
  }
}

export function storeSessionToken(
  token: string,
  tokenName = 'mobile',
  rememberDevice = false,
): void {
  const clean = token.trim()
  if (!clean || typeof window === 'undefined') return
  try {
    window.sessionStorage?.setItem(SESSION_TOKEN_KEY, clean)
    window.sessionStorage?.setItem(SESSION_TOKEN_NAME_KEY, tokenName)
  } catch {
    // sessionStorage restricted
  }
  try {
    if (rememberDevice && isNativeAndroid()) {
      _nativeRememberedHydrated = true
      void SecureStorage.set({
        key: REMEMBERED_SESSION_KEY,
        value: JSON.stringify({
          token: clean,
          tokenName,
          backendUrl: getStoredBackendUrl(),
        }),
      }).catch(() => {})
    } else if (rememberDevice && typeof window.localStorage?.setItem === 'function') {
      window.localStorage.setItem(
        REMEMBERED_SESSION_KEY,
        JSON.stringify({
          token: clean,
          tokenName,
          backendUrl: getStoredBackendUrl(),
        }),
      )
    } else if (
      typeof window.localStorage?.getItem === 'function' &&
      window.localStorage.getItem(REMEMBERED_SESSION_KEY) !== null
    ) {
      window.localStorage.removeItem(REMEMBERED_SESSION_KEY)
    }
    if (!rememberDevice && isNativeAndroid()) {
      _nativeRememberedHydrated = false
      void SecureStorage.remove({ key: REMEMBERED_SESSION_KEY }).catch(() => {})
    }
  } catch {
    // storage restricted
  }
}

export function clearSessionToken(): void {
  if (typeof window === 'undefined') return
  try {
    if (window.sessionStorage) {
      window.sessionStorage.removeItem(SESSION_TOKEN_KEY)
      window.sessionStorage.removeItem(SESSION_TOKEN_NAME_KEY)
      const keysToRemove: string[] = []
      for (let i = 0; i < window.sessionStorage.length; i += 1) {
        const key = window.sessionStorage.key(i)
        if (key && key.startsWith(CHAT_STATE_PREFIX)) {
          keysToRemove.push(key)
        }
      }
      for (const k of keysToRemove) {
        window.sessionStorage.removeItem(k)
      }
    }
  } catch {
    // ignore
  }
  try {
    _nativeRememberedHydrated = false
    if (isNativeAndroid()) {
      void SecureStorage.remove({ key: REMEMBERED_SESSION_KEY }).catch(() => {})
    }
    if (
      typeof window.localStorage?.getItem === 'function' &&
      window.localStorage.getItem(REMEMBERED_SESSION_KEY) !== null
    ) {
      window.localStorage.removeItem(REMEMBERED_SESSION_KEY)
    }
  } catch {
    // ignore
  }
}

export function getStoredBackendUrl(): string {
  if (typeof window !== 'undefined') {
    try {
      const val = window.sessionStorage?.getItem(SESSION_BACKEND_URL_KEY)
      if (val && val.trim()) {
        return val.trim().replace(/\/+$/, '')
      }
      const remembered = readRememberedSession()
      if (remembered?.backendUrl && remembered.backendUrl.trim()) {
        return remembered.backendUrl.trim().replace(/\/+$/, '')
      }
    } catch {
      // ignore
    }
  }
  return _defaultBaseUrl
}

export function setApiBaseUrl(url: string): void {
  const clean = url.trim().replace(/\/+$/, '')
  if (!clean || !isValidMobileBackendUrl(clean)) return
  _defaultBaseUrl = clean
  if (typeof window !== 'undefined' && window.sessionStorage) {
    try {
      window.sessionStorage.setItem(SESSION_BACKEND_URL_KEY, clean)
    } catch {
      // ignore
    }
  }
}

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  _unauthorizedHandler = handler
}

export function resolveWsUrl(baseUrl?: string): string {
  const resolved = (baseUrl || getStoredBackendUrl()).replace(/\/+$/, '')
  if (resolved.startsWith('https://')) {
    return `wss://${resolved.slice('https://'.length)}/events`
  }
  if (resolved.startsWith('http://')) {
    return `ws://${resolved.slice('http://'.length)}/events`
  }
  if (typeof window !== 'undefined' && window.location) {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const prefix = resolved.startsWith('/') ? resolved : `/${resolved}`
    return `${proto}//${window.location.host}${prefix}/events`
  }
  return 'ws://127.0.0.1:8000/events'
}

function buildHeaders(options: ApiRequestOptions, isJsonBody: boolean): Record<string, string> {
  const headers: Record<string, string> = { ...(options.headers || {}) }
  if (isJsonBody && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json'
  }
  if (!options.skipAuth && !headers.Authorization) {
    const token = options.token !== undefined ? options.token : getStoredToken()
    if (token) {
      headers.Authorization = `Bearer ${token}`
    }
  }
  return headers
}

export async function apiRequest(path: string, options: ApiRequestOptions = {}): Promise<Response> {
  const baseUrl = (options.baseUrl && options.baseUrl.trim().replace(/\/+$/, '')) || getStoredBackendUrl()
  const targetUrl = path.startsWith('http://') || path.startsWith('https://') ? path : `${baseUrl}${path}`
  let sameOrigin = !path.startsWith('http://') && !path.startsWith('https://')
  if (!sameOrigin) {
    try {
      const targetOrigin = new URL(targetUrl).origin
      const baseOrigin = baseUrl.startsWith('http') ? new URL(baseUrl).origin : (typeof window !== 'undefined' ? window.location.origin : '')
      sameOrigin = Boolean(baseOrigin && targetOrigin === baseOrigin)
    } catch {
      sameOrigin = false
    }
  }
  const isJsonBody = typeof options.body === 'string' && !options.headers?.['Content-Type']
  const headers = buildHeaders(sameOrigin ? options : { ...options, skipAuth: true }, isJsonBody)

  let timeoutId: ReturnType<typeof setTimeout> | null = null
  let timedOut = false
  let controller: AbortController | null = null
  let onAbort: (() => void) | null = null
  let signal = options.signal

  if (options.timeoutMs && options.timeoutMs > 0) {
    controller = new AbortController()
    if (options.signal) {
      if (options.signal.aborted) {
        controller.abort()
      } else {
        onAbort = () => controller?.abort()
        options.signal.addEventListener('abort', onAbort, { once: true })
      }
    }
    timeoutId = setTimeout(() => {
      timedOut = true
      controller?.abort()
    }, options.timeoutMs)
    signal = controller.signal
  }

  try {
    const response = await fetch(targetUrl, {
      method: options.method || 'GET',
      headers,
      ...(options.body !== undefined ? { body: options.body } : {}),
      ...(signal ? { signal } : {}),
    })

    if (response.status === 401 && !options.skipAuth && !options.skipUnauthorizedHandler && _unauthorizedHandler) {
      void _unauthorizedHandler()
    }

    return response
  } catch (err) {
    if (timedOut) {
      throw new Error('Connection timed out. Check the Sunday Core URL and Wi-Fi network.')
    }
    throw err
  } finally {
    if (onAbort && options.signal) {
      options.signal.removeEventListener('abort', onAbort)
    }
    if (timeoutId !== null) {
      clearTimeout(timeoutId)
    }
  }
}

async function parseErrorMessage(response: Response): Promise<{ message: string; data: unknown }> {
  const text = await response.text().catch(() => '')
  if (!text) {
    return { message: `Request failed (${response.status})`, data: null }
  }
  try {
    const parsed = JSON.parse(text) as Record<string, unknown>
    const msg =
      (typeof parsed.detail === 'string' && parsed.detail) ||
      (typeof parsed.error === 'string' && parsed.error) ||
      `Request failed (${response.status})`
    return { message: msg, data: parsed }
  } catch {
    return { message: text || `Request failed (${response.status})`, data: text }
  }
}

export async function requestJson<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const response = await apiRequest(path, options)
  if (!response.ok) {
    const { message, data } = await parseErrorMessage(response)
    throw new ApiError(message, response.status, data)
  }
  return (await response.json()) as T
}

export const apiClient = {
  setBaseUrl: setApiBaseUrl,
  setUnauthorizedHandler,
  request: apiRequest,
  stream: apiRequest,
  getJson: <T>(path: string, options?: ApiRequestOptions) =>
    requestJson<T>(path, { ...options, method: 'GET' }),
  postJson: <T>(path: string, body?: unknown, options?: ApiRequestOptions) =>
    requestJson<T>(path, {
      ...options,
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(options?.headers || {}) },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    }),
  putJson: <T>(path: string, body?: unknown, options?: ApiRequestOptions) =>
    requestJson<T>(path, {
      ...options,
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', ...(options?.headers || {}) },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    }),
  patchJson: <T>(path: string, body?: unknown, options?: ApiRequestOptions) =>
    requestJson<T>(path, {
      ...options,
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', ...(options?.headers || {}) },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    }),
  deleteJson: <T>(path: string, options?: ApiRequestOptions) =>
    requestJson<T>(path, { ...options, method: 'DELETE' }),
}
