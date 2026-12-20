import React, { createContext, useCallback, useContext, useEffect, useState } from 'react'
import {
  ApiError,
  apiClient,
  clearSessionToken,
  getStoredBackendUrl,
  getStoredToken,
  getStoredTokenName,
  hydrateRememberedSession,
  isSessionRemembered,
  setApiBaseUrl,
  setUnauthorizedHandler,
  storeSessionToken,
} from './apiClient'
import { isNativeAndroid } from '../lib/nativeBridge'
import type {
  ConnectionState,
  PasswordLoginResponse,
  TokenRotateResponse,
  TokenValidationResponse,
} from './types'

export interface SessionState {
  authenticated: boolean
  hydrating: boolean
  tokenName: string | null
  expiresAt: string | null
  backendUrl: string
  connectionState: ConnectionState
  authError: string | null
  busy: boolean
}

interface SessionContextValue extends SessionState {
  loginWithToken: (backendUrl: string, token: string, rememberDevice?: boolean) => Promise<boolean>
  loginWithPassword: (
    backendUrl: string,
    passwordOrPin: string,
    options?: { deviceName?: string; rememberDevice?: boolean },
  ) => Promise<boolean>
  refreshToken: () => Promise<boolean>
  logout: () => Promise<void>
  setConnectionState: (state: ConnectionState) => void
  clearError: () => void
}

const SessionContext = createContext<SessionContextValue | null>(null)

