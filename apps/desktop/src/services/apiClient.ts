/**
 * Unified HTTP API client for Sunday Desktop.
 *
 * Centralizes Bearer token retrieval (Windows Credential Manager via Tauri IPC
 * with sessionStorage fallback — never localStorage), JSON serialization,
 * base URL resolution, and 401 unauthorized session handling.
 */

import { getBackendUrl, getStoredToken } from '../credentialService'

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
  baseUrl?: string
  token?: string | null
  skipAuth?: boolean
  skipUnauthorizedHandler?: boolean
}

type UnauthorizedHandler = () => void | Promise<void>

let _defaultBaseUrl = 'http://127.0.0.1:8000'
let _unauthorizedHandler: UnauthorizedHandler | null = null

export function setApiBaseUrl(url: string): void {
  if (url && url.trim()) {
    _defaultBaseUrl = url.trim().replace(/\/+$/, '')
  }
}

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  _unauthorizedHandler = handler
}

async function resolveBaseUrl(override?: string): Promise<string> {
  if (override && override.trim()) {
    return override.trim().replace(/\/+$/, '')
  }
  if (_defaultBaseUrl) {
    return _defaultBaseUrl
  }
  const url = await getBackendUrl()
  return url.replace(/\/+$/, '')
}

async function buildHeaders(options: ApiRequestOptions, isJsonBody: boolean): Promise<Record<string, string>> {
  const headers: Record<string, string> = { ...(options.headers || {}) }
  if (isJsonBody && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json'
  }
  if (!options.skipAuth && !headers.Authorization) {
    const token = options.token !== undefined ? options.token : await getStoredToken()
    if (token) {
      headers.Authorization = `Bearer ${token}`
    }
  }
  return headers
}

export async function apiRequest(path: string, options: ApiRequestOptions = {}): Promise<Response> {
  const baseUrl = await resolveBaseUrl(options.baseUrl)
  const targetUrl = path.startsWith('http://') || path.startsWith('https://') ? path : `${baseUrl}${path}`
  let sameOrigin = true
  try {
    sameOrigin = new URL(targetUrl).origin === new URL(baseUrl).origin
  } catch {
    sameOrigin = false
  }
  const isJsonBody = typeof options.body === 'string' && !options.headers?.['Content-Type']
  const headers = await buildHeaders(sameOrigin ? options : { ...options, skipAuth: true }, isJsonBody)

  const response = await fetch(targetUrl, {
    method: options.method || 'GET',
    headers,
    ...(options.body !== undefined ? { body: options.body } : {}),
    ...(options.signal ? { signal: options.signal } : {}),
  })

  if (response.status === 401 && !options.skipAuth && !options.skipUnauthorizedHandler && _unauthorizedHandler) {
    void _unauthorizedHandler()
  }

  return response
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
