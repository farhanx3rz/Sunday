import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { NeuralBrainVisualizer, type NeuralBrainVisualizerProps } from '../components/NeuralBrainVisualizer'
import { Sidebar } from '../components/Sidebar'
import App from '../App'
import type { Task } from '../types'

const mockInvoke = vi.fn()
vi.mock('@tauri-apps/api/core', () => ({
  invoke: (...args: unknown[]) => mockInvoke(...args),
  isTauri: () => false,
}))

class MockWebSocket {
  static OPEN = 1
  static CLOSED = 3
  readyState = MockWebSocket.OPEN
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null

  constructor(public url: string, public protocols?: string | string[]) {
    queueMicrotask(() => {
      this.onopen?.(new Event('open'))
    })
  }

  close() {
    this.readyState = MockWebSocket.CLOSED
  }

  send() {}
}

function makeVisualizerProps(overrides: Partial<NeuralBrainVisualizerProps> = {}): NeuralBrainVisualizerProps {
  return {
    visualizer: 'IDLE',
    connected: true,
    authenticated: true,
    status: {
      mode: 'local',
      offline_lock: 'unlocked',
      tasks: {
        total: 0,
        running: 0,
        by_status: {},
      },
    },
    modes: { mode: 'local', offline_lock: 'unlocked' },
    tasks: [],
    modelInfo: {
      eligible: true,
      provider: 'ollama',
      model: 'qwen3.5:9b',
      is_local: true,
      reason: 'local-first routing active',
    },
    modelHealth: {
      healthy: true,
      providers: {},
    },
    routingPrefs: {
      prefer_local: true,
      allow_cloud_fallback: false,
      strict_privacy: true,
    },
    securityStatus: {
      offline_lock: 'unlocked',
      enforcement_level: 'app_level',
      os_firewall_active: false,
      firewall_rules: [],
      blocked_egress_count: 0,
      blocked_requests: [],
      last_changed: null,
    },
    wsEventCount: 0,
    onNavigate: vi.fn(),
    onModeChange: vi.fn(),
    onRequestLockToggle: vi.fn(),
    onFocusCommand: vi.fn(),
    onScrollToActivity: vi.fn(),
    ...overrides,
  }
}

describe('NeuralBrainVisualizer', () => {
  it('renders honest IDLE state without invented modules or fake metrics', () => {
    render(<NeuralBrainVisualizer {...makeVisualizerProps()} />)

    const pill = screen.getByTestId('visualizer-status-pill')
    expect(pill).toHaveTextContent(/Ready/)
    expect(screen.getByText('Idle and waiting for your next command.')).toBeInTheDocument()

    // Real subsystem pods are present
    expect(screen.getByText('Task Orchestrator')).toBeInTheDocument()
    expect(screen.getByText('Model Gateway')).toBeInTheDocument()
    expect(screen.getByText('Routing Policy')).toBeInTheDocument()
    expect(screen.getByText('Operating Mode')).toBeInTheDocument()
    expect(screen.getByText('Offline Lock Guard')).toBeInTheDocument()
    expect(screen.getByText('Event Telemetry')).toBeInTheDocument()

    // Unimplemented modules and fake percentages must NOT exist
    expect(screen.queryByText('Memory')).not.toBeInTheDocument()
    expect(screen.queryByText('Knowledge')).not.toBeInTheDocument()
    expect(screen.queryByText('Agents')).not.toBeInTheDocument()
    expect(screen.queryByText('37%')).not.toBeInTheDocument()
  })

  it('transitions accurately across THINKING, EXECUTING, and ERROR states', () => {
    const base = makeVisualizerProps()
    const { rerender } = render(<NeuralBrainVisualizer {...base} visualizer="THINKING" />)
    expect(screen.getByTestId('visualizer-status-pill')).toHaveTextContent(/Thinking/)
    expect(screen.getByText('Planning and routing your request.')).toBeInTheDocument()

    rerender(
      <NeuralBrainVisualizer
        {...base}
        visualizer="EXECUTING"
        status={{ mode: 'local', offline_lock: 'unlocked', tasks: { total: 1, running: 2, by_status: { running: 2 } } }}
      />,
    )
    expect(screen.getByTestId('visualizer-status-pill')).toHaveTextContent(/Executing/)
    expect(screen.getByText('2 tasks running now.')).toBeInTheDocument()

    rerender(<NeuralBrainVisualizer {...base} visualizer="ERROR" />)
    expect(screen.getByTestId('visualizer-status-pill')).toHaveTextContent(/Attention/)
    expect(screen.getByText('The last task reported an error.')).toBeInTheDocument()
  })

  it('triggers real subsystem callbacks when pods and mode buttons are clicked', () => {
    const props = makeVisualizerProps()
    render(<NeuralBrainVisualizer {...props} />)

    fireEvent.click(screen.getByText('Task Orchestrator'))
    expect(props.onFocusCommand).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByText('Model Gateway'))
    expect(props.onNavigate).toHaveBeenCalledWith('models')

    fireEvent.click(screen.getByRole('button', { name: /^online$/i }))
    expect(props.onModeChange).toHaveBeenCalledWith('online')

    fireEvent.click(screen.getByText('Offline Lock Guard'))
    expect(props.onRequestLockToggle).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByText('Event Telemetry'))
    expect(props.onScrollToActivity).toHaveBeenCalledTimes(1)
  })

  it('keeps Blue Visualizer powered down when locked in online mode even with THINKING or EXECUTING task states', () => {
    const props = makeVisualizerProps({
      visualizer: 'THINKING',
      intelligenceMode: 'online',
      modes: { mode: 'online', offline_lock: 'locked' },
      status: {
        mode: 'online',
        offline_lock: 'locked',
        tasks: { total: 7, running: 0, by_status: { created: 7 } },
      },
    })
    render(<NeuralBrainVisualizer {...props} />)

    const hero = screen.getByLabelText('Sunday Neural Thinking Visualizer')
    expect(hero).toHaveAttribute('data-intelligence-mode', 'online')
    expect(hero).toHaveAttribute('data-core-state', 'offline')
    expect(screen.getByTestId('visualizer-status-pill')).toHaveTextContent(/Powered down/)
    expect(screen.getByText('Offline Lock is active. Online intelligence is powered down.')).toBeInTheDocument()
  })
})

