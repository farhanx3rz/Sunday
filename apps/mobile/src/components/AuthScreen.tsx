import React, { useEffect, useState } from 'react'
import { AlertCircle, CheckCircle2, ChevronDown, ChevronUp, KeyRound, Lock, QrCode, Server, ShieldCheck } from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import type { PasswordStatusResponse, PasswordUpdateResponse } from '../api/types'
import { getPendingNativeIntent, subscribeNativeIntents } from '../lib/nativeBridge'
import { QrScannerModal } from './QrScannerModal'
import { SundayLogo } from './SundayLogo'

const MOBILE_APP_VERSION = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '1.1.0'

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
  const [showQrScanner, setShowQrScanner] = useState(false)

  useEffect(() => {
    const applyPair = (url?: string, pin?: string) => {
      if (!url) return
      setUrlInput(url)
      if (pin) {
        setPasswordInput(pin)
        void loginWithPassword(url, pin, { rememberDevice })
      }
    }
    void getPendingNativeIntent().then((pending) => {
      if (pending?.pairUrl) {
        applyPair(pending.pairUrl, pending.pairPin)
      }
    })
    return subscribeNativeIntents((ev) => {
      if (ev.pairUrl) {
        applyPair(ev.pairUrl, ev.pairPin)
      }
    })
  }, [loginWithPassword, rememberDevice])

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
    if (cleanNew.length < 8) {
      setPwError('New password must be at least 8 characters long.')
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
      <div className="w-full max-w-sm">
        <div className="relative rounded-2xl border border-border bg-card p-6 flex flex-col gap-5">
          <div className="flex flex-col items-center text-center gap-2.5">
            <div className="size-14 rounded-2xl border border-border bg-background flex items-center justify-center">
              <SundayLogo size={38} />
            </div>
            <h1 className="text-xl font-medium tracking-[-0.015em] text-foreground">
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
              placeholder="http://127.0.0.1:8000"
              className="w-full min-h-[44px] rounded-xl border border-border bg-background px-3.5 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
              autoCapitalize="none"
              autoCorrect="off"
            />
            <span className="block font-mono text-[10.5px] text-muted-foreground">
              Local Core: <code className="font-mono text-[#f5a623]">http://127.0.0.1:8000</code> · Phone LAN: PC Wi-Fi IP
            </span>
          </label>

          {(() => {
            const normalizedInput = urlInput.trim().replace(/\/+$/, '')
            const quickUrls = Array.from(
              new Set([
                'http://127.0.0.1:8000',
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
                      className={`min-h-[44px] px-3 py-1.5 rounded-xl border font-mono text-[11px] transition-colors sunday-press ${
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
                      ? 'Password or 8-digit PIN'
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
              className="w-full min-h-[44px] rounded-xl border border-border bg-background px-3.5 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.3] focus:outline-none transition-colors"
              autoCapitalize="none"
              autoCorrect="off"
            />
          </label>

          <label className="flex items-center gap-2.5 min-h-[44px] text-[12.5px] text-muted-foreground select-none cursor-pointer">
            <input
              type="checkbox"
              checked={rememberDevice}
              onChange={(e) => setRememberDevice(e.target.checked)}
              className="size-5 rounded border-border bg-background accent-[#f5a623] shrink-0"
            />
            <span>Remember this phone across app restarts</span>
          </label>

          <div className="flex gap-2">
            <button
              type="submit"
              disabled={busy || (!passwordInput.trim() && !tokenInput.trim())}
              className="sunday-btn-primary flex-1 h-11 rounded-xl text-[14px] flex items-center justify-center gap-2 disabled:opacity-45"
            >
              <Lock size={15} strokeWidth={1.5} />
              <span>{busy ? 'Validating…' : 'Connect'}</span>
            </button>
            <button
              type="button"
              onClick={() => setShowQrScanner(true)}
              aria-label="Scan QR Code"
              className="h-11 px-3.5 rounded-xl border border-border bg-secondary hover:bg-[#2a2a2d] text-[13px] font-medium text-foreground flex items-center justify-center gap-1.5 shrink-0"
            >
              <QrCode size={15} strokeWidth={1.5} />
              <span>Scan QR</span>
            </button>
          </div>
        </form>

        <div className="flex flex-col gap-2.5 pt-2 border-t border-border">
          <div className="flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => {
                setShowChangePassword((v) => !v)
                setPwError(null)
              }}
              className="min-h-[44px] px-1 text-[12px] font-mono text-secondary-foreground hover:text-foreground transition-colors text-left sunday-press"
            >
              {showChangePassword ? 'Cancel Password Change' : 'Change Password'}
            </button>

            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="min-h-[44px] px-1 inline-flex items-center gap-1 text-[11.5px] font-mono text-muted-foreground hover:text-foreground transition-colors sunday-press"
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
                className="w-full min-h-[44px] rounded-xl border border-border bg-card px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
                autoCapitalize="none"
                autoCorrect="off"
              />
              <input
                type="password"
                aria-label="New Password (min 8 chars)"
                value={nextPw}
                onChange={(e) => {
                  setPwError(null)
                  setNextPw(e.target.value)
                }}
                placeholder="New Password (min 8 chars)"
                className="w-full min-h-[44px] rounded-xl border border-border bg-card px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
                autoCapitalize="none"
                autoCorrect="off"
              />
              {pwError && <div className="text-[12px] text-[#f28b8f]">{pwError}</div>}
              <button
                type="submit"
                disabled={pwBusy || nextPw.trim().length < 8}
                className="w-full min-h-[44px] rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border font-medium text-[13px] text-foreground disabled:opacity-45 transition-colors sunday-press"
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
                className="w-full min-h-[44px] rounded-xl border border-border bg-card px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
                autoCapitalize="none"
                autoCorrect="off"
              />
            </label>
          )}
        </div>

        <div className="text-center font-mono text-[10.5px] text-muted-foreground pt-1">
          Sunday Mobile v{MOBILE_APP_VERSION}
        </div>
        </div>
      </div>

      {showQrScanner && (
        <QrScannerModal
          onClose={() => setShowQrScanner(false)}
          onPaired={({ url, pin }) => {
            setShowQrScanner(false)
            setUrlInput(url)
            setPasswordInput(pin)
            void loginWithPassword(url, pin, { rememberDevice })
          }}
        />
      )}
    </div>
  )
}
