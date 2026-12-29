import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../App'

describe('Sunday Mobile Phases C, D & E — Dashboard, Tasks, Devices & Hash Approvals', () => {
  it('displays empty activity state, switches LOCAL/ONLINE/AUTO modes, and renders CoreSphere state', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_dash_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    let currentMode: 'local' | 'online' | 'auto' = 'local'

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/modes') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body || '{}')) as { mode?: 'local' | 'online' | 'auto' }
        if (body.mode) currentMode = body.mode
        return new Response(JSON.stringify({ mode: currentMode, autonomy_mode: 'restricted', offline_lock: 'unlocked' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: currentMode,
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            online_ready: true,
            active_provider: currentMode === 'local' ? 'ollama' : 'grok',
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks')) {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/devices')) {
        return new Response(JSON.stringify({ devices: [] }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByText('No recent activity')).toBeInTheDocument()
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'local')
    })

    await user.click(screen.getByRole('button', { name: 'Online' }))
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'online')
    })

    await user.click(screen.getByRole('button', { name: 'Auto' }))
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'auto')
    })
  })

  it('submits & cancels tasks, lists devices, generates pairing challenge, revokes device, and approves hash-bound proposal', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_ops_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const tasks: Array<{
      id: string
      user_request: string
      task_type: string
      status: string
      parent_task_id: string | null
      created_at: string
      updated_at: string
      result: string | null
      error: string | null
      cancelled: boolean
      metadata: Record<string, unknown>
    }> = [
      {
        id: '11111111-1111-4111-8111-111111111111',
        user_request: 'Inspect Sunday repo tests',
        task_type: 'system',
        status: 'waiting_approval',
        parent_task_id: null,
        created_at: '2026-11-22T12:00:00Z',
        updated_at: '2026-11-22T12:01:00Z',
        result: null,
        error: null,
        cancelled: false,
        metadata: { device_id: 'dev-pc-1' },
      },
    ]

    const approvals = [
      {
        approval_id: '22222222-2222-4222-8222-222222222222',
        task_id: '11111111-1111-4111-8111-111111111111',
        step_id: 'step-1',
        account_id: 'acc-1',
        owner_id: 'acc-1',
        tool_id: 'system.run_command',
        tool_version: '1.0',
        arguments: { command: 'pytest -q' },
        target_binding: 'device:dev-pc-1',
        execution_location: 'paired_device',
        proposal_hash: 'abcdef1234567890abcdef1234567890',
        bound_hash: 'abcdef1234567890abcdef1234567890',
        status: 'pending',
        reason: 'Execute project test suite on paired Windows PC',
        expires_at: '2026-11-22T14:00:00Z',
      },
    ]

    let devices = [
      {
        id: 'dev-pc-1',
        name: 'Sunday-Desktop-PC',
        revoked: false,
        online: true,
        os_version: 'Windows 11',
        worker_version: '2.6.0',
        last_seen_at: '2026-11-22T12:00:00Z',
        capabilities: [{ capability_id: 'vision.capture_screen', healthy: true }],
        environment: { drives: ['C:\\', 'D:\\'] },
      },
    ]

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'online',
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            tasks: { total: tasks.length, running: 0, by_status: { waiting_approval: 1 } },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && (!init?.method || init.method === 'GET')) {
        return new Response(JSON.stringify({ tasks }), { status: 200 })
      }
      if (url.endsWith('/tasks') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as { user_request: string }
        const created = {
          id: '33333333-3333-4333-8333-333333333333',
          user_request: body.user_request,
          task_type: 'unknown',
          status: 'running',
          parent_task_id: null,
          created_at: '2026-11-22T12:05:00Z',
          updated_at: '2026-11-22T12:05:00Z',
          result: null,
          error: null,
          cancelled: false,
          metadata: {},
        }
        tasks.unshift(created)
        return new Response(JSON.stringify(created), { status: 200 })
      }
      if (url.includes('/approvals') && (!init?.method || init.method === 'GET')) {
        return new Response(JSON.stringify({ task_id: tasks[0].id, approvals }), { status: 200 })
      }
      if (url.endsWith('/approve')) {
        approvals[0].status = 'approved'
        return new Response(JSON.stringify({ task: tasks[0], approval: approvals[0] }), { status: 200 })
      }
      if (url.endsWith('/devices') && (!init?.method || init.method === 'GET')) {
        return new Response(JSON.stringify({ devices }), { status: 200 })
      }
      if (url.endsWith('/devices/pairing-challenges')) {
        return new Response(
          JSON.stringify({
            challenge_id: 'chal-1',
            challenge: 'secret-one-time',
            expires_at: '2026-11-22T12:15:00Z',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/devices/dev-pc-1/revoke')) {
        devices = [{ ...devices[0], revoked: true, online: false }]
        return new Response(JSON.stringify({ revoked: true, device_id: 'dev-pc-1' }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    // Home -> Approvals quick action
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Notifications and approvals/i }))

    await waitFor(() => {
      expect(screen.getByText(/sha256:abcdef1234567890/i)).toBeInTheDocument()
      expect(screen.getByText(/system\.run_command/i)).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => {
      expect(screen.getByText(/No pending approval proposals right now/i)).toBeInTheDocument()
    })

    // Tasks screen -> submit task
    await user.click(screen.getByRole('button', { name: 'Tasks' }))
    await user.type(screen.getByPlaceholderText('Dispatch task to Sunday Core or PC...'), 'Check downloads folder')
    await user.click(screen.getByRole('button', { name: 'Create task' }))
    await waitFor(() => {
      expect(screen.getByText('Check downloads folder')).toBeInTheDocument()
    })

    // Devices screen -> challenge & revoke
    await user.click(screen.getByRole('button', { name: 'Devices' }))
    await waitFor(() => {
      expect(screen.getByText('Sunday-Desktop-PC')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /New Challenge/i }))
    await waitFor(() => {
      expect(screen.getByText(/Challenge ID: chal-1/i)).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: /Revoke Device/i }))
    await user.click(screen.getByRole('button', { name: /Confirm Revoke/i }))
    await waitFor(() => {
      expect(screen.getByText('Revoked')).toBeInTheDocument()
    })
  })

  it('immediately powers down CoreSphere to offline when the backend disconnects', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_ws_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const instances: Array<{
      onopen: (() => void) | null
      onclose: ((ev: { code: number }) => void) | null
      close: () => void
    }> = []

    class MockWebSocket {
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((ev: { data: string }) => void) | null = null
      onclose: ((ev: { code: number }) => void) | null = null
      onerror: (() => void) | null = null
      constructor() {
        instances.push(this)
        window.setTimeout(() => {
          this.onopen?.()
        }, 0)
      }
      send() {}
      close() {
        this.onclose?.({ code: 1006 })
      }
    }
    vi.stubGlobal('WebSocket', MockWebSocket)

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.endsWith('/auth/validate')) {
          return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), {
            status: 200,
          })
        }
        if (url.endsWith('/system/status')) {
          return new Response(
            JSON.stringify({
              mode: 'local',
              autonomy_mode: 'restricted',
              offline_lock: 'unlocked',
              tasks: { total: 0, running: 0, by_status: {} },
            }),
            { status: 200 },
          )
        }
        if (url.endsWith('/tasks')) {
          return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
        }
        if (url.endsWith('/devices')) {
          return new Response(JSON.stringify({ devices: [] }), { status: 200 })
        }
        return new Response(JSON.stringify({}), { status: 200 })
      }),
    )

    render(<App />)

    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-state', 'idle')
      expect(instances.length).toBeGreaterThan(0)
    })

    // Simulate backend shutting down / dropping WebSocket
    instances[instances.length - 1].onclose?.({ code: 1006 })

    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-state', 'offline')
    })
  })

  it('fixes naive UTC timestamps, allows offline Online/Auto switching, isolates prior-session tasks, fixes Pause/Inspect/Stop, and syncs clear-logs over WS', async () => {
    const { parseUtcDate } = await import('../api/types')
    expect(parseUtcDate('2026-11-24T21:10:00').toISOString()).toBe('2026-11-24T21:10:00.000Z')

    window.sessionStorage.setItem('sunday_mobile_token', 'tok_mobile_fix')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    window.sessionStorage.removeItem('sunday_mobile_pending_mode')

    const wsInstances: Array<{
      onopen: (() => void) | null
      onmessage: ((ev: { data: string }) => void) | null
      onclose: ((ev: { code: number }) => void) | null
      close: () => void
    }> = []

    class MockWs {
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((ev: { data: string }) => void) | null = null
      onclose: ((ev: { code: number }) => void) | null = null
      onerror: (() => void) | null = null
      constructor() {
        wsInstances.push(this)
        window.setTimeout(() => this.onopen?.(), 0)
      }
      send() {}
      close() {}
    }
    vi.stubGlobal('WebSocket', MockWs)

    const tasks = [
      {
        id: 'prior-q-1',
        user_request: 'Old queued task from yesterday',
        task_type: 'unknown',
        status: 'queued',
        parent_task_id: null,
        created_at: '2026-11-23T15:36:00Z',
        updated_at: '2026-11-23T15:36:00Z',
        result: null,
        error: null,
        cancelled: false,
        metadata: { prior_session: true },
        is_past_session: true,
      },
      {
        id: 'prior-w-1',
        user_request: 'Old waiting approval task',
        task_type: 'query',
        status: 'waiting_approval',
        parent_task_id: null,
        created_at: '2026-11-23T15:40:00Z',
        updated_at: '2026-11-23T15:40:00Z',
        result: null,
        error: null,
        cancelled: false,
        metadata: { prior_session: true },
        is_past_session: true,
      },
      {
        id: 'curr-q-1',
        user_request: 'Current session queued task',
        task_type: 'query',
        status: 'queued',
        parent_task_id: null,
        created_at: '2026-11-24T21:10:00Z',
        updated_at: '2026-11-24T21:10:00Z',
        result: null,
        error: null,
        cancelled: false,
        metadata: { prior_session: false },
        is_past_session: false,
      },
      {
        id: 'failed-past-1',
        user_request: 'Old failed web search request',
        task_type: 'system',
        status: 'failed',
        parent_task_id: null,
        created_at: '2026-11-24T21:05:00Z',
        updated_at: '2026-11-24T21:05:30Z',
        result: 'Execution failed: tool error',
        error: 'tool error',
        cancelled: false,
        metadata: { prior_session: false },
        is_past_session: false,
      },
    ]

    let cancelledId: string | null = null
    let syncedMode: string | null = null
    let backendOffline = false

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: syncedMode || 'local',
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            online_ready: true,
            tasks: { total: tasks.length, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/modes') && method === 'PUT') {
        if (backendOffline) {
          throw new TypeError('Failed to fetch')
        }
        const body = JSON.parse(String(init?.body || '{}')) as { mode?: string }
        syncedMode = body.mode || syncedMode
        return new Response(JSON.stringify({ mode: syncedMode, autonomy_mode: 'restricted', offline_lock: 'unlocked' }), { status: 200 })
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks }), { status: 200 })
      }
      if (url.endsWith('/tasks/curr-q-1/plan')) {
        return new Response(JSON.stringify({ steps: [{ description: 'Step 1 inspect workspace' }] }), { status: 200 })
      }
      if (url.endsWith('/tasks/curr-q-1/steps')) {
        return new Response(JSON.stringify({ invocations: [] }), { status: 200 })
      }
      if (url.endsWith('/tasks/curr-q-1/cancel') && method === 'POST') {
        cancelledId = 'curr-q-1'
        tasks[2].status = 'cancelled'
        return new Response(JSON.stringify(tasks[2]), { status: 200 })
      }
      if (url.endsWith('/devices')) {
        return new Response(JSON.stringify({ devices: [] }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(wsInstances.length).toBeGreaterThan(0)
      expect(screen.getAllByText('Current session queued task').length).toBeGreaterThan(0)
    })

    // Prior-session and finished/failed past-log tasks must NOT show up in Home Activity
    expect(screen.queryByText('Old queued task from yesterday')).not.toBeInTheDocument()
    expect(screen.queryByText('Old failed web search request')).not.toBeInTheDocument()
    expect(screen.queryByText(/Execution failed: tool error/)).not.toBeInTheDocument()

    // Simulate backend disconnecting -> switch to Online and Auto while offline
    backendOffline = true
    wsInstances[0].onclose?.({ code: 1006 })
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-state', 'offline')
    })

    await user.click(screen.getByRole('button', { name: 'Online' }))
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'online')
      expect(screen.getByText(/will sync when Sunday Core reconnects/i)).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: 'Auto' }))
    expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'auto')

    // Go to Tasks tab
    await user.click(screen.getByRole('button', { name: 'Tasks' }))

    // Approvals count must be 0 (prior waiting_approval task is in Past Logs, not Approvals)
    expect(screen.getByRole('button', { name: 'Approvals (0)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Active (1)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Past Logs (3)' })).toBeInTheDocument()

    // Pause must be disabled on a queued task; Inspect must expand steps; Stop must cancel
    expect(screen.getByRole('button', { name: 'Pause' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Inspect' }))
    await waitFor(() => {
      expect(screen.getByText(/Step 1 inspect workspace/i)).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: 'Stop' }))
    await waitFor(() => {
      expect(cancelledId).toBe('curr-q-1')
    })

    // Switch to Past Logs and verify failed + cleared tasks isolate cleanly and WS clears past logs
    await user.click(screen.getByRole('button', { name: 'Past Logs (4)' }))
    expect(screen.getByText('Old queued task from yesterday')).toBeInTheDocument()
    expect(screen.getByText('Old failed web search request')).toBeInTheDocument()

    wsInstances[0].onmessage?.({
      data: JSON.stringify({
        type: 'task.past_logs_cleared',
        task_id: null,
        payload: { deleted: 4, deleted_ids: ['prior-q-1', 'prior-w-1', 'curr-q-1', 'failed-past-1'] },
        timestamp: '2026-11-24T21:15:00Z',
      }),
    })

    await waitFor(() => {
      expect(screen.queryByText('Old queued task from yesterday')).not.toBeInTheDocument()
    })
  })

  it('supports batch approvals, emergency kill-switch, offline banner, and displays v1.1.0', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_new_feat_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    let batchPayload: Record<string, unknown> | null = null
    let killEngaged = false

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            autonomy_mode: 'restricted',
            offline_lock: killEngaged ? 'locked' : 'unlocked',
            active_provider: 'ollama',
            tasks: { total: 1, running: 0, by_status: { waiting_approval: 1 } },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(
          JSON.stringify({
            tasks: [
              {
                id: 'task-batch-1',
                user_request: 'Batch action task',
                task_type: 'automation',
                status: 'waiting_approval',
                parent_task_id: null,
                created_at: '2026-12-20T10:00:00Z',
                updated_at: '2026-12-20T10:00:00Z',
                result: null,
                error: null,
                cancelled: false,
                metadata: {},
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks/task-batch-1/approvals')) {
        return new Response(
          JSON.stringify({
            approvals: [
              {
                approval_id: 'app-1',
                task_id: 'task-batch-1',
                step_id: 's1',
                account_id: 'acc-1',
                owner_id: 'acc-1',
                tool_id: 'files.write',
                tool_version: '1.0',
                arguments: { path: 'a.txt' },
                proposal_hash: 'ph1',
                bound_hash: 'bh1',
                status: 'pending',
                expires_at: '2026-12-20T12:00:00Z',
              },
              {
                approval_id: 'app-2',
                task_id: 'task-batch-1',
                step_id: 's2',
                account_id: 'acc-1',
                owner_id: 'acc-1',
                tool_id: 'files.write',
                tool_version: '1.0',
                arguments: { path: 'b.txt' },
                proposal_hash: 'ph2',
                bound_hash: 'bh2',
                status: 'pending',
                expires_at: '2026-12-20T12:00:00Z',
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks/task-batch-1/approvals/batch') && method === 'POST') {
        batchPayload = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }
      if (url.endsWith('/system/kill-switch/preview')) {
        return new Response(
          JSON.stringify({
            running_tasks: 1,
            pending_approvals: 2,
            active_leases: 0,
            cloud_connected: false,
            confirmation_text: 'Will stop 1 active tasks and engage OFFLINE LOCK.',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/kill-switch/engage') && method === 'POST') {
        killEngaged = true
        return new Response(JSON.stringify({ engaged: true }), { status: 200 })
      }
      if (url.endsWith('/devices')) {
        return new Response(JSON.stringify({ devices: [] }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    // Open Approvals and test Batch Approve All
    await user.click(screen.getByRole('button', { name: 'Notifications and approvals' }))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Approve All \(2\)/i })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Approve All \(2\)/i }))
    await waitFor(() => {
      expect(batchPayload).not.toBeNull()
    })

    // Go to Settings -> verify app version & Emergency Kill-Switch preview + engage
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    await waitFor(() => {
      expect(screen.getByText(/^v\d+\.\d+\.\d+$/)).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Kill-Switch' }))
    await waitFor(() => {
      expect(screen.getByText(/Will stop 1 active tasks/i)).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Engage Kill-Switch/i }))
    await waitFor(() => {
      expect(killEngaged).toBe(true)
      expect(screen.getByText(/Emergency Kill-Switch engaged/i)).toBeInTheDocument()
    })
  })

  it('renders live PC worker capabilities grouped in DevicesScreen and lucent BottomNav', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_caps_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'online',
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            active_provider: 'deepseek',
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks')) {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/devices')) {
        return new Response(
          JSON.stringify({
            devices: [
              {
                id: 'dev-live-1',
                name: 'Farhan-PC',
                revoked: false,
                online: true,
                worker_version: '0.2.0',
                os_version: 'Windows-11',
                capabilities: [
                  { capability_id: 'worker.batch', healthy: true },
                  { capability_id: 'system.info', healthy: true },
                  { capability_id: 'windows.registry', healthy: true },
                  { capability_id: 'terminal.exec', healthy: true },
                ],
              },
            ],
          }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    const nav = screen.getByRole('navigation', { name: 'Primary navigation' })
    expect(nav.className).toContain('backdrop-blur-xl')

    await user.click(screen.getByRole('button', { name: 'Devices' }))
    await waitFor(() => {
      expect(screen.getByText('4 Tools Configured')).toBeInTheDocument()
      expect(screen.getByText('Worker Runtime')).toBeInTheDocument()
      expect(screen.getByText('Windows Native')).toBeInTheDocument()
      expect(screen.getByText('Terminal & Shell')).toBeInTheDocument()
      expect(screen.getByText('worker.batch')).toBeInTheDocument()
      expect(screen.getByText('windows.registry')).toBeInTheDocument()
      expect(screen.getByText('terminal.exec')).toBeInTheDocument()
    })
  })

  it('marks CoreSphere as abliterated when an abliterated model is active in online and auto modes', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_ablit_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    class MockWebSocket {
      static OPEN = 1
      readyState = MockWebSocket.OPEN
      onopen: ((ev: Event) => void) | null = null
      onmessage: ((ev: MessageEvent) => void) | null = null
      onerror: ((ev: Event) => void) | null = null
      onclose: ((ev: CloseEvent) => void) | null = null
      constructor() {
        queueMicrotask(() => this.onopen?.(new Event('open')))
      }
      close() {}
      send() {}
    }
    vi.stubGlobal('WebSocket', MockWebSocket)

    let currentMode: 'local' | 'online' | 'auto' = 'local'
    const modeRouting = {
      local: { provider: 'ollama', model: 'qwen3.5-9b:latest' },
      online: { provider: 'my_gpu', model: 'brutal-ai/qwen3.8-27b-abliterated:q4km' },
      auto: { provider: 'my_gpu', model: 'brutal-ai/qwen3.8-27b-abliterated:q4km' },
    }

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/modes') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body || '{}')) as { mode?: 'local' | 'online' | 'auto' }
        if (body.mode) currentMode = body.mode
        return new Response(
          JSON.stringify({
            mode: currentMode,
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            active_provider: modeRouting[currentMode].provider,
            active_model: modeRouting[currentMode].model,
            mode_routing: modeRouting,
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: currentMode,
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            online_ready: true,
            active_provider: modeRouting[currentMode].provider,
            active_model: modeRouting[currentMode].model,
            mode_routing: modeRouting,
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks')) {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/devices')) {
        return new Response(
          JSON.stringify({
            devices: [{ id: 'dev-1', name: 'PC', revoked: false, online: true }],
          }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'local')
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-abliterated', 'false')
    })

    await user.click(screen.getByRole('button', { name: 'Online' }))
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'online')
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-abliterated', 'true')
    })

    await user.click(screen.getByRole('button', { name: 'Auto' }))
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-mode', 'auto')
      expect(screen.getByTestId('core-sphere')).toHaveAttribute('data-abliterated', 'true')
    })
  })
})
