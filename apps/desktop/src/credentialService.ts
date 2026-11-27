/**
 * Credential Service — Unified credential and connection manager for Sunday Desktop.
 *
 * Provides safe storage abstraction:
 * - Desktop Tauri mode: Uses Windows Credential Manager via Tauri IPC.
 * - Browser / Dev mode: Uses sessionStorage (tab-scoped, no plaintext tokens in localStorage).
 * - Automatic graceful fallback when Tauri IPC is unavailable.
 */

import { invoke, isTauri } from '@tauri-apps/api/core'

const SESSION_TOKEN_KEY = 'sunday_session_token'
const SESSION_TOKEN_NAME_KEY = 'sunday_token_name'
const DEFAULT_BACKEND_URL = 'http://127.0.0.1:8000'

export function isTauriEnvironment(): boolean {
  try {
    if (typeof isTauri === 'function' && isTauri()) {
      return true
    }
    if (typeof window !== 'undefined' && Boolean((window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__)) {
      return true
    }
  } catch {
    return false
  }
  return false
}

/**
 * Retrieve the active stored token.
 * Checks Windows Credential Manager (Tauri) first, falls back to sessionStorage.
 */
export async function getStoredToken(): Promise<string | null> {
  try {
    const token = await invoke<string | null>('get_stored_token')
    if (token && typeof token === 'string' && token.trim()) {
      return token.trim()
    }
  } catch (err) {
    // Expected in browser dev mode where Tauri IPC is unavailable
  }

  // Browser / Dev fallback: sessionStorage only
  if (typeof window !== 'undefined' && window.sessionStorage) {
    try {
      const sessionToken = window.sessionStorage.getItem(SESSION_TOKEN_KEY)
      if (sessionToken && sessionToken.trim()) {
        return sessionToken.trim()
      }
    } catch {
      // sessionStorage restricted / unavailable
    }
  }

  return null
}

/**
 * Persist an API token.
 * Stores in Windows Credential Manager (via Tauri) and mirrors in sessionStorage.
 */
export async function storeToken(token: string, tokenName: string = 'desktop'): Promise<void> {
  const cleanToken = token.trim()
  if (!cleanToken) return

  // Always keep session storage up to date in browser environment
  if (typeof window !== 'undefined' && window.sessionStorage) {
    try {
      window.sessionStorage.setItem(SESSION_TOKEN_KEY, cleanToken)
      window.sessionStorage.setItem(SESSION_TOKEN_NAME_KEY, tokenName)
    } catch {
      // ignore
    }
  }

  try {
    await invoke('store_token', {
      token: cleanToken,
      tokenName,
    })
  } catch (err) {
    console.warn('Tauri store_token warning (safe fallback):', err)
  }
}

/**
 * Clear stored credentials on logout or revocation.
 */
export async function clearToken(): Promise<void> {
  if (typeof window !== 'undefined' && window.sessionStorage) {
    try {
      window.sessionStorage.removeItem(SESSION_TOKEN_KEY)
      window.sessionStorage.removeItem(SESSION_TOKEN_NAME_KEY)
    } catch {
      // ignore
    }
  }

  try {
    await invoke('clear_token')
  } catch (err) {
    console.warn('Tauri clear_token warning:', err)
  }
}

/**
 * Retrieve the backend URL from Tauri config or defaults.
 */
export async function getBackendUrl(): Promise<string> {
  try {
    const url = await invoke<string>('get_backend_url')
    if (url && typeof url === 'string' && url.trim()) {
      return url.trim()
    }
  } catch {
    // fallback below
  }

  if (typeof import.meta !== 'undefined' && import.meta.env && import.meta.env.VITE_BACKEND_URL) {
    return (import.meta.env.VITE_BACKEND_URL as string).trim()
  }

  return DEFAULT_BACKEND_URL
}

const DEFAULT_USER_NAME = 'User'

/** Return true when a stored/validated token label represents a system or device identifier rather than a person's name. */
export function isSystemTokenName(name?: string | null): boolean {
  if (!name) return true
  const normalized = name.trim().toLowerCase()
  return (
    !normalized ||
    normalized === 'desktop' ||
    normalized === 'initial' ||
    normalized === 'default' ||
    normalized === 'sunday desktop' ||
    normalized.startsWith('device:') ||
    normalized.startsWith('device-') ||
    normalized.startsWith('desktop_')
  )
}

/** Resolve the user's display name from token metadata, session storage, environment configuration, or default. */
export function getUserDisplayName(tokenName?: string | null): string {
  if (tokenName && !isSystemTokenName(tokenName)) {
    return tokenName.trim()
  }

  if (typeof window !== 'undefined' && window.localStorage) {
    try {
      const savedName = window.localStorage.getItem('sunday_user_name')
      if (savedName && savedName.trim()) {
        return savedName.trim()
      }
    } catch {
      // ignore
    }
  }

  if (typeof window !== 'undefined' && window.sessionStorage) {
    try {
      const stored = window.sessionStorage.getItem(SESSION_TOKEN_NAME_KEY)
      if (stored && !isSystemTokenName(stored)) {
        return stored.trim()
      }
    } catch {
      // sessionStorage restricted / unavailable
    }
  }

  if (typeof import.meta !== 'undefined' && import.meta.env) {
    const env = import.meta.env as Record<string, string | undefined>
    const envName = env.VITE_SUNDAY_USER_NAME || env.VITE_USER_NAME
    if (envName && envName.trim()) {
      return envName.trim()
    }
  }

  return DEFAULT_USER_NAME
}
