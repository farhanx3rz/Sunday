/**
 * AuthPage — Unified Entry & Connection experience for Sunday.
 *
 * Combines the Entry introduction with the local backend connection & pairing
 * workflow while preserving all existing credential storage, Tauri IPC, pairing
 * code provisioning, and atomic token rotation contracts.
 */

import { useState, useCallback, useEffect, useId } from 'react'
import {
  Eye,
  EyeOff,
  Copy,
  Check,
  ChevronDown,
  ChevronUp,
  RefreshCw,
  AlertCircle,
  CheckCircle2,
  Loader2,
  ArrowRight,
  KeyRound,
} from 'lucide-react'
import { storeToken, getStoredToken, getUserDisplayName } from './credentialService'
import { apiClient } from './services/apiClient'
import { SundayBrandMark } from './components/Sidebar'
import { NeuralCore, type CoreState } from './components/NeuralCore'

type Tab = 'connect' | 'get-token'
type ConnectionPhase = 'idle' | 'working' | 'error' | 'success'

export interface AuthPageProps {
  backendUrl: string
  backendOnline?: boolean | null
  userName?: string
  onAuthenticated: (token: string) => void | Promise<void>
  onLocalAuthenticated?: (localToken: string | null) => void
}

function cn(...classes: (string | undefined | false | null)[]) {
  return classes.filter(Boolean).join(' ')
}

async function apiPost(backendUrl: string, path: string, body: unknown): Promise<Response> {
  return apiClient.request(path, {
    baseUrl: backendUrl,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    skipAuth: true,
    skipUnauthorizedHandler: true,
  })
}

function TokenReveal({ token, label = 'Your token' }: { token: string; label?: string }) {
  const [visible, setVisible] = useState(false)
  const [copied, setCopied] = useState(false)

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(token)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch (err) {
      console.warn('Clipboard write failed:', err)
    }
  }

  return (
    <div className="rounded-lg border border-white/[0.08] bg-white/[0.025] p-4 space-y-2.5 animate-fade-in">
      <div className="flex items-center justify-between">
        <span className="text-[12px] font-medium text-white/60">{label}</span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => setVisible((v) => !v)}
            className="sunday-icon-btn"
            aria-label={visible ? 'Hide token' : 'Show token'}
            title={visible ? 'Hide token' : 'Show token'}
          >
            {visible ? <EyeOff size={14} /> : <Eye size={14} />}
          </button>
          <button
            type="button"
            onClick={copy}
            className="sunday-icon-btn"
            aria-label="Copy token"
            title="Copy token"
          >
            {copied ? <Check size={14} className="text-gold-300" /> : <Copy size={14} />}
          </button>
        </div>
      </div>
      <div className="font-mono text-xs break-all text-white/90 select-all min-h-[2rem] leading-relaxed">
        {visible ? token : '•'.repeat(Math.min(token.length, 48))}
      </div>
      <div className="flex items-start gap-2 pt-2 border-t border-white/[0.06]">
        <AlertCircle size={12} className="text-gold-300 mt-0.5 shrink-0" />
        <p className="text-[11.5px] text-white/55 leading-snug">
          This token will not be shown again. Copy it now and store it securely.
        </p>
      </div>
    </div>
  )
}

function RotateTokenDialog({
  onConfirm,
  onCancel,
  loading,
}: {
  onConfirm: () => void
  onCancel: () => void
  loading: boolean
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-md p-4 animate-fade-in">
      <div className="neural-panel w-full max-w-sm rounded-xl border-white/[0.09] p-6 shadow-2xl animate-slide-up">
        <div className="flex items-center gap-2.5 mb-3">
          <RefreshCw size={15} className="text-gold-300" />
          <h3 className="text-[15px] font-semibold text-white">Rotate Token?</h3>
        </div>
        <p className="text-[13px] text-white/65 leading-relaxed mb-5">
          This will <strong className="text-white font-medium">immediately revoke</strong> your
          current token and generate a new one. Any session using the old token will be
          disconnected.
          <br />
          <br />
          You will need to save the new token before closing this dialog.
        </p>
        <div className="flex gap-2.5 justify-end">
          <button
            type="button"
            onClick={onCancel}
            disabled={loading}
            className="sunday-btn-secondary px-4 py-2 rounded-lg text-[13px] font-medium disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={loading}
            className="sunday-btn-primary px-4 py-2 rounded-lg text-[13px] font-medium disabled:opacity-50 flex items-center gap-2"
          >
            {loading ? <Loader2 size={13} className="animate-spin" /> : null}
            {loading ? 'Rotating…' : 'Rotate Token'}
          </button>
        </div>
      </div>
    </div>
  )
}

