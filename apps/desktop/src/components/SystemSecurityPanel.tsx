import React, { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  Copy,
  KeyRound,
  Lock,
  LockOpen,
  LogOut,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { buildPairingUri, QrCodeSvg } from '../lib/qrCode'
import { cn } from '../lib/utils'
import { apiClient } from '../services/apiClient'
import type {
  AutonomyMode,
  CapabilitySummary,
  DeviceCapabilityStatus,
  Mode,
  OfflineLock,
  OfflineLockSecurityStatus,
  PairedDevice,
  PairingChallengeResponse,
  ProviderConfigStatus,
  RotatedDeviceCredential,
  SystemStatus,
} from '../types'
import { ChannelsGatewayPanel } from './ChannelsGatewayPanel'
import { IntelligenceInspector } from './IntelligenceInspector'
import { PerformancePanel } from './PerformancePanel'
import { TrustLedgerPanel } from './TrustLedgerPanel'
import { Alert } from './ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from './ui/alert-dialog'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Empty } from './ui/empty'
import { Input } from './ui/input'
import { Switch } from './ui/switch'

interface SystemSecurityPanelProps {
  authenticated: boolean
  connected: boolean
  backendUrl: string
  intelligenceMode?: 'local' | 'online'
  providerConfig?: ProviderConfigStatus | null
  status: SystemStatus | null
  modes: { mode: Mode; offline_lock: OfflineLock; autonomy_mode?: AutonomyMode } | null
  securityStatus: OfflineLockSecurityStatus | null
  pairedDevices?: PairedDevice[]
  systemCapabilities?: DeviceCapabilityStatus[]
  capabilitySummary?: CapabilitySummary | null
  refreshingSecurity?: boolean
  lastDevicesRefreshedAt?: string | null
  devicesError?: string | null
  activePairingChallenge?: PairingChallengeResponse | null
  rotatedCredential?: RotatedDeviceCredential | null
  onModeChange: (mode: Mode) => void
  onAutonomyModeChange?: (autonomyMode: AutonomyMode) => void
  onOpenProviderModal?: () => void
  onRequestLock: () => void
  onRequestUnlock: () => void
  onRefreshSecurity: () => void
  alwaysOn?: boolean
  alwaysOnBusy?: boolean
  onToggleAlwaysOn?: (enabled: boolean) => void
  holdToTalk?: boolean
  holdToTalkBusy?: boolean
  onToggleHoldToTalk?: (enabled: boolean) => void
  onCreatePairingChallenge?: () => void
  onRevokeDevice?: (deviceId: string) => void
  onRotateDeviceCredential?: (deviceId: string) => void
  onLogout: () => void
}

const DESKTOP_APP_VERSION = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '1.1.0'

export const SystemSecurityPanel: React.FC<SystemSecurityPanelProps> = ({
  authenticated,
  connected,
  backendUrl,
  intelligenceMode = 'local',
  providerConfig = null,
  status,
  modes,
  securityStatus,
  pairedDevices = [],
  systemCapabilities = [],
  capabilitySummary = null,
  refreshingSecurity = false,
  lastDevicesRefreshedAt = null,
  devicesError = null,
  activePairingChallenge = null,
  rotatedCredential = null,
  onModeChange,
  onAutonomyModeChange,
  onOpenProviderModal,
  onRequestLock,
  onRequestUnlock,
  onRefreshSecurity,
  alwaysOn = true,
  alwaysOnBusy = false,
  onToggleAlwaysOn,
  holdToTalk = false,
  holdToTalkBusy = false,
  onToggleHoldToTalk,
  onCreatePairingChallenge,
  onRevokeDevice,
  onRotateDeviceCredential,
  onLogout,
}) => {
  const locked = modes?.offline_lock === 'locked' || securityStatus?.offline_lock === 'locked'
  const [newPassword, setNewPassword] = useState('')
  const [savingPassword, setSavingPassword] = useState(false)
  const [passwordFeedback, setPasswordFeedback] = useState<string | null>(null)
  const [passwordError, setPasswordError] = useState<string | null>(null)
  const [generatingPin, setGeneratingPin] = useState(false)
  const [quickPinInfo, setQuickPinInfo] = useState<{
    pin: string
    expires_in_seconds: number
    lan_urls: string[]
  } | null>(null)
  const [killPreview, setKillPreview] = useState<string | null>(null)
  const [killAudit, setKillAudit] = useState<string | null>(null)
  const [killBusy, setKillBusy] = useState(false)
  const [killDialogOpen, setKillDialogOpen] = useState(false)
  const [activeTab, setActiveTab] = useState<'security' | 'performance'>('security')

  const handlePreviewKillSwitch = useCallback(async () => {
    if (!authenticated) return
    setKillBusy(true)
    try {
      const res = await apiClient.request('/system/kill-switch/preview', { baseUrl: backendUrl })
      if (res.ok) {
        const d = await res.json()
        setKillPreview(d.confirmation_text || 'Ready to engage kill switch.')
      }
    } finally {
      setKillBusy(false)
    }
  }, [authenticated, backendUrl])

  const handleEngageKillSwitch = async () => {
    if (!authenticated) return
    setKillBusy(true)
    try {
      const res = await apiClient.request('/system/kill-switch/engage', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      if (res.ok) {
        const d = await res.json()
        setKillAudit(d.audit_summary || 'Emergency kill switch engaged.')
        setKillPreview(null)
        setKillDialogOpen(false)
        onRefreshSecurity()
      }
    } finally {
      setKillBusy(false)
    }
  }

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        void handlePreviewKillSwitch()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [handlePreviewKillSwitch])

  const handleSavePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = newPassword.trim()
    if (clean.length < 8 || !authenticated) {
      setPasswordError('Password must be at least 8 characters long.')
      return
    }
    setSavingPassword(true)
    setPasswordError(null)
    setPasswordFeedback(null)
    try {
      const res = await apiClient.request('/auth/password', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_password: clean }),
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        setPasswordError(data.detail || 'Failed to update Sunday password.')
        return
      }
      setNewPassword('')
      setPasswordFeedback(data.message || 'Sunday password updated.')
    } catch (err) {
      setPasswordError(err instanceof Error ? err.message : 'Unable to reach Sunday backend.')
    } finally {
      setSavingPassword(false)
    }
  }

  const handleGenerateQuickPin = async () => {
    if (!authenticated) return
    setGeneratingPin(true)
    setPasswordError(null)
    try {
      const res = await apiClient.request('/auth/quick-pin', {
        baseUrl: backendUrl,
        method: 'POST',
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        setPasswordError(data.detail || 'Failed to generate 8-digit phone PIN.')
        return
      }
      setQuickPinInfo(data)
    } catch (err) {
      setPasswordError(err instanceof Error ? err.message : 'Unable to reach Sunday backend.')
    } finally {
      setGeneratingPin(false)
    }
  }

  const activeCloudProvider = providerConfig?.active_provider
    ? providerConfig.providers?.find((p) => p.id === providerConfig.active_provider)
    : providerConfig?.providers?.find((p) => p.configured)

  return (
    <div className="flex flex-col gap-5 animate-fade-in">
      <div className="flex items-center gap-2 border-b border-border pb-3" role="tablist" aria-label="System and Security Sections">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'security'}
          data-testid="system-security-tab"
          onClick={() => setActiveTab('security')}
          className={cn(
            'px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5 transition-colors cursor-pointer border',
            activeTab === 'security'
              ? 'bg-secondary text-foreground border-white/[0.14]'
              : 'text-muted-foreground hover:text-foreground border-transparent',
          )}
        >
          <ShieldCheck size={14} strokeWidth={1.5} />
          Security &amp; Governance
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'performance'}
          data-testid="system-performance-tab"
          onClick={() => setActiveTab('performance')}
          className={cn(
            'px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5 transition-colors cursor-pointer border',
            activeTab === 'performance'
              ? 'bg-accent/15 text-accent border-accent/35'
              : 'text-muted-foreground hover:text-foreground border-transparent',
          )}
        >
          <Activity size={14} strokeWidth={1.5} />
          Performance
        </button>
      </div>

      {activeTab === 'performance' ? (
        <PerformancePanel backendUrl={backendUrl} authenticated={authenticated} />
      ) : (
        <>
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            {/* Operating Mode Governance */}
            <Card className="p-5 sm:p-6 lg:col-span-6">
              <div className="mb-4">
                <h2 className="text-[15px] font-medium tracking-[-0.01em] text-foreground">
                  Operating Mode Governance
                </h2>
                <p className="text-[12.5px] text-muted-foreground mt-0.5">
                  Controls cloud vs local execution eligibility across ModelGateway
                </p>
              </div>

              <div className="grid grid-cols-3 gap-2.5 my-4">
                {([
                  { id: 'local' as Mode, title: 'LOCAL', desc: 'Device-only inference; blocks external cloud' },
                  { id: 'online' as Mode, title: 'ONLINE', desc: 'Cloud Core enabled when unlocked' },
                  { id: 'auto' as Mode, title: 'AUTO', desc: 'Dynamic policy & privacy routing' },
                ]).map((item) => {
                  const active = modes?.mode === item.id
                  const isOnlineActive = active && (item.id === 'online' || item.id === 'auto') && intelligenceMode === 'online'
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => onModeChange(item.id)}
                      disabled={!authenticated}
                      aria-pressed={active}
                      className={cn(
                        'p-3.5 rounded-lg border text-left transition-colors disabled:opacity-40 cursor-pointer',
                        active
                          ? isOnlineActive
                            ? 'border-online/45 bg-online/10'
                            : 'border-accent/45 bg-accent/10'
                          : 'border-border bg-background hover:bg-secondary/50',
                      )}
                    >
                      <div
                        className={cn(
                          'text-[12.5px] font-mono font-semibold',
                          active ? (isOnlineActive ? 'text-online' : 'text-accent') : 'text-foreground',
                        )}
                      >
                        {item.title}
                      </div>
                      <p className="text-[12px] text-muted-foreground mt-1 leading-snug">{item.desc}</p>
                    </button>
                  )
                })}
              </div>

              {onAutonomyModeChange && (
                <div className="mb-4">
                  <div className="text-[12.5px] font-medium text-foreground mb-2">Autonomy Governance</div>
                  <div className="grid grid-cols-2 gap-2.5">
                    {([
                      {
                        id: 'restricted' as AutonomyMode,
                        title: 'RESTRICTED',
                        desc: 'Workspace sandbox; manual approvals; chat refuses task execution.',
                      },
                      {
                        id: 'full_autonomy' as AutonomyMode,
                        title: 'FULL AUTONOMY',
                        desc: 'Whole-PC drive access, pytest/shell execution, chat tasks, and Auto Team collaboration.',
                      },
                    ]).map((item) => {
                      const activeAutonomy = (modes?.autonomy_mode ?? 'restricted') === item.id
                      return (
                        <button
                          key={item.id}
                          type="button"
                          onClick={() => onAutonomyModeChange(item.id)}
                          disabled={!authenticated}
                          aria-pressed={activeAutonomy}
                          className={cn(
                            'p-3.5 rounded-lg border text-left transition-colors disabled:opacity-40 cursor-pointer',
                            activeAutonomy
                              ? item.id === 'full_autonomy'
                                ? 'border-positive/45 bg-positive/10'
                                : 'border-accent/45 bg-accent/10'
                              : 'border-border bg-background hover:bg-secondary/50',
                          )}
                        >
                          <div
                            className={cn(
                              'text-[12.5px] font-mono font-semibold',
                              activeAutonomy
                                ? item.id === 'full_autonomy'
                                  ? 'text-positive'
                                  : 'text-accent'
                                : 'text-foreground',
                            )}
                          >
                            {item.title}
                          </div>
                          <p className="text-[12px] text-muted-foreground mt-1 leading-snug">{item.desc}</p>
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}

              {onOpenProviderModal && (
                <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-border bg-background px-4 py-3 text-[12.5px]">
                  <div className="min-w-0">
                    <div className="text-foreground font-medium">Online Intelligence Provider</div>
                    <div className="text-[12px] text-muted-foreground truncate">
                      {providerConfig?.online_ready
                        ? `${activeCloudProvider?.label || providerConfig.active_provider || 'Cloud Provider'} connected · ${activeCloudProvider?.masked_key || 'Encrypted'}`
                        : 'Not configured · click to enter API key'}
                    </div>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={onOpenProviderModal}
                    disabled={!authenticated}
                    className="shrink-0"
                  >
                    {providerConfig?.online_ready ? 'Manage Provider' : 'Connect Provider'}
                  </Button>
                </div>
              )}

              {onToggleAlwaysOn && (
                <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-border bg-background px-4 py-3 text-[12.5px]">
                  <div className="min-w-0">
                    <div className="text-foreground font-medium">Always-On Wake &amp; Background Mode</div>
                    <div className="text-[12px] text-muted-foreground">
                      {alwaysOn
                        ? 'Active: host mic wake word ("Sunday"), orb overlay, Alt+S hotkey, and startup autostart enabled.'
                        : 'Disabled: all wake features, orb overlay, startup autostart, and background residency are terminated.'}
                    </div>
                  </div>
                  <Switch
                    checked={alwaysOn}
                    aria-label="Toggle Always-On background wake features"
                    disabled={!authenticated || alwaysOnBusy}
                    onCheckedChange={() => onToggleAlwaysOn(!alwaysOn)}
                    tone="amber"
                  />
                </div>
              )}

              {onToggleHoldToTalk && (
                <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-border bg-background px-4 py-3 text-[12.5px]">
                  <div className="min-w-0">
                    <div className="text-foreground font-medium">Hold-to-Talk Hotkey (Alt+S)</div>
                    <div className="text-[12px] text-muted-foreground">
                      {holdToTalk
                        ? 'Enabled: hold Alt+S to talk and release to transcribe immediately. Wake word ("Sunday") remains active by default.'
                        : 'Disabled (default): Alt+S toggles listening and wake word ("Sunday") runs hands-free.'}
                    </div>
                  </div>
                  <Switch
                    checked={holdToTalk}
                    aria-label="Toggle Hold-to-Talk Alt+S mode"
                    disabled={!authenticated || !alwaysOn || holdToTalkBusy}
                    onCheckedChange={() => onToggleHoldToTalk(!holdToTalk)}
                    tone="sky"
                  />
                </div>
              )}

              <div className="divide-y divide-border rounded-lg border border-border bg-background text-[12.5px]">
                <div className="flex justify-between px-4 py-2.5">
                  <span className="text-muted-foreground">Backend endpoint</span>
                  <span className="font-mono text-foreground">{backendUrl}</span>
                </div>
                <div className="flex justify-between px-4 py-2.5">
                  <span className="text-muted-foreground">WebSocket event stream</span>
                  <span className={connected ? 'text-positive' : 'text-destructive'}>
                    {connected ? 'Connected (/events)' : 'Disconnected'}
                  </span>
                </div>
                <div className="flex justify-between px-4 py-2.5">
                  <span className="text-muted-foreground">Task store summary</span>
                  <span className="tabular-nums text-foreground">
                    {status ? `${status.tasks.total} total · ${status.tasks.running} running` : '—'}
                  </span>
                </div>
              </div>
            </Card>

            {/* OFFLINE LOCK & Firewall Inspection */}
            <Card className="p-5 sm:p-6 lg:col-span-6">
              <div className="flex items-start justify-between mb-4">
                <div className="flex items-start gap-2.5">
                  {locked ? (
                    <Lock size={16} strokeWidth={1.5} className="text-accent mt-0.5 shrink-0" />
                  ) : (
                    <ShieldCheck size={16} strokeWidth={1.5} className="text-positive mt-0.5 shrink-0" />
                  )}
                  <div>
                    <h2 className="text-[15px] font-medium tracking-[-0.01em] text-foreground">
                      OFFLINE LOCK &amp; Network Policy
                    </h2>
                    <p className="text-[12.5px] text-muted-foreground mt-0.5">
                      Application and OS firewall egress governance
                    </p>
                  </div>
                </div>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={onRefreshSecurity}
                  disabled={!authenticated || refreshingSecurity}
                  aria-label="Refresh security status"
                  title="Refresh security status"
                >
                  <RefreshCw size={14} strokeWidth={1.5} className={refreshingSecurity ? 'animate-spin' : ''} />
                </Button>
              </div>

              <div
                className={cn(
                  'rounded-lg border p-4 mb-4',
                  locked ? 'border-accent/35 bg-accent/[0.06]' : 'border-border bg-background',
                )}
              >
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <div className={cn('text-[13.5px] font-mono font-semibold', locked ? 'text-accent' : 'text-positive')}>
                      {locked ? 'LOCKED — CLOUD EGRESS PROHIBITED' : 'UNLOCKED'}
                    </div>
                    <div className="text-[12px] text-muted-foreground mt-1">
                      Enforcement: {securityStatus?.enforcement_state ?? (locked ? 'LOCKED' : 'UNLOCKED')} (
                      {securityStatus?.enforcement_level ?? 'app_level'})
                    </div>
                    {securityStatus?.reason && (
                      <div className="text-[12px] text-foreground mt-1">Reason: {securityStatus.reason}</div>
                    )}
                  </div>

                  <Button
                    variant={locked ? 'default' : 'secondary'}
                    size="sm"
                    onClick={locked ? onRequestUnlock : onRequestLock}
                    disabled={!authenticated}
                    className="shrink-0"
                  >
                    {locked ? <LockOpen size={13} strokeWidth={1.5} /> : <Lock size={13} strokeWidth={1.5} />}
                    {locked ? 'Unlock...' : 'Engage Lock'}
                  </Button>
                </div>
              </div>

              <div>
                <h3 className="text-[12.5px] font-medium text-muted-foreground mb-2 flex items-center gap-1.5">
                  <ShieldAlert size={13} strokeWidth={1.5} className="text-accent" />
                  Blocked Egress Attempts ({securityStatus?.blocked_attempts?.length ?? 0})
                </h3>
                <div className="max-h-36 overflow-y-auto flex flex-col gap-1.5 pr-1">
                  {(securityStatus?.blocked_attempts || []).map((attempt, idx) => (
                    <div
                      key={idx}
                      className="px-3 py-2 rounded-lg border border-accent/25 bg-background text-[12px] font-mono flex items-center justify-between gap-2"
                    >
                      <span className="text-accent truncate">
                        {attempt.host || attempt.destination || attempt.reason || 'Blocked target'}
                      </span>
                      <span className="text-muted-foreground tabular-nums shrink-0">{attempt.timestamp || ''}</span>
                    </div>
                  ))}
                  {(!securityStatus?.blocked_attempts || securityStatus.blocked_attempts.length === 0) && (
                    <p className="text-[12.5px] text-muted-foreground">No blocked external requests recorded.</p>
                  )}
                </div>
              </div>
            </Card>
          </div>

          {/* Paired PC Worker Devices */}
          <Card className="p-5 sm:p-6">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
              <div>
                <h3 className="text-[14.5px] font-medium tracking-[-0.01em] text-foreground">
                  Paired PC Worker Devices
                </h3>
                <p className="text-[12.5px] text-muted-foreground mt-0.5">
                  Outbound-only Windows execution workers authenticated with per-device credentials and leases
                </p>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {lastDevicesRefreshedAt && (
                  <span className="text-[11px] font-mono text-muted-foreground hidden sm:inline">
                    Synced {new Date(lastDevicesRefreshedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
                  </span>
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={onRefreshSecurity}
                  disabled={!authenticated || refreshingSecurity}
                  aria-label="Refresh devices"
                  title="Refresh devices and mode capabilities"
                >
                  <RefreshCw size={13} strokeWidth={1.5} className={cn('mr-1.5', refreshingSecurity && 'animate-spin')} />
                  {refreshingSecurity ? 'Refreshing…' : 'Refresh'}
                </Button>
                {onCreatePairingChallenge && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={onCreatePairingChallenge}
                    disabled={!authenticated}
                    className="shrink-0"
                  >
                    Generate Pairing Code
                  </Button>
                )}
              </div>
            </div>

            {devicesError && (
              <Alert variant="destructive" className="mb-4 text-[12px]">
                {devicesError}
              </Alert>
            )}

            {(capabilitySummary || systemCapabilities.length > 0) && (
              <div className="mb-4 rounded-lg border border-border bg-background p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="text-[12.5px] font-medium text-foreground">
                      Capabilities in Current Mode
                    </span>
                    <Badge variant="outline" className="font-mono text-[10.5px]">
                      {(capabilitySummary?.autonomy_mode ?? modes?.autonomy_mode ?? 'restricted') === 'full_autonomy'
                        ? 'Full Autonomy'
                        : 'Restricted'}
                    </Badge>
                    {(capabilitySummary?.offline_lock ?? modes?.offline_lock) === 'locked' && (
                      <Badge variant="destructive" className="font-mono text-[10.5px]">
                        Offline Locked
                      </Badge>
                    )}
                  </div>
                  <span className="font-mono text-[11.5px] text-foreground tabular-nums">
                    {capabilitySummary
                      ? `${capabilitySummary.available}/${capabilitySummary.total} available`
                      : `${systemCapabilities.filter((c) => c.available ?? c.healthy).length}/${systemCapabilities.length} available`}
                    {capabilitySummary && (
                      <span className="text-muted-foreground">
                        {' '}· {capabilitySummary.allowed} allowed · {capabilitySummary.requires_approval} approval · {capabilitySummary.blocked} blocked
                      </span>
                    )}
                  </span>
                </div>
                {systemCapabilities.length > 0 && (
                  <details className="group">
                    <summary className="cursor-pointer text-[11.5px] font-mono text-muted-foreground hover:text-foreground select-none">
                      Inspect all {systemCapabilities.length} registered capabilities ({systemCapabilities.filter((c) => c.policy_decision === 'deny').length} blocked in current mode)
                    </summary>
                    <div className="mt-2.5 flex flex-wrap gap-1.5 max-h-56 overflow-y-auto pr-1">
                      {systemCapabilities.map((cap) => {
                        const isBlocked = cap.policy_decision === 'deny' || cap.available === false
                        const needsApproval = cap.policy_decision === 'require_approval' || cap.requires_approval
                        return (
                          <span
                            key={cap.capability_id}
                            title={cap.blocked_reason || (needsApproval ? 'Requires explicit approval' : 'Allowed in current mode')}
                            className={cn(
                              'inline-flex items-center gap-1.5 px-2 py-0.5 rounded border font-mono text-[10.5px]',
                              isBlocked
                                ? 'border-destructive/30 bg-destructive/5 text-muted-foreground line-through opacity-75'
                                : needsApproval
                                  ? 'border-accent/40 bg-accent/10 text-foreground'
                                  : 'border-border bg-card text-foreground',
                            )}
                          >
                            <span
                              className={cn(
                                'size-1.5 rounded-full',
                                isBlocked ? 'bg-destructive' : needsApproval ? 'bg-accent' : 'bg-positive',
                              )}
                            />
                            {cap.capability_id}
                          </span>
                        )
                      })}
                    </div>
                  </details>
                )}
              </div>
            )}

            {activePairingChallenge && (
              <Alert variant="online" className="mb-4 font-mono text-[12px]">
                <div className="font-semibold mb-1">One-Time Owner Pairing Challenge (5m TTL)</div>
                <div className="text-foreground break-all">Challenge ID: {activePairingChallenge.challenge_id}</div>
                <div className="text-foreground break-all">Challenge Secret: {activePairingChallenge.challenge}</div>
                <div className="text-muted-foreground mt-0.5">Expires: {activePairingChallenge.expires_at}</div>
              </Alert>
            )}

            {rotatedCredential && (
              <Alert variant="accent" className="mb-4 font-mono text-[12px]">
                <div className="font-semibold mb-1">
                  Rotated Credential (Device {rotatedCredential.device_id} · Epoch {rotatedCredential.credential_epoch})
                </div>
                <div className="text-foreground break-all">Credential: {rotatedCredential.credential}</div>
              </Alert>
            )}

            {pairedDevices.length === 0 ? (
              <Empty
                title="No PC worker devices paired"
                description="Generate a pairing code above to connect an outbound-only Windows worker."
                className="py-5"
              />
            ) : (
              <div className="flex flex-col gap-2.5">
                {pairedDevices.map((dev) => {
                  const statusLabel = dev.revoked ? 'REVOKED' : dev.online ? 'ONLINE' : 'OFFLINE'
                  const badgeVariant = dev.revoked ? 'destructive' : dev.online ? 'positive' : 'outline'
                  return (
                    <div
                      key={dev.id}
                      className="rounded-lg border border-border bg-background p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                    >
                      <div className="min-w-0 flex flex-col gap-1">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-[13px] font-medium text-foreground">{dev.name}</span>
                          <Badge variant={badgeVariant} className="font-mono text-[10.5px]">
                            {statusLabel}
                          </Badge>
                          {typeof dev.credential_epoch === 'number' && (
                            <span className="text-[11.5px] font-mono text-muted-foreground tabular-nums">
                              epoch {dev.credential_epoch}
                            </span>
                          )}
                        </div>
                        <div className="text-[11.5px] font-mono text-muted-foreground flex flex-wrap gap-x-3 gap-y-0.5">
                          <span>id: {dev.id}</span>
                          {dev.worker_version && <span>v{dev.worker_version}</span>}
                          {dev.os_version && <span>{dev.os_version}</span>}
                          <span>last seen: {dev.last_seen_at || 'never'}</span>
                        </div>
                        <div className="text-[11.5px] text-muted-foreground">
                          Capabilities:{' '}
                          {dev.capabilities && dev.capabilities.length > 0
                            ? dev.capabilities.map((c) => `${c.capability_id} (${c.healthy ? 'healthy' : 'unhealthy'})`).join(', ')
                            : 'none reported'}
                        </div>
                        {dev.environment && (
                          <div className="text-[11.5px] font-mono text-muted-foreground flex flex-wrap gap-x-3 gap-y-0.5">
                            {dev.environment.user_home && <span>home: {dev.environment.user_home}</span>}
                            {dev.environment.drives && dev.environment.drives.length > 0 && (
                              <span>drives: {dev.environment.drives.join(', ')}</span>
                            )}
                          </div>
                        )}
                      </div>
                      {!dev.revoked && (
                        <div className="flex items-center gap-2 shrink-0">
                          {onRotateDeviceCredential && (
                            <Button
                              variant="secondary"
                              size="sm"
                              onClick={() => onRotateDeviceCredential(dev.id)}
                              disabled={!authenticated}
                            >
                              Rotate Key
                            </Button>
                          )}
                          {onRevokeDevice && (
                            <Button
                              variant="destructive"
                              size="sm"
                              onClick={() => onRevokeDevice(dev.id)}
                              disabled={!authenticated}
                            >
                              Revoke
                            </Button>
                          )}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </Card>

          {/* Session & Credentials */}
          <Card className="p-5 sm:p-6 flex flex-col gap-5">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
              <div>
                <h3 className="text-[14.5px] font-medium tracking-[-0.01em] text-foreground">
                  Device Session &amp; Credential Vault
                </h3>
                <p className="text-[12.5px] text-muted-foreground mt-0.5 leading-relaxed">
                  Tokens are stored via Windows Credential Manager (Tauri IPC) or tab-scoped sessionStorage. Disconnect to switch credentials.
                </p>
              </div>
              <Button variant="destructive" onClick={onLogout} className="shrink-0">
                <LogOut size={14} strokeWidth={1.5} />
                Disconnect Session
              </Button>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 pt-4 border-t border-border">
              <form onSubmit={handleSavePassword} className="flex flex-col gap-2.5">
                <div className="flex items-center gap-2 text-[12.5px] font-medium text-foreground">
                  <KeyRound size={14} strokeWidth={1.5} className="text-accent" />
                  Sunday Password (Desktop &amp; Phone Login)
                </div>
                <p className="text-[12px] text-muted-foreground">
                  Set one password after pairing so every future startup unlocks automatically with it.
                </p>
                <div className="flex gap-2">
                  <Input
                    type="password"
                    aria-label="Sunday password"
                    value={newPassword}
                    onChange={(e) => {
                      setNewPassword(e.target.value)
                      if (passwordFeedback) setPasswordFeedback(null)
                      if (passwordError) setPasswordError(null)
                    }}
                    placeholder="Set or change Sunday password (min 8 chars)"
                    disabled={!authenticated || savingPassword}
                    className="flex-1"
                  />
                  <Button
                    type="submit"
                    variant="default"
                    disabled={!authenticated || savingPassword || newPassword.trim().length < 8}
                    className="shrink-0"
                  >
                    {savingPassword ? 'Saving…' : 'Save Password'}
                  </Button>
                </div>
                {passwordFeedback && (
                  <Alert variant="positive" className="text-[12px]">
                    {passwordFeedback}
                  </Alert>
                )}
                {passwordError && (
                  <Alert variant="destructive" className="text-[12px]">
                    {passwordError}
                  </Alert>
                )}
              </form>

              <div className="flex flex-col gap-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <div className="text-[12.5px] font-medium text-foreground">8-Digit Phone Quick PIN</div>
                    <p className="text-[12px] text-muted-foreground">
                      One-time 5-minute code to sign in a phone using the same Sunday account.
                    </p>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => void handleGenerateQuickPin()}
                    disabled={!authenticated || generatingPin}
                    className="shrink-0"
                  >
                    {generatingPin ? 'Generating…' : 'Generate 8-Digit PIN'}
                  </Button>
                </div>
                {quickPinInfo && (
                  <Alert variant="online" className="font-mono text-[12px] flex flex-col gap-2">
                    <div className="flex items-center justify-between">
                      <span>Quick PIN ({Math.round(quickPinInfo.expires_in_seconds / 60)}m TTL)</span>
                      <span className="text-base font-semibold tracking-[0.2em] text-positive tabular-nums">
                        {quickPinInfo.pin}
                      </span>
                    </div>
                    {(() => {
                      const pairUrl = quickPinInfo.lan_urls?.[0] || backendUrl || 'http://127.0.0.1:8000'
                      const uri = buildPairingUri(pairUrl, quickPinInfo.pin)
                      return (
                        <div className="flex items-center gap-3 pt-1">
                          <QrCodeSvg value={uri} size={112} label="Phone Pairing QR Code" />
                          <div className="flex flex-col gap-1.5 min-w-0">
                            <span className="text-[11px] text-muted-foreground">
                              Scan from Sunday Mobile to pair automatically
                            </span>
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              onClick={() => void navigator.clipboard?.writeText(uri)}
                              className="w-fit gap-1.5 text-[11px]"
                            >
                              <Copy size={12} /> Copy Pairing Link
                            </Button>
                          </div>
                        </div>
                      )
                    })()}
                    {quickPinInfo.lan_urls?.length > 0 && (
                      <div className="text-[11.5px] text-muted-foreground break-all">
                        URLs: {quickPinInfo.lan_urls.join(' · ')}
                      </div>
                    )}
                  </Alert>
                )}
                <div className="text-[11px] font-mono text-muted-foreground pt-1">
                  Sunday Desktop v{DESKTOP_APP_VERSION}
                </div>
              </div>
            </div>
          </Card>

          {/* Legible One-Keystroke Kill Switch */}
          <Card className="border-destructive/30 bg-destructive/[0.04] p-4 flex flex-col gap-2.5">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <div className="flex items-center gap-2">
                <ShieldAlert size={14} strokeWidth={1.5} className="text-destructive shrink-0" />
                <span className="text-[13px] font-medium text-destructive">
                  Emergency Kill Switch (Ctrl+Shift+K)
                </span>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={!authenticated || killBusy}
                  onClick={() => void handlePreviewKillSwitch()}
                >
                  Preview Impact
                </Button>
                <AlertDialog open={killDialogOpen} onOpenChange={setKillDialogOpen}>
                  <AlertDialogTrigger
                    render={
                      <Button variant="destructive" size="sm" disabled={!authenticated || killBusy}>
                        Engage Kill Switch
                      </Button>
                    }
                  />
                  <AlertDialogContent>
                    <AlertDialogHeader>
                      <AlertDialogTitle>Engage Emergency Kill Switch?</AlertDialogTitle>
                      <AlertDialogDescription>
                        {killPreview ||
                          'This immediately halts active autonomous tasks, revokes elevated leases, and demotes autonomy tiers.'}
                      </AlertDialogDescription>
                    </AlertDialogHeader>
                    <AlertDialogFooter>
                      <AlertDialogCancel>Cancel</AlertDialogCancel>
                      <AlertDialogAction
                        onClick={() => void handleEngageKillSwitch()}
                        className="bg-destructive text-white hover:bg-destructive/90"
                      >
                        {killBusy ? 'Engaging…' : 'Confirm Kill Switch'}
                      </AlertDialogAction>
                    </AlertDialogFooter>
                  </AlertDialogContent>
                </AlertDialog>
              </div>
            </div>
            {killPreview && <div className="text-[12px] text-accent">{killPreview}</div>}
            {killAudit && <div className="text-[12px] text-positive font-mono">{killAudit}</div>}
          </Card>

          {/* Earned Autonomy & Tamper-Evident Trust Ledger */}
          <TrustLedgerPanel backendUrl={backendUrl} authenticated={authenticated} />

          {/* Messaging Gateway & DM Pairing */}
          <ChannelsGatewayPanel backendUrl={backendUrl} authenticated={authenticated} />

          {/* Personal Memory & Sunday System Intelligence */}
          <IntelligenceInspector backendUrl={backendUrl} authenticated={authenticated} />
        </>
      )}
    </div>
  )
}
