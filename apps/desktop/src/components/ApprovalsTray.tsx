import React, { useState } from 'react'
import { Check, ShieldAlert, X } from 'lucide-react'
import { cn } from '../lib/utils'
import { parseUtcDate, type ProposalApproval } from '../types'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Input } from './ui/input'

interface ApprovalsTrayProps {
  approvals: ProposalApproval[]
  authenticated: boolean
  busyApprovalId?: string | null
  onApprove: (taskId: string, approvalId: string) => void | Promise<void>
  onReject: (taskId: string, approvalId: string, reason?: string) => void | Promise<void>
}

export const ApprovalsTray: React.FC<ApprovalsTrayProps> = ({
  approvals,
  authenticated,
  busyApprovalId = null,
  onApprove,
  onReject,
}) => {
  const [rejectReasons, setRejectReasons] = useState<Record<string, string>>({})
  const [batchBusy, setBatchBusy] = useState(false)

  if (!approvals || approvals.length === 0) {
    return null
  }

  const pendingApprovals = approvals.filter((a) => a.status === 'pending')
  const recentDecided = approvals.filter((a) => a.status !== 'pending').slice(0, 3)
  const hasPending = pendingApprovals.length > 0

  const handleBatchApprove = async () => {
    if (!authenticated || batchBusy || busyApprovalId !== null) return
    setBatchBusy(true)
    try {
      for (const p of pendingApprovals) {
        await onApprove(p.task_id, p.approval_id)
      }
    } finally {
      setBatchBusy(false)
    }
  }

  return (
    <div
      className={cn(
        'rounded-xl border p-4 flex flex-col gap-3',
        hasPending ? 'border-accent/30 bg-accent/[0.04]' : 'border-border bg-card',
      )}
      data-testid="approvals-tray"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert
            size={16}
            strokeWidth={1.5}
            className={cn('shrink-0', hasPending ? 'text-accent' : 'text-muted-foreground')}
          />
          <span
            className={cn(
              'text-[13px] font-medium tabular-nums',
              hasPending ? 'text-accent' : 'text-foreground',
            )}
          >
            Hash-Bound Proposal Approvals ({pendingApprovals.length} pending)
          </span>
        </div>
        {pendingApprovals.length > 1 && (
          <Button
            size="sm"
            variant="secondary"
            disabled={!authenticated || batchBusy || busyApprovalId !== null}
            onClick={() => void handleBatchApprove()}
            className="h-7 px-2.5 text-[12px] border-positive/30 text-positive hover:bg-positive/15"
          >
            Batch Approve All ({pendingApprovals.length})
          </Button>
        )}
      </div>

      {pendingApprovals.map((item) => {
        const busy = batchBusy || busyApprovalId === item.approval_id
        const reasonVal = rejectReasons[item.approval_id] ?? ''
        const fallbackSummary =
          item.human_summary ||
          `Action requires operator review${item.target_binding ? ` on ${item.target_binding}` : ''}`
        const diffEntries = item.simulated_evidence?.diff_previews
          ? Object.entries(item.simulated_evidence.diff_previews)
          : []
        const argKeys = Object.keys(item.arguments || {})

        return (
          <div
            key={item.approval_id}
            className="rounded-lg border border-border bg-card p-4 flex flex-col gap-2.5 text-[12.5px]"
          >
            <div className="text-[13.5px] font-medium text-foreground">{fallbackSummary}</div>
            {item.impact_preview && (
              <div className="text-[12.5px] text-accent">{item.impact_preview}</div>
            )}

            {item.simulated_evidence && (
              <div
                data-testid={`shadow-evidence-${item.approval_id}`}
                className="rounded-lg border border-online/25 bg-online/[0.05] px-3 py-2.5 flex flex-col gap-1.5 text-[12px]"
              >
                <div className="flex items-center justify-between gap-2 font-medium text-online">
                  <span>Shadow Dry-Run Preview</span>
                  <Badge
                    variant={
                      item.simulated_evidence.predicted_verification_passed === false
                        ? 'destructive'
                        : 'online'
                    }
                    className="font-mono text-[11px]"
                  >
                    {item.simulated_evidence.predicted_verification_passed === false
                      ? 'PREDICTED FAIL'
                      : 'PREDICTED PASS'}
                  </Badge>
                </div>
                {item.simulated_evidence.approval_summary && (
                  <div className="text-foreground">{item.simulated_evidence.approval_summary}</div>
                )}
                {diffEntries.length > 0 && (
                  <>
                    <pre className="text-[11.5px] font-mono bg-sidebar rounded-md p-2 overflow-x-auto text-foreground max-h-24 border border-border">
                      {diffEntries
                        .slice(0, 2)
                        .map(([file, diff]) => `${file}:\n${diff}`)
                        .join('\n\n')}
                    </pre>
                    {diffEntries.length > 2 && (
                      <span className="text-[11.5px] text-muted-foreground font-mono">
                        +{diffEntries.length - 2} more files
                      </span>
                    )}
                  </>
                )}
              </div>
            )}

            <div className="flex items-center justify-between gap-2 flex-wrap">
              <div className="font-mono text-[12px] text-secondary-foreground">
                {item.tool_id}{' '}
                <span className="text-muted-foreground font-normal">v{item.tool_version}</span>
              </div>
              <div className="flex items-center gap-1.5">
                {item.reversible !== undefined && (
                  <Badge variant={item.reversible ? 'outline' : 'destructive'}>
                    {item.reversible ? 'reversible' : 'irreversible'}
                  </Badge>
                )}
                {item.execution_location && (
                  <Badge variant="secondary" className="font-mono">
                    {item.execution_location}
                  </Badge>
                )}
              </div>
            </div>

            {item.reason && <div className="text-secondary-foreground">{item.reason}</div>}

            {item.target_binding && (
              <div className="font-mono text-[12px] text-muted-foreground break-all">
                Target: {item.target_binding}
              </div>
            )}

            {argKeys.length > 0 && (
              <details className="rounded-md border border-border bg-sidebar" open={argKeys.length <= 3}>
                <summary className="px-2.5 py-1.5 font-mono text-[11.5px] text-muted-foreground cursor-pointer select-none">
                  Arguments ({argKeys.length})
                </summary>
                <pre className="border-t border-border p-2 font-mono text-[11.5px] text-foreground overflow-x-auto max-h-28">
                  {JSON.stringify(item.arguments || {}, null, 2)}
                </pre>
              </details>
            )}

            <div className="flex items-center justify-between gap-2 text-[11.5px] font-mono text-muted-foreground flex-wrap tabular-nums">
              <span title={item.bound_hash}>Hash: sha256:{item.bound_hash.slice(0, 16)}…</span>
              <span>Expires: {parseUtcDate(item.expires_at).toLocaleTimeString()}</span>
            </div>

            <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 pt-1">
              <Input
                type="text"
                value={reasonVal}
                onChange={(e) =>
                  setRejectReasons((prev) => ({ ...prev, [item.approval_id]: e.target.value }))
                }
                placeholder="Optional rejection reason..."
                aria-label="Optional rejection reason"
                disabled={!authenticated || busy}
                className="flex-1 h-8 text-[12.5px]"
              />
              <div className="flex items-center gap-2 shrink-0">
                <Button
                  size="sm"
                  variant="secondary"
                  aria-busy={busy}
                  onClick={() => onApprove(item.task_id, item.approval_id)}
                  disabled={!authenticated || busy}
                  className="border-positive/30 bg-positive/12 text-positive hover:bg-positive/20"
                >
                  <Check size={14} strokeWidth={1.5} />
                  <span>Approve</span>
                </Button>
                <Button
                  size="sm"
                  variant="destructive"
                  aria-busy={busy}
                  onClick={() =>
                    onReject(
                      item.task_id,
                      item.approval_id,
                      reasonVal.trim() || 'Rejected by operator',
                    )
                  }
                  disabled={!authenticated || busy}
                >
                  <X size={14} strokeWidth={1.5} />
                  <span>Reject</span>
                </Button>
              </div>
            </div>
          </div>
        )
      })}

      {recentDecided.map((item) => (
        <div
          key={item.approval_id}
          className="rounded-lg border border-border bg-sidebar px-3 py-2 flex items-center justify-between gap-2 text-[12px] font-mono"
        >
          <span className="text-foreground truncate">{item.tool_id}</span>
          <Badge
            variant={
              item.status === 'approved' || item.status === 'consumed'
                ? 'positive'
                : 'destructive'
            }
          >
            {item.status.toUpperCase()}
          </Badge>
        </div>
      ))}
    </div>
  )
}
