import React, { useMemo, useState } from 'react'
import {
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Cloud,
  Cpu,
  Eye,
  FolderKanban,
  HardDrive,
  KeyRound,
  Link2,
  Lock,
  Monitor,
  MousePointerClick,
  RefreshCw,
  ShieldOff,
  Terminal,
  Wrench,
  X,
  Zap,
} from 'lucide-react'
import { apiClient } from '../api/apiClient'
import {
  parseUtcDate,
  type DeviceCapabilityStatus,
  type PairingChallengeResponse,
  type RotatedDeviceCredential,
  type Task,
} from '../api/types'
import { useSundayStore } from '../state/store'

const CAPABILITY_GROUP_META: Record<
  string,
  { title: string; icon: React.ComponentType<{ size?: number | string; className?: string }> }
> = {
  files: { title: 'File System', icon: FolderKanban },
  browser: { title: 'Browser Control', icon: Monitor },
  desktop: { title: 'Desktop Automation', icon: MousePointerClick },
  vision: { title: 'Vision Engine', icon: Eye },
  terminal: { title: 'Terminal & Shell', icon: Terminal },
  process: { title: 'Process Control', icon: Cpu },
  system: { title: 'System & Runtime', icon: Wrench },
  windows: { title: 'Windows Native', icon: HardDrive },
  worker: { title: 'Worker Runtime', icon: Zap },
  memory: { title: 'Memory & Graph', icon: Cpu },
  research: { title: 'Web Research', icon: Cloud },
  skills: { title: 'Skills & Workflows', icon: Zap },
  automation: { title: 'Scheduled Tasks', icon: Zap },
  code: { title: 'Code Sandbox', icon: Terminal },
  channel: { title: 'Channels', icon: Cloud },
  other: { title: 'Other Tools', icon: Wrench },
}

function groupCapabilities(capabilities: DeviceCapabilityStatus[]) {
  const buckets = new Map<string, DeviceCapabilityStatus[]>()
  for (const cap of capabilities) {
    const rawPrefix = (cap.capability_id.split('.')[0] || '').toLowerCase()
    const key = rawPrefix in CAPABILITY_GROUP_META ? rawPrefix : 'other'
    const list = buckets.get(key) ?? []
    list.push(cap)
    buckets.set(key, list)
  }
  const order = [
    'files',
    'browser',
    'desktop',
    'vision',
    'terminal',
    'process',
    'system',
    'windows',
    'worker',
    'memory',
    'research',
    'skills',
    'automation',
    'code',
    'channel',
    'other',
  ]
  return order
    .filter((k) => buckets.has(k))
    .map((k) => {
      const items = buckets.get(k)!
      const healthyCount = items.filter((i) => i.available ?? i.healthy).length
      return {
        key: k,
        title: CAPABILITY_GROUP_META[k].title,
        icon: CAPABILITY_GROUP_META[k].icon,
        items,
        healthyCount,
      }
    })
}

function extractScreenshotSrc(resultText: string | null): string | null {
  if (!resultText) return null
  const dataUri = resultText.match(/data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+/)
  if (dataUri) return dataUri[0]
  try {
    const parsed = JSON.parse(resultText) as Record<string, unknown>
    const b64 = parsed.image_base64 || parsed.screenshot_base64 || parsed.base64
    if (typeof b64 === 'string' && b64.length > 32) {
      return b64.startsWith('data:image/') ? b64 : `data:image/png;base64,${b64}`
    }
  } catch {
    // not JSON
  }
  return null
}

const DEFAULT_INTEGRATIONS = [
  {
    id: 'desktop.uia',
    title: 'Desktop GUI Automation',
    desc: 'Direct input, window ops & OCR vision',
    badge: 'Enabled',
    icon: MousePointerClick,
  },
  {
    id: 'system.shell',
    title: 'PowerShell & Terminal',
    desc: 'Sandboxed command execution',
    badge: 'Permission Broker',
    icon: Terminal,
  },
  {
    id: 'browser.cdp',
    title: 'Browser Agent (CDP)',
    desc: 'Chrome session manipulation & navigation',
    badge: 'Enabled',
    icon: Monitor,
  },
  {
    id: 'filesystem.scope',
    title: 'File System Scope',
    desc: 'Approved local roots on paired PC',
    badge: 'Scoped',
    icon: FolderKanban,
  },
] as const