function ConnectForm({
  backendUrl,
  onAuthenticated,
  onLocalAuthenticated,
  onPhase,
  showAdvanced = false,
  onOpenPairing,
}: {
  backendUrl: string
  onAuthenticated: (token: string) => void | Promise<void>
  onLocalAuthenticated?: (localToken: string | null) => void
  onPhase?: (phase: ConnectionPhase, errorDetail?: string | null) => void
  showAdvanced?: boolean
  onOpenPairing?: () => void
}) {
  const [tokenInput, setTokenInput] = useState('')
  const [showToken, setShowToken] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showRotateDialog, setShowRotateDialog] = useState(false)
  const [rotating, setRotating] = useState(false)
  const [rotatedToken, setRotatedToken] = useState<string | null>(null)
  const [continuingRotated, setContinuingRotated] = useState(false)
  const [showChangePassword, setShowChangePassword] = useState(false)
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwBusy, setPwBusy] = useState(false)
  const [pwError, setPwError] = useState<string | null>(null)
  const [pwFeedback, setPwFeedback] = useState<string | null>(null)
  const inputId = useId()

  useEffect(() => {
    onPhase?.(
      loading || rotating || continuingRotated || pwBusy
        ? 'working'
        : error || pwError
        ? 'error'
        : rotatedToken || pwFeedback
        ? 'success'
        : 'idle',
      error || pwError,
    )
  }, [loading, rotating, continuingRotated, pwBusy, error, pwError, rotatedToken, pwFeedback, onPhase])

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    if (pwBusy) return
    const cleanNew = newPassword.trim()
    if (cleanNew.length < 4) {
      setPwError('New password must be at least 4 characters long.')
      return
    }
    if (cleanNew !== confirmPassword.trim()) {
      setPwError('New password and confirmation do not match.')
      return
    }
    setPwBusy(true)
    setPwError(null)
    setPwFeedback(null)
    try {
      const res = await apiPost(backendUrl, '/auth/change-password', {
        current_password: currentPassword.trim(),
        new_password: cleanNew,
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        setPwError(data.detail || `Failed to change password (${res.status}).`)
        return
      }
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setPwFeedback(data.message || 'Sunday password changed successfully.')
      setShowChangePassword(false)
      setTokenInput(cleanNew)
    } catch {
      setPwError(`Cannot reach the Sunday backend. Is it running on ${backendUrl}?`)
    } finally {
      setPwBusy(false)
    }
  }

  const handleConnect = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault()
      const token = tokenInput.trim()
      if (!token || loading) return

      setLoading(true)
      setError(null)

      let res: Response
      try {
        res = await apiPost(backendUrl, '/auth/validate', { token })
      } catch {
        setError(`Cannot reach the Sunday backend. Is it running on ${backendUrl}?`)
        setLoading(false)
        return
      }

      if (res.status === 429) {
        setError('Too many failed attempts. Please wait before retrying.')
        setLoading(false)
        return
      }

      if (res.status === 401) {
        const data = await res.json().catch(() => ({}))
        const detail = (data.detail || '').toLowerCase()
        if (detail.includes('revoked')) {
          setError('This token has been revoked. Generate a new one.')
        } else {
          setError('Invalid or expired token. Check the token and try again.')
        }
        setLoading(false)
        return
      }

      if (res.status >= 500) {
        setError(`Authentication service error (${res.status}). Please try again.`)
        setLoading(false)
        return
      }

      if (!res.ok) {
        const data = await res.json().catch(() => ({}))
        setError(data.detail || `Authentication failed (${res.status}).`)
        setLoading(false)
        return
      }

      const valData = await res.json().catch(() => ({}))
      const resolvedToken =
        typeof valData?.token === 'string' && valData.token.trim() ? valData.token.trim() : token

      let localToken: string | null = null
      const isLoopback = /^https?:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$/i.test(
        backendUrl.trim().replace(/\/+$/, ''),
      )
      if (!isLoopback) {
        try {
          const localRes = await apiPost('http://127.0.0.1:8000', '/auth/validate', { token })
          if (localRes.ok) {
            const localData = await localRes.json().catch(() => ({}))
            localToken =
              typeof localData?.token === 'string' && localData.token.trim()
                ? localData.token.trim()
                : token
          }
        } catch {
          // Local backend may be offline; cloud login still succeeds.
        }
      } else {
        localToken = resolvedToken
      }

      try {
        await storeToken(resolvedToken, 'desktop')
      } catch (storageErr) {
        console.warn('Storage notification warning:', storageErr)
      }

      try {
        onLocalAuthenticated?.(localToken)
        await onAuthenticated(resolvedToken)
      } catch (cbErr) {
        console.error('Session transition error:', cbErr)
        setError('Failed to enter Sunday dashboard. Please try again.')
      } finally {
        setLoading(false)
      }
    },
    [tokenInput, loading, backendUrl, onAuthenticated, onLocalAuthenticated],
  )

  const handleRotateConfirm = async () => {
    setRotating(true)
    setError(null)
    try {
      const activeToken = tokenInput.trim() || (await getStoredToken())
      if (!activeToken) {
        setShowRotateDialog(false)
        setError('Enter your active token in the API Token field or connect first to rotate.')
        setRotating(false)
        return
      }

      let res: Response
      try {
        res = await apiClient.request('/auth/rotate', {
          baseUrl: backendUrl,
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          token: activeToken,
          body: JSON.stringify({}),
          skipUnauthorizedHandler: true,
        })
      } catch {
        setError('Cannot reach Sunday backend for token rotation.')
        setShowRotateDialog(false)
        return
      }

      if (res.ok) {
        const data = await res.json()
        const newToken = data.token as string
        await storeToken(newToken, 'desktop')
        setRotatedToken(newToken)
        setTokenInput(newToken)
        setShowRotateDialog(false)
      } else if (res.status === 401) {
        setError('Current token is invalid or already revoked. Please use Get Token to provision a new device.')
        setShowRotateDialog(false)
      } else if (res.status === 429) {
        setError('Too many attempts. Please wait before retrying token rotation.')
        setShowRotateDialog(false)
      } else {
        const data = await res.json().catch(() => ({}))
        setError(data.detail || 'Token rotation failed. Your existing token remains valid.')
        setShowRotateDialog(false)
      }
    } catch (err) {
      console.error('Rotate error:', err)
      setError('Unexpected error during token rotation.')
      setShowRotateDialog(false)
    } finally {
      setRotating(false)
    }
  }

  const handleContinueRotated = async () => {
    if (!rotatedToken || continuingRotated) return
    setContinuingRotated(true)
    try {
      await storeToken(rotatedToken, 'desktop')
      await onAuthenticated(rotatedToken)
    } catch (err) {
      console.error('Failed to continue with rotated token:', err)
      setError('Failed to transition session with rotated token.')
    } finally {
      setContinuingRotated(false)
    }
  }

  return (
    <>
      {showRotateDialog && (
        <RotateTokenDialog
          onConfirm={handleRotateConfirm}
          onCancel={() => setShowRotateDialog(false)}
          loading={rotating}
        />
      )}

      <form onSubmit={handleConnect} className={cn('space-y-4', error && 'sunday-shake')} noValidate>
        <div>
          <label htmlFor={inputId} className="block text-[13px] font-medium text-white/75 mb-2">
            Sunday Password
          </label>
          <div className="relative">
            <div className="absolute left-3.5 top-1/2 -translate-y-1/2 text-white/35 pointer-events-none">
              <KeyRound size={14} />
            </div>
            <input
              id={inputId}
              type={showToken ? 'text' : 'password'}
              className={cn(
                'sunday-input w-full pl-10 pr-10 py-2.5 rounded-lg text-white text-sm font-mono',
                'placeholder:text-white/30 placeholder:font-sans',
                error && 'border-[#ff6b5a]/50 focus:border-[#ff6b5a]',
              )}
              placeholder="Enter your Sunday password"
              aria-label="Sunday Password"
              value={tokenInput}
              onChange={(e) => {
                setTokenInput(e.target.value)
                if (error) setError(null)
              }}
              autoFocus
              autoComplete="off"
              spellCheck={false}
              disabled={loading || rotating}
            />
            <button
              type="button"
              onClick={() => setShowToken((v) => !v)}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1 text-white/40 hover:text-white/85 transition-colors rounded-md focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-gold-300/50"
              tabIndex={-1}
              aria-label={showToken ? 'Hide password' : 'Show password'}
            >
              {showToken ? <EyeOff size={14} /> : <Eye size={14} />}
            </button>
          </div>
        </div>

        {pwFeedback && (
          <div className="flex items-start gap-2 rounded-lg border border-emerald-400/30 bg-emerald-500/[0.08] px-3.5 py-2.5 animate-fade-in">
            <CheckCircle2 size={14} className="text-emerald-300 mt-0.5 shrink-0" />
            <p className="text-[12.5px] text-emerald-200 leading-snug">{pwFeedback}</p>
          </div>
        )}

        {error && (
          <div className="flex items-start gap-2.5 rounded-lg border border-[#ff6b5a]/30 bg-[#ff6b5a]/10 px-3.5 py-2.5 animate-fade-in">
            <AlertCircle size={14} className="text-[#ff8a7a] mt-0.5 shrink-0" />
            <p className="text-[12.5px] text-[#ffb4a9] leading-snug">{error}</p>
          </div>
        )}

        <button
          type="submit"
          disabled={!tokenInput.trim() || loading || rotating}
          className={cn(
            'sunday-btn-primary w-full py-2.5 rounded-lg text-[13.5px] font-semibold',
            'disabled:opacity-40 disabled:cursor-not-allowed flex items-center justify-center gap-2',
          )}
        >
          {loading ? <Loader2 size={14} className="animate-spin" /> : null}
          {loading ? 'Connecting…' : 'Connect'}
        </button>

        <div className="flex items-center justify-between pt-0.5">
          <button
            type="button"
            onClick={() => {
              setShowChangePassword((v) => !v)
              setPwError(null)
            }}
            className="text-[12px] font-medium text-gold-200/85 hover:text-gold-200 transition-colors"
          >
            {showChangePassword ? 'Cancel Change Password' : 'Change Password'}
          </button>
        </div>

        {rotatedToken && (
          <div className="animate-slide-up space-y-3 pt-2">
            <TokenReveal token={rotatedToken} label="New token (save this now)" />
            <button
              type="button"
              onClick={handleContinueRotated}
              disabled={continuingRotated}
              className="sunday-btn-secondary w-full py-2.5 rounded-lg text-[13px] font-medium flex items-center justify-center gap-2 disabled:opacity-50"
            >
              {continuingRotated ? <Loader2 size={14} className="animate-spin" /> : <ArrowRight size={14} />}
              {continuingRotated ? 'Connecting to Sunday…' : 'Continue with new token'}
            </button>
          </div>
        )}
      </form>

      {showChangePassword && (
        <form
          onSubmit={handleChangePassword}
          className="mt-4 rounded-lg border border-white/[0.08] bg-white/[0.02] p-3.5 space-y-2.5 animate-fade-in"
          noValidate
        >
          <div className="text-[12px] font-medium text-white/80">Change Sunday Password</div>
          <input
            type="password"
            aria-label="Current Password"
            placeholder="Current Password"
            value={currentPassword}
            onChange={(e) => {
              setCurrentPassword(e.target.value)
              if (pwError) setPwError(null)
            }}
            className="sunday-input w-full px-3 py-2 rounded-lg text-white text-xs placeholder:text-white/30"
            disabled={pwBusy}
          />
          <input
            type="password"
            aria-label="New Password (min 4 chars)"
            placeholder="New Password (min 4 chars)"
            value={newPassword}
            onChange={(e) => {
              setNewPassword(e.target.value)
              if (pwError) setPwError(null)
            }}
            className="sunday-input w-full px-3 py-2 rounded-lg text-white text-xs placeholder:text-white/30"
            disabled={pwBusy}
          />
          <input
            type="password"
            aria-label="Confirm New Password"
            placeholder="Confirm New Password"
            value={confirmPassword}
            onChange={(e) => {
              setConfirmPassword(e.target.value)
              if (pwError) setPwError(null)
            }}
            className="sunday-input w-full px-3 py-2 rounded-lg text-white text-xs placeholder:text-white/30"
            disabled={pwBusy}
          />
          {pwError && <p className="text-[11.5px] text-[#ffb4a9]">{pwError}</p>}
          <button
            type="submit"
            disabled={pwBusy || newPassword.trim().length < 4}
            className="sunday-btn-secondary w-full py-2 rounded-lg text-xs font-medium disabled:opacity-45"
          >
            {pwBusy ? 'Updating…' : 'Update Password'}
          </button>
        </form>
      )}

      {showAdvanced && !rotatedToken && (
        <div className="mt-4 pt-3.5 border-t border-white/[0.06] space-y-2.5 animate-fade-in">
          <div className="grid grid-cols-2 gap-2">
            {onOpenPairing && (
              <button
                type="button"
                onClick={onOpenPairing}
                disabled={loading || rotating}
                className="sunday-btn-secondary py-2 px-2.5 rounded-lg text-[12px] font-medium disabled:opacity-40"
              >
                Device Pairing (Get Token)
              </button>
            )}
            <button
              type="button"
              onClick={() => setShowRotateDialog(true)}
              disabled={loading || rotating}
              className="sunday-btn-secondary py-2 px-2.5 rounded-lg text-[12px] font-medium flex items-center justify-center gap-1.5 disabled:opacity-40"
            >
              <RefreshCw size={12} />
              Rotate Token
            </button>
          </div>
          <p className="text-[11px] text-white/40 text-center">
            Optional fallback tools for API token provisioning or rotation.
          </p>
        </div>
      )}
    </>
  )
}

