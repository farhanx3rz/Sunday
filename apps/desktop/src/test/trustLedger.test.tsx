import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { TrustLedgerPanel } from '../components/TrustLedgerPanel'
import { ApprovalsTray } from '../components/ApprovalsTray'
import type { ProposalApproval } from '../types'

describe('TrustLedgerPanel & Shadow Evidence UI', () => {
  const originalFetch = global.fetch

  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    global.fetch = originalFetch
  })

  it('renders autonomy cards, hash chain status, calibration summary, and supports Demote and Kill Switch', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/system/autonomy') && (!init?.method || init.method === 'GET')) {
        return new Response(
          JSON.stringify({
            cards: [
              {
                category: 'files_mutation',
                level: 2,
                level_label: 'L2',
                score: 0.94,
                sample_size: 14,
                clean_streak: 12,
                last_n: [1, 1, 1, 1],
                trend: 'improving',
                recommendation: '8 clean outcomes needed for L3',
                demotion_notice: null,
                post_graduation_total: 2,
                post_graduation_failure_rate: 0.0,
                updated_at: '2026-11-24T00:00:00Z',
              },
            ],
            verification: { valid: true, entries: 15, head_hash: 'abc123' },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      }
      if (url.endsWith('/system/calibration')) {
        return new Response(
          JSON.stringify({
            sample_size: 48,
            brier_score: 0.0812,
            naive_baseline_brier: 0.25,
            beats_baseline: true,
            ece: 0.041,
            per_class: {},
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      }
      if (url.endsWith('/system/autonomy/files_mutation/demote') && init?.method === 'POST') {
        return new Response(JSON.stringify({ category: 'files_mutation', new_level: 1 }), { status: 200 })
      }
      if (url.endsWith('/system/autonomy/kill-switch') && init?.method === 'POST') {
        return new Response(JSON.stringify({ demoted_count: 1 }), { status: 200 })
      }
      return new Response('{}', { status: 404 })
    })
    global.fetch = fetchMock as unknown as typeof fetch

    render(<TrustLedgerPanel backendUrl="http://127.0.0.1:8000" authenticated={true} />)

    await waitFor(() => {
      expect(screen.getByTestId('trust-ledger-panel')).toBeTruthy()
      expect(screen.getByTestId('autonomy-card-files_mutation')).toBeTruthy()
      expect(screen.getByText('HASH CHAIN VERIFIED (15)')).toBeTruthy()
      expect(screen.getByTestId('calibration-summary')).toBeTruthy()
      expect(screen.getByText(/0\.0812/)).toBeTruthy()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Demote' }))
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        'http://127.0.0.1:8000/system/autonomy/files_mutation/demote',
        expect.objectContaining({ method: 'POST' })
      )
    })

    fireEvent.click(screen.getByRole('button', { name: /Kill Switch/i }))
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        'http://127.0.0.1:8000/system/autonomy/kill-switch',
        expect.objectContaining({ method: 'POST' })
      )
    })
  })

  it('renders simulated shadow evidence inside ApprovalsTray', () => {
    const approvals: ProposalApproval[] = [
      {
        approval_id: 'apr-shadow-1',
        task_id: 'task-1',
        step_id: 'step-1',
        account_id: 'acc-1',
        owner_id: 'usr-1',
        tool_id: 'files.write_file',
        tool_version: '1.0',
        arguments: { path: 'notes.txt' },
        proposal_hash: 'ph1',
        bound_hash: 'bh1',
        status: 'pending',
        expires_at: '2026-12-01T00:00:00Z',
        human_summary: 'Write notes.txt',
        simulated_evidence: {
          sandbox_isolated: true,
          predicted_verification_passed: true,
          approval_summary: 'Shadow simulation (files_mutation): +1 created, ~0 modified, -0 deleted; predicted verification: PASS.',
          files_created: ['notes.txt'],
          diff_previews: { 'notes.txt': '+hello shadow' },
        },
      },
    ]

    render(
      <ApprovalsTray
        approvals={approvals}
        authenticated={true}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    )

    expect(screen.getByTestId('shadow-evidence-apr-shadow-1')).toBeTruthy()
    expect(screen.getByText('Shadow Dry-Run Preview')).toBeTruthy()
    expect(screen.getByText('PREDICTED PASS')).toBeTruthy()
    expect(screen.getByText(/\+hello shadow/)).toBeTruthy()
  })
})
