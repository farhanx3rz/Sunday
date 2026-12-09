import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { apiClient, setApiBaseUrl, setUnauthorizedHandler } from '../services/apiClient'
import { ApprovalsTray } from '../components/ApprovalsTray'
import { SystemSecurityPanel } from '../components/SystemSecurityPanel'
import type { PairedDevice, ProposalApproval } from '../types'

vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn().mockRejectedValue(new Error('No Tauri runtime')),
  isTauri: () => false,
}))

describe('Unified apiClient, Hash-Bound ApprovalsTray & Device Environment UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    window.sessionStorage.clear()
    setUnauthorizedHandler(null)
    setApiBaseUrl('http://127.0.0.1:8000')
  })

  it('attaches Bearer token from sessionStorage without touching localStorage and fires 401 handler', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'tok_unified_123')
    const onUnauth = vi.fn()
    setUnauthorizedHandler(onUnauth)

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'expired' }), { status: 401 }))
    vi.stubGlobal('fetch', fetchMock)

    const resOk = await apiClient.getJson<{ ok: boolean }>('/system/status')
    expect(resOk.ok).toBe(true)
    expect(fetchMock).toHaveBeenCalledWith(
      'http://127.0.0.1:8000/system/status',
      expect.objectContaining({
        method: 'GET',
        headers: expect.objectContaining({
          Authorization: 'Bearer tok_unified_123',
        }),
      }),
    )

    await expect(apiClient.getJson('/tasks')).rejects.toMatchObject({ status: 401 })
    expect(onUnauth).toHaveBeenCalledTimes(1)

    if (typeof window.localStorage !== 'undefined' && typeof window.localStorage.getItem === 'function') {
      expect(window.localStorage.length).toBe(0)
    }
  })

  it('renders pending hash-bound proposal and handles Approve & Reject callbacks', async () => {
    const onApprove = vi.fn()
    const onReject = vi.fn()
    const pending: ProposalApproval = {
      approval_id: 'appr-1111',
      task_id: 'task-2222',
      step_id: 'step-1',
      account_id: 'acc-1',
      owner_id: 'acc-1',
      tool_id: 'files.delete',
      tool_version: '1.0.0',
      arguments: { path: 'C:\\Users\\Developer\\Desktop\\old.txt' },
      target_binding: 'file:C:\\Users\\Developer\\Desktop\\old.txt',
      execution_location: 'paired_device',
      proposal_hash: 'a'.repeat(64),
      bound_hash: 'f'.repeat(64),
      status: 'pending',
      reason: 'Deleting file requires explicit approval in Restricted mode',
      expires_at: new Date(Date.now() + 600_000).toISOString(),
    }

    render(
      <ApprovalsTray
        approvals={[pending]}
        authenticated={true}
        onApprove={onApprove}
        onReject={onReject}
      />,
    )

    expect(screen.getByText(/Hash-Bound Proposal Approvals \(1 pending\)/i)).toBeInTheDocument()
    expect(screen.getByText(/files\.delete/)).toBeInTheDocument()
    expect(screen.getByText(/sha256:ffffffffffffffff/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(onApprove).toHaveBeenCalledWith('task-2222', 'appr-1111'))

    const reasonInput = screen.getByPlaceholderText('Optional rejection reason...')
    fireEvent.change(reasonInput, { target: { value: 'Keep that file' } })
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(onReject).toHaveBeenCalledWith('task-2222', 'appr-1111', 'Keep that file'))
  })

  it('displays worker DeviceEnvironment home path and drives in SystemSecurityPanel', () => {
    const devices: PairedDevice[] = [
      {
        id: 'dev-999',
        name: 'Sunday-Local-Worker',
        revoked: false,
        online: true,
        credential_epoch: 2,
        capabilities: [{ capability_id: 'system.run_command', healthy: true }],
        environment: {
          os_name: 'windows',
          user_home: 'C:\\Users\\Developer',
          drives: ['C:\\', 'D:\\'],
        },
      },
    ]

    render(
      <SystemSecurityPanel
        authenticated={true}
        connected={true}
        backendUrl="http://127.0.0.1:8000"
        status={null}
        modes={{ mode: 'local', offline_lock: 'unlocked', autonomy_mode: 'restricted' }}
        securityStatus={null}
        pairedDevices={devices}
        onModeChange={() => {}}
        onRequestLock={() => {}}
        onRequestUnlock={() => {}}
        onRefreshSecurity={() => {}}
        onLogout={() => {}}
      />,
    )

    expect(screen.getByText('Sunday-Local-Worker')).toBeInTheDocument()
    expect(screen.getByText(/home: C:\\Users\\Developer/)).toBeInTheDocument()
    expect(screen.getByText(/drives: C:\\, D:\\/)).toBeInTheDocument()
  })
})
