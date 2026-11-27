import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MarkdownContent } from '../components/MarkdownContent'
import App from '../App'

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

describe('MarkdownContent', () => {
  it('renders multi-line ordered lists, bold labels, headings, tables, and safe links without raw asterisks', () => {
    const sample = [
      '### Top 3 Hacker News Stories',
      '',
      '1.  **Title:** "Deterministic Web Verification"',
      '    **Points:** 412',
      '    **Summary:** Shows real verification on [Hacker News](https://news.ycombinator.com).',
      '',
      '2.  **Title:** "Local Inference Tuning"',
      '    **Points:** 318',
      '    **Summary:** Details `vulkan` performance gains.',
      '',
      '| Rank | Story | Points |',
      '| --- | --- | --- |',
      '| 1 | Verification | 412 |',
      '',
      '> Blocked attempt: [bad](javascript:alert(1))',
    ].join('\n')

    const { container } = render(<MarkdownContent content={sample} />)

    expect(screen.getByRole('heading', { level: 3, name: 'Top 3 Hacker News Stories' })).toBeInTheDocument()
    const ol = container.querySelector('ol')
    expect(ol).toBeTruthy()
    expect(container.querySelectorAll('ol > li')).toHaveLength(2)

    // Bold tokens converted to <strong> and zero literal ** markers remain
    expect(container.textContent).not.toContain('**')
    const strongTexts = Array.from(container.querySelectorAll('strong')).map((el) => el.textContent)
    expect(strongTexts).toContain('Title:')
    expect(strongTexts).toContain('Points:')
    expect(strongTexts).toContain('Summary:')

    // Inline code and table rendered cleanly
    expect(container.querySelector('code')?.textContent).toBe('vulkan')
    expect(container.querySelectorAll('table th')).toHaveLength(3)
    expect(container.querySelectorAll('table tbody td')).toHaveLength(3)

    // Safe external link allowed; javascript: link neutralized
    const hnLink = screen.getByRole('link', { name: 'Hacker News' })
    expect(hnLink).toHaveAttribute('href', 'https://news.ycombinator.com')
    expect(hnLink).toHaveAttribute('target', '_blank')
    expect(hnLink).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.queryByRole('link', { name: 'bad' })).not.toBeInTheDocument()
  })

  it('renders fenced code blocks including unclosed streaming fences with a copy button', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.assign(navigator, { clipboard: { writeText } })

    const streamingMarkdown = [
      'Here is the snippet:',
      '',
      '```python',
      'def greet():',
      '    return "sunday"',
    ].join('\n')

    const { container } = render(<MarkdownContent content={streamingMarkdown} />)
    const code = container.querySelector('pre code')
    expect(code?.textContent).toContain('def greet():')

    fireEvent.click(screen.getByRole('button', { name: 'Copy code block' }))
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('def greet():\n    return "sunday"')
    })
  })
})

describe('App Live Full Autonomy Chat Execution & Markdown Rendering', () => {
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

  it('displays Full Autonomy badge, live execution progress steps, and formatted Markdown reply in chat', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_live_chat_exec_token')

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Farhan' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'auto',
            autonomy_mode: 'full_autonomy',
            offline_lock: 'unlocked',
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') && method === 'GET') {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.includes('/models/routing/preview')) {
        return new Response(
          JSON.stringify({
            eligible: true,
            selected_provider: 'ollama',
            selected_model: 'qwen3.5-9b:latest',
            is_local: true,
            reason: 'local policy default',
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
      if (url.endsWith('/models')) {
        return new Response(JSON.stringify({ providers: [], models: [] }), { status: 200 })
      }
      if (url.includes('/models/health')) {
        return new Response(JSON.stringify({ healthy: true, providers: {} }), { status: 200 })
      }
      if (url.includes('/models/routing/history')) {
        return new Response(JSON.stringify({ history: [] }), { status: 200 })
      }
      if (url.endsWith('/security/offline-lock')) {
        return new Response(
          JSON.stringify({
            offline_lock: 'unlocked',
            enforcement_level: 'app_level',
            blocked_attempts: [],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/conversation/stream') && method === 'POST') {
        const sse = [
          'data: {"type":"route","provider":"sunday-orchestrator","model":"full_autonomy (auto)","is_local":false,"autonomy_mode":"full_autonomy","reason":"Full Autonomy chat task execution via Orchestrator"}\n\n',
          'data: {"type":"task_started","task_id":"task-live-hn-1","task_type":"automation","status":"queued","operating_mode":"auto","timestamp":"2026-11-21T17:15:00Z"}\n\n',
          'data: {"type":"task_progress","task_id":"task-live-hn-1","stage":"ACT","step_id":"1","tool_id":"browser.open_url","tool_target":"https://news.ycombinator.com","summary":"Step 1: Open target URL in browser (https://news.ycombinator.com)","elapsed_seconds":1.2,"timestamp":"2026-11-21T17:15:01Z"}\n\n',
          'data: {"type":"task_progress","task_id":"task-live-hn-1","stage":"OBSERVE","step_id":"1","tool_id":"browser.open_url","summary":"Recorded observation for step 1","tool_result_summary":"browser.open_url: title=\'Hacker News\', url=https://news.ycombinator.com","elapsed_seconds":2.1,"timestamp":"2026-11-21T17:15:02Z"}\n\n',
          'data: {"type":"task_completed","task_id":"task-live-hn-1","status":"completed","elapsed_seconds":3.4,"steps_count":2}\n\n',
          'data: {"type":"delta","text":"Task executed in Full Autonomy mode (status: completed).\\n\\n1.  **Title:** Verified Live Story\\n    **Points:** 412"}\n\n',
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

    const autonomyBadge = await screen.findByTestId('conversation-autonomy-badge')
    expect(autonomyBadge).toHaveTextContent('Full Autonomy · Tasks Enabled')

    // Confirm updated empty-state capability pills replaced old starters
    expect(screen.getByText('How can I help you today?')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Work on a coding task' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Research a topic' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Analyze a document' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Automate a task' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Use my computer' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Summarize Hacker News top stories' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Run worker diagnostics' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'List files on Desktop' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Open Brave browser' })).not.toBeInTheDocument()

    const input = screen.getByPlaceholderText('Ask Sunday anything...')
    fireEvent.change(input, { target: { value: 'Open https://news.ycombinator.com and summarize the top story' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    // Execution progress card is hidden in chat (belongs in Orchestrator / Live Activity)
    const liveCard = await screen.findByTestId('conversation-live-activity')
    expect(liveCard).not.toBeVisible()

    // Markdown formatted answer rendered in chat thread without literal **
    const md = await screen.findByTestId('markdown-content')
    expect(md.textContent).toContain('Verified Live Story')
    expect(md.textContent).not.toContain('**')
    expect(md.querySelectorAll('strong').length).toBeGreaterThanOrEqual(2)
  })
})
