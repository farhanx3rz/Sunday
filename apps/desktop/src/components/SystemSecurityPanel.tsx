import React, { useState } from 'react'
import { IntelligenceInspector } from './IntelligenceInspector'
import { TrustLedgerPanel } from './TrustLedgerPanel'
import { ChannelsGatewayPanel } from './ChannelsGatewayPanel'
import { PerformancePanel } from './PerformancePanel'
import { Spotlight } from './motion-primitives'
import {
  Activity,
  KeyRound,
  Lock,
  LockOpen,
  LogOut,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { apiClient } from '../services/apiClient'
import type {
  AutonomyMode,
  Mode,
  OfflineLock,
  OfflineLockSecurityStatus,
  PairedDevice,
  PairingChallengeResponse,
  ProviderConfigStatus,
  RotatedDeviceCredential,
  SystemStatus,
} from '../types'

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
  const [activeTab, setActiveTab] = useState<'security' | 'performance'>('security')

  const handlePreviewKillSwitch = async () => {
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
  }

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
        onRefreshSecurity()
      }
    } finally {
      setKillBusy(false)
    }
  }

  React.useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        void handlePreviewKillSwitch()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  })

  const handleSavePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = newPassword.trim()
    if (clean.length < 4 || !authenticated) {
      setPasswordError('Password must be at least 4 characters long.')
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
        setPasswordError(data.detail || 'Failed to generate 6-digit phone PIN.')
        return
      }
      setQuickPinInfo(data)
    } catch (err) {
      setPasswordError(err instanceof Error ? err.message : 'Unable to reach Sunday backend.')
    } finally {
      setGeneratingPin(false)
    }
  }

  return (
    <div className="space-y-5 animate-fade-in">
      <div className="flex items-center gap-2 border-b border-white/[0.08] pb-3" role="tablist" aria-label="System and Security Sections">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'security'}
          data-testid="system-security-tab"
          onClick={() => setActiveTab('security')}
          className={`px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5 transition cursor-pointer ${
            activeTab === 'security'
              ? 'bg-white/[0.10] text-white border border-white/[0.16]'
              : 'text-white/55 hover:text-white/85 border border-transparent'
          }`}
        >
          <ShieldCheck size={13} />
          Security &amp; Governance
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'performance'}
          data-testid="system-performance-tab"
          onClick={() => setActiveTab('performance')}
          className={`px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5 transition cursor-pointer ${
            activeTab === 'performance'
              ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40'
              : 'text-white/55 hover:text-white/85 border border-transparent'
          }`}
        >
          <Activity size={13} />
          Performance
        </button>
      </div>

      {activeTab === 'performance' ? (
        <PerformancePanel backendUrl={backendUrl} authenticated={authenticated} />
      ) : (
        <>
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Operating Mode Governance */}
        <section className="obsidian-card relative overflow-hidden rounded-2xl p-5 sm:p-6 lg:col-span-6">
          <Spotlight size={220} className="from-sky-400/12 via-[#f5a623]/8 to-transparent" />
          <div className="mb-4">
            <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-white">Operating Mode Governance</h2>
            <p className="text-[12.5px] text-white/45 mt-0.5">Controls cloud vs local execution eligibility across ModelGateway</p>
          </div>

          <div className="grid grid-cols-3 gap-2.5 my-4">
            {([
              { id: 'local' as Mode, title: 'LOCAL', desc: 'Device-only inference; blocks external cloud' },
              { id: 'online' as Mode, title: 'ONLINE', desc: 'Cloud Core enabled when unlocked' },
              { id: 'auto' as Mode, title: 'AUTO', desc: 'Dynamic policy & privacy routing' },
            ]).map((item) => {
              const active = modes?.mode === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onModeChange(item.id)}
                  disabled={!authenticated}
                  aria-pressed={active}
                  className={`p-3.5 rounded-lg border text-left transition-colors disabled:opacity-40 ${
                    active
                      ? (item.id === 'online' || item.id === 'auto') && intelligenceMode === 'online'
                        ? 'border-sky-400/50 bg-sky-500/[0.10]'
                        : 'border-gold-300/45 bg-gold-400/[0.08]'
                      : 'border-white/[0.06] bg-white/[0.015] hover:bg-white/[0.03] hover:border-white/[0.12]'
                  }`}
                >
                  <div
                    className={`text-[12.5px] font-mono font-semibold ${
                      active
                        ? (item.id === 'online' || item.id === 'auto') && intelligenceMode === 'online'
                          ? 'text-sky-300'
                          : 'text-gold-200'
                        : 'text-white/90'
                    }`}
                  >
                    {item.title}
                  </div>
                  <p className="text-[12px] text-white/45 mt-1 leading-snug">{item.desc}</p>
                </button>
              )
            })}
          </div>

          {onAutonomyModeChange && (
            <div className="mb-4">
              <div className="text-[12.5px] font-medium text-white/80 mb-2">Autonomy Governance</div>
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
                      className={`p-3.5 rounded-lg border text-left transition-colors disabled:opacity-40 ${
                        activeAutonomy
                          ? item.id === 'full_autonomy'
                            ? 'border-emerald-400/50 bg-emerald-500/[0.10]'
                            : 'border-gold-300/45 bg-gold-400/[0.08]'
                          : 'border-white/[0.06] bg-white/[0.015] hover:bg-white/[0.03] hover:border-white/[0.12]'
                      }`}
                    >
                      <div
                        className={`text-[12.5px] font-mono font-semibold ${
                          activeAutonomy
                            ? item.id === 'full_autonomy'
                              ? 'text-emerald-300'
                              : 'text-gold-200'
                            : 'text-white/90'
                        }`}
                      >
                        {item.title}
                      </div>
                      <p className="text-[12px] text-white/45 mt-1 leading-snug">{item.desc}</p>
                    </button>
                  )
                })}
              </div>
            </div>
          )}

          {onOpenProviderModal && (
            <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-white/[0.06] bg-white/[0.02] px-4 py-3 text-[12.5px]">
              <div className="min-w-0">
                <div className="text-white/85 font-medium">Online Intelligence Provider</div>
                <div className="text-[11.5px] text-white/45 truncate">
                  {providerConfig?.online_ready
                    ? `Grok (xAI) connected · ${providerConfig.providers.find((p) => p.id === 'grok')?.masked_key || 'Encrypted'}`
                    : 'Not configured · click to enter API key'}
                </div>
              </div>
              <button
                type="button"
                onClick={onOpenProviderModal}
                disabled={!authenticated}
                className="sunday-btn-secondary px-3 py-1.5 rounded-lg text-[12px] font-medium shrink-0 disabled:opacity-40"
              >
                {providerConfig?.online_ready ? 'Manage Provider' : 'Connect Provider'}
              </button>
            </div>
          )}

          {onToggleAlwaysOn && (
            <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-white/[0.06] bg-white/[0.02] px-4 py-3 text-[12.5px]">
              <div className="min-w-0">
                <div className="text-white/85 font-medium">Always-On Wake &amp; Background Mode</div>
                <div className="text-[11.5px] text-white/45">
                  {alwaysOn
                    ? 'Active: host mic wake word ("Sunday"), orb overlay, Alt+S hotkey, and startup autostart enabled.'
                    : 'Disabled: all wake features, orb overlay, startup autostart, and background residency are terminated.'}
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={alwaysOn}
                aria-label="Toggle Always-On background wake features"
                disabled={!authenticated || alwaysOnBusy}
                onClick={() => onToggleAlwaysOn(!alwaysOn)}
                className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border transition-colors disabled:opacity-40 ${
                  alwaysOn
                    ? 'border-emerald-400/50 bg-emerald-500/30'
                    : 'border-white/15 bg-white/10'
                }`}
              >
                <span
                  className={`inline-block h-4 w-4 transform rounded-full transition-transform ${
                    alwaysOn ? 'translate-x-6 bg-emerald-300' : 'translate-x-1 bg-white/60'
                  }`}
                />
              </button>
            </div>
          )}

          {onToggleHoldToTalk && (
            <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-white/[0.06] bg-white/[0.02] px-4 py-3 text-[12.5px]">
              <div className="min-w-0">
                <div className="text-white/85 font-medium">Hold-to-Talk Hotkey (Alt+S)</div>
                <div className="text-[11.5px] text-white/45">
                  {holdToTalk
                    ? 'Enabled: hold Alt+S to talk and release to transcribe immediately. Wake word ("Sunday") remains active by default.'
                    : 'Disabled (default): Alt+S toggles listening and wake word ("Sunday") runs hands-free.'}
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={holdToTalk}
                aria-label="Toggle Hold-to-Talk Alt+S mode"
                disabled={!authenticated || !alwaysOn || holdToTalkBusy}
                onClick={() => onToggleHoldToTalk(!holdToTalk)}
                className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border transition-colors disabled:opacity-40 ${
                  holdToTalk
                    ? 'border-sky-400/50 bg-sky-500/30'
                    : 'border-white/15 bg-white/10'
                }`}
              >
                <span
                  className={`inline-block h-4 w-4 transform rounded-full transition-transform ${
                    holdToTalk ? 'translate-x-6 bg-sky-300' : 'translate-x-1 bg-white/60'
                  }`}
                />
              </button>
            </div>
          )}

          <div className="divide-y divide-white/[0.05] rounded-lg border border-white/[0.06] bg-white/[0.015] text-[12.5px]">
            <div className="flex justify-between px-4 py-2.5">
              <span className="text-white/45">Backend endpoint</span>
              <span className="font-mono text-white/85">{backendUrl}</span>
            </div>
            <div className="flex justify-between px-4 py-2.5">
              <span className="text-white/45">WebSocket event stream</span>
              <span className={connected ? 'text-emerald-400/90' : 'text-[#ff9b8e]'}>
                {connected ? 'Connected (/events)' : 'Disconnected'}
              </span>
            </div>
            <div className="flex justify-between px-4 py-2.5">
              <span className="text-white/45">Task store summary</span>
              <span className="tabular-nums text-white/85">
                {status ? `${status.tasks.total} total · ${status.tasks.running} running` : '—'}
              </span>
            </div>
          </div>
        </section>

        {/* OFFLINE LOCK & Firewall Inspection */}
        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-6">
          <div className="flex items-start justify-between mb-4">
            <div className="flex items-start gap-2.5">
              {locked ? (
                <Lock size={16} className="text-gold-300 mt-0.5 shrink-0" />
              ) : (
                <ShieldCheck size={16} className="text-emerald-400/90 mt-0.5 shrink-0" />
              )}
              <div>
                <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-white">OFFLINE LOCK &amp; Network Policy</h2>
                <p className="text-[12.5px] text-white/45 mt-0.5">Application and OS firewall egress governance</p>
              </div>
            </div>
            <button
              type="button"
              onClick={onRefreshSecurity}
              disabled={!authenticated}
              className="sunday-icon-btn"
              aria-label="Refresh security status"
              title="Refresh security status"
            >
              <RefreshCw size={14} />
            </button>
          </div>

          <div
            className={`rounded-lg border p-4 mb-4 ${
              locked ? 'border-gold-300/35 bg-gold-400/[0.06]' : 'border-white/[0.07] bg-white/[0.02]'
            }`}
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className={`text-[13.5px] font-mono font-semibold ${locked ? 'text-gold-200' : 'text-emerald-300'}`}>
                  {locked ? 'LOCKED — CLOUD EGRESS PROHIBITED' : 'UNLOCKED'}
                </div>
                <div className="text-[12px] text-white/45 mt-1">
                  Enforcement: {securityStatus?.enforcement_state ?? (locked ? 'LOCKED' : 'UNLOCKED')} (
                  {securityStatus?.enforcement_level ?? 'app_level'})
                </div>
                {securityStatus?.reason && (
                  <div className="text-[12px] text-white/70 mt-1">Reason: {securityStatus.reason}</div>
                )}
              </div>

              <button
                type="button"
                onClick={locked ? onRequestUnlock : onRequestLock}
                disabled={!authenticated}
                className={`${locked ? 'sunday-btn-primary' : 'sunday-btn-secondary'} px-3.5 py-2 rounded-lg text-[12.5px] font-medium flex items-center gap-1.5 shrink-0 disabled:opacity-40`}
              >
                {locked ? <LockOpen size={13} /> : <Lock size={13} />}
                {locked ? 'Unlock...' : 'Engage Lock'}
              </button>
            </div>
          </div>

          <div>
            <h3 className="text-[12.5px] font-medium text-white/55 mb-2 flex items-center gap-1.5">
              <ShieldAlert size={13} className="text-gold-300" />
              Blocked Egress Attempts ({securityStatus?.blocked_attempts?.length ?? 0})
            </h3>
            <div className="max-h-36 overflow-y-auto space-y-1.5 pr-1">
              {(securityStatus?.blocked_attempts || []).map((attempt, idx) => (
                <div
                  key={idx}
                  className="px-3 py-2 rounded-lg border border-gold-300/20 bg-white/[0.02] text-[12px] font-mono flex items-center justify-between gap-2"
                >
                  <span className="text-gold-200 truncate">
                    {attempt.host || attempt.destination || attempt.reason || 'Blocked target'}
                  </span>
                  <span className="text-white/40 tabular-nums shrink-0">{attempt.timestamp || ''}</span>
                </div>
              ))}
              {(!securityStatus?.blocked_attempts || securityStatus.blocked_attempts.length === 0) && (
                <p className="text-[12.5px] text-white/40">No blocked external requests recorded.</p>
              )}
            </div>
          </div>
        </section>
      </div>

      {/* Paired PC Worker Devices */}
      <section className="obsidian-card rounded-2xl p-5 sm:p-6">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
          <div>
            <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-white">Paired PC Worker Devices</h3>
            <p className="text-[12.5px] text-white/45 mt-0.5">
              Outbound-only Windows execution workers authenticated with per-device credentials and leases
            </p>
          </div>
          {onCreatePairingChallenge && (
            <button
              type="button"
              onClick={onCreatePairingChallenge}
              disabled={!authenticated}
              className="sunday-btn-secondary px-3.5 py-2 rounded-lg text-[12.5px] font-medium shrink-0 disabled:opacity-40"
            >
              Generate Pairing Code
            </button>
          )}
        </div>

        {activePairingChallenge && (
          <div className="mb-4 rounded-lg border border-sky-400/35 bg-sky-500/[0.08] p-3.5 text-[12px] font-mono">
            <div className="text-sky-200 font-semibold mb-1">One-Time Owner Pairing Challenge (5m TTL)</div>
            <div className="text-white/80 break-all">Challenge ID: {activePairingChallenge.challenge_id}</div>
            <div className="text-white/90 break-all">Challenge Secret: {activePairingChallenge.challenge}</div>
            <div className="text-white/50 mt-0.5">Expires: {activePairingChallenge.expires_at}</div>
          </div>
        )}

        {rotatedCredential && (
          <div className="mb-4 rounded-lg border border-gold-300/35 bg-gold-400/[0.08] p-3.5 text-[12px] font-mono">
            <div className="text-gold-200 font-semibold mb-1">
              Rotated Credential (Device {rotatedCredential.device_id} · Epoch {rotatedCredential.credential_epoch})
            </div>
            <div className="text-white/90 break-all">Credential: {rotatedCredential.credential}</div>
          </div>
        )}

        {pairedDevices.length === 0 ? (
          <p className="text-[12.5px] text-white/40">No PC worker devices paired yet.</p>
        ) : (
          <div className="space-y-2.5">
            {pairedDevices.map((dev) => {
              const statusLabel = dev.revoked ? 'REVOKED' : dev.online ? 'ONLINE' : 'OFFLINE'
              const badgeClass = dev.revoked
                ? 'border-[#ff6b5a]/30 bg-[#ff6b5a]/10 text-[#ffb4a9]'
                : dev.online
                  ? 'border-emerald-400/30 bg-emerald-500/10 text-emerald-300'
                  : 'border-white/15 bg-white/[0.04] text-white/60'
              return (
                <div
                  key={dev.id}
                  className="rounded-lg border border-white/[0.06] bg-white/[0.02] p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-[13px] font-semibold text-white">{dev.name}</span>
                      <span className={`px-2 py-0.5 rounded-md border text-[10.5px] font-mono font-semibold ${badgeClass}`}>
                        {statusLabel}
                      </span>
                      {typeof dev.credential_epoch === 'number' && (
                        <span className="text-[11px] font-mono text-white/45">epoch {dev.credential_epoch}</span>
                      )}
                    </div>
                    <div className="text-[11.5px] font-mono text-white/45 flex flex-wrap gap-x-3 gap-y-0.5">
                      <span>id: {dev.id}</span>
                      {dev.worker_version && <span>v{dev.worker_version}</span>}
                      {dev.os_version && <span>{dev.os_version}</span>}
                      <span>last seen: {dev.last_seen_at || 'never'}</span>
                    </div>
                    <div className="text-[11.5px] text-white/55">
                      Capabilities:{' '}
                      {dev.capabilities && dev.capabilities.length > 0
                        ? dev.capabilities.map((c) => `${c.capability_id} (${c.healthy ? 'healthy' : 'unhealthy'})`).join(', ')
                        : 'none reported'}
                    </div>
                    {dev.environment && (
                      <div className="text-[11px] font-mono text-white/45 flex flex-wrap gap-x-3 gap-y-0.5">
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
                        <button
                          type="button"
                          onClick={() => onRotateDeviceCredential(dev.id)}
                          disabled={!authenticated}
                          className="sunday-btn-secondary px-3 py-1.5 rounded-lg text-[12px] font-medium disabled:opacity-40"
                        >
                          Rotate Key
                        </button>
                      )}
                      {onRevokeDevice && (
                        <button
                          type="button"
                          onClick={() => onRevokeDevice(dev.id)}
                          disabled={!authenticated}
                          className="px-3 py-1.5 rounded-lg border border-[#ff6b5a]/30 bg-[#ff6b5a]/[0.08] text-[12px] font-medium text-[#ffb4a9] hover:bg-[#ff6b5a]/15 transition-colors disabled:opacity-40"
                        >
                          Revoke
                        </button>
                      )}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </section>

      {/* Session & Credentials */}
      <section className="obsidian-card rounded-2xl p-5 sm:p-6 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <h3 className="text-[14.5px] font-semibold tracking-[-0.01em] text-white">Device Session &amp; Credential Vault</h3>
            <p className="text-[12.5px] text-white/45 mt-0.5 leading-relaxed">
              Tokens are stored via Windows Credential Manager (Tauri IPC) or tab-scoped sessionStorage. Disconnect to switch credentials.
            </p>
          </div>
          <button
            type="button"
            onClick={onLogout}
            className="px-4 py-2 rounded-lg border border-[#ff6b5a]/30 bg-[#ff6b5a]/[0.08] text-[13px] font-medium text-[#ffb4a9] hover:bg-[#ff6b5a]/15 transition-colors flex items-center gap-2 shrink-0"
          >
            <LogOut size={14} />
            Disconnect Session
          </button>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 pt-4 border-t border-white/[0.06]">
          <form onSubmit={handleSavePassword} className="space-y-2.5">
            <div className="flex items-center gap-2 text-[12.5px] font-medium text-white/85">
              <KeyRound size={14} className="text-gold-300" />
              Sunday Password (Desktop &amp; Phone Login)
            </div>
            <p className="text-[11.5px] text-white/45">
              Set one password after pairing so every future startup unlocks automatically with it.
            </p>
            <div className="flex gap-2">
              <input
                type="password"
                aria-label="Sunday password"
                value={newPassword}
                onChange={(e) => {
                  setNewPassword(e.target.value)
                  if (passwordFeedback) setPasswordFeedback(null)
                  if (passwordError) setPasswordError(null)
                }}
                placeholder="Set or change Sunday password (min 4 chars)"
                disabled={!authenticated || savingPassword}
                className="sunday-input flex-1 px-3 py-2 rounded-lg text-[12.5px] text-white placeholder:text-white/30 disabled:opacity-45"
              />
              <button
                type="submit"
                disabled={!authenticated || savingPassword || newPassword.trim().length < 4}
                className="sunday-btn-primary px-3.5 py-2 rounded-lg text-[12.5px] font-medium shrink-0 disabled:opacity-40"
              >
                {savingPassword ? 'Saving…' : 'Save Password'}
              </button>
            </div>
            {passwordFeedback && (
              <div className="text-[12px] text-emerald-300">{passwordFeedback}</div>
            )}
            {passwordError && (
              <div className="text-[12px] text-[#ffb4a9]">{passwordError}</div>
            )}
          </form>

          <div className="space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <div>
                <div className="text-[12.5px] font-medium text-white/85">6-Digit Phone Quick PIN</div>
                <p className="text-[11.5px] text-white/45">
                  One-time 5-minute code to sign in a phone using the same Sunday account.
                </p>
              </div>
              <button
                type="button"
                onClick={() => void handleGenerateQuickPin()}
                disabled={!authenticated || generatingPin}
                className="sunday-btn-secondary px-3 py-2 rounded-lg text-[12px] font-medium shrink-0 disabled:opacity-40"
              >
                {generatingPin ? 'Generating…' : 'Generate 6-Digit PIN'}
              </button>
            </div>
            {quickPinInfo && (
              <div className="rounded-lg border border-sky-400/30 bg-sky-500/[0.08] px-3.5 py-2.5 text-[12px] font-mono space-y-1">
                <div className="flex items-center justify-between">
                  <span className="text-sky-200">Quick PIN ({Math.round(quickPinInfo.expires_in_seconds / 60)}m TTL)</span>
                  <span className="text-base font-bold tracking-[0.2em] text-emerald-300">{quickPinInfo.pin}</span>
                </div>
                {quickPinInfo.lan_urls?.length > 0 && (
                  <div className="text-[11px] text-white/60 break-all">
                    URLs: {quickPinInfo.lan_urls.join(' · ')}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Legible One-Keystroke Kill Switch */}
      <section className="rounded-lg border border-rose-400/25 bg-rose-500/[0.04] p-3.5 space-y-2.5">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-2">
            <ShieldAlert size={14} className="text-rose-300 shrink-0" />
            <span className="text-[12.5px] font-semibold text-rose-200">
              Emergency Kill Switch (Ctrl+Shift+K)
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={!authenticated || killBusy}
              onClick={() => void handlePreviewKillSwitch()}
              className="sunday-btn-secondary px-2.5 py-1 rounded-md text-[11px] disabled:opacity-40"
            >
              Preview Impact
            </button>
            <button
              type="button"
              disabled={!authenticated || killBusy}
              onClick={() => void handleEngageKillSwitch()}
              className="px-2.5 py-1 rounded-md border border-rose-400/40 bg-rose-500/20 text-rose-100 hover:bg-rose-500/30 text-[11px] font-semibold disabled:opacity-40"
            >
              Engage Kill Switch
            </button>
          </div>
        </div>
        {killPreview && <div className="text-[11.5px] text-amber-200">{killPreview}</div>}
        {killAudit && <div className="text-[11.5px] text-emerald-300 font-mono">{killAudit}</div>}
      </section>

      {/* Earned Autonomy & Tamper-Evident Trust Ledger */}
      <TrustLedgerPanel backendUrl={backendUrl} authenticated={authenticated} />

      {/* 24-Channel Messaging Gateway & DM Pairing */}
      <ChannelsGatewayPanel backendUrl={backendUrl} authenticated={authenticated} />

      {/* Personal Memory & Sunday System Intelligence */}
      <IntelligenceInspector backendUrl={backendUrl} authenticated={authenticated} />
        </>
      )}
    </div>
  )
}