function GetTokenForm({
  backendUrl,
  userName,
  onAuthenticated,
  onPhase,
}: {
  backendUrl: string
  userName: string
  onAuthenticated: (token: string) => void | Promise<void>
  onPhase?: (phase: ConnectionPhase, errorDetail?: string | null) => void
}) {
  const [pairingCode, setPairingCode] = useState('')
  const [deviceName, setDeviceName] = useState('Sunday Desktop')
  const [setupPassword, setSetupPassword] = useState('')
  const [passwordSaved, setPasswordSaved] = useState(false)
  const [postPasswordSaving, setPostPasswordSaving] = useState(false)
  const [postPasswordError, setPostPasswordError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [continuing, setContinuing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [generatedCode, setGeneratedCode] = useState<string | null>(null)
  const [issuedToken, setIssuedToken] = useState<string | null>(null)
  const [expiresIn, setExpiresIn] = useState<number | null>(null)
  const codeId = useId()
  const deviceId = useId()
  const passwordId = useId()

  useEffect(() => {
    onPhase?.(
      loading || generating || continuing || postPasswordSaving
        ? 'working'
        : error || postPasswordError
        ? 'error'
        : issuedToken
        ? 'success'
        : 'idle',
      error || postPasswordError,
    )
  }, [loading, generating, continuing, postPasswordSaving, error, postPasswordError, issuedToken, onPhase])

  const handleGenerateCode = async () => {
    setGenerating(true)
    setError(null)
    setGeneratedCode(null)
    try {
      let res: Response
      try {
        res = await apiPost(backendUrl, '/auth/generate-pairing-code', {})
      } catch {
        setError(`Cannot reach the Sunday backend. Is it running on ${backendUrl}?`)
        return
      }

      if (res.ok) {
        const data = await res.json()
        setGeneratedCode(data.pairing_code)
        setExpiresIn(data.expires_in_seconds)
        setPairingCode(data.pairing_code)
      } else if (res.status === 403) {
        setError('Pairing codes can only be generated from the local machine.')
      } else {
        const data = await res.json().catch(() => ({}))
        setError(data.detail || 'Failed to generate pairing code. Please try again.')
      }
    } catch (err) {
      console.error('Generate pairing code error:', err)
      setError('Unexpected error generating pairing code.')
    } finally {
      setGenerating(false)
    }
  }

  const handleRedeem = async (e: React.FormEvent) => {
    e.preventDefault()
    const code = pairingCode.trim()
    const cleanPassword = setupPassword.trim()
    if (!code || loading || generating) return
    if (cleanPassword.length > 0 && cleanPassword.length < 4) {
      setError('Password must be at least 4 characters long.')
      return
    }

    setLoading(true)
    setError(null)

    try {
      let res: Response
      try {
        res = await apiPost(backendUrl, '/auth/redeem-pairing-code', {
          pairing_code: code,
          device_name: deviceName.trim() || 'Sunday Desktop',
          device_id: typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID() : `device-${Date.now()}`,
          ...(cleanPassword ? { password: cleanPassword } : {}),
        })
      } catch {
        setError(`Cannot reach the Sunday backend. Is it running on ${backendUrl}?`)
        return
      }

      if (res.ok) {
        const data = await res.json()
        const newToken = data.token as string
        await storeToken(newToken, 'desktop')
        setPasswordSaved(Boolean(cleanPassword || data.password_configured))
        setIssuedToken(newToken)
      } else if (res.status === 400) {
        const data = await res.json().catch(() => ({}))
        setError(data.detail || 'Invalid or expired pairing code.')
      } else if (res.status === 429) {
        setError('Too many failed attempts. Please wait before retrying.')
      } else if (res.status === 403) {
        setError('Pairing is only allowed from the local machine.')
      } else {
        const data = await res.json().catch(() => ({}))
        setError(data.detail || 'Failed to redeem pairing code.')
      }
    } catch (err) {
      console.error('Redeem pairing code error:', err)
      setError('Unexpected error redeeming pairing code.')
    } finally {
      setLoading(false)
    }
  }

  const handleSavePostPassword = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!issuedToken || postPasswordSaving) return
    const clean = setupPassword.trim()
    if (clean.length < 4) {
      setPostPasswordError('Password must be at least 4 characters long.')
      return
    }
    setPostPasswordSaving(true)
    setPostPasswordError(null)
    try {
      const res = await apiClient.request('/auth/password', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        token: issuedToken,
        body: JSON.stringify({ new_password: clean }),
        skipUnauthorizedHandler: true,
      })
      if (res.ok) {
        setPasswordSaved(true)
      } else {
        const data = await res.json().catch(() => ({}))
        setPostPasswordError(data.detail || 'Failed to save Sunday password.')
      }
    } catch {
      setPostPasswordError('Cannot reach Sunday backend to save password.')
    } finally {
      setPostPasswordSaving(false)
    }
  }

  const handleContinue = () => {
    if (!issuedToken || continuing) return
    setContinuing(true)
    try {
      storeToken(issuedToken, 'desktop').catch(console.warn)
      onAuthenticated(issuedToken)
    } catch (err) {
      console.error('Navigation to Sunday dashboard failed:', err)
      setError('Failed to navigate to Sunday dashboard. Please try again.')
      setContinuing(false)
    }
  }

  if (issuedToken) {
    return (
      <div className="space-y-4 animate-slide-up">
        <div className="flex items-center gap-2.5">
          <div className="w-5 h-5 rounded-full bg-gold-400/15 border border-gold-400/40 flex items-center justify-center">
            <Check size={11} className="text-gold-200" />
          </div>
          <span className="text-[13.5px] font-medium text-white">Device provisioned successfully</span>
        </div>

        <TokenReveal token={issuedToken} label="Your new API token" />

        {passwordSaved ? (
          <div className="rounded-lg border border-emerald-400/30 bg-emerald-500/[0.08] px-3.5 py-2.5 text-[12px] text-emerald-200">
            Sunday Password active — use this password on future Desktop &amp; Phone startups without re-pairing.
          </div>
        ) : (
          <form onSubmit={handleSavePostPassword} className="rounded-lg border border-white/[0.08] bg-white/[0.02] p-3.5 space-y-2.5">
            <div className="text-[12px] font-medium text-white/80">
              Set Sunday Password (skip future pairing codes)
            </div>
            <div className="flex gap-2">
              <input
                type="password"
                value={setupPassword}
                onChange={(e) => {
                  setSetupPassword(e.target.value)
                  if (postPasswordError) setPostPasswordError(null)
                }}
                placeholder="Create Sunday password (min 4 chars)"
                aria-label="Set Sunday Password"
                className="sunday-input flex-1 px-3 py-2 rounded-lg text-white text-xs placeholder:text-white/30"
              />
              <button
                type="submit"
                disabled={postPasswordSaving || setupPassword.trim().length < 4}
                className="sunday-btn-secondary px-3 py-2 rounded-lg text-xs font-medium disabled:opacity-45 shrink-0"
              >
                {postPasswordSaving ? 'Saving…' : 'Save Password'}
              </button>
            </div>
            {postPasswordError && (
              <p className="text-[11.5px] text-[#ffb4a9]">{postPasswordError}</p>
            )}
          </form>
        )}

        {error && (
          <div className="flex items-start gap-2.5 rounded-lg border border-[#ff6b5a]/30 bg-[#ff6b5a]/10 px-3.5 py-2.5 animate-fade-in">
            <AlertCircle size={14} className="text-[#ff8a7a] mt-0.5 shrink-0" />
            <p className="text-[12.5px] text-[#ffb4a9]">{error}</p>
          </div>
        )}

        <button
          type="button"
          onClick={handleContinue}
          disabled={continuing}
          className="sunday-btn-primary w-full py-2.5 rounded-lg text-[13.5px] font-semibold flex items-center justify-center gap-2 disabled:opacity-50"
        >
          {continuing ? <Loader2 size={14} className="animate-spin" /> : <ArrowRight size={14} />}
          {continuing ? 'Connecting to Sunday…' : 'Continue to Sunday'}
        </button>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <p className="text-[12.5px] text-white/55 leading-relaxed">
        Generate a <strong className="text-white/90 font-medium">one-time pairing code</strong> from
        the backend, then redeem it to receive a token for this device.
      </p>

      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-[12px] font-medium text-white/60">Step 1 — Generate code</span>
          {expiresIn ? (
            <span className="text-[11.5px] tabular-nums text-gold-200/80">Expires in {expiresIn}s</span>
          ) : null}
        </div>
        <button
          type="button"
          onClick={handleGenerateCode}
          disabled={generating || loading}
          className="sunday-btn-secondary w-full py-2 rounded-lg text-[13px] font-medium flex items-center justify-center gap-2 disabled:opacity-40"
        >
          {generating ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
          {generating ? 'Generating code…' : generatedCode ? 'Regenerate Code' : 'Generate Pairing Code'}
        </button>
        {generatedCode && (
          <div className="rounded-lg border border-gold-300/25 bg-gold-400/[0.06] px-3.5 py-2.5 animate-fade-in">
            <div className="flex items-center justify-between mb-1">
              <p className="text-[11.5px] text-white/55">Pairing code (auto-filled below):</p>
              <button
                type="button"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(generatedCode)
                  } catch {}
                }}
                className="sunday-icon-btn !w-6 !h-6"
                aria-label="Copy pairing code"
              >
                <Copy size={11} />
              </button>
            </div>
            <p className="font-mono text-sm text-gold-200 tracking-widest select-all text-center py-0.5">
              {generatedCode.match(/.{1,8}/g)?.join(' ') ?? generatedCode}
            </p>
          </div>
        )}
      </div>

      <form onSubmit={handleRedeem} className="space-y-3 pt-1" noValidate>
        <div>
          <span className="text-[12px] font-medium text-white/60">Step 2 — Redeem code</span>
        </div>
        <div>
          <label htmlFor={codeId} className="block text-[12.5px] text-white/75 mb-1.5">
            Pairing Code
          </label>
          <input
            id={codeId}
            type="text"
            value={pairingCode}
            onChange={(e) => {
              setPairingCode(e.target.value)
              if (error) setError(null)
            }}
            placeholder="Paste or enter pairing code"
            className={cn(
              'sunday-input w-full px-3.5 py-2.5 rounded-lg text-white text-sm font-mono',
              'placeholder:text-white/30 placeholder:font-sans',
              error && 'border-[#ff6b5a]/50',
            )}
            disabled={loading || generating}
            autoComplete="off"
            spellCheck={false}
          />
        </div>
        <div>
          <label htmlFor={deviceId} className="block text-[12.5px] text-white/75 mb-1.5">
            Device Name <span className="text-white/35">(optional)</span>
          </label>
          <input
            id={deviceId}
            type="text"
            value={deviceName}
            onChange={(e) => setDeviceName(e.target.value)}
            placeholder={`e.g. ${userName}'s Desktop`}
            className="sunday-input w-full px-3.5 py-2 rounded-lg text-white text-sm placeholder:text-white/30"
            disabled={loading || generating}
          />
        </div>

        <div>
          <label htmlFor={passwordId} className="block text-[12.5px] text-white/75 mb-1.5">
            Set Sunday Password{' '}
            <span className="text-white/35">(sign in with this password on future startups &amp; phone)</span>
          </label>
          <input
            id={passwordId}
            type="password"
            value={setupPassword}
            onChange={(e) => {
              setSetupPassword(e.target.value)
              if (error) setError(null)
            }}
            placeholder="Create Sunday password (min 4 chars)"
            aria-label="Set Sunday Password"
            className="sunday-input w-full px-3.5 py-2 rounded-lg text-white text-sm placeholder:text-white/30"
            disabled={loading || generating}
          />
        </div>

        {error && (
          <div className="flex items-start gap-2.5 rounded-lg border border-[#ff6b5a]/30 bg-[#ff6b5a]/10 px-3.5 py-2.5 animate-fade-in">
            <AlertCircle size={14} className="text-[#ff8a7a] mt-0.5 shrink-0" />
            <p className="text-[12.5px] text-[#ffb4a9]">{error}</p>
          </div>
        )}

        <button
          type="submit"
          disabled={!pairingCode.trim() || loading || generating}
          className="sunday-btn-primary w-full py-2.5 rounded-lg text-[13.5px] font-semibold disabled:opacity-40 disabled:cursor-not-allowed flex items-center justify-center gap-2"
        >
          {loading ? <Loader2 size={14} className="animate-spin" /> : null}
          {loading ? 'Provisioning device…' : 'Redeem & Connect'}
        </button>
      </form>
    </div>
  )
}

