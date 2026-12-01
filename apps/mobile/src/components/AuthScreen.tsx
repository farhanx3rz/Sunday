import React, { useEffect, useState } from 'react'
import { AlertCircle, CheckCircle2, ChevronDown, ChevronUp, KeyRound, Lock, Server, ShieldCheck } from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import type { PasswordStatusResponse, PasswordUpdateResponse } from '../api/types'
import { SundayLogo } from './SundayLogo'

export const AuthScreen: React.FC = () => {
  const { backendUrl, authError, busy, loginWithToken, loginWithPassword, clearError } =
    useSession()
  const [urlInput, setUrlInput] = useState(backendUrl)
  const [passwordInput, setPasswordInput] = useState('')
  const [tokenInput, setTokenInput] = useState('')
  const [rememberDevice, setRememberDevice] = useState(false)
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [showChangePassword, setShowChangePassword] = useState(false)
  const [currentPw, setCurrentPw] = useState('')
  const [nextPw, setNextPw] = useState('')
  const [pwBusy, setPwBusy] = useState(false)
  const [pwFeedback, setPwFeedback] = useState<string | null>(null)
  const [pwError, setPwError] = useState<string | null>(null)
  const [passwordStatus, setPasswordStatus] = useState<PasswordStatusResponse | null>(null)

  useEffect(() => {
    const cleanUrl = urlInput.trim().replace(/\/+$/, '')
    if (!cleanUrl || (!cleanUrl.startsWith('http://') && !cleanUrl.startsWith('https://') && !cleanUrl.startsWith('/'))) {
      return
    }
    let active = true
    const timer = window.setTimeout(() => {
      apiClient
        .getJson<PasswordStatusResponse>('/auth/password-status', {
          baseUrl: cleanUrl,
          skipAuth: true,
          skipUnauthorizedHandler: true,
          timeoutMs: 3000,
        })
        .then((res) => {
          if (active && typeof res.password_configured === 'boolean') {
            setPasswordStatus(res)
          }
        })
        .catch(() => {
          if (active) setPasswordStatus(null)
        })
    }, 150)
    return () => {
      active = false
      window.clearTimeout(timer)
    }
  }, [urlInput])

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (showAdvanced && tokenInput.trim() && !passwordInput.trim()) {
      await loginWithToken(urlInput, tokenInput, rememberDevice)
      return
    }
    if (passwordInput.trim()) {
      await loginWithPassword(urlInput, passwordInput, { rememberDevice })
      return
    }
    if (tokenInput.trim()) {
      await loginWithToken(urlInput, tokenInput, rememberDevice)
    }
  }

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanNew = nextPw.trim()
    if (cleanNew.length < 4) {
      setPwError('New password must be at least 4 characters long.')
      return
    }
    const cleanUrl = urlInput.trim().replace(/\/+$/, '') || backendUrl
    setPwBusy(true)
    setPwError(null)
    setPwFeedback(null)
    try {
      const res = await apiClient.postJson<PasswordUpdateResponse>(
        '/auth/change-password',
        {
          current_password: currentPw.trim(),
          new_password: cleanNew,
        },
        { baseUrl: cleanUrl, skipAuth: true, skipUnauthorizedHandler: true, timeoutMs: 6000 },
      )
      setCurrentPw('')
      setNextPw('')
      setPwFeedback(res.message || 'Sunday password changed successfully.')
      setShowChangePassword(false)
      setPasswordInput(cleanNew)
    } catch (err) {
      setPwError(err instanceof Error ? err.message : 'Failed to change password.')
    } finally {
      setPwBusy(false)
    }
  }

  return (
    <div className="min-h-full bg-background text-foreground flex flex-col items-center justify-center px-5 py-8 pt-safe pb-safe">
      <div className="w-full max-w-sm rounded-[22px] p-[1px] bg-gradient-to-b from-white/[0.16] via-white/[0.08] to-white/[0.03] shadow-[0_24px_60px_-14px_rgba(0,0,0,0.85)]">
        <div className="relative obsidian-card rounded-[21px] p-6 flex flex-col gap-5 overflow-hidden">
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-[#f5a623]/45 to-transparent"
          />
          <div className="flex flex-col items-center text-center gap-2.5">
            <div className="size-14 rounded-2xl border border-white/[0.12] bg-black/45 flex items-center justify-center shadow-[0_0_24px_rgba(245,166,35,0.14)]">
              <SundayLogo size={38} />
            </div>
            <h1 className="font-display text-xl font-medium tracking-[-0.015em] text-foreground">
              Connect to Sunday Core
            </h1>
          <p className="text-[13px] text-muted-foreground leading-relaxed">
            Unlock Sunday with your password. Your session stays scoped cleanly to this device.
          </p>
        </div>

        {authError && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/10 p-3 text-[12.5px] text-[#f5b8ba]"
          >
            <AlertCircle size={16} strokeWidth={1.5} className="shrink-0 text-[#f28b8f] mt-0.5" />
            <span>{authError}</span>
          </div>
        )}

        {pwFeedback && (
          <div className="flex items-start gap-2 rounded-lg border border-[#4cc38a]/30 bg-[#4cc38a]/12 p-3 text-[12.5px] text-[#4cc38a]">
            <CheckCircle2 size={15} strokeWidth={1.5} className="shrink-0 mt-0.5" />
            <span>{pwFeedback}</span>
          </div>
        )}

        <form onSubmit={handleSubmit} className="flex flex-col gap-3.5">
          <label className="flex flex-col gap-1.5">
            <span className="flex items-center gap-1.5 font-mono text-[11.5px] font-medium text-muted-foreground">
              <Server size={13} strokeWidth={1.5} /> Sunday Core URL
            </span>
            <input
              type="text"
              value={urlInput}
              onChange={(e) => {
                clearError()
                setUrlInput(e.target.value)
              }}
              placeholder="https://34.131.89.215.sslip.io"
              className="w-full h-11 rounded-lg border border-border bg-background px-3.5 text-[14px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
              autoCapitalize="none"
              autoCorrect="off"
            />
            <span className="block font-mono text-[10.5px] text-muted-foreground">
              Cloud Core: <code className="font-mono text-[#f5a623]">https://34.131.89.215.sslip.io</code> · Phone LAN: PC Wi-Fi IP
            </span>
          </label>

          {(() => {
            const normalizedInput = urlInput.trim().replace(/\/+$/, '')
            const quickUrls = Array.from(
              new Set([
                'https://34.131.89.215.sslip.io',
                'http://192.168.1.3:8000',
                'http://10.0.2.2:8000',
                ...(passwordStatus?.lan_urls ?? []),
              ]),
            ).slice(0, 4)
            return (
              <div className="flex flex-wrap gap-1.5">
                {quickUrls.map((presetUrl) => {
                  const isActive = normalizedInput === presetUrl
                  return (
                    <button
                      key={presetUrl}
                      type="button"
                      onClick={() => {
                        clearError()
                        setUrlInput(presetUrl)
                      }}
                      className={`px-2.5 py-1 rounded-md border font-mono text-[11px] transition-colors ${
                        isActive
                          ? 'bg-[#f5a623]/12 border-[#f5a623]/40 text-[#f5a623]'
                          : 'bg-secondary hover:bg-[#2a2a2d] border-border text-secondary-foreground'
                      }`}
                    >
                      {presetUrl}
                    </button>
                  )
                })}
              </div>
            )
          })()}

          <label className="flex flex-col gap-1.5">
            <span className="flex items-center justify-between gap-1.5 font-mono text-[11.5px] font-medium text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <ShieldCheck size={13} strokeWidth={1.5} /> Sunday Password
              </span>
              {passwordStatus && (
                <span className="text-[11px] text-[#f5a623]">
                  {passwordStatus.password_configured
                    ? passwordStatus.quick_pin_active
                      ? 'Password or PIN'
                      : 'Password active'
                    : 'First login sets password'}
                </span>
              )}
            </span>
            <input
              type="password"
              aria-label="Sunday Password"
              value={passwordInput}
              onChange={(e) => {
                clearError()
                setPasswordInput(e.target.value)
              }}
              placeholder="Enter your Sunday password"
              className="w-full h-11 rounded-xl border border-white/[0.11] bg-black/45 px-3.5 text-[14px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.3] focus:outline-none transition-colors"
              autoCapitalize="none"
              autoCorrect="off"
            />
          </label>

          <label className="flex items-center gap-2.5 text-[12.5px] text-muted-foreground select-none cursor-pointer">
            <input
              type="checkbox"
              checked={rememberDevice}
              onChange={(e) => setRememberDevice(e.target.checked)}
              className="size-4 rounded border-border bg-background accent-[#f5a623]"
            />
            <span>Remember this phone across app restarts</span>
          </label>

          <button
            type="submit"
            disabled={busy || (!passwordInput.trim() && !tokenInput.trim())}
            className="sunday-btn-primary w-full h-11 rounded-xl text-[14px] flex items-center justify-center gap-2 disabled:opacity-45"
          >
            <Lock size={15} strokeWidth={1.5} />
            <span className="kokonut-slide-text" data-label={busy ? 'Validating…' : 'Connect'}>
              <span>{busy ? 'Validating…' : 'Connect'}</span>
            </span>
          </button>
        </form>

        <div className="flex flex-col gap-2.5 pt-2 border-t border-border">
          <div className="flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => {
                setShowChangePassword((v) => !v)
                setPwError(null)
              }}
              className="text-[12px] font-mono text-secondary-foreground hover:text-foreground transition-colors"
            >
              {showChangePassword ? 'Cancel Password Change' : 'Change Password'}
            </button>

            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="inline-flex items-center gap-1 text-[11.5px] font-mono text-muted-foreground hover:text-foreground transition-colors"
            >
              Advanced (API Token)
              {showAdvanced ? <ChevronUp size={13} strokeWidth={1.5} /> : <ChevronDown size={13} strokeWidth={1.5} />}
            </button>
          </div>

          {showChangePassword && (
            <form
              onSubmit={handleChangePassword}
              className="rounded-lg border border-border bg-background p-3 flex flex-col gap-2.5"
            >
              <div className="font-mono text-[11px] font-medium text-muted-foreground">
                Change Sunday Password
              </div>
              <input
                type="password"
                aria-label="Current Password"
                value={currentPw}
                onChange={(e) => {
                  setPwError(null)
                  setCurrentPw(e.target.value)
                }}
                placeholder="Current Password"
                className="w-full h-10 rounded-lg border border-border bg-card px-3 text-[13px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
                autoCapitalize="none"
                autoCorrect="off"
              />
              <input
                type="password"
                aria-label="New Password (min 4 chars)"
                value={nextPw}
                onChange={(e) => {
                  setPwError(null)
                  setNextPw(e.target.value)
                }}
                placeholder="New Password (min 4 chars)"
                className="w-full h-10 rounded-lg border border-border bg-card px-3 text-[13px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
                autoCapitalize="none"
                autoCorrect="off"
              />
              {pwError && <div className="text-[12px] text-[#f28b8f]">{pwError}</div>}
              <button
                type="submit"
                disabled={pwBusy || nextPw.trim().length < 4}
                className="w-full h-10 rounded-lg bg-secondary hover:bg-[#2a2a2d] border border-border font-medium text-[13px] text-foreground disabled:opacity-45 transition-colors"
              >
                {pwBusy ? 'Updating…' : 'Update Password'}
              </button>
            </form>
          )}

          {showAdvanced && (
            <label className="flex flex-col gap-1.5 rounded-lg border border-border bg-background p-3">
              <span className="flex items-center gap-1.5 font-mono text-[11.5px] font-medium text-muted-foreground">
                <KeyRound size={13} strokeWidth={1.5} /> Access Token
              </span>
              <input
                type="password"
                value={tokenInput}
                onChange={(e) => {
                  clearError()
                  setTokenInput(e.target.value)
                }}
                placeholder="Paste Sunday API token"
                className="w-full h-10 rounded-lg border border-border bg-card px-3 text-[13px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
                autoCapitalize="none"
                autoCorrect="off"
              />
            </label>
          )}
        </div>
        </div>
      </div>
    </div>
  )
}
