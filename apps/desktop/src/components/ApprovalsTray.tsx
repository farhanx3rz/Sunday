import React, { useState } from 'react'
import { Check, ShieldAlert, X } from 'lucide-react'
import { parseUtcDate, type ProposalApproval } from '../types'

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

  if (!approvals || approvals.length === 0) {
    return null
  }

  const pendingApprovals = approvals.filter((a) => a.status === 'pending')
  const recentDecided = approvals.filter((a) => a.status !== 'pending').slice(0, 3)

  return (
    <div
      className="rounded-xl border border-[#f5a623]/25 bg-[#f5a623]/[0.05] p-4 flex flex-col gap-3"
      data-testid="approvals-tray"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert size={16} strokeWidth={1.5} className="text-[#f5a623] shrink-0" />
          <span className="text-[13px] font-medium text-[#f5a623] tabular-nums">
            Hash-Bound Proposal Approvals ({pendingApprovals.length} pending)
          </span>
        </div>
        {pendingApprovals.length > 1 && (
          <button
            type="button"
            disabled={!authenticated}
            onClick={() => {
              pendingApprovals.forEach((p) => {
                void onApprove(p.task_id, p.approval_id)
              })
            }}
            className="px-2.5 py-1 rounded-md border border-[#4cc38a]/30 bg-[#4cc38a]/12 text-[#4cc38a] hover:bg-[#4cc38a]/20 text-[11.5px] font-medium disabled:opacity-40 transition-colors"
          >
            Batch Approve All ({pendingApprovals.length})
          </button>
        )}
      </div>

      {pendingApprovals.map((item) => {
        const busy = busyApprovalId === item.approval_id
        const reasonVal = rejectReasons[item.approval_id] ?? ''
        const fallbackSummary =
          item.human_summary ||
          `Action requires operator review${item.target_binding ? ` on ${item.target_binding}` : ''}`
        return (
          <div
            key={item.approval_id}
            className="rounded-lg border border-border bg-card p-3.5 flex flex-col gap-2.5 text-[12.5px]"
          >
            <div className="text-[13px] font-medium text-foreground">{fallbackSummary}</div>
            {item.impact_preview && (
              <div className="text-[12px] text-[#f5a623]/90">{item.impact_preview}</div>
            )}
            {item.simulated_evidence && (
              <div
                data-testid={`shadow-evidence-${item.approval_id}`}
                className="rounded-lg border border-sky-400/25 bg-sky-400/[0.06] px-3 py-2 flex flex-col gap-1 text-[11.5px] text-sky-100"
              >
                <div className="flex items-center justify-between gap-2 font-medium text-sky-200">
                  <span>Shadow Dry-Run Preview</span>
                  <span className="font-mono text-[10.5px] px-1.5 py-0.5 rounded bg-sky-500/15">
                    {item.simulated_evidence.predicted_verification_passed === false ? 'PREDICTED FAIL' : 'PREDICTED PASS'}
                  </span>
                </div>
                {item.simulated_evidence.approval_summary && (
                  <div className="text-sky-100/90">{item.simulated_evidence.approval_summary}</div>
                )}
                {item.simulated_evidence.diff_previews && Object.keys(item.simulated_evidence.diff_previews).length > 0 && (
                  <pre className="text-[11px] font-mono bg-background rounded p-2 overflow-x-auto text-foreground/90 max-h-24 border border-border">
                    {Object.entries(item.simulated_evidence.diff_previews)
                      .slice(0, 2)
                      .map(([file, diff]) => `${file}:\n${diff}`)
                      .join('\n\n')}
                  </pre>
                )}
              </div>
            )}
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <div className="font-mono text-[11.5px] text-secondary-foreground">
                {item.tool_id} <span className="text-muted-foreground font-normal">v{item.tool_version}</span>
              </div>
              <div className="flex items-center gap-1.5">
                {item.reversible !== undefined && (
                  <span className="px-2 py-0.5 rounded-md border border-border bg-secondary text-[11px] text-muted-foreground">
                    {item.reversible ? 'reversible' : 'irreversible'}
                  </span>
                )}
                {item.execution_location && (
                  <span className="px-2 py-0.5 rounded-md border border-border bg-secondary font-mono text-[11px] text-muted-foreground">
                    {item.execution_location}
                  </span>
                )}
              </div>
            </div>

            {item.reason && <div className="text-[#a1a1a6]">{item.reason}</div>}

            {item.target_binding && (
              <div className="font-mono text-[11.5px] text-muted-foreground break-all">
                Target: {item.target_binding}
              </div>
            )}

            <pre className="rounded-md border border-border bg-background p-2 font-mono text-[11.5px] text-foreground/85 overflow-x-auto max-h-28">
              {JSON.stringify(item.arguments || {}, null, 2)}
            </pre>

            <div className="flex items-center justify-between gap-2 text-[11px] font-mono text-muted-foreground flex-wrap tabular-nums">
              <span title={item.bound_hash}>Hash: sha256:{item.bound_hash.slice(0, 16)}…</span>
              <span>Expires: {parseUtcDate(item.expires_at).toLocaleTimeString()}</span>
            </div>

            <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 pt-1">
              <input
                type="text"
                value={reasonVal}
                onChange={(e) =>
                  setRejectReasons((prev) => ({ ...prev, [item.approval_id]: e.target.value }))
                }
                placeholder="Optional rejection reason..."
                disabled={!authenticated || busy}
                className="sunday-input flex-1 px-3 py-1.5 rounded-lg text-[12px] text-foreground placeholder:text-muted-foreground"
              />
              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  onClick={() => onApprove(item.task_id, item.approval_id)}
                  disabled={!authenticated || busy}
                  className="px-3 py-1.5 rounded-lg border border-[#4cc38a]/30 bg-[#4cc38a]/12 text-[#4cc38a] hover:bg-[#4cc38a]/20 font-medium flex items-center gap-1.5 disabled:opacity-40 transition-colors"
                >
                  <Check size={14} strokeWidth={1.5} />
                  Approve
                </button>
                <button
                  type="button"
                  onClick={() =>
                    onReject(
                      item.task_id,
                      item.approval_id,
                      reasonVal.trim() || 'Rejected by operator',
                    )
                  }
                  disabled={!authenticated || busy}
                  className="px-3 py-1.5 rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/12 text-[#f28b8f] hover:bg-[#e5484d]/20 font-medium flex items-center gap-1.5 disabled:opacity-40 transition-colors"
                >
                  <X size={14} strokeWidth={1.5} />
                  Reject
                </button>
              </div>
            </div>
          </div>
        )
      })}

      {recentDecided.map((item) => (
        <div
          key={item.approval_id}
          className="rounded-lg border border-border bg-background px-3 py-2 flex items-center justify-between gap-2 text-[11.5px] font-mono"
        >
          <span className="text-foreground/85 truncate">{item.tool_id}</span>
          <span
            className={
              item.status === 'approved' || item.status === 'consumed'
                ? 'text-emerald-300'
                : 'text-[#ff9b8e]'
            }
          >
            {item.status.toUpperCase()}
          </span>
        </div>
      ))}
    </div>
  )
}