export function AuthPage({ backendUrl, backendOnline = null, userName, onAuthenticated, onLocalAuthenticated }: AuthPageProps) {
  const resolvedUserName = getUserDisplayName(userName)
  const [activeTab, setActiveTab] = useState<Tab>('connect')
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [phase, setPhase] = useState<ConnectionPhase>('idle')
  const [errorDetail, setErrorDetail] = useState<string | null>(null)

  const handlePhase = useCallback((next: ConnectionPhase, detail?: string | null) => {
    setPhase(next)
    setErrorDetail(detail ?? null)
  }, [])

  const isUnreachable =
    (phase === 'error' && Boolean(errorDetail?.toLowerCase().includes('cannot reach'))) ||
    (phase === 'idle' && backendOnline === false)

  const coreState: CoreState =
    phase === 'working'
      ? 'connecting'
      : phase === 'success'
      ? 'connected'
      : isUnreachable
      ? 'offline'
      : phase === 'error'
      ? 'failed'
      : 'idle'

  const statusText =
    phase === 'working'
      ? 'Connecting to backend…'
      : phase === 'success'
      ? 'Authenticated'
      : isUnreachable
      ? 'Backend unreachable'
      : phase === 'error'
      ? 'Authentication error'
      : backendOnline === true
      ? 'Loopback ready'
      : 'Awaiting connection'

  const dotClass =
    phase === 'working'
      ? 'bg-[#f5a623]'
      : phase === 'success' || backendOnline === true
      ? 'bg-[#4cc38a]'
      : phase === 'error' || isUnreachable
      ? 'bg-[#e5484d]'
      : 'bg-muted-foreground'

  return (
    <div className="neural-shell min-h-screen flex items-center px-5 py-10 sm:px-10 relative overflow-hidden">
      <div className="relative w-full max-w-[1060px] mx-auto grid grid-cols-1 lg:grid-cols-12 gap-8 lg:gap-12 items-center">
        {/* Left column: Entry / Welcome + Neural Identity */}
        <div className="lg:col-span-6 flex flex-col gap-6 sunday-rise">
          <div className="flex items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <SundayBrandMark size={28} />
              <span className="font-mono text-sm font-semibold tracking-wide text-[#f5a623]">
                SUNDAY
              </span>
            </div>
            <div className="inline-flex items-center gap-2 text-[12px] text-muted-foreground">
              <span className={`size-1.5 rounded-full transition-colors duration-200 ${dotClass}`} />
              <span>{statusText}</span>
            </div>
          </div>

          <div className="flex flex-col gap-3 sunday-rise sunday-rise-1">
            <h1 className="text-[28px] sm:text-[36px] leading-[1.12] font-medium tracking-[-0.02em] text-foreground">
              Welcome back, {resolvedUserName}.
            </h1>
            <p className="text-[16px] sm:text-[17px] font-medium tracking-[-0.01em] text-[#f5a623]">
              Your intelligence. Your control.
            </p>
            <p className="text-[14px] leading-relaxed text-[#a1a1a6] max-w-[34rem]">
              Your personal Sunday environment is standing by on this machine — ready to dispatch
              tasks, route models locally, and keep every decision under your control.
            </p>
          </div>

          <div className="relative h-[220px] sm:h-[290px] w-full rounded-2xl border border-white/[0.09] bg-black/35 overflow-hidden shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] sunday-reveal">
            <NeuralCore
              state={coreState}
              variant="ambient"
              className="w-full h-full"
              ariaLabel="Sunday neural core status visualization"
            />
          </div>

          <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-muted-foreground sunday-rise sunday-rise-2">
            <span className="obsidian-badge border-white/[0.09] bg-white/[0.04] py-1 px-2.5">
              Loopback API authentication
            </span>
            <span className="obsidian-badge border-white/[0.09] bg-white/[0.04] py-1 px-2.5">
              Local-first model routing
            </span>
            <span className="obsidian-badge border-white/[0.09] bg-white/[0.04] py-1 px-2.5">
              Offline Lock enforcement
            </span>
          </div>
        </div>

        {/* Right column: Watermelon Double-Bezel Connection Panel */}
        <div className="lg:col-span-6 xl:col-span-5 xl:col-start-8 w-full max-w-md mx-auto lg:max-w-none sunday-rise sunday-rise-1">
          <div className="rounded-[22px] p-[1px] bg-gradient-to-b from-white/[0.16] via-white/[0.08] to-white/[0.03] shadow-[0_24px_64px_-16px_rgba(0,0,0,0.85)]">
            <div className="relative rounded-[21px] bg-[#0d0e13]/95 backdrop-blur-2xl p-6 sm:p-7 overflow-hidden">
              <div
                aria-hidden="true"
                className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-[#f5a623]/45 to-transparent"
              />
              <div className="mb-5">
              <h2 className="text-[18px] font-medium tracking-[-0.015em] text-foreground">
                Connect to your Sunday backend
              </h2>
              <p className="text-[13px] text-muted-foreground mt-1 leading-relaxed">
                {activeTab === 'connect'
                  ? `Enter your Sunday password to unlock ${resolvedUserName}'s workspace.`
                  : 'Generate and redeem a one-time pairing code to provision this device.'}
              </p>
            </div>

            {activeTab === 'get-token' && (
              <div className="mb-4">
                <button
                  type="button"
                  onClick={() => {
                    setActiveTab('connect')
                    setPhase('idle')
                    setErrorDetail(null)
                  }}
                  className="text-[12.5px] font-medium text-[#f5a623] hover:text-[#f8c35c] transition-colors"
                >
                  ← Back to Password Login
                </button>
              </div>
            )}

            <div className="animate-fade-in" key={activeTab}>
              {activeTab === 'connect' ? (
                <>
                  <ConnectForm
                    backendUrl={backendUrl}
                    onAuthenticated={onAuthenticated}
                    onLocalAuthenticated={onLocalAuthenticated}
                    onPhase={handlePhase}
                    showAdvanced={showAdvanced}
                    onOpenPairing={() => {
                      setActiveTab('get-token')
                      setPhase('idle')
                      setErrorDetail(null)
                    }}
                  />
                  <div className="mt-4 pt-3 border-t border-border flex justify-center">
                    <button
                      type="button"
                      onClick={() => setShowAdvanced((v) => !v)}
                      className="inline-flex items-center gap-1.5 text-[12px] text-muted-foreground hover:text-foreground transition-colors"
                    >
                      <span>Advanced (API Token / Device Pairing)</span>
                      {showAdvanced ? <ChevronUp size={14} strokeWidth={1.5} /> : <ChevronDown size={14} strokeWidth={1.5} />}
                    </button>
                  </div>
                </>
              ) : (
                <GetTokenForm
                  backendUrl={backendUrl}
                  userName={resolvedUserName}
                  onAuthenticated={onAuthenticated}
                  onPhase={handlePhase}
                />
              )}
            </div>
            </div>
          </div>

          <p className="text-center text-[12px] text-muted-foreground mt-4 font-mono tabular-nums">
            Sunday v0.1.0 · Personal Core · Backend: {backendUrl}
          </p>
        </div>
      </div>
    </div>
  )
}

export default AuthPage