export const SessionProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [authenticated, setAuthenticated] = useState<boolean>(() => Boolean(getStoredToken()))
  const [hydrating, setHydrating] = useState<boolean>(() => isNativeAndroid() && !getStoredToken())
  const [tokenName, setTokenName] = useState<string | null>(() => getStoredTokenName())
  const [expiresAt, setExpiresAt] = useState<string | null>(null)
  const [backendUrl, setBackendUrl] = useState<string>(() => getStoredBackendUrl())
  const [connectionState, setConnectionState] = useState<ConnectionState>(() => {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) return 'offline'
    return getStoredToken() ? 'connecting' : 'disconnected'
  })
  const [authError, setAuthError] = useState<string | null>(null)
  const [busy, setBusy] = useState<boolean>(false)

  const handleUnauthorized = useCallback(() => {
    clearSessionToken()
    setAuthenticated(false)
    setTokenName(null)
    setExpiresAt(null)
    setConnectionState('unauthorized')
    setAuthError('Session expired or token was revoked. Please sign in again.')
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(handleUnauthorized)
    return () => setUnauthorizedHandler(null)
  }, [handleUnauthorized])

  useEffect(() => {
    const onOnline = () => {
      setConnectionState((prev) => (prev === 'offline' ? (authenticated ? 'connecting' : 'disconnected') : prev))
    }
    const onOffline = () => setConnectionState('offline')
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [authenticated])

  // Hydrate remembered native Android session & verify stored token on mount
  useEffect(() => {
    let active = true
    const init = async () => {
      let existing = getStoredToken()
      if (!existing) {
        const restored = await hydrateRememberedSession()
        if (!active) return
        if (restored) {
          existing = getStoredToken()
          setBackendUrl(getStoredBackendUrl())
          setTokenName(getStoredTokenName())
          if (existing) {
            setAuthenticated(true)
            setConnectionState('connecting')
          }
        }
      }
      if (!active) return
      setHydrating(false)
      if (!existing) return

      try {
        const res = await apiClient.postJson<TokenValidationResponse>(
          '/auth/validate',
          { token: existing },
          { skipAuth: true, skipUnauthorizedHandler: true, timeoutMs: 6000 },
        )
        if (!active) return
        if (res.valid) {
          setAuthenticated(true)
          setTokenName(res.name)
          setExpiresAt(res.expires_at ?? null)
          setConnectionState('connected')
        } else {
          handleUnauthorized()
        }
      } catch (err) {
        if (!active) return
        if (err instanceof ApiError && err.status === 401) {
          handleUnauthorized()
          return
        }
        setConnectionState(
          typeof navigator !== 'undefined' && navigator.onLine === false ? 'offline' : 'disconnected',
        )
      }
    }
    void init()
    return () => {
      active = false
    }
  }, [handleUnauthorized])

  const loginWithToken = useCallback(
    async (rawUrl: string, rawToken: string, rememberDevice = false): Promise<boolean> => {
      const cleanUrl = rawUrl.trim().replace(/\/+$/, '') || getStoredBackendUrl()
      const cleanToken = rawToken.trim()
      if (!cleanToken) {
        setAuthError('Access token is required.')
        return false
      }

      setBusy(true)
      setAuthError(null)
      setConnectionState('connecting')
      try {
        const res = await apiClient.postJson<TokenValidationResponse>(
          '/auth/validate',
          { token: cleanToken },
          { baseUrl: cleanUrl, skipAuth: true, skipUnauthorizedHandler: true, timeoutMs: 6000 },
        )
        if (!res.valid) {
          setAuthError('Token validation failed.')
          setConnectionState('unauthorized')
          return false
        }
        setApiBaseUrl(cleanUrl)
        storeSessionToken(cleanToken, res.name, rememberDevice)
        setBackendUrl(cleanUrl)
        setTokenName(res.name)
        setExpiresAt(res.expires_at ?? null)
        setAuthenticated(true)
        setConnectionState('connected')
        return true
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setAuthError('Token validation failed.')
          setConnectionState('unauthorized')
          return false
        }
        const msg = err instanceof Error ? err.message : 'Unable to reach Sunday Core.'
        setAuthError(msg)
        setConnectionState('disconnected')
        return false
      } finally {
        setBusy(false)
      }
    },
    [],
  )

  const loginWithPassword = useCallback(
    async (
      rawUrl: string,
      passwordOrPin: string,
      options?: { deviceName?: string; rememberDevice?: boolean },
    ): Promise<boolean> => {
      const cleanUrl = rawUrl.trim().replace(/\/+$/, '') || getStoredBackendUrl()
      const cleanSecret = passwordOrPin.trim()
      if (!cleanSecret) {
        setAuthError('Password, 8-digit PIN, or access token is required.')
        return false
      }

      setBusy(true)
      setAuthError(null)
      setConnectionState('connecting')
      try {
        const res = await apiClient.postJson<PasswordLoginResponse>(
          '/auth/login',
          {
            password: cleanSecret,
            device_name: options?.deviceName || 'Sunday Mobile',
            create_if_unset: true,
          },
          { baseUrl: cleanUrl, skipAuth: true, skipUnauthorizedHandler: true, timeoutMs: 6000 },
        )
        if (!res.valid || !res.token) {
          setAuthError('Authentication failed.')
          setConnectionState('unauthorized')
          return false
        }
        setApiBaseUrl(cleanUrl)
        storeSessionToken(
          res.token,
          res.name || 'Sunday Mobile',
          Boolean(options?.rememberDevice),
        )
        setBackendUrl(cleanUrl)
        setTokenName(res.name || 'Sunday Mobile')
        setExpiresAt(res.expires_at ?? null)
        setAuthenticated(true)
        setConnectionState('connected')
        return true
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setAuthError('Token validation failed.')
          setConnectionState('unauthorized')
          return false
        }
        const msg = err instanceof Error ? err.message : 'Unable to reach Sunday Core.'
        setAuthError(msg)
        setConnectionState('disconnected')
        return false
      } finally {
        setBusy(false)
      }
    },
    [],
  )

  const refreshToken = useCallback(async (): Promise<boolean> => {
    const current = getStoredToken()
    if (!current) return false
    setBusy(true)
    try {
      const rotated = await apiClient.postJson<TokenRotateResponse>('/auth/rotate', {
        device_name: tokenName || 'Sunday Mobile',
      })
      if (rotated.token) {
        storeSessionToken(
          rotated.token,
          rotated.name || tokenName || 'mobile',
          isSessionRemembered(),
        )
        setTokenName(rotated.name || tokenName)
        return true
      }
      return false
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Token rotation failed.'
      setAuthError(msg)
      return false
    } finally {
      setBusy(false)
    }
  }, [tokenName])

  const logout = useCallback(async (): Promise<void> => {
    const current = getStoredToken()
    const currentName = tokenName
    setBusy(true)
    try {
      if (current) {
        await apiClient.postJson(
          '/auth/revoke',
          currentName ? { name: currentName } : {},
          { skipUnauthorizedHandler: true },
        )
      }
    } catch {
      // Clear local session regardless of network failure
    } finally {
      clearSessionToken()
      setAuthenticated(false)
      setTokenName(null)
      setExpiresAt(null)
      setAuthError(null)
      setConnectionState('disconnected')
      setBusy(false)
    }
  }, [tokenName])

  const clearError = useCallback(() => setAuthError(null), [])

  return (
    <SessionContext.Provider
      value={{
        authenticated,
        hydrating,
        tokenName,
        expiresAt,
        backendUrl,
        connectionState,
        authError,
        busy,
        loginWithToken,
        loginWithPassword,
        refreshToken,
        logout,
        setConnectionState,
        clearError,
      }}
    >
      {children}
    </SessionContext.Provider>
  )
}

export function useSession(): SessionContextValue {
  const ctx = useContext(SessionContext)
  if (!ctx) {
    throw new Error('useSession must be used inside SessionProvider')
  }
  return ctx
}
