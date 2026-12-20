/**
 * AuthPage — Unified Entry & Connection experience for Sunday.
 *
 * Preserves all existing credential storage, Tauri IPC, pairing code provisioning,
 * password change, and atomic token rotation contracts.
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
import { storeToken, getStoredToken, getUserDisplayName, isTauriEnvironment } from './credentialService'

const DESKTOP_APP_VERSION = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '1.1.0'
import { apiClient } from './services/apiClient'
import { cn } from './lib/utils'
import { SundayBrandMark } from './components/Sidebar'
import { NeuralCore, type CoreState } from './components/NeuralCore'
import { Alert } from './components/ui/alert'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from './components/ui/alert-dialog'
import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './components/ui/card'
import { Field, FieldGroup, FieldLabel } from './components/ui/field'
import { Input } from './components/ui/input'

type Tab = 'connect' | 'get-token'
type ConnectionPhase = 'idle' | 'working' | 'error' | 'success'

export interface AuthPageProps {
  backendUrl: string
  backendOnline?: boolean | null
  userName?: string
  onAuthenticated: (token: string) => void | Promise<void>
  onLocalAuthenticated?: (localToken: string | null) => void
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
    <div className="rounded-lg border border-border bg-sidebar p-4 flex flex-col gap-2.5 animate-fade-in">
      <div className="flex items-center justify-between">
        <span className="text-[12.5px] font-medium text-secondary-foreground">{label}</span>
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => setVisible((v) => !v)}
            aria-label={visible ? 'Hide token' : 'Show token'}
            title={visible ? 'Hide token' : 'Show token'}
          >
            {visible ? <EyeOff size={15} strokeWidth={1.5} /> : <Eye size={15} strokeWidth={1.5} />}
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={copy}
            aria-label="Copy token"
            title="Copy token"
          >
            {copied ? (
              <Check size={15} strokeWidth={1.5} className="text-positive" />
            ) : (
              <Copy size={15} strokeWidth={1.5} />
            )}
          </Button>
        </div>
      </div>
      <div className="font-mono text-[12.5px] break-all text-foreground select-all min-h-[2rem] leading-relaxed">
        {visible ? token : '•'.repeat(Math.min(token.length, 48))}
      </div>
      <div className="flex items-start gap-2 pt-2 border-t border-border">
        <AlertCircle size={14} strokeWidth={1.5} className="text-accent mt-0.5 shrink-0" />
        <p className="text-[12px] text-muted-foreground leading-snug">
          This token will not be shown again. Copy it now and store it securely.
        </p>
      </div>
    </div>
  )
}

function RotateTokenDialog({
  open,
  onConfirm,
  onCancel,
  loading,
}: {
  open: boolean
  onConfirm: () => void
  onCancel: () => void
  loading: boolean
}) {
  return (
    <AlertDialog open={open} onOpenChange={(next) => (!next && !loading ? onCancel() : undefined)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle className="flex items-center gap-2">
            <RefreshCw size={16} strokeWidth={1.5} className="text-accent" />
            <span>Rotate Token?</span>
          </AlertDialogTitle>
          <AlertDialogDescription>
            This will immediately revoke your current token and generate a new one. Any session
            using the old token will be disconnected. Save the new token before closing.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <Button variant="secondary" onClick={onCancel} disabled={loading}>
            Cancel
          </Button>
          <Button variant="default" onClick={onConfirm} disabled={loading}>
            {loading && <Loader2 size={14} strokeWidth={1.5} className="animate-spin" />}
            {loading ? 'Rotating…' : 'Rotate Token'}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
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
        setError(
          'Current token is invalid or already revoked. Please use Get Token to provision a new device.',
        )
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
      <RotateTokenDialog
        open={showRotateDialog}
        onConfirm={handleRotateConfirm}
        onCancel={() => setShowRotateDialog(false)}
        loading={rotating}
      />

      <form
        onSubmit={handleConnect}
        className={cn('flex flex-col gap-4', error && 'sunday-shake')}
        noValidate
      >
        <FieldGroup>
          <Field>
            <FieldLabel htmlFor={inputId}>Sunday Password</FieldLabel>
            <div className="relative">
              <div className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none">
                <KeyRound size={15} strokeWidth={1.5} />
              </div>
              <Input
                id={inputId}
                type={showToken ? 'text' : 'password'}
                className="pl-9 pr-10 font-mono"
                placeholder="Enter your Sunday password"
                aria-label="Sunday Password"
                aria-invalid={Boolean(error)}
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
                className="sunday-icon-btn absolute right-1 top-1/2 -translate-y-1/2"
                tabIndex={-1}
                aria-label={showToken ? 'Hide password' : 'Show password'}
              >
                {showToken ? (
                  <EyeOff size={15} strokeWidth={1.5} />
                ) : (
                  <Eye size={15} strokeWidth={1.5} />
                )}
              </button>
            </div>
          </Field>
        </FieldGroup>

        {pwFeedback && (
          <Alert variant="positive" className="animate-fade-in">
            <CheckCircle2 size={16} strokeWidth={1.5} className="text-positive shrink-0 mt-0.5" />
            <span>{pwFeedback}</span>
          </Alert>
        )}

        {error && (
          <Alert variant="destructive" className="animate-fade-in">
            <AlertCircle size={16} strokeWidth={1.5} className="shrink-0 mt-0.5" />
            <span>{error}</span>
          </Alert>
        )}

        <Button
          type="submit"
          disabled={!tokenInput.trim() || loading || rotating}
          className="w-full"
        >
          {loading && <Loader2 size={15} strokeWidth={1.5} className="animate-spin" />}
          {loading ? 'Connecting…' : 'Connect'}
        </Button>

        <div className="flex items-center justify-between">
          <button
            type="button"
            onClick={() => {
              setShowChangePassword((v) => !v)
              setPwError(null)
            }}
            className="text-[12.5px] font-medium text-accent hover:text-[#f8c35c] transition-colors cursor-pointer"
          >
            {showChangePassword ? 'Cancel Change Password' : 'Change Password'}
          </button>
        </div>

        {rotatedToken && (
          <div className="animate-slide-up flex flex-col gap-3 pt-1">
            <TokenReveal token={rotatedToken} label="New token (save this now)" />
            <Button
              variant="secondary"
              onClick={handleContinueRotated}
              disabled={continuingRotated}
              className="w-full"
            >
              {continuingRotated ? (
                <Loader2 size={15} strokeWidth={1.5} className="animate-spin" />
              ) : (
                <ArrowRight size={15} strokeWidth={1.5} />
              )}
              {continuingRotated ? 'Connecting to Sunday…' : 'Continue with new token'}
            </Button>
          </div>
        )}
      </form>

      {showChangePassword && (
        <form
          onSubmit={handleChangePassword}
          className="mt-4 rounded-lg border border-border bg-sidebar p-3.5 flex flex-col gap-2.5 animate-fade-in"
          noValidate
        >
          <div className="text-[12.5px] font-medium text-foreground">Change Sunday Password</div>
          <Input
            type="password"
            aria-label="Current Password"
            placeholder="Current Password"
            value={currentPassword}
            onChange={(e) => {
              setCurrentPassword(e.target.value)
              if (pwError) setPwError(null)
            }}
            disabled={pwBusy}
          />
          <Input
            type="password"
            aria-label="New Password (min 4 chars)"
            placeholder="New Password (min 4 chars)"
            value={newPassword}
            onChange={(e) => {
              setNewPassword(e.target.value)
              if (pwError) setPwError(null)
            }}
            disabled={pwBusy}
          />
          <Input
            type="password"
            aria-label="Confirm New Password"
            placeholder="Confirm New Password"
            value={confirmPassword}
            onChange={(e) => {
              setConfirmPassword(e.target.value)
              if (pwError) setPwError(null)
            }}
            disabled={pwBusy}
          />
          {pwError && (
            <p role="alert" className="text-[12px] text-[#f28b8f]">
              {pwError}
            </p>
          )}
          <Button
            type="submit"
            variant="secondary"
            size="sm"
            disabled={pwBusy || newPassword.trim().length < 4}
            className="w-full"
          >
            {pwBusy ? 'Updating…' : 'Update Password'}
          </Button>
        </form>
      )}

      {showAdvanced && !rotatedToken && (
        <div className="mt-4 pt-3.5 border-t border-border flex flex-col gap-2.5 animate-fade-in">
          <div className="grid grid-cols-2 gap-2">
            {onOpenPairing && (
              <Button
                variant="secondary"
                size="sm"
                onClick={onOpenPairing}
                disabled={loading || rotating}
              >
                Device Pairing (Get Token)
              </Button>
            )}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setShowRotateDialog(true)}
              disabled={loading || rotating}
            >
              <RefreshCw size={14} strokeWidth={1.5} />
              Rotate Token
            </Button>
          </div>
          <p className="text-[12px] text-muted-foreground text-center">
            Optional tools for API token provisioning or rotation.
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
  const [copiedCode, setCopiedCode] = useState(false)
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
      if (isTauriEnvironment()) {
        try {
          const { invoke } = await import('@tauri-apps/api/core')
          const data = await invoke<{ pairing_code?: string; expires_in_seconds?: number }>('generate_pairing_code_ipc')
          if (data?.pairing_code) {
            setGeneratedCode(data.pairing_code)
            setExpiresIn(data.expires_in_seconds ?? 300)
            setPairingCode(data.pairing_code)
            return
          }
        } catch {
          // fall through to HTTP check
        }
      }
      let res: Response
      try {
        res = await apiPost(backendUrl, '/auth/generate-pairing-code', {})
      } catch {
        setError(`Cannot reach the Sunday backend. Is it running on ${backendUrl}?`)
        return
      }

      if (res.ok) {
        const data = await res.json()
        if (data.pairing_code) {
          setGeneratedCode(data.pairing_code)
          setExpiresIn(data.expires_in_seconds)
          setPairingCode(data.pairing_code)
        } else {
          setExpiresIn(data.expires_in_seconds)
          setError('Pairing code printed to Sunday server console. Paste it below.')
        }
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
    if (cleanPassword.length > 0 && cleanPassword.length < 8) {
      setError('Password must be at least 8 characters long.')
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
          device_id:
            typeof crypto !== 'undefined' && crypto.randomUUID
              ? crypto.randomUUID()
              : `device-${Date.now()}`,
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
      <div className="flex flex-col gap-4 animate-slide-up">
        <div className="flex items-center gap-2">
          <CheckCircle2 size={16} strokeWidth={1.5} className="text-positive" />
          <span className="text-[13.5px] font-medium text-foreground">
            Device provisioned successfully
          </span>
        </div>

        <TokenReveal token={issuedToken} label="Your new API token" />

        {passwordSaved ? (
          <Alert variant="positive">
            Sunday Password active — use this password on future Desktop &amp; Phone startups without
            re-pairing.
          </Alert>
        ) : (
          <form
            onSubmit={handleSavePostPassword}
            className="rounded-lg border border-border bg-sidebar p-3.5 flex flex-col gap-2.5"
          >
            <div className="text-[12.5px] font-medium text-foreground">
              Set Sunday Password (skip future pairing codes)
            </div>
            <div className="flex gap-2">
              <Input
                type="password"
                value={setupPassword}
                onChange={(e) => {
                  setSetupPassword(e.target.value)
                  if (postPasswordError) setPostPasswordError(null)
                }}
                placeholder="Create Sunday password (min 4 chars)"
                aria-label="Set Sunday Password"
                className="flex-1"
              />
              <Button
                type="submit"
                variant="secondary"
                disabled={postPasswordSaving || setupPassword.trim().length < 4}
                className="shrink-0"
              >
                {postPasswordSaving ? 'Saving…' : 'Save Password'}
              </Button>
            </div>
            {postPasswordError && (
              <p role="alert" className="text-[12px] text-[#f28b8f]">
                {postPasswordError}
              </p>
            )}
          </form>
        )}

        {error && (
          <Alert variant="destructive">
            <AlertCircle size={16} strokeWidth={1.5} className="shrink-0 mt-0.5" />
            <span>{error}</span>
          </Alert>
        )}

        <Button onClick={handleContinue} disabled={continuing} className="w-full">
          {continuing ? (
            <Loader2 size={15} strokeWidth={1.5} className="animate-spin" />
          ) : (
            <ArrowRight size={15} strokeWidth={1.5} />
          )}
          {continuing ? 'Connecting to Sunday…' : 'Continue to Sunday'}
        </Button>
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-[13px] text-muted-foreground leading-relaxed">
        Generate a one-time pairing code from the backend, then redeem it to issue a token for this
        device.
      </p>

      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <span className="text-[12.5px] font-medium text-secondary-foreground">
            Step 1 — Generate code
          </span>
          {expiresIn ? (
            <span className="text-[12px] font-mono tabular-nums text-accent">
              Expires in {expiresIn}s
            </span>
          ) : null}
        </div>
        <Button
          variant="secondary"
          onClick={handleGenerateCode}
          disabled={generating || loading}
          className="w-full"
        >
          {generating ? (
            <Loader2 size={15} strokeWidth={1.5} className="animate-spin" />
          ) : (
            <RefreshCw size={15} strokeWidth={1.5} />
          )}
          {generating
            ? 'Generating code…'
            : generatedCode
              ? 'Regenerate Code'
              : 'Generate Pairing Code'}
        </Button>
        {generatedCode && (
          <div className="rounded-lg border border-accent/30 bg-accent/[0.06] px-3.5 py-2.5 animate-fade-in">
            <div className="flex items-center justify-between mb-1">
              <p className="text-[12px] text-muted-foreground">Pairing code (auto-filled below)</p>
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(generatedCode)
                    setCopiedCode(true)
                    setTimeout(() => setCopiedCode(false), 1800)
                  } catch {}
                }}
                aria-label="Copy pairing code"
              >
                {copiedCode ? (
                  <Check size={14} strokeWidth={1.5} className="text-positive" />
                ) : (
                  <Copy size={14} strokeWidth={1.5} />
                )}
              </Button>
            </div>
            <p className="font-mono text-sm text-accent tracking-widest select-all text-center py-0.5 tabular-nums">
              {generatedCode.match(/.{1,8}/g)?.join(' ') ?? generatedCode}
            </p>
          </div>
        )}
      </div>

      <form onSubmit={handleRedeem} className="flex flex-col gap-3 pt-1" noValidate>
        <div className="text-[12.5px] font-medium text-secondary-foreground">
          Step 2 — Redeem code
        </div>
        <Field>
          <FieldLabel htmlFor={codeId}>Pairing Code</FieldLabel>
          <Input
            id={codeId}
            type="text"
            value={pairingCode}
            onChange={(e) => {
              setPairingCode(e.target.value)
              if (error) setError(null)
            }}
            placeholder="Paste or enter pairing code"
            className="font-mono"
            aria-invalid={Boolean(error)}
            disabled={loading || generating}
            autoComplete="off"
            spellCheck={false}
          />
        </Field>
        <Field>
          <FieldLabel htmlFor={deviceId}>
            Device Name <span className="text-muted-foreground font-normal">(optional)</span>
          </FieldLabel>
          <Input
            id={deviceId}
            type="text"
            value={deviceName}
            onChange={(e) => setDeviceName(e.target.value)}
            placeholder={`e.g. ${userName}'s Desktop`}
            disabled={loading || generating}
          />
        </Field>
        <Field>
          <FieldLabel htmlFor={passwordId}>
            Set Sunday Password{' '}
            <span className="text-muted-foreground font-normal">(optional for future sign-ins)</span>
          </FieldLabel>
          <Input
            id={passwordId}
            type="password"
            value={setupPassword}
            onChange={(e) => {
              setSetupPassword(e.target.value)
              if (error) setError(null)
            }}
            placeholder="Create Sunday password (min 4 chars)"
            aria-label="Set Sunday Password"
            disabled={loading || generating}
          />
        </Field>

        {error && (
          <Alert variant="destructive" className="animate-fade-in">
            <AlertCircle size={16} strokeWidth={1.5} className="shrink-0 mt-0.5" />
            <span>{error}</span>
          </Alert>
        )}

        <Button
          type="submit"
          disabled={!pairingCode.trim() || loading || generating}
          className="w-full"
        >
          {loading && <Loader2 size={15} strokeWidth={1.5} className="animate-spin" />}
          {loading ? 'Provisioning device…' : 'Redeem & Connect'}
        </Button>
      </form>
    </div>
  )
}

export function AuthPage({
  backendUrl,
  backendOnline = null,
  userName,
  onAuthenticated,
  onLocalAuthenticated,
}: AuthPageProps) {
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
      ? 'bg-accent'
      : phase === 'success' || backendOnline === true
        ? 'bg-positive'
        : phase === 'error' || isUnreachable
          ? 'bg-destructive'
          : 'bg-muted-foreground'

  return (
    <div className="bg-background min-h-screen flex items-center px-5 py-10 sm:px-10">
      <div className="w-full max-w-[1040px] mx-auto grid grid-cols-1 lg:grid-cols-12 gap-8 lg:gap-12 items-center">
        {/* Left column: Identity & Core status */}
        <div className="lg:col-span-6 flex flex-col gap-6">
          <div className="flex items-center justify-between gap-4">
            <div className="flex items-center gap-2.5">
              <SundayBrandMark size={26} />
              <span className="text-[15px] font-medium text-foreground">Sunday</span>
            </div>
            <div className="inline-flex items-center gap-2 text-[12px] text-muted-foreground">
              <span className={cn('size-1.5 rounded-full transition-colors duration-200', dotClass)} />
              <span>{statusText}</span>
            </div>
          </div>

          <div className="flex flex-col gap-2">
            <h1 className="text-[28px] sm:text-[32px] leading-[1.15] font-medium tracking-[-0.02em] text-foreground">
              Sign in to Sunday
            </h1>
            <p className="text-[14px] leading-relaxed text-secondary-foreground max-w-[34rem]">
              Local-first workspace for {resolvedUserName}. Dispatch tasks, route models, and
              manage permissions on this machine.
            </p>
          </div>

          <div className="h-[220px] sm:h-[280px] w-full rounded-xl border border-border bg-card overflow-hidden">
            <NeuralCore
              state={coreState}
              variant="ambient"
              className="w-full h-full"
              ariaLabel="Sunday neural core status visualization"
            />
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline">Loopback API auth</Badge>
            <Badge variant="outline">Local-first routing</Badge>
            <Badge variant="outline">Offline Lock</Badge>
          </div>
        </div>

        {/* Right column: Connection card */}
        <div className="lg:col-span-6 xl:col-span-5 xl:col-start-8 w-full max-w-md mx-auto lg:max-w-none">
          <Card className="rounded-2xl">
            <CardHeader>
              <CardTitle className="text-[18px]">Connect to your Sunday backend</CardTitle>
              <CardDescription>
                {activeTab === 'connect'
                  ? `Enter your Sunday password to unlock ${resolvedUserName}'s workspace.`
                  : 'Generate and redeem a one-time pairing code to provision this device.'}
              </CardDescription>
            </CardHeader>
            <CardContent className="flex flex-col gap-4">
              {activeTab === 'get-token' && (
                <div>
                  <button
                    type="button"
                    onClick={() => {
                      setActiveTab('connect')
                      setPhase('idle')
                      setErrorDetail(null)
                    }}
                    className="text-[12.5px] font-medium text-accent hover:text-[#f8c35c] transition-colors cursor-pointer"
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
                        className="inline-flex items-center gap-1.5 text-[12px] text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                      >
                        <span>Advanced (API Token / Device Pairing)</span>
                        {showAdvanced ? (
                          <ChevronUp size={14} strokeWidth={1.5} />
                        ) : (
                          <ChevronDown size={14} strokeWidth={1.5} />
                        )}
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
            </CardContent>
          </Card>

          <p className="text-center text-[12px] text-muted-foreground mt-4 font-mono tabular-nums">
            Sunday v{DESKTOP_APP_VERSION} · {backendUrl}
          </p>
        </div>
      </div>
    </div>
  )
}

export default AuthPage
