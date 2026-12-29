import React, { useEffect, useState } from 'react'
import { BellRing, Check, CheckCheck, ShieldAlert, X, XCircle } from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { parseUtcDate } from '../api/types'
import {
  authenticateFingerprint,
  isFingerprintForSensitiveActionsEnabled,
  isFingerprintLockEnabled,
  triggerHaptic,
} from '../lib/nativeBridge'
import { useSundayStore } from '../state/store'

interface ApprovalsSheetProps {
  onClose: () => void
}

interface DeviceNotificationItem {
  id?: string
  title?: string
  body?: string
  created_at?: string
}

export const ApprovalsSheet: React.FC<ApprovalsSheetProps> = ({ onClose }) => {
  const { pendingApprovals, devices, reconcile } = useSundayStore()
  const [rejectReasons, setRejectReasons] = useState<Record<string, string>>({})
  const [busyId, setBusyId] = useState<string | null>(null)
  const [batchBusy, setBatchBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notifications, setNotifications] = useState<DeviceNotificationItem[]>([])
  const [showNotifs, setShowNotifs] = useState(false)

  const activeDeviceId = devices.find((d) => !d.revoked)?.id

  useEffect(() => {
    if (!activeDeviceId) return
    let active = true
    apiClient
      .getJson<{ notifications?: DeviceNotificationItem[] }>(
        `/devices/${activeDeviceId}/notifications`,
        { timeoutMs: 4000 },
      )
      .then((res) => {
        if (active) setNotifications(res.notifications ?? [])
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [activeDeviceId])

  const verifyFingerprintIfRequired = async (): Promise<boolean> => {
    if (isFingerprintLockEnabled() && isFingerprintForSensitiveActionsEnabled()) {
      const fp = await authenticateFingerprint('Verify fingerprint to approve Sunday action')
      if (!fp.ok) {
        triggerHaptic('error')
        setError(fp.error || 'Fingerprint verification cancelled.')
        return false
      }
    }
    return true
  }

  const handleApprove = async (taskId: string, approvalId: string) => {
    if (!(await verifyFingerprintIfRequired())) return
    setBusyId(approvalId)
    setError(null)
    try {
      await apiClient.postJson(`/tasks/${taskId}/approvals/${approvalId}/approve`, {
        client_id: 'sunday-mobile',
      })
      triggerHaptic('success')
      await reconcile()
    } catch (err) {
      triggerHaptic('error')
      setError(err instanceof Error ? err.message : 'Approval rejected by Permission Broker.')
    } finally {
      setBusyId(null)
    }
  }

  const handleReject = async (taskId: string, approvalId: string) => {
    setBusyId(approvalId)
    setError(null)
    try {
      await apiClient.postJson(`/tasks/${taskId}/approvals/${approvalId}/reject`, {
        reason: rejectReasons[approvalId]?.trim() || 'Rejected from Sunday Mobile',
      })
      triggerHaptic('warning')
      await reconcile()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to reject proposal.')
    } finally {
      setBusyId(null)
    }
  }

  const handleBatch = async (action: 'approve' | 'reject') => {
    if (pendingApprovals.length === 0) return
    if (action === 'approve' && !(await verifyFingerprintIfRequired())) return
    setBatchBusy(true)
    setError(null)
    try {
      const byTask = new Map<string, typeof pendingApprovals>()
      for (const item of pendingApprovals) {
        const list = byTask.get(item.task_id) ?? []
        list.push(item)
        byTask.set(item.task_id, list)
      }
      for (const [taskId, items] of byTask.entries()) {
        await apiClient.postJson(`/tasks/${taskId}/approvals/batch`, {
          actor: 'sunday-mobile',
          decisions: items.map((item) => ({
            approval_id: item.approval_id,
            action,
            expected_proposal_hash: item.proposal_hash,
            expected_bound_hash: item.bound_hash,
            ...(action === 'reject' ? { reason: 'Batch rejected from Sunday Mobile' } : {}),
          })),
        })
      }
      triggerHaptic(action === 'approve' ? 'success' : 'warning')
      await reconcile()
    } catch (err) {
      triggerHaptic('error')
      setError(err instanceof Error ? err.message : `Batch ${action} failed.`)
    } finally {
      setBatchBusy(false)
    }
  }

  return (
    <div className="flex flex-col gap-4 pb-6" data-testid="mobile-approvals-view">
      <div className="flex items-center justify-between pt-1">
        <div className="flex items-center gap-2.5">
          <div className="size-9 rounded-lg bg-secondary border border-border text-[#f5a623] flex items-center justify-center">
            <ShieldAlert size={17} strokeWidth={1.5} />
          </div>
          <div>
            <h1 className="font-display text-[19px] font-medium text-foreground leading-tight tabular-nums">
              Approvals ({pendingApprovals.length})
            </h1>
            <span className="font-mono text-[11px] text-muted-foreground">
              Permission Broker queue
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="min-h-[44px] px-3.5 rounded-xl border border-border bg-card font-mono text-[12px] text-secondary-foreground hover:text-foreground transition-colors sunday-press"
        >
          Back
        </button>
      </div>

      <p className="text-[12.5px] text-muted-foreground leading-relaxed">
        Every approval is cryptographically bound to its proposal hash and validated by Sunday Core&apos;s Permission Broker.
      </p>

      {error && (
        <div className="rounded-xl border border-[#e5484d]/30 bg-[#e5484d]/10 p-3 text-xs text-[#f5b8ba]">
          {error}
        </div>
      )}

      {pendingApprovals.length > 1 && (
        <div className="flex gap-2">
          <button
            type="button"
            disabled={batchBusy}
            onClick={() => void handleBatch('approve')}
            className="flex-1 min-h-[44px] rounded-xl bg-positive/15 border border-positive/35 text-positive font-medium text-xs flex items-center justify-center gap-1.5 disabled:opacity-50 sunday-press"
          >
            <CheckCheck size={14} /> Approve All ({pendingApprovals.length})
          </button>
          <button
            type="button"
            disabled={batchBusy}
            onClick={() => void handleBatch('reject')}
            className="flex-1 min-h-[44px] rounded-xl bg-destructive/15 border border-destructive/35 text-destructive font-medium text-xs flex items-center justify-center gap-1.5 disabled:opacity-50 sunday-press"
          >
            <XCircle size={14} /> Reject All
          </button>
        </div>
      )}

      {pendingApprovals.length === 0 ? (
        <div className="rounded-xl border border-border bg-card p-6 text-center text-xs text-muted-foreground">
          No pending approval proposals right now.
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {pendingApprovals.map((item) => {
            const busy = busyId === item.approval_id
            return (
              <div
                key={item.approval_id}
                className="rounded-xl border border-[#f5a623]/30 bg-card p-4 flex flex-col gap-2.5"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="font-mono text-sm font-medium text-foreground">
                    {item.tool_id}{' '}
                    <span className="text-muted-foreground text-xs">v{item.tool_version}</span>
                  </div>
                  {item.execution_location && (
                    <span className="rounded-md bg-secondary border border-border px-2 py-0.5 font-mono text-[11px] text-sky-400">
                      {item.execution_location}
                    </span>
                  )}
                </div>

                {item.reason && <div className="text-xs text-secondary-foreground">{item.reason}</div>}

                {item.target_binding && (
                  <div className="font-mono text-[11px] text-muted-foreground break-all">
                    Target: {item.target_binding}
                  </div>
                )}

                <pre className="rounded-lg border border-border bg-background p-2.5 font-mono text-[11px] text-foreground/90 overflow-x-auto max-h-36">
                  {JSON.stringify(item.arguments || {}, null, 2)}
                </pre>

                <div className="flex items-center justify-between text-[11px] font-mono text-muted-foreground flex-wrap gap-2 tabular-nums">
                  <span title={item.bound_hash}>Hash: sha256:{item.bound_hash.slice(0, 16)}…</span>
                  <span>Expires: {parseUtcDate(item.expires_at).toLocaleTimeString()}</span>
                </div>

                <div className="flex flex-col gap-2 pt-1">
                  <input
                    type="text"
                    value={rejectReasons[item.approval_id] ?? ''}
                    onChange={(e) =>
                      setRejectReasons((prev) => ({
                        ...prev,
                        [item.approval_id]: e.target.value,
                      }))
                    }
                    placeholder="Optional rejection reason..."
                    className="w-full min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-[rgba(237,237,237,0.3)] focus:outline-none"
                  />
                  <div className="flex gap-2">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleApprove(item.task_id, item.approval_id)}
                      className="flex-1 h-11 rounded-lg bg-positive/15 border border-positive/35 text-positive font-medium text-xs flex items-center justify-center gap-1.5 disabled:opacity-50"
                    >
                      <Check size={14} strokeWidth={1.5} /> Approve
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleReject(item.task_id, item.approval_id)}
                      className="flex-1 h-11 rounded-lg bg-destructive/15 border border-destructive/35 text-destructive font-medium text-xs flex items-center justify-center gap-1.5 disabled:opacity-50"
                    >
                      <X size={14} /> Reject
                    </button>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {notifications.length > 0 && (
        <div className="rounded-xl border border-border bg-card p-3 space-y-2">
          <button
            type="button"
            onClick={() => setShowNotifs((v) => !v)}
            className="w-full min-h-[44px] flex items-center justify-between text-xs font-medium text-foreground sunday-press"
          >
            <span className="inline-flex items-center gap-1.5">
              <BellRing size={14} className="text-[#87ceff]" />
              Recent Device Notifications ({notifications.length})
            </span>
            <span className="font-mono text-[10px] text-muted-foreground">
              {showNotifs ? 'Hide' : 'Show'}
            </span>
          </button>
          {showNotifs && (
            <div className="space-y-1.5 pt-1 border-t border-border">
              {notifications.slice(0, 8).map((n, idx) => (
                <div key={n.id || idx} className="text-[11px] text-secondary-foreground">
                  <span className="font-medium text-foreground">{n.title || 'Update'}: </span>
                  <span>{n.body || ''}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