describe('Sidebar', () => {
  it('renders only implemented navigation items and handles selection & collapse', () => {
    const onSelectSection = vi.fn()
    const onToggleCollapse = vi.fn()

    render(
      <Sidebar
        activeSection="dashboard"
        onSelectSection={onSelectSection}
        collapsed={false}
        onToggleCollapse={onToggleCollapse}
        connected={true}
        authenticated={true}
        mode="local"
        offlineLock="unlocked"
        runningTasks={0}
      />,
    )

    expect(screen.getByRole('button', { name: 'Dashboard' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Tasks' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Memory Graph' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Models & Routing' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'System & Security' })).toBeInTheDocument()

    expect(screen.queryByRole('button', { name: 'Memory' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Knowledge' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Tools' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Agents' })).not.toBeInTheDocument()

    expect(screen.getByText('Sunday Active')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Models & Routing' }))
    expect(onSelectSection).toHaveBeenCalledWith('models')

    fireEvent.click(screen.getByRole('button', { name: /Collapse sidebar|Expand sidebar/i }))
    expect(onToggleCollapse).toHaveBeenCalledTimes(1)
  })
})

describe('App Authenticated Dashboard Integration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.sessionStorage.clear()
    mockInvoke.mockImplementation(async () => null)
    vi.stubGlobal('WebSocket', MockWebSocket)
    window.HTMLElement.prototype.scrollIntoView = vi.fn()
  })

  afterEach(() => {
    window.sessionStorage.clear()
    vi.unstubAllGlobals()
  })

  it('loads dashboard telemetry, submits a real task, and handles OFFLINE LOCK modal flow', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_123')

    let currentLock: 'locked' | 'unlocked' = 'unlocked'
    let tasksDb: Task[] = []

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            offline_lock: currentLock,
            tasks: {
              total: tasksDb.length,
              running: 0,
              by_status: tasksDb.length ? { queued: tasksDb.length } : {},
            },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: tasksDb }), { status: 200 })
      }
      if (url.endsWith('/tasks') && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}'))
        const created: Task = {
          id: 'task_abc123',
          user_request: body.user_request,
          task_type: body.task_type || 'query',
          status: 'queued',
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        }
        tasksDb = [created, ...tasksDb]
        return new Response(JSON.stringify(created), { status: 201 })
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: 'ollama',
            selected_model: 'qwen3.5:9b',
            is_local: true,
            reason: 'local policy default',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(
          JSON.stringify({ prefer_local: true, allow_cloud_fallback: false, strict_privacy: true }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models')) {
        return new Response(JSON.stringify({ providers: [], models: [] }), { status: 200 })
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: {} }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock') && method === 'GET') {
        return new Response(
          JSON.stringify({
            offline_lock: currentLock,
            enforcement_level: 'app_level',
            os_firewall_active: false,
            firewall_rules: [],
            blocked_egress_count: 0,
            blocked_requests: [],
            last_changed: null,
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/modes') && (method === 'PUT' || method === 'POST')) {
        const body = JSON.parse(String(init?.body || '{}'))
        if (body.offline_lock) {
          currentLock = body.offline_lock
        }
        return new Response(
          JSON.stringify({ mode: body.mode || 'local', offline_lock: currentLock }),
          { status: 200 },
        )
      }

      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // Dashboard loads authenticated with user's token name and visualizer
    await waitFor(() => {
      expect(screen.getByTestId('visualizer-status-pill')).toBeInTheDocument()
    })
    expect(screen.getByTestId('visualizer-status-pill')).toHaveTextContent(/Ready/)
    expect(screen.getByText('Idle and waiting for your next command.')).toBeInTheDocument()
    expect(screen.getByText(/Farhan/)).toBeInTheDocument()

    // Submit a real task
    const input = screen.getByPlaceholderText('Issue a command to Sunday...')
    fireEvent.change(input, { target: { value: 'Check repository status' } })
    fireEvent.click(screen.getByRole('button', { name: /Execute/i }))

    await waitFor(() => {
      expect(screen.getAllByText('Check repository status').length).toBeGreaterThan(0)
    })

    const postCall = fetchMock.mock.calls.find(
      ([u, opts]) => String(u).endsWith('/tasks') && opts?.method === 'POST',
    )
    expect(postCall).toBeTruthy()

    // Engage Offline Lock from pod
    fireEvent.click(screen.getByText('Offline Lock Guard'))

    await waitFor(() => {
      expect(screen.getByText('OFFLINE LOCK ACTIVE')).toBeInTheDocument()
    })

    // Open Unlock confirmation modal
    fireEvent.click(screen.getByRole('button', { name: 'Unlock...' }))
    expect(screen.getByText('Disable OFFLINE LOCK?')).toBeInTheDocument()

    // Confirm Disable unlocks back to unlocked
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Disable' }))

    await waitFor(() => {
      expect(screen.queryByText('OFFLINE LOCK ACTIVE')).not.toBeInTheDocument()
    })
  })

  it('navigates all 4 sections, exercises Models & Routing + System & Security + header controls', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_456')

    let routingPrefsState = {
      prefer_local: true,
      allow_cloud_fallback: false,
      prefer_fast: false,
      prefer_cost: false,
    }

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            offline_lock: 'unlocked',
            tasks: { total: 1, running: 0, by_status: { completed: 1 } },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(
          JSON.stringify({
            tasks: [
              {
                id: 'task_done_1',
                user_request: 'Verify Ollama catalog',
                task_type: 'query',
                status: 'completed',
                result: 'OK',
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString(),
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: 'ollama',
            selected_model: 'qwen3.5:9b',
            is_local: true,
            reason: method === 'POST' ? 'previewed deterministic route' : 'local policy default',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        if (method === 'PUT') {
          routingPrefsState = { ...routingPrefsState, ...JSON.parse(String(init?.body || '{}')) }
        }
        return new Response(JSON.stringify(routingPrefsState), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(
          JSON.stringify({
            providers: [{ name: 'ollama', display_name: 'Ollama Local', is_local: true, base_url: 'http://127.0.0.1:11434' }],
            models: [{ name: 'qwen3.5:9b', provider: 'ollama', size_gb: 5.8 }],
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/health')) {
        return new Response(
          JSON.stringify({ healthy: true, providers: { ollama: { healthy: true } } }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/models/providers/config')) {
        return new Response(
          JSON.stringify({
            online_ready: false,
            active_provider: null,
            active_model: null,
            providers: [
              {
                id: 'grok',
                name: 'Grok (xAI)',
                description: 'xAI frontier reasoning and real-time online intelligence.',
                implemented: true,
                configured: false,
                masked_key: null,
                healthy: false,
                health_status: 'unconfigured',
                status_detail: 'API key not configured',
                models: [],
                active_model: null,
              },
              {
                id: 'deepseek',
                name: 'DeepSeek',
                description: 'DeepSeek cloud reasoning provider (planned future integration).',
                implemented: false,
                configured: false,
                masked_key: null,
                healthy: false,
                health_status: 'coming_soon',
                status_detail: 'Coming soon',
                models: [],
                active_model: null,
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({
            offline_lock: 'unlocked',
            enforcement_state: 'UNLOCKED',
            enforcement_level: 'app_level',
            blocked_attempts: [],
          }),
          { status: 200 },
        )
      }

      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    await waitFor(() => {
      expect(screen.getByTestId('visualizer-status-pill')).toBeInTheDocument()
    })

    const sidebar = within(screen.getByLabelText('Primary Navigation'))

    // 1. Navigate to Tasks
    fireEvent.click(sidebar.getByRole('button', { name: 'Tasks' }))
    expect(screen.queryByTestId('visualizer-status-pill')).not.toBeInTheDocument()
    expect(screen.getByText('Current Task & Command')).toBeInTheDocument()
    expect(screen.getByText('Live Activity')).toBeInTheDocument()

    // 2. Navigate to Models & Routing and exercise controls
    fireEvent.click(sidebar.getByRole('button', { name: 'Models & Routing' }))
    expect(screen.getByText('ModelGateway Routing Preview')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Preview Route/i }))
    await waitFor(() => {
      expect(screen.getByText('previewed deterministic route')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: /Check Health/i }))
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([u]) => String(u).includes('/models/health?force_refresh=true')),
      ).toBe(true)
    })

    const preferLocalCheckbox = screen.getByLabelText(/Prefer Local Models/i) as HTMLInputElement
    expect(preferLocalCheckbox.checked).toBe(true)
    fireEvent.click(preferLocalCheckbox)
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(
          ([u, opts]) => String(u).endsWith('/models/routing/preferences') && opts?.method === 'PUT',
        ),
      ).toBe(true)
    })

    // 3. Navigate to System & Security
    fireEvent.click(sidebar.getByRole('button', { name: 'System & Security' }))
    expect(screen.getByText('Operating Mode Governance')).toBeInTheDocument()
    expect(screen.getByText('OFFLINE LOCK & Network Policy')).toBeInTheDocument()

    // 4. Return to Dashboard & test header search + events drawer
    fireEvent.click(sidebar.getByRole('button', { name: 'Dashboard' }))
    await waitFor(() => {
      expect(screen.getByTestId('visualizer-status-pill')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Filter tasks' }))
    expect(screen.getByPlaceholderText('Filter tasks...')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Toggle live events drawer' }))
    expect(screen.getByText(/Live WebSocket Events/i)).toBeInTheDocument()
  })

  it('opens Connect Online Intelligence dialog when clicking Online without a provider and activates Online Blue mode after connecting Grok', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_789')

    let currentMode: 'local' | 'online' = 'local'
    let grokConfigured = false

    const buildProvidersPayload = () => ({
      online_ready: grokConfigured,
      active_provider: grokConfigured ? 'grok' : null,
      active_model: grokConfigured ? 'grok-3-mini' : null,
      providers: [
        {
          id: 'grok',
          name: 'Grok (xAI)',
          description: 'xAI frontier reasoning and real-time online intelligence.',
          implemented: true,
          configured: grokConfigured,
          masked_key: grokConfigured ? 'xai-••••••••8888' : null,
          healthy: grokConfigured,
          health_status: grokConfigured ? 'available' : 'unconfigured',
          status_detail: grokConfigured ? 'Connected to Grok (xAI)' : 'API key not configured',
          models: grokConfigured ? ['grok-3-mini', 'grok-3'] : [],
          active_model: grokConfigured ? 'grok-3-mini' : null,
        },
        {
          id: 'deepseek',
          name: 'DeepSeek',
          description: 'DeepSeek cloud reasoning provider (planned future integration).',
          implemented: false,
          configured: false,
          masked_key: null,
          healthy: false,
          health_status: 'coming_soon',
          status_detail: 'Coming soon',
          models: [],
          active_model: null,
        },
      ],
    })

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: currentMode,
            offline_lock: 'unlocked',
            online_ready: grokConfigured,
            active_provider: grokConfigured ? 'grok' : null,
            active_model: grokConfigured ? 'grok-3-mini' : null,
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/providers/config') && method === 'GET') {
        return new Response(JSON.stringify(buildProvidersPayload()), { status: 200 })
      }
      if (url.endsWith('/models/providers/config') && method === 'POST') {
        grokConfigured = true
        currentMode = 'online'
        return new Response(
          JSON.stringify({
            ...buildProvidersPayload(),
            mode: 'online',
            offline_lock: 'unlocked',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/modes') && method === 'PUT') {
        const body = JSON.parse(String(init?.body || '{}'))
        if (body.mode) currentMode = body.mode
        return new Response(
          JSON.stringify({
            mode: currentMode,
            offline_lock: 'unlocked',
            ...buildProvidersPayload(),
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(
          JSON.stringify({
            providers: [
              { name: 'ollama', display_name: 'Ollama Local', is_local: true, base_url: 'http://127.0.0.1:11434' },
              ...(grokConfigured
                ? [{ name: 'grok', display_name: 'Grok (xAI)', is_local: false, base_url: 'https://api.x.ai/v1' }]
                : []),
            ],
            models: [
              { name: 'qwen3.5:9b', provider: 'ollama', size_gb: 5.8 },
              ...(grokConfigured
                ? [
                    { name: 'grok-3-mini', provider: 'grok' },
                    { name: 'grok-3', provider: 'grok' },
                  ]
                : []),
            ],
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: grokConfigured && currentMode === 'online' ? 'grok' : 'ollama',
            selected_model: grokConfigured && currentMode === 'online' ? 'grok-3-mini' : 'qwen3.5:9b',
            is_local: !(grokConfigured && currentMode === 'online'),
            reason: grokConfigured ? 'Cloud execution prioritized in ONLINE mode' : 'Local default',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(
          JSON.stringify({ prefer_local: true, allow_cloud_fallback: false, prefer_fast: false, prefer_cost: false }),
          { status: 200 },
        )
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: { ollama: { healthy: true } } }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({
            offline_lock: 'unlocked',
            enforcement_state: 'UNLOCKED',
            enforcement_level: 'app_level',
            blocked_attempts: [],
          }),
          { status: 200 },
        )
      }

      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    await waitFor(() => {
      expect(screen.getByTestId('visualizer-status-pill')).toBeInTheDocument()
    })

    const modeGroup = within(screen.getByRole('group', { name: 'Operating mode' }))

    // Clicking Online when unconfigured opens Connect Online Intelligence dialog and does NOT switch mode
    fireEvent.click(modeGroup.getByRole('button', { name: 'Online' }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Connect Online Intelligence')).toBeInTheDocument()
    expect(within(dialog).getByText('Grok (xAI)')).toBeInTheDocument()
    expect(within(dialog).getByText('DeepSeek')).toBeInTheDocument()
    expect(within(dialog).getByText('Coming soon')).toBeInTheDocument()

    expect(
      fetchMock.mock.calls.some(([u, opts]) => String(u).endsWith('/system/modes') && opts?.method === 'PUT'),
    ).toBe(false)

    // DeepSeek button must be disabled
    const deepseekBtn = within(dialog).getByText('DeepSeek').closest('button')
    expect(deepseekBtn).toBeDisabled()

    // Enter API key and click Connect
    const keyInput = within(dialog).getByPlaceholderText('Enter xai-... API key')
    fireEvent.change(keyInput, { target: { value: 'xai-test-key-99998888' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Connect' }))

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })

    await waitFor(() => {
      expect(screen.getByText('Online mode (Grok xAI)')).toBeInTheDocument()
    })
    expect(modeGroup.getByRole('button', { name: 'Online' })).toHaveAttribute('aria-pressed', 'true')

    const connectCall = fetchMock.mock.calls.find(
      ([u, opts]) => String(u).endsWith('/models/providers/config') && opts?.method === 'POST',
    )
    expect(connectCall).toBeTruthy()
    expect(JSON.parse(String(connectCall?.[1]?.body || '{}'))).toMatchObject({
      provider: 'grok',
      api_key: 'xai-test-key-99998888',
      activate_online: true,
    })

    // Key is never persisted to browser storage
    if (typeof window.localStorage !== 'undefined' && typeof window.localStorage.getItem === 'function') {
      expect(window.localStorage.length).toBe(0)
    }
    expect(JSON.stringify(window.sessionStorage)).not.toContain('xai-test-key-99998888')
  })

  it('syncs Auto mode visualizer theme dynamically with active online vs local route', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_auto')

    let currentMode: 'local' | 'online' | 'auto' = 'auto'
    let preferLocal = false

    const providerPayload = {
      online_ready: true,
      active_provider: 'grok',
      active_model: 'grok-4.20-0309-non-reasoning',
      providers: [
        {
          id: 'grok',
          name: 'Grok (xAI)',
          description: 'xAI frontier reasoning and real-time online intelligence.',
          implemented: true,
          configured: true,
          masked_key: 'xai-••••••••8888',
          healthy: true,
          health_status: 'available',
          status_detail: 'Connected to Grok (xAI)',
          models: ['grok-4.20-0309-non-reasoning', 'grok-3-mini'],
          active_model: 'grok-4.20-0309-non-reasoning',
        },
        {
          id: 'deepseek',
          name: 'DeepSeek',
          description: 'DeepSeek cloud reasoning provider (planned future integration).',
          implemented: false,
          configured: false,
          masked_key: null,
          healthy: false,
          health_status: 'coming_soon',
          status_detail: 'Coming soon',
          models: [],
          active_model: null,
        },
      ],
    }

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: currentMode,
            offline_lock: 'unlocked',
            ...providerPayload,
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/modes') && method === 'PUT') {
        const body = JSON.parse(String(init?.body || '{}'))
        if (body.mode) currentMode = body.mode
        return new Response(
          JSON.stringify({
            mode: currentMode,
            offline_lock: 'unlocked',
            ...providerPayload,
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/providers/config')) {
        return new Response(JSON.stringify(providerPayload), { status: 200 })
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(
          JSON.stringify({
            providers: [
              { name: 'ollama', display_name: 'Ollama Local', is_local: true, base_url: 'http://127.0.0.1:11434' },
              { name: 'grok', display_name: 'Grok (xAI)', is_local: false, base_url: 'https://api.x.ai/v1' },
            ],
            models: [
              { name: 'qwen3.5:9b', provider: 'ollama', size_gb: 5.8 },
              { name: 'grok-4.20-0309-non-reasoning', provider: 'grok' },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/preview')) {
        const routeLocal = currentMode === 'local' || (currentMode === 'auto' && preferLocal)
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: routeLocal ? 'ollama' : 'grok',
            selected_model: routeLocal ? 'qwen3.5:9b' : 'grok-4.20-0309-non-reasoning',
            is_local: routeLocal,
            reason: routeLocal ? 'Local model preferred' : 'Selected grok:grok-4.20-0309-non-reasoning',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        if (method === 'PUT') {
          const body = JSON.parse(String(init?.body || '{}'))
          if (typeof body.prefer_local === 'boolean') preferLocal = body.prefer_local
        }
        return new Response(
          JSON.stringify({
            prefer_local: preferLocal,
            allow_cloud_fallback: true,
            prefer_fast: false,
            prefer_cost: false,
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/health')) {
        return new Response(
          JSON.stringify({ healthy: true, providers: { ollama: { healthy: true }, grok: { healthy: true } } }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({
            offline_lock: 'unlocked',
            enforcement_state: 'UNLOCKED',
            enforcement_level: 'app_level',
            blocked_attempts: [],
          }),
          { status: 200 },
        )
      }

      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // In Auto mode routing to Grok (is_local: false), Online Blue theme is active
    await waitFor(() => {
      expect(screen.getByText('Auto mode · Online (Grok xAI)')).toBeInTheDocument()
    })
    const modeGroup = within(screen.getByRole('group', { name: 'Operating mode' }))
    const autoBtn = modeGroup.getByRole('button', { name: 'Auto' })
    expect(autoBtn).toHaveAttribute('aria-pressed', 'true')
    expect(autoBtn.className).toContain('bg-sky-500/20')

    // Enable Prefer Local Models -> Auto switches its active route to Ollama and reverts UI to Local Amber
    const sidebar = within(screen.getByLabelText('Primary Navigation'))
    fireEvent.click(sidebar.getByRole('button', { name: 'Models & Routing' }))
    const preferLocalCheckbox = (await screen.findByLabelText(/Prefer Local Models/i)) as HTMLInputElement
    fireEvent.click(preferLocalCheckbox)

    await waitFor(() => {
      expect(screen.getByText('Auto mode')).toBeInTheDocument()
    })
    fireEvent.click(sidebar.getByRole('button', { name: 'Dashboard' }))
    await waitFor(() => {
      const autoBtnLocal = within(screen.getByRole('group', { name: 'Operating mode' })).getByRole('button', {
        name: 'Auto',
      })
      expect(autoBtnLocal.className).not.toContain('bg-sky-500/20')
    })
  })

  it('powers down the Blue Visualizer on Offline Lock before switching to Local, and shows powered-down Blue when switching back to Online or Auto while locked', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_lock_blue')

    let currentMode: 'local' | 'online' | 'auto' = 'online'
    let currentLock: 'locked' | 'unlocked' = 'unlocked'

    const providerPayload = {
      online_ready: true,
      active_provider: 'grok',
      active_model: 'grok-3-mini',
      providers: [
        {
          id: 'grok',
          name: 'Grok (xAI)',
          description: 'xAI frontier reasoning and real-time online intelligence.',
          implemented: true,
          configured: true,
          masked_key: 'xai-••••••••8888',
          healthy: true,
          health_status: 'available',
          status_detail: 'Connected to Grok (xAI)',
          models: ['grok-3-mini', 'grok-3'],
          active_model: 'grok-3-mini',
        },
        {
          id: 'deepseek',
          name: 'DeepSeek',
          description: 'DeepSeek cloud reasoning provider (planned future integration).',
          implemented: false,
          configured: false,
          masked_key: null,
          healthy: false,
          health_status: 'coming_soon',
          status_detail: 'Coming soon',
          models: [],
          active_model: null,
        },
      ],
    }

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: currentMode,
            offline_lock: currentLock,
            ...providerPayload,
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/modes') && method === 'PUT') {
        const body = JSON.parse(String(init?.body || '{}'))
        if (body.mode) currentMode = body.mode
        if (body.offline_lock) currentLock = body.offline_lock
        return new Response(
          JSON.stringify({
            mode: currentMode,
            offline_lock: currentLock,
            ...providerPayload,
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/providers/config')) {
        return new Response(
          JSON.stringify({
            ...providerPayload,
            online_ready: currentLock !== 'locked',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(
          JSON.stringify({
            providers: [
              { name: 'ollama', display_name: 'Ollama Local', is_local: true, base_url: 'http://127.0.0.1:11434' },
              { name: 'grok', display_name: 'Grok (xAI)', is_local: false, base_url: 'https://api.x.ai/v1' },
            ],
            models: [
              { name: 'qwen3.5:9b', provider: 'ollama', size_gb: 5.8 },
              { name: 'grok-3-mini', provider: 'grok' },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/preview')) {
        const isLocalRoute = currentLock === 'locked' || currentMode === 'local'
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: isLocalRoute ? 'ollama' : 'grok',
            selected_model: isLocalRoute ? 'qwen3.5:9b' : 'grok-3-mini',
            is_local: isLocalRoute,
            reason: isLocalRoute ? 'Local execution' : 'Cloud execution prioritized',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(
          JSON.stringify({ prefer_local: false, allow_cloud_fallback: true, prefer_fast: false, prefer_cost: false }),
          { status: 200 },
        )
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: { ollama: { healthy: true } } }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({
            offline_lock: currentLock,
            enforcement_state: currentLock === 'locked' ? 'LOCKED' : 'UNLOCKED',
            enforcement_level: 'app_level',
            blocked_attempts: [],
          }),
          { status: 200 },
        )
      }

      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    await waitFor(() => {
      expect(screen.getByText('Online mode (Grok xAI)')).toBeInTheDocument()
    })

    const hero = screen.getByLabelText('Sunday Neural Thinking Visualizer')
    expect(hero).toHaveAttribute('data-intelligence-mode', 'online')
    expect(hero).toHaveAttribute('data-core-state', 'idle')

    // Enable Offline Lock while in Online mode -> Blue Visualizer powers down FIRST
    fireEvent.click(screen.getByRole('button', { name: /Offline Lock Guard/i }))

    await waitFor(() => {
      expect(screen.getByText('Powered down')).toBeInTheDocument()
      expect(screen.getByText('Online Core Powered Down')).toBeInTheDocument()
      expect(screen.getByText('Online mode · Offline Lock')).toBeInTheDocument()
    })
    expect(hero).toHaveAttribute('data-intelligence-mode', 'online')
    expect(hero).toHaveAttribute('data-core-state', 'offline')

    // After power-down window, automatically transitions to Local offline-locked mode
    await waitFor(
      () => {
        expect(hero).toHaveAttribute('data-intelligence-mode', 'local')
        expect(hero).toHaveAttribute('data-core-state', 'idle')
      },
      { timeout: 2500 },
    )

    // User can still switch to Online or Auto while locked -> immediately shows powered-down Blue Visualizer
    const modeGroup = within(screen.getByRole('group', { name: 'Operating mode' }))
    fireEvent.click(modeGroup.getByRole('button', { name: 'Online' }))

    await waitFor(() => {
      expect(modeGroup.getByRole('button', { name: 'Online' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByText('Powered down')).toBeInTheDocument()
      expect(screen.getByText('Online mode · Offline Lock')).toBeInTheDocument()
    })
    expect(hero).toHaveAttribute('data-intelligence-mode', 'online')
    expect(hero).toHaveAttribute('data-core-state', 'offline')

    fireEvent.click(modeGroup.getByRole('button', { name: 'Auto' }))
    await waitFor(() => {
      expect(modeGroup.getByRole('button', { name: 'Auto' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByText('Auto mode · Offline Lock')).toBeInTheDocument()
    })
    expect(hero).toHaveAttribute('data-intelligence-mode', 'online')
    expect(hero).toHaveAttribute('data-core-state', 'offline')
  })

  it('keeps Blue Visualizer powered down in Online+Locked mode with queued tasks, and powers down before switching to Local on lock', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_lock_queued')

    let currentMode: 'local' | 'online' | 'auto' = 'online'
    let currentLock: 'locked' | 'unlocked' = 'locked'

    const oldIso = new Date(Date.now() - 30 * 60 * 1000).toISOString()
    const queuedTasks: Task[] = [
      {
        id: 'task_old_created',
        user_request: 'fixture transport verification',
        task_type: 'query',
        status: 'created',
        created_at: oldIso,
        updated_at: oldIso,
      },
      {
        id: 'task_planning_sample',
        user_request: 'background planning item',
        task_type: 'query',
        status: 'planning',
        created_at: oldIso,
        updated_at: oldIso,
      },
    ]

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: currentMode,
            offline_lock: currentLock,
            online_ready: false,
            tasks: { total: 2, running: 0, by_status: { created: 1, planning: 1 } },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/system/modes') && method === 'PUT') {
        const body = JSON.parse(String(init?.body || '{}'))
        if (body.mode) currentMode = body.mode
        if (body.offline_lock) currentLock = body.offline_lock
        return new Response(
          JSON.stringify({ mode: currentMode, offline_lock: currentLock, online_ready: false }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/providers/config')) {
        return new Response(
          JSON.stringify({ online_ready: false, active_provider: null, active_model: null, providers: [] }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: queuedTasks }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(JSON.stringify({ providers: [], models: [] }), { status: 200 })
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: 'ollama',
            selected_model: 'qwen3.5:9b',
            is_local: true,
            reason: 'Local execution',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(JSON.stringify({ prefer_local: true, allow_cloud_fallback: false }), { status: 200 })
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: { ollama: { healthy: true } } }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({
            offline_lock: currentLock,
            enforcement_state: currentLock === 'locked' ? 'LOCKED' : 'UNLOCKED',
            enforcement_level: 'app_level',
            blocked_attempts: [],
          }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // In Online mode with Offline Lock already active (even with planning/created tasks and no cloud key),
    // the Blue Visualizer MUST render powered down (not Thinking)
    await waitFor(() => {
      expect(screen.getByText('Powered down')).toBeInTheDocument()
      expect(screen.getByText('Online Core Powered Down')).toBeInTheDocument()
    })
    const hero = screen.getByLabelText('Sunday Neural Thinking Visualizer')
    expect(hero).toHaveAttribute('data-intelligence-mode', 'online')
    expect(hero).toHaveAttribute('data-core-state', 'offline')

    // Unlock, then re-lock while in Online mode -> powers down Blue first, then switches to Local
    fireEvent.click(screen.getByRole('button', { name: 'Unlock...' }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Disable' }))
    await waitFor(() => {
      expect(screen.queryByText('Powered down')).not.toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: /Offline Lock Guard/i }))
    await waitFor(() => {
      expect(screen.getByText('Powered down')).toBeInTheDocument()
    })
    expect(hero).toHaveAttribute('data-intelligence-mode', 'online')
    expect(hero).toHaveAttribute('data-core-state', 'offline')

    await waitFor(
      () => {
        expect(hero).toHaveAttribute('data-intelligence-mode', 'local')
      },
      { timeout: 2500 },
    )
  })

  it('supports pasting copied images, attaching files, and displaying gateway routed model in ConversationPanel', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_conv_attach')

    const postedBodies: Array<Record<string, unknown>> = []

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            offline_lock: 'unlocked',
            online_ready: false,
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/providers/config')) {
        return new Response(
          JSON.stringify({ online_ready: false, active_provider: null, active_model: null, providers: [] }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(
          JSON.stringify({
            providers: [
              { name: 'ollama', display_name: 'Ollama Local', is_local: true, base_url: 'http://127.0.0.1:11434' },
            ],
            models: [
              {
                id: 'ollama:qwen3.5-9b:latest',
                name: 'qwen3.5-9b:latest',
                provider: 'ollama',
                is_local: true,
                capabilities: ['text_generation', 'streaming'],
              },
              {
                id: 'ollama:hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M',
                name: 'hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M',
                provider: 'ollama',
                is_local: true,
                capabilities: ['text_generation', 'streaming', 'vision'],
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: 'ollama',
            selected_model: 'qwen3.5-9b:latest',
            is_local: true,
            reason: 'Local default',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(
          JSON.stringify({ prefer_local: true, allow_cloud_fallback: false }),
          { status: 200 },
        )
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: { ollama: { healthy: true } } }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({
            offline_lock: 'unlocked',
            enforcement_state: 'UNLOCKED',
            enforcement_level: 'app_level',
            blocked_attempts: [],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/conversation/stream') && method === 'POST') {
        postedBodies.push(JSON.parse(String(init?.body || '{}')))
        const sse = [
          'data: {"type":"route","provider":"ollama","model":"hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M","is_local":true,"reason":"Vision model selected","has_images":true}\n\n',
          'data: {"type":"delta","text":"I see both your image and Python file."}\n\n',
          'data: {"type":"done"}\n\n',
        ].join('')
        const encoder = new TextEncoder()
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(encoder.encode(sse))
            controller.close()
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }

      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    const modelSelect = await screen.findByLabelText('Conversation model')
    expect((modelSelect as HTMLSelectElement).value).toBe('auto')
    expect(within(modelSelect).getByText('Auto (Gateway Route)')).toBeInTheDocument()

    // Test new capability pill wiring and Tools menu before attaching files
    fireEvent.click(screen.getByRole('button', { name: 'Work on a coding task' }))
    const input = screen.getByPlaceholderText('Ask Sunday anything...') as HTMLTextAreaElement
    expect(input.value).toContain('Help me work on this coding task:')
    expect(screen.getByRole('button', { name: /Tools · Coding/i })).toBeInTheDocument()

    // Switching to another capability pill replaces the composer text automatically
    fireEvent.click(screen.getByRole('button', { name: 'Analyze a document' }))
    expect(input.value).toBe('Analyze this document and extract key takeaways and action items.')
    expect(screen.getByRole('button', { name: /Tools · Docs/i })).toBeInTheDocument()

    // Switching back to Work on a coding task updates composer text and opens Tools menu cleanly
    fireEvent.click(screen.getByRole('button', { name: 'Work on a coding task' }))
    expect(input.value).toBe('Help me work on this coding task: ')
    fireEvent.click(screen.getByRole('button', { name: /Tools · Coding/i }))
    const routingIntentSelect = screen.getByLabelText('Conversation routing intent') as HTMLSelectElement
    expect(routingIntentSelect.value).toBe('coding')

    // 1. Paste a copied image into the conversation input
    const pastedImage = new File(['png-bytes'], 'pasted-snap.png', { type: 'image/png' })
    fireEvent.paste(input, {
      clipboardData: {
        items: [{ kind: 'file', type: 'image/png', getAsFile: () => pastedImage }],
        files: [pastedImage],
      },
    })

    const tray = await screen.findByTestId('conversation-attachments-tray')
    expect(within(tray).getByText('pasted-snap.png')).toBeInTheDocument()

    // 2. Attach a text/code file via the hidden file input
    const fileInput = screen.getByTestId('conversation-file-input')
    const codeFile = new File(['print("hello sunday")'], 'helper.py', { type: 'text/x-python' })
    fireEvent.change(fileInput, { target: { files: [codeFile] } })

    await waitFor(() => {
      expect(within(screen.getByTestId('conversation-attachments-tray')).getByText('helper.py')).toBeInTheDocument()
    })

    // 3. Send without needing to type text (or with a short prompt)
    fireEvent.change(input, { target: { value: 'Inspect these' } })
    const sendButton = screen.getByRole('button', { name: 'Send' })
    fireEvent.click(sendButton)

    await waitFor(() => {
      expect(screen.getByText('I see both your image and Python file.')).toBeInTheDocument()
    })

    expect(postedBodies.length).toBe(1)
    expect(postedBodies[0].model).toBe('auto')
    expect(Array.isArray(postedBodies[0].attachments)).toBe(true)
    const sentAtts = postedBodies[0].attachments as Array<Record<string, unknown>>
    expect(sentAtts).toHaveLength(2)
    expect(sentAtts[0]).toMatchObject({ name: 'pasted-snap.png', kind: 'image' })
    expect(typeof sentAtts[0].data_base64).toBe('string')
    expect(sentAtts[1]).toMatchObject({ name: 'helper.py', kind: 'file', text_content: 'print("hello sunday")' })

    const badge = screen.getByTestId('conversation-routed-badge')
    expect(badge).toHaveTextContent('ollama / hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M')
  })

  it('allows disabling and enabling a local model from Discovered Model Catalog', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_catalog_toggle')

    let uiTarsEnabled = true

    const buildCatalog = () => [
      {
        id: 'ollama:qwen3.5-9b:latest',
        name: 'qwen3.5-9b:latest',
        provider: 'ollama',
        is_local: true,
        enabled: true,
        capabilities: ['text_generation', 'streaming'],
      },
      {
        id: 'ollama:ui-tars-1.5-7b:latest',
        name: 'ui-tars-1.5-7b:latest',
        provider: 'ollama',
        is_local: true,
        enabled: uiTarsEnabled,
        capabilities: ['text_generation', 'streaming', 'tool_calling'],
      },
    ]

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            offline_lock: 'unlocked',
            online_ready: false,
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/providers/config')) {
        return new Response(
          JSON.stringify({ online_ready: false, active_provider: null, active_model: null, providers: [] }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks')) {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(
          JSON.stringify({
            providers: [{ name: 'ollama', display_name: 'Ollama Local', is_local: true, base_url: 'http://127.0.0.1:11434' }],
            models: buildCatalog(),
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/catalog/toggle') && method === 'PUT') {
        const body = JSON.parse(String(init?.body || '{}'))
        uiTarsEnabled = Boolean(body.enabled)
        return new Response(
          JSON.stringify({
            model: buildCatalog()[1],
            models: buildCatalog(),
          }),
          { status: 200 },
        )
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: 'ollama',
            selected_model: 'qwen3.5-9b:latest',
            is_local: true,
            reason: 'Local default',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(JSON.stringify({ prefer_local: true, allow_cloud_fallback: false }), { status: 200 })
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: { ollama: { healthy: true } } }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({ offline_lock: 'unlocked', enforcement_state: 'UNLOCKED', blocked_attempts: [] }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // Navigate to Models section
    const navButtons = await screen.findAllByRole('button', { name: /Models/i })
    fireEvent.click(navButtons[0])

    const disableBtn = await screen.findByTestId('toggle-model-ui-tars-1.5-7b:latest')
    expect(disableBtn).toHaveTextContent('Disable')

    fireEvent.click(disableBtn)

    await waitFor(() => {
      expect(screen.getByTestId('toggle-model-ui-tars-1.5-7b:latest')).toHaveTextContent('Enable')
      expect(screen.getByText('Disabled')).toBeInTheDocument()
    })
  })

  it('displays paired PC worker devices and supports pairing code, key rotation, and revocation in Security panel', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_devices')

    let revoked = false
    let epoch = 1
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'local', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks')) {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(JSON.stringify({ providers: [], models: [] }), { status: 200 })
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(JSON.stringify({ eligible: true, selected_provider: 'ollama', selected_model: 'qwen3.5-9b:latest', is_local: true, reason: 'ok' }), { status: 200 })
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(JSON.stringify({ prefer_local: true, allow_cloud_fallback: false }), { status: 200 })
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: {} }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(JSON.stringify({ offline_lock: 'unlocked', enforcement_state: 'UNLOCKED', blocked_attempts: [] }), { status: 200 })
      }
      if (url.endsWith('/devices') && method === 'GET') {
        return new Response(
          JSON.stringify({
            devices: [
              {
                id: 'dev-uuid-01',
                name: 'Workstation-01',
                revoked,
                online: !revoked,
                worker_version: '0.2.0',
                os_version: 'Windows-11',
                credential_epoch: epoch,
                last_seen_at: '2026-11-15T12:00:00',
                capabilities: [{ capability_id: 'worker.diagnostics', healthy: true }],
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/devices/pairing-challenges') && method === 'POST') {
        return new Response(
          JSON.stringify({ challenge_id: 'ch-123', challenge: 'secret-one-time', expires_at: '2026-11-15T12:05:00' }),
          { status: 200 },
        )
      }
      if (url.endsWith('/devices/dev-uuid-01/rotate-credential') && method === 'POST') {
        epoch = 2
        return new Response(
          JSON.stringify({ device_id: 'dev-uuid-01', credential: 'new-rotated-secret', credential_epoch: 2 }),
          { status: 200 },
        )
      }
      if (url.endsWith('/devices/dev-uuid-01/revoke') && method === 'POST') {
        revoked = true
        return new Response(JSON.stringify({ revoked: true, device_id: 'dev-uuid-01' }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    const secNav = await screen.findAllByRole('button', { name: /Security/i })
    fireEvent.click(secNav[0])

    expect(await screen.findByText('Paired PC Worker Devices')).toBeInTheDocument()
    expect(await screen.findByText('Workstation-01')).toBeInTheDocument()
    expect(screen.getAllByText('ONLINE').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText('epoch 1')).toBeInTheDocument()
    expect(screen.getByText(/worker\.diagnostics \(healthy\)/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Generate Pairing Code' }))
    expect(await screen.findByText(/secret-one-time/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Rotate Key' }))
    expect(await screen.findByText(/new-rotated-secret/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Revoke' }))
    expect(await screen.findByText('REVOKED')).toBeInTheDocument()
  })

  it('isolates prior-session tasks to Past Logs, unsticks Current Task, opens Bell notifications, and clears past logs', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_token_123')

    const priorWaitingTask: Task = {
      id: 'task_prior_wait',
      user_request: 'Clean up everything and delete all old things.',
      task_type: 'query',
      status: 'waiting_approval',
      parent_task_id: null,
      created_at: '2026-11-23T15:40:05.000Z',
      updated_at: '2026-11-23T15:40:05.000Z',
      result: 'Ambiguous destructive action',
      error: null,
      cancelled: false,
      metadata: { prior_session: true },
      is_past_session: true,
    }
    const priorQueuedTask: Task = {
      id: 'task_prior_queued',
      user_request: 'Read C:\\Users\\Farhan\\Desktop\\Sunday\\endurance_seed.txt',
      task_type: 'query',
      status: 'queued',
      parent_task_id: null,
      created_at: '2026-11-23T15:36:45.000Z',
      updated_at: '2026-11-23T15:36:45.000Z',
      result: null,
      error: null,
      cancelled: false,
      metadata: { prior_session: true },
      is_past_session: true,
    }
    let tasksDb: Task[] = [priorWaitingTask, priorQueuedTask]
    let deletePastCalled = false

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            offline_lock: 'unlocked',
            tasks: { total: tasksDb.length, running: 0, current_session_active: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: tasksDb }), { status: 200 })
      }
      if (url.endsWith('/tasks/past-logs') && method === 'DELETE') {
        deletePastCalled = true
        const deletedIds = tasksDb.map((t) => t.id)
        tasksDb = []
        return new Response(JSON.stringify({ deleted: deletedIds.length, deleted_ids: deletedIds }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(JSON.stringify({ providers: [], models: [] }), { status: 200 })
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(JSON.stringify({ eligible: true, selected_provider: 'ollama', selected_model: 'qwen3.5-9b:latest', is_local: true, reason: 'ok' }), { status: 200 })
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(JSON.stringify({ prefer_local: true, allow_cloud_fallback: false }), { status: 200 })
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: {} }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(JSON.stringify({ offline_lock: 'unlocked', enforcement_level: 'app_level', blocked_attempts: [] }), { status: 200 })
      }
      if (url.endsWith('/devices')) {
        return new Response(JSON.stringify({ devices: [] }), { status: 200 })
      }
      if (url.endsWith('/voice/status')) {
        return new Response(JSON.stringify({ stt: { available: false }, tts: { available: false } }), { status: 200 })
      }
      if (url.endsWith('/models/providers/config')) {
        return new Response(JSON.stringify({ online_ready: false, active_provider: null, active_model: null, providers: [] }), { status: 200 })
      }
      if (url.endsWith('/voice/wake-config')) {
        return new Response(JSON.stringify({ always_on: false, enabled: false }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })

    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    // Current Task & Command must NOT be stuck on the prior-session command
    expect(await screen.findByText(/No active command in this session/i)).toBeInTheDocument()
    // Live Activity "All" tab must NOT show prior-session tasks
    expect(screen.getByText(/No tasks in this session yet/i)).toBeInTheDocument()
    expect(screen.queryByText('Clean up everything and delete all old things.')).not.toBeInTheDocument()

    // Active task selector in ConversationPanel must default to No Active Tasks
    const selector = screen.getByRole('combobox', { name: 'Active task selector' }) as HTMLSelectElement
    expect(selector.value).toBe('')
    expect(within(selector).getByText('No Active Tasks')).toBeInTheDocument()

    // Prior-session tasks ARE visible in Past Logs tab
    fireEvent.click(screen.getByRole('button', { name: /Past Logs \(2\)/i }))
    expect(screen.getByText('Clean up everything and delete all old things.')).toBeInTheDocument()

    // ConversationPanel Bell notification button opens anchored Notifications dialog & closes on Escape
    fireEvent.click(screen.getByRole('button', { name: 'Toggle chat event notifications' }))
    expect(screen.getByRole('dialog', { name: 'Notifications' })).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: 'Notifications' })).not.toBeInTheDocument()

    // Clear Past Logs triggers DELETE /tasks/past-logs and clears past logs
    fireEvent.click(screen.getByRole('button', { name: /Clear Past Logs/i }))
    await waitFor(() => {
      expect(deletePastCalled).toBe(true)
      expect(screen.getByText('No past task logs yet.')).toBeInTheDocument()
    })
  })
})