export const DevicesScreen: React.FC = () => {
  const {
    devices,
    systemCapabilities,
    capabilitySummary,
    systemStatus,
    tasks,
    reconcile,
    refreshDevices,
    loading,
    refreshingDevices,
    lastDevicesRefreshedAt,
    devicesError,
  } = useSundayStore()
  const [pairing, setPairing] = useState<PairingChallengeResponse | null>(null)
  const [pairingBusy, setPairingBusy] = useState(false)
  const [revokingId, setRevokingId] = useState<string | null>(null)
  const [rotatingId, setRotatingId] = useState<string | null>(null)
  const [rotatedCredential, setRotatedCredential] = useState<RotatedDeviceCredential | null>(null)
  const [confirmRevokeId, setConfirmRevokeId] = useState<string | null>(null)
  const [capturing, setCapturing] = useState(false)
  const [screenshotInfo, setScreenshotInfo] = useState<{
    capturedAt: string
    imageSrc: string | null
    summary: string
  } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({})

  const onlinePc = devices.find((d) => !d.revoked && d.online)
  const targetPc = onlinePc ?? devices.find((d) => !d.revoked)
  const liveCapabilities = systemCapabilities.length > 0 ? systemCapabilities : (targetPc?.capabilities ?? [])
  const capabilityGroups = useMemo(() => groupCapabilities(liveCapabilities), [liveCapabilities])
  const activeBridgeCount = devices.filter((d) => !d.revoked && d.online).length
  const isRefreshing = loading || refreshingDevices
  const displayError = error || devicesError

  const handleGenerateChallenge = async () => {
    setPairingBusy(true)
    setError(null)
    try {
      const res = await apiClient.postJson<PairingChallengeResponse>('/devices/pairing-challenges', {})
      setPairing(res)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create pairing challenge.')
    } finally {
      setPairingBusy(false)
    }
  }

  const handleRevoke = async (deviceId: string) => {
    setRevokingId(deviceId)
    setError(null)
    try {
      await apiClient.postJson(`/devices/${deviceId}/revoke`, {})
      setConfirmRevokeId(null)
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to revoke device.')
    } finally {
      setRevokingId(null)
    }
  }

  const handleRotateCredential = async (deviceId: string) => {
    setRotatingId(deviceId)
    setError(null)
    try {
      const res = await apiClient.postJson<RotatedDeviceCredential>(
        `/devices/${deviceId}/rotate-credential`,
        {},
      )
      setRotatedCredential(res)
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to rotate device credential.')
    } finally {
      setRotatingId(null)
    }
  }

  const handleCaptureScreenshot = async () => {
    if (!onlinePc) return
    setCapturing(true)
    setError(null)
    try {
      const task = await apiClient.postJson<Task>('/tasks', {
        user_request: 'Take a screenshot of my desktop using vision.capture_screen',
        task_type: 'system',
        auto_execute: true,
        source: 'mobile',
      })
      const img = extractScreenshotSrc(task.result)
      setScreenshotInfo({
        capturedAt: task.updated_at || new Date().toISOString(),
        imageSrc: img,
        summary:
          task.result || `Screenshot task ${task.id.slice(0, 8)} dispatched (${task.status}).`,
      })
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Screenshot request failed.')
    } finally {
      setCapturing(false)
    }
  }

  const latestShotTask = tasks.find(
    (t) =>
      t.status.toLowerCase() === 'completed' &&
      (t.user_request.toLowerCase().includes('screenshot') ||
        t.user_request.includes('vision.capture_screen')),
  )
  const latestImg =
    screenshotInfo?.imageSrc || extractScreenshotSrc(latestShotTask?.result ?? null)

  return (
    <div className="space-y-4 pb-6">
      {/* Status Strip / Bridge Summary */}
      <div className="rounded-2xl border border-border bg-card flex items-center justify-between gap-2 px-3.5 py-3">
        <div className="flex items-center gap-2 min-w-0">
          <div
            className={`size-2 rounded-full shrink-0 ${
              onlinePc ? 'bg-positive' : 'bg-muted-foreground'
            }`}
          />
          <div className="flex flex-col min-w-0">
            <span className="font-mono text-[11.5px] text-foreground font-medium truncate">
              {onlinePc ? 'All systems nominal' : 'Waiting for PC bridge'}
            </span>
            <span className="font-mono text-[10.5px] text-muted-foreground truncate">
              Sunday Core Bridge · {onlinePc ? onlinePc.name : 'No active PC worker'}
              {lastDevicesRefreshedAt
                ? ` · Synced ${new Date(lastDevicesRefreshedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`
                : ''}
            </span>
          </div>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-secondary border border-border font-mono text-[10.5px] text-secondary-foreground tabular-nums">
            {activeBridgeCount} Active Bridge
          </span>
          <button
            type="button"
            disabled={isRefreshing}
            onClick={() => void refreshDevices()}
            aria-label="Refresh devices"
            className="size-11 rounded-lg bg-secondary hover:bg-[#2a2a2d] border border-border flex items-center justify-center text-secondary-foreground transition-colors disabled:opacity-60"
          >
            <RefreshCw size={15} strokeWidth={1.5} className={isRefreshing ? 'animate-spin' : ''} />
          </button>
        </div>
      </div>

      {displayError && (
        <div role="alert" className="rounded-xl border border-destructive/35 bg-destructive/10 p-3 text-xs text-destructive">
          {displayError}
        </div>
      )}

      {/* Primary Device Cards */}
      {devices.length === 0 ? (
        <div className="rounded-xl border border-border bg-card p-6 text-center text-xs text-muted-foreground">
          No paired PCs registered for this account.
        </div>
      ) : (
        <div className="space-y-3">
          {devices.map((dev) => {
            const totalCaps = capabilitySummary
              ? capabilitySummary.total
              : systemCapabilities.length > 0
                ? systemCapabilities.length
                : dev.capabilities.length
            const activeCaps = capabilitySummary
              ? capabilitySummary.available
              : systemCapabilities.length > 0
                ? systemCapabilities.filter((c) => c.available ?? c.healthy).length
                : dev.capabilities.filter((c) => c.available ?? c.healthy).length
            const capRatio =
              totalCaps > 0
                ? Math.round((activeCaps / totalCaps) * 100)
                : dev.online
                  ? 100
                  : 0
            return (
              <section
                key={dev.id}
                className="rounded-xl bg-card border border-border p-4 space-y-3.5"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-10 h-10 rounded-lg bg-secondary border border-border flex items-center justify-center shrink-0">
                      <Monitor
                        size={20}
                        strokeWidth={1.5}
                        className={
                          dev.revoked
                            ? 'text-destructive'
                            : dev.online
                              ? 'text-accent'
                              : 'text-muted-foreground'
                        }
                      />
                    </div>
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <h2 className="text-[16px] text-foreground font-medium truncate">
                          {dev.name}
                        </h2>
                        <span
                          className={`w-2 h-2 rounded-full shrink-0 ${
                            dev.revoked
                              ? 'bg-[#ffb4ab]'
                              : dev.online
                                ? 'bg-[#4edea3]'
                                : 'bg-slate-500'
                          }`}
                        />
                      </div>
                      <p className="font-mono text-[10px] text-[#94a3b8] truncate">
                        Sunday Host · {dev.id}
                      </p>
                    </div>
                  </div>
                  <span
                    className={`px-2 py-1 rounded font-mono text-[10px] flex items-center gap-1 shrink-0 uppercase ${
                      dev.revoked
                        ? 'bg-[#93000a]/50 text-[#ffb4ab]'
                        : dev.online
                          ? 'bg-[#343537] text-[#ffb77f]'
                          : 'bg-[#292a2c] text-[#94a3b8]'
                    }`}
                  >
                    <CheckCircle2 size={11} />
                    {dev.revoked ? 'Revoked' : dev.online ? 'Online' : 'Offline'}
                  </span>
                </div>

                {/* Specs Grid */}
                <div className="grid grid-cols-2 gap-2">
                  <div className="p-2.5 rounded-lg bg-[#1b1c1e] flex flex-col justify-between">
                    <span className="font-mono text-[10px] text-[#94a3b8] flex items-center gap-1">
                      <Cpu size={12} /> OS / System
                    </span>
                    <div className="mt-1">
                      <span className="font-mono text-[11px] text-[#e3e2e5] block font-semibold truncate">
                        {dev.os_version || dev.environment?.os_name || 'Windows 11'}
                      </span>
                      <span className="font-mono text-[10px] text-[#94a3b8] truncate block">
                        Worker v{dev.worker_version || 'unknown'}
                      </span>
                    </div>
                  </div>

                  <div className="p-2.5 rounded-lg bg-[#1b1c1e] flex flex-col justify-between">
                    <span className="font-mono text-[10px] text-[#94a3b8] flex items-center gap-1">
                      <Zap size={12} /> Capabilities
                    </span>
                    <div className="mt-1 flex items-baseline justify-between gap-1">
                      <span className="font-mono text-[11px] text-[#e3e2e5] font-semibold">
                        {activeCaps}/{totalCaps}
                      </span>
                      <span className="font-mono text-[10px] text-[#87ceff] truncate">
                        {dev.last_seen_at
                          ? parseUtcDate(dev.last_seen_at).toLocaleTimeString([], {
                              hour: '2-digit',
                              minute: '2-digit',
                            })
                          : 'Never'}
                      </span>
                    </div>
                  </div>
                </div>

                {/* Capability Allocation Bar */}
                <div className="p-3 rounded-lg bg-[#1b1c1e] space-y-2">
                  <div className="flex items-center justify-between font-mono text-[10.5px]">
                    <span className="text-[#e3e2e5] font-medium">Host Worker Health</span>
                    <span className="text-[#ffb77f]">{capRatio}% Active</span>
                  </div>
                  <div className="w-full bg-secondary rounded-full h-1.5 overflow-hidden flex">
                    <div
                      className="bg-[#f5a623] h-full transition-[width] duration-300 ease-sunday"
                      style={{ width: `${capRatio}%` }}
                    />
                  </div>
                  {dev.environment?.drives && dev.environment.drives.length > 0 && (
                    <div className="flex items-center gap-1.5 font-mono text-[10px] text-[#94a3b8]">
                      <HardDrive size={11} />
                      <span>Drives: {dev.environment.drives.join(', ')}</span>
                    </div>
                  )}
                </div>

                {/* Footnote + Revoke */}
                <div className="flex items-center justify-between gap-2 pt-0.5">
                  <span className="flex items-center gap-1 font-mono text-[10px] text-[#94a3b8] truncate">
                    <Lock size={12} className="text-[#ffb77f]" />
                    Sunday Daemon (Encrypted Bridge)
                  </span>

                  {!dev.revoked && (
                    confirmRevokeId === dev.id ? (
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          type="button"
                          disabled={revokingId === dev.id}
                          onClick={() => void handleRevoke(dev.id)}
                          className="min-h-[32px] px-2.5 rounded-lg bg-[#93000a] text-[11px] font-mono font-semibold text-[#ffdad6]"
                        >
                          {revokingId === dev.id ? 'Revoking…' : 'Confirm Revoke'}
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmRevokeId(null)}
                          className="min-h-[32px] px-2.5 rounded-lg bg-[#292a2c] text-[11px] font-mono text-[#c1c7d2]"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          type="button"
                          disabled={rotatingId === dev.id}
                          onClick={() => void handleRotateCredential(dev.id)}
                          className="min-h-[32px] px-2.5 rounded-lg bg-[#292a2c] hover:bg-[#343537] text-[11px] font-mono text-[#87ceff] inline-flex items-center gap-1 shrink-0 transition-colors disabled:opacity-50"
                        >
                          <KeyRound size={12} /> {rotatingId === dev.id ? 'Rotating…' : 'Rotate Key'}
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmRevokeId(dev.id)}
                          className="min-h-[32px] px-2.5 rounded-lg bg-[#292a2c] hover:bg-[#93000a]/60 text-[11px] font-mono text-[#ffb4ab] inline-flex items-center gap-1 shrink-0 transition-colors"
                        >
                          <ShieldOff size={12} /> Revoke Device
                        </button>
                      </div>
                    )
                  )}
                </div>
              </section>
            )
          })}

          {rotatedCredential && (
            <div className="rounded-xl border border-[#87ceff]/35 bg-[#12161f] p-3.5 space-y-1.5 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-[11px] font-semibold text-[#87ceff]">
                  Rotated Worker Credential (Epoch {rotatedCredential.credential_epoch})
                </span>
                <button
                  type="button"
                  onClick={() => setRotatedCredential(null)}
                  aria-label="Dismiss rotated credential"
                  className="text-[#94a3b8] hover:text-[#e3e2e5]"
                >
                  <X size={14} />
                </button>
              </div>
              <div className="font-mono text-[11px] text-[#e3e2e5] break-all">
                Device ID: {rotatedCredential.device_id}
              </div>
              <div className="font-mono text-[11px] text-[#4edea3] break-all">
                Credential: {rotatedCredential.credential}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Host Integrations Matrix */}
      <section className="space-y-2.5">
        <div className="flex items-center justify-between px-0.5">
          <h3 className="font-display text-[17px] text-[#e3e2e5] font-semibold">
            Host Integrations
          </h3>
          <span className="font-mono text-[10px] text-[#94a3b8]">
            {capabilitySummary
              ? `${capabilitySummary.available}/${capabilitySummary.total} Active · ${
                  capabilitySummary.autonomy_mode === 'full_autonomy' ? 'Full Autonomy' : 'Restricted'
                }${capabilitySummary.offline_lock === 'locked' ? ' (Locked)' : ''}`
              : systemCapabilities.length > 0
                ? `${systemCapabilities.filter((c) => c.available ?? c.healthy).length}/${systemCapabilities.length} Active · ${
                    systemStatus?.autonomy_mode === 'full_autonomy' ? 'Full Autonomy' : 'Restricted'
                  }`
                : `${liveCapabilities.length || DEFAULT_INTEGRATIONS.length} Tools Configured`}
          </span>
        </div>

        <div className="space-y-1.5">
          {capabilityGroups.length > 0 ? (
            capabilityGroups.map((group) => {
              const Icon = group.icon
              const expanded = !collapsedGroups[group.key]
              const allHealthy = group.healthyCount === group.items.length
              const badgeCls =
                group.healthyCount === 0
                  ? 'bg-[#292a2c] text-[#94a3b8]'
                  : allHealthy
                    ? 'bg-[#20bf86]/20 text-[#4edea3]'
                    : 'bg-[#343537] text-[#ffb77f]'
              return (
                <div
                  key={group.key}
                  className="rounded-lg bg-[#1f2022] border border-[#292d33] shadow-sm overflow-hidden"
                >
                  <button
                    type="button"
                    onClick={() =>
                      setCollapsedGroups((prev) => ({ ...prev, [group.key]: !prev[group.key] }))
                    }
                    className="w-full flex items-center justify-between p-3 text-left"
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="w-8 h-8 rounded bg-[#292a2c] flex items-center justify-center shrink-0 text-[#ffb77f]">
                        <Icon size={16} />
                      </div>
                      <div className="min-w-0">
                        <p className="text-[13px] text-[#e3e2e5] font-medium truncate">
                          {group.title}
                        </p>
                        <p className="font-mono text-[10px] text-[#94a3b8] truncate">
                          {group.items.length} capability{group.items.length === 1 ? '' : 'ies'}
                        </p>
                      </div>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <span className={`px-2 py-0.5 rounded font-mono text-[10px] ${badgeCls}`}>
                        {group.healthyCount}/{group.items.length}
                      </span>
                      {expanded ? (
                        <ChevronUp size={14} className="text-[#94a3b8]" />
                      ) : (
                        <ChevronDown size={14} className="text-[#94a3b8]" />
                      )}
                    </div>
                  </button>
                  {expanded && (
                    <div className="px-3 pb-3 pt-0.5 flex flex-wrap gap-1.5 border-t border-[#292d33]/60">
                      {group.items.map((cap) => {
                        const isBlocked = cap.policy_decision === 'deny' || cap.available === false
                        const needsApproval = cap.policy_decision === 'require_approval' || cap.requires_approval
                        const isAllowed = !isBlocked && (cap.available ?? cap.healthy)
                        return (
                          <span
                            key={cap.capability_id}
                            title={cap.blocked_reason || (needsApproval ? 'Requires explicit approval' : 'Active in current mode')}
                            className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded bg-[#141517] border font-mono text-[10px] ${
                              isBlocked
                                ? 'border-[#93000a]/50 text-[#94a3b8] line-through opacity-65'
                                : needsApproval
                                  ? 'border-[#f5a623]/45 text-[#ffb77f]'
                                  : 'border-[#292d33] text-[#e3e2e5]'
                            }`}
                          >
                            <span
                              className={`size-1.5 rounded-full ${
                                isBlocked
                                  ? 'bg-[#ffb4ab]'
                                  : needsApproval
                                    ? 'bg-[#f5a623]'
                                    : isAllowed
                                      ? 'bg-[#4edea3]'
                                      : 'bg-[#94a3b8]'
                              }`}
                            />
                            {cap.capability_id}
                          </span>
                        )
                      })}
                    </div>
                  )}
                </div>
              )
            })
          ) : (
            DEFAULT_INTEGRATIONS.map((item) => {
              const Icon = item.icon
              return (
                <div
                  key={item.id}
                  className="flex items-center justify-between p-3 rounded-lg bg-[#1f2022] border border-[#292d33] shadow-sm"
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-8 h-8 rounded bg-[#292a2c] flex items-center justify-center shrink-0 text-[#ffb77f]">
                      <Icon size={16} />
                    </div>
                    <div className="min-w-0">
                      <p className="text-[13px] text-[#e3e2e5] font-medium truncate">{item.title}</p>
                      <p className="font-mono text-[10px] text-[#94a3b8] truncate">{item.desc}</p>
                    </div>
                  </div>
                  <span className="px-2 py-0.5 rounded bg-[#343537] text-[#ffb77f] font-mono text-[10px] shrink-0">
                    {onlinePc ? item.badge : 'Standby'}
                  </span>
                </div>
              )
            })
          )}
        </div>
      </section>

      {/* Network Relays, Screenshot & Pairing */}
      <section className="space-y-2.5">
        <div className="grid grid-cols-2 gap-2">
          <div className="p-3 rounded-lg bg-[#1f2022] border border-[#292d33] flex flex-col justify-between space-y-2">
            <div className="flex items-center justify-between">
              <Cloud size={17} className="text-[#87ceff]" />
              <span className="w-1.5 h-1.5 rounded-full bg-[#4edea3]" />
            </div>
            <div>
              <p className="text-[12.5px] text-[#e3e2e5] font-medium truncate">Sunday Core Relay</p>
              <span className="font-mono text-[10px] text-[#94a3b8]">WebSocket + REST</span>
            </div>
          </div>

          <button
            type="button"
            disabled={!onlinePc || capturing}
            onClick={() => void handleCaptureScreenshot()}
            className="p-3 rounded-lg bg-[#1f2022] border border-[#292d33] hover:bg-[#292a2c] flex flex-col justify-between space-y-2 text-left disabled:opacity-50 transition-colors"
          >
            <div className="flex items-center justify-between w-full">
              <Camera size={17} className="text-[#ffb77f]" />
              <span className="font-mono text-[10px] text-[#ffb77f]">
                {capturing ? 'Capturing…' : 'Capture'}
              </span>
            </div>
            <div>
              <p className="text-[12.5px] text-[#e3e2e5] font-medium truncate">Screenshot</p>
              <span className="font-mono text-[10px] text-[#94a3b8]">vision.capture_screen</span>
            </div>
          </button>
        </div>

        {(screenshotInfo || latestShotTask) && (
          <div className="rounded-xl border border-[#292d33] bg-[#0d0e10] p-3 space-y-2">
            {latestImg && (
              <img
                src={latestImg}
                alt="Remote PC desktop screenshot"
                className="w-full rounded-lg border border-[#292d33] object-contain max-h-56"
              />
            )}
            <div className="font-mono text-[10px] text-[#94a3b8]">
              Captured:{' '}
              {parseUtcDate(
                screenshotInfo?.capturedAt || latestShotTask?.updated_at || new Date().toISOString(),
              ).toLocaleString()}
            </div>
            {(screenshotInfo?.summary || latestShotTask?.result) && !latestImg && (
              <div className="text-xs text-[#e3e2e5]/85 break-words">
                {screenshotInfo?.summary || latestShotTask?.result}
              </div>
            )}
          </div>
        )}

        {/* Pair New PC Trigger */}
        <div className="rounded-xl border border-[#292d33] bg-[#1f2022] p-3.5 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <div className="text-[13px] font-semibold text-[#e3e2e5]">Pair New Windows PC</div>
              <div className="font-mono text-[10px] text-[#94a3b8]">
                Generate one-time cryptographic challenge
              </div>
            </div>
            <button
              type="button"
              disabled={pairingBusy}
              onClick={() => void handleGenerateChallenge()}
              className="min-h-[36px] px-3 rounded-lg bg-[#292a2c] hover:bg-[#343537] text-xs font-mono text-[#87ceff] inline-flex items-center gap-1.5"
            >
              <Link2 size={14} /> {pairingBusy ? 'Creating…' : 'New Challenge'}
            </button>
          </div>

          {pairing && (
            <div className="rounded-lg border border-[#87ceff]/30 bg-[#0d0e10] p-3 space-y-1 text-xs">
              <div className="text-[#94a3b8] font-mono text-[10px]">
                Expires {parseUtcDate(pairing.expires_at).toLocaleTimeString()}
              </div>
              <div className="font-mono text-[11px] text-[#e3e2e5] break-all">
                Challenge ID: {pairing.challenge_id}
              </div>
              <div className="font-mono text-[11px] text-[#87ceff] break-all">
                Secret: {pairing.challenge}
              </div>
            </div>
          )}
        </div>
      </section>
    </div>
  )
}
