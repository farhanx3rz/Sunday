import { describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../App'
import { EventStreamClient } from '../api/events'
import { parseSseBuffer } from '../api/sse'

describe('Sunday Mobile Phase B — SSE, WebSocket Events & Chat', () => {
  it('parses split SSE chunks across boundaries cleanly', () => {
    const first = parseSseBuffer('data: {"type":"route","provider":"ollama","model":"qwen3.5"}\n\ndata: {"type":"del')
    expect(first.frames).toHaveLength(1)
    expect(first.frames[0]).toMatchObject({ type: 'route', provider: 'ollama' })

    const second = parseSseBuffer(first.rest + 'ta","text":"Hello world"}\n\ndata: {"type":"done"}\n\n')
    expect(second.frames).toHaveLength(2)
    expect(second.frames[0]).toEqual({ type: 'delta', text: 'Hello world' })
    expect(second.frames[1]).toEqual({ type: 'done' })
    expect(second.rest).toBe('')
  })

  it('deduplicates WebSocket events, triggers onReconnect on open, and stops on 1008', () => {
    vi.useFakeTimers()
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_ws_test')

    const sockets: Array<{
      onopen: (() => void) | null
      onmessage: ((e: { data: string }) => void) | null
      onclose: ((e: { code: number }) => void) | null
      close: () => void
      send: (d: string) => void
      readyState: number
    }> = []

    class MockWebSocket {
      static OPEN = 1
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((e: { data: string }) => void) | null = null
      onclose: ((e: { code: number }) => void) | null = null
      onerror: (() => void) | null = null
      close = vi.fn()
      send = vi.fn()
      constructor(_url: string, protocols?: string[]) {
        expect(protocols).toEqual(['bearer.tok_ws_test'])
        sockets.push(this)
      }
    }

    vi.stubGlobal('WebSocket', MockWebSocket as unknown as typeof WebSocket)

    const onEvent = vi.fn()
    const onReconnect = vi.fn()
    const onUnauthorized = vi.fn()

    const client = new EventStreamClient({
      onEvent,
      onReconnect,
      onUnauthorized,
      minBackoffMs: 1000,
    })

    client.start()
    expect(sockets).toHaveLength(1)

    sockets[0].onopen?.()
    expect(onReconnect).toHaveBeenCalledTimes(1)

    const frame = JSON.stringify({
      type: 'task.progress',
      task_id: 't-1',
      payload: { step: 1 },
      timestamp: '2026-11-22T10:00:00Z',
    })
    sockets[0].onmessage?.({ data: frame })
    sockets[0].onmessage?.({ data: frame }) // duplicate ignored
    expect(onEvent).toHaveBeenCalledTimes(1)

    // Abnormal close triggers exponential backoff reconnect
    sockets[0].onclose?.({ code: 1006 })
    vi.advanceTimersByTime(1000)
    expect(sockets).toHaveLength(2)

    sockets[1].onopen?.()
    expect(onReconnect).toHaveBeenCalledTimes(2)

    // 1008 stops reconnection and invokes onUnauthorized
    sockets[1].onclose?.({ code: 1008 })
    vi.advanceTimersByTime(5000)
    expect(sockets).toHaveLength(2)
    expect(onUnauthorized).toHaveBeenCalledTimes(1)

    client.stop()
    vi.useRealTimers()
  })

  it('streams assistant response into chat card and marks offline send as unsent draft', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_chat_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    const encoder = new TextEncoder()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'online',
            autonomy_mode: 'full_autonomy',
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
      if (url.endsWith('/conversation/stream')) {
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(
              encoder.encode(
                'data: {"type":"route","provider":"grok","model":"grok-3-mini","is_local":false,"conversation_id":"conv-1"}\n\n',
              ),
            )
            controller.enqueue(
              encoder.encode('data: {"type":"delta","text":"All tests **passing**."}\n\n'),
            )
            controller.enqueue(encoder.encode('data: {"type":"done"}\n\n'))
            controller.close()
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))

    await waitFor(() => {
      expect(screen.getByPlaceholderText('Message Sunday...')).toBeInTheDocument()
    })

    await user.type(screen.getByPlaceholderText('Message Sunday...'), 'Run summary')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(screen.getByText(/All tests/i)).toBeInTheDocument()
    })

    // Switching away to Home and back to Sunday keeps the active conversation intact
    await user.click(screen.getByRole('button', { name: 'Home' }))
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))
    await waitFor(() => {
      expect(screen.getByPlaceholderText('Message Sunday...')).toBeInTheDocument()
      expect(screen.getByText('Run summary')).toBeInTheDocument()
      expect(screen.getByText(/All tests/i)).toBeInTheDocument()
    })

    // Go offline -> send creates Unsent draft
    await act(async () => {
      Object.defineProperty(window.navigator, 'onLine', { configurable: true, value: false })
      window.dispatchEvent(new Event('offline'))
    })
    await user.type(screen.getByPlaceholderText('Message Sunday...'), 'Offline check')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(screen.getByText('Unsent draft')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
    })
    Object.defineProperty(window.navigator, 'onLine', { configurable: true, value: true })
  })

  it('recognizes PC shutdown execution when backend connection drops mid-stream', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_shutdown_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const encoder = new TextEncoder()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), {
          status: 200,
        })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'local', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.endsWith('/conversation/stream')) {
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(
              encoder.encode('data: {"type":"task_started","task_id":"t-pwr-1","task_type":"system","status":"running"}\n\n'),
            )
            controller.error(new TypeError('Failed to fetch'))
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))
    await user.type(screen.getByPlaceholderText('Message Sunday...'), 'shut down my pc')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(
        screen.getByText(/Shutdown executed on your PC\. Connection closed as the PC powered off\./i),
      ).toBeInTheDocument()
    })
    expect(screen.queryByText(/Connection interrupted/i)).not.toBeInTheDocument()
  })

  it('resets composer textarea height after sending and shows Retry on empty model response', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_empty_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    const encoder = new TextEncoder()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'online', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.endsWith('/conversation/stream')) {
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(
              encoder.encode(
                'data: {"type":"route","provider":"my_gpu","model":"brutal-ai/qwen3.8-27b-abliterated:q4km","is_local":false,"conversation_id":"conv-empty"}\n\n',
              ),
            )
            controller.enqueue(encoder.encode('data: {"type":"done"}\n\n'))
            controller.close()
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))

    const textarea = await screen.findByPlaceholderText('Message Sunday...')
    await user.type(textarea, 'Test prompt')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(screen.getByText(/No response from brutal-ai\/qwen3\.8-27b-abliterated:q4km/i)).toBeInTheDocument()
      expect(screen.getByText(/No response returned by the model\./i)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
    })
    expect((textarea as HTMLTextAreaElement).style.height).toBe('')
  })

  it('supports searching, renaming, and deleting previous conversations in drawer', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_drawer_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    const nowIso = new Date().toISOString()
    let serverConvs = [
      { id: 'c-1', title: 'Alpha Chat', created_at: nowIso, updated_at: nowIso },
      { id: 'c-2', title: 'Beta Chat', created_at: nowIso, updated_at: nowIso },
    ]

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'online', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.includes('/conversations?')) {
        return new Response(JSON.stringify({ conversations: serverConvs }), { status: 200 })
      }
      if (url.endsWith('/conversations/c-1/messages')) {
        return new Response(
          JSON.stringify({
            conversation_id: 'c-1',
            title: 'Alpha Chat',
            messages: [{ id: 'm-1', role: 'user', content: 'Hello alpha', created_at: nowIso }],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/conversations/c-2') && method === 'PATCH') {
        const body = JSON.parse(String(init?.body || '{}')) as { title: string }
        serverConvs = serverConvs.map((c) => (c.id === 'c-2' ? { ...c, title: body.title } : c))
        return new Response(JSON.stringify({ id: 'c-2', title: body.title }), { status: 200 })
      }
      if (url.endsWith('/conversations/c-1') && method === 'DELETE') {
        serverConvs = serverConvs.filter((c) => c.id !== 'c-1')
        return new Response(JSON.stringify({ deleted: true, conversation_id: 'c-1' }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))

    // Open drawer and load conversations
    await user.click(screen.getByRole('button', { name: 'Open conversations' }))
    await waitFor(() => {
      expect(screen.getByText('Alpha Chat')).toBeInTheDocument()
      expect(screen.getByText('Beta Chat')).toBeInTheDocument()
    })

    // Open Alpha Chat so it becomes active
    await user.click(screen.getByText('Alpha Chat'))
    await waitFor(() => {
      expect(screen.getByText('Hello alpha')).toBeInTheDocument()
    })

    // Re-open drawer, search filters list
    await user.click(screen.getByRole('button', { name: 'Open conversations' }))
    const searchInput = await screen.findByLabelText('Search conversations')
    const drawerEl = searchInput.closest('.fixed') as HTMLElement
    await user.type(searchInput, 'Beta')
    expect(within(drawerEl).queryByText('Alpha Chat')).not.toBeInTheDocument()
    expect(within(drawerEl).getByText('Beta Chat')).toBeInTheDocument()

    // Rename Beta Chat
    await user.click(within(drawerEl).getByRole('button', { name: 'Rename Beta Chat' }))
    const renameInput = within(drawerEl).getByLabelText('Rename conversation title')
    await user.clear(renameInput)
    await user.type(renameInput, 'Renamed Beta')
    await user.click(within(drawerEl).getByRole('button', { name: 'Save conversation title' }))
    await waitFor(() => {
      expect(within(drawerEl).getByText('Renamed Beta')).toBeInTheDocument()
    })

    // Clear search and delete active Alpha Chat (with confirmation)
    await user.clear(searchInput)
    await waitFor(() => {
      expect(within(drawerEl).getByText('Alpha Chat')).toBeInTheDocument()
    })
    await user.click(within(drawerEl).getByRole('button', { name: 'Delete Alpha Chat' }))
    await user.click(within(drawerEl).getByRole('button', { name: 'Delete' }))

    await waitFor(() => {
      expect(within(drawerEl).queryByText('Alpha Chat')).not.toBeInTheDocument()
    })
    // Active chat was cleared when Alpha Chat was deleted
    expect(screen.queryByText('Hello alpha')).not.toBeInTheDocument()
  })

  it('does not double (Online) on route badge or duplicate autonomous reply when WS completed arrives mid-stream', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_chat_dedup')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    const wsSockets: Array<{
      onopen: (() => void) | null
      onmessage: ((e: { data: string }) => void) | null
      onclose: (() => void) | null
      close: () => void
      send: (d: string) => void
      readyState: number
    }> = []

    class MockWs {
      static OPEN = 1
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((e: { data: string }) => void) | null = null
      onclose: (() => void) | null = null
      onerror: (() => void) | null = null
      close = vi.fn()
      send = vi.fn()
      constructor() {
        wsSockets.push(this)
      }
    }
    vi.stubGlobal('WebSocket', MockWs as unknown as typeof WebSocket)

    const encoder = new TextEncoder()
    let releaseStream!: () => void
    const streamGate = new Promise<void>((resolve) => {
      releaseStream = resolve
    })

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'online',
            autonomy_mode: 'full_autonomy',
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
      if (url.endsWith('/conversation/stream')) {
        const stream = new ReadableStream({
          async start(controller) {
            controller.enqueue(
              encoder.encode(
                'data: {"type":"route","provider":"sunday-orchestrator","model":"full_autonomy (online)","is_local":false,"conversation_id":"conv-dedup"}\n\n',
              ),
            )
            controller.enqueue(
              encoder.encode(
                'data: {"type":"task_started","task_id":"task-dedup-1","task_type":"automation","status":"queued"}\n\n',
              ),
            )
            await streamGate
            controller.enqueue(
              encoder.encode('data: {"type":"delta","text":"Single clean autonomous reply."}\n\n'),
            )
            controller.enqueue(encoder.encode('data: {"type":"done"}\n\n'))
            controller.close()
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))

    await waitFor(() => {
      expect(screen.getByPlaceholderText('Message Sunday...')).toBeInTheDocument()
    })

    await user.type(screen.getByPlaceholderText('Message Sunday...'), 'open youtube')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(screen.getByText(/Running via full_autonomy \(online\)/i)).toBeInTheDocument()
    })
    expect(screen.queryByText(/\(online\)\s*\(Online\)/i)).not.toBeInTheDocument()

    // Simulate WS conversation.turn completed arriving while SSE is still streaming
    act(() => {
      for (const ws of wsSockets) {
        ws.onmessage?.({
          data: JSON.stringify({
            id: 'ws-turn-1',
            type: 'conversation.turn',
            task_id: 'task-dedup-1',
            payload: {
              phase: 'completed',
              task_id: 'task-dedup-1',
              assistant_message: 'Single clean autonomous reply.',
              status: 'completed',
            },
            timestamp: '2026-12-25T00:00:00Z',
          }),
        })
      }
    })

    releaseStream()

    await waitFor(() => {
      expect(screen.getByText('Single clean autonomous reply.')).toBeInTheDocument()
    })
    expect(screen.getAllByText(/Single clean autonomous reply\./)).toHaveLength(1)
  })

  it('supports editing a user message, regenerating a reply, jump-to-bottom on scroll up, and image attachment previews', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_chat_ux_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    const sentPrompts: string[] = []
    const encoder = new TextEncoder()
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'local', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.endsWith('/conversation/stream')) {
        const body = JSON.parse(String(init?.body || '{}')) as { message: string }
        sentPrompts.push(body.message)
        const replyText = `Reply to: ${body.message}`
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(
              encoder.encode('data: {"type":"route","provider":"ollama","model":"qwen2.5","is_local":true,"conversation_id":"conv-ux"}\n\n'),
            )
            controller.enqueue(encoder.encode(`data: {"type":"delta","text":${JSON.stringify(replyText)}}\n\n`))
            controller.enqueue(encoder.encode('data: {"type":"done"}\n\n'))
            controller.close()
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    const { container } = render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))

    // Attach an image file and verify thumbnail preview renders
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const imgFile = new File(['abc'], 'photo.png', { type: 'image/png' })
    await user.upload(fileInput, imgFile)
    await waitFor(() => {
      expect(screen.getByAltText('photo.png')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Remove photo.png' }))

    // Send first prompt
    await user.type(screen.getByPlaceholderText('Message Sunday...'), 'First prompt')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(screen.getByText('Reply to: First prompt')).toBeInTheDocument()
    })

    // Regenerate assistant response
    await user.click(screen.getByRole('button', { name: 'Regenerate response' }))
    await waitFor(() => {
      expect(sentPrompts).toEqual(['First prompt', 'First prompt'])
    })

    // Edit user message and resend
    await user.click(screen.getByRole('button', { name: 'Edit message' }))
    const editBox = screen.getByLabelText('Edit message text')
    await user.clear(editBox)
    await user.type(editBox, 'Edited prompt')
    await user.click(screen.getByRole('button', { name: /Save & Send/i }))

    await waitFor(() => {
      expect(screen.getByText('Reply to: Edited prompt')).toBeInTheDocument()
    })
    expect(sentPrompts).toEqual(['First prompt', 'First prompt', 'Edited prompt'])

    // Scroll up -> Jump to bottom button becomes active and scrolls back on click
    const scrollEl = container.querySelector('.overflow-y-auto.overscroll-contain') as HTMLElement
    Object.defineProperty(scrollEl, 'scrollHeight', { configurable: true, value: 1200 })
    Object.defineProperty(scrollEl, 'clientHeight', { configurable: true, value: 500 })
    Object.defineProperty(scrollEl, 'scrollTop', { configurable: true, writable: true, value: 100 })
    scrollEl.dispatchEvent(new Event('scroll', { bubbles: true }))

    const jumpBtn = await screen.findByRole('button', { name: 'Jump to bottom' })
    expect(jumpBtn).toHaveAttribute('aria-hidden', 'false')
    await user.click(jumpBtn)
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled()
  })

  it('supports Escape close, Clear search, error Retry, and swipe-to-close on ConversationDrawer', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_drawer_ux')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    let failConvs = true
    const nowIso = new Date().toISOString()
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'local', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.includes('/conversations?')) {
        if (failConvs) {
          return new Response(JSON.stringify({ detail: 'Core busy' }), { status: 500 })
        }
        return new Response(
          JSON.stringify({
            conversations: [
              { id: 'c-a', title: 'Alpha Thread', created_at: nowIso, updated_at: nowIso },
              { id: 'c-b', title: 'Beta Thread', created_at: nowIso, updated_at: nowIso },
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

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))
    await user.click(screen.getByRole('button', { name: 'Open conversations' }))

    // Error state shows Retry button; clicking Retry loads conversations
    const retryBtn = await screen.findByRole('button', { name: 'Retry' })
    failConvs = false
    await user.click(retryBtn)

    await waitFor(() => {
      expect(screen.getByText('Alpha Thread')).toBeInTheDocument()
      expect(screen.getByText('Beta Thread')).toBeInTheDocument()
    })

    // Clear search button restores filtered items
    const searchInput = screen.getByLabelText('Search conversations')
    await user.type(searchInput, 'Beta')
    expect(screen.queryByText('Alpha Thread')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Clear search' }))
    expect(screen.getByText('Alpha Thread')).toBeInTheDocument()

    // Escape closes drawer
    await user.keyboard('{Escape}')
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Conversations' })).not.toBeInTheDocument()
    })

    // Re-open and test swipe-to-close pointer gesture
    await user.click(screen.getByRole('button', { name: 'Open conversations' }))
    const dialog = await screen.findByRole('dialog', { name: 'Conversations' })
    const panel = dialog.firstElementChild as HTMLElement
    act(() => {
      panel.dispatchEvent(Object.assign(new Event('pointerdown', { bubbles: true }), { pointerId: 1, clientX: 240, clientY: 200 }))
      panel.dispatchEvent(Object.assign(new Event('pointermove', { bubbles: true }), { pointerId: 1, clientX: 60, clientY: 205 }))
      panel.dispatchEvent(Object.assign(new Event('pointerup', { bubbles: true }), { pointerId: 1, clientX: 60, clientY: 205 }))
    })
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Conversations' })).not.toBeInTheDocument()
    })
  })

  it('opens portaled Model & Connection sheet, switches mode, and sends empty-state suggestion chips', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_part1_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    let currentMode: 'local' | 'online' | 'auto' = 'local'
    const sentPrompts: string[] = []
    const encoder = new TextEncoder()

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: currentMode,
            active_provider: currentMode === 'online' ? 'grok' : 'ollama',
            active_model: currentMode === 'online' ? 'grok-3-mini' : 'qwen2.5:7b',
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
        return new Response(
          JSON.stringify({
            devices: [{ id: 'dev-pc', name: 'Workstation', online: true, revoked: false }],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models')) {
        return new Response(
          JSON.stringify({
            models: [
              { id: 'qwen2.5:7b', name: 'Qwen 2.5 7B', provider: 'ollama', is_local: true, enabled: true },
              { id: 'grok-3-mini', name: 'Grok 3 Mini', provider: 'grok', is_local: false, enabled: true },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(JSON.stringify({}), { status: 200 })
      }
      if (url.endsWith('/system/modes') && method === 'PUT') {
        const body = JSON.parse(String(init?.body || '{}')) as { mode: 'local' | 'online' | 'auto' }
        currentMode = body.mode
        return new Response(
          JSON.stringify({
            mode: currentMode,
            active_provider: currentMode === 'online' ? 'grok' : 'ollama',
            active_model: currentMode === 'online' ? 'grok-3-mini' : 'qwen2.5:7b',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/conversation/stream')) {
        const body = JSON.parse(String(init?.body || '{}')) as { message: string }
        sentPrompts.push(body.message)
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(
              encoder.encode('data: {"type":"route","provider":"ollama","model":"qwen2.5:7b","is_local":true,"conversation_id":"conv-sugg"}\n\n'),
            )
            controller.enqueue(encoder.encode('data: {"type":"delta","text":"PC is idle and healthy."}\n\n'))
            controller.enqueue(encoder.encode('data: {"type":"done"}\n\n'))
            controller.close()
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))

    // Open Model & Connection sheet via the center Sunday header button
    await user.click(screen.getByRole('button', { name: 'Model and connection' }))
    const sheet = await screen.findByRole('dialog', { name: 'Model and connection' })
    expect(sheet.parentElement).toBe(document.body)
    expect(within(sheet).getByText('Workstation')).toBeInTheDocument()
    expect(within(sheet).getByText('ollama')).toBeInTheDocument()

    // Switch routing mode to Online
    await user.click(within(sheet).getByRole('radio', { name: 'Online' }))
    await waitFor(() => {
      expect(within(sheet).getByText('Grok 3 Mini')).toBeInTheDocument()
    })

    await user.click(within(sheet).getByRole('button', { name: 'Close model sheet' }))
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Model and connection' })).not.toBeInTheDocument()
    })

    // Tap one of the 3 empty-state suggestion chips
    await user.click(screen.getByRole('button', { name: "Summarize what's running on my PC" }))
    await waitFor(() => {
      expect(sentPrompts).toEqual(["Summarize what's running on my PC"])
      expect(screen.getByText('PC is idle and healthy.')).toBeInTheDocument()
    })
  })

  it('morphs single Send/Stop button during streaming and hides BottomNav when keyboard opens', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_part2_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    let currentInnerHeight = 800
    let vvHeight = 800
    const vvListeners = new Set<() => void>()
    const mockVv = {
      get height() {
        return vvHeight
      },
      addEventListener: (_type: string, cb: () => void) => {
        vvListeners.add(cb)
      },
      removeEventListener: (_type: string, cb: () => void) => {
        vvListeners.delete(cb)
      },
    }
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      get: () => currentInnerHeight,
    })
    Object.defineProperty(window, 'visualViewport', {
      configurable: true,
      value: mockVv,
    })

    const encoder = new TextEncoder()

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'local', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.endsWith('/conversation/stream')) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(
              encoder.encode('data: {"type":"route","provider":"ollama","model":"qwen2.5:7b","is_local":true,"conversation_id":"conv-morph"}\n\n'),
            )
            init?.signal?.addEventListener('abort', () => {
              controller.error(new DOMException('Aborted', 'AbortError'))
            })
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))

    const nav = screen.getByRole('navigation', { name: 'Primary navigation' })
    expect(nav).toHaveAttribute('aria-hidden', 'false')

    // Simulate software keyboard opening (viewport shrinks >120px)
    act(() => {
      vvHeight = 460
      currentInnerHeight = 460
      for (const cb of vvListeners) cb()
      window.dispatchEvent(new Event('resize'))
    })
    expect(nav).toHaveAttribute('aria-hidden', 'true')

    // Simulate keyboard closing
    act(() => {
      vvHeight = 800
      currentInnerHeight = 800
      for (const cb of vvListeners) cb()
      window.dispatchEvent(new Event('resize'))
    })
    expect(nav).toHaveAttribute('aria-hidden', 'false')

    // Single Send/Stop button morphs to Stop during streaming, then back to Send on click
    const input = screen.getByPlaceholderText('Message Sunday...')
    await user.type(input, 'Test morph')
    const sendBtn = screen.getByRole('button', { name: 'Send message' })
    await user.click(sendBtn)

    const stopBtn = await screen.findByRole('button', { name: 'Stop streaming' })
    expect(stopBtn).toBe(sendBtn)

    await user.click(stopBtn)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Send message' })).toBe(sendBtn)
    })
  })

  it('supports long-press in ConversationDrawer for Rename and Delete and cancels on drag >10px', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_part3_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    const nowIso = new Date().toISOString()
    let serverConvs = [
      { id: 'c-lp-1', title: 'Long Press Chat', created_at: nowIso, updated_at: nowIso },
    ]

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'local', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.includes('/conversations?')) {
        return new Response(JSON.stringify({ conversations: serverConvs }), { status: 200 })
      }
      if (url.endsWith('/conversations/c-lp-1') && method === 'PATCH') {
        const body = JSON.parse(String(init?.body || '{}')) as { title: string }
        serverConvs = serverConvs.map((c) => (c.id === 'c-lp-1' ? { ...c, title: body.title } : c))
        return new Response(JSON.stringify({ id: 'c-lp-1', title: body.title }), { status: 200 })
      }
      if (url.endsWith('/conversations/c-lp-1') && method === 'DELETE') {
        serverConvs = serverConvs.filter((c) => c.id !== 'c-lp-1')
        return new Response(JSON.stringify({ deleted: true }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Sunday' }))
    await user.click(screen.getByRole('button', { name: 'Open conversations' }))

    const rowBtn = await screen.findByRole('button', { name: /^Long Press Chat/i })

    // Moving >10px cancels long press
    act(() => {
      rowBtn.dispatchEvent(Object.assign(new Event('pointerdown', { bubbles: true }), { pointerId: 1, clientX: 100, clientY: 200 }))
      rowBtn.dispatchEvent(Object.assign(new Event('pointermove', { bubbles: true }), { pointerId: 1, clientX: 100, clientY: 225 }))
    })
    await new Promise((r) => setTimeout(r, 500))
    expect(screen.queryByRole('menu', { name: 'Conversation actions' })).not.toBeInTheDocument()

    // Holding for 450ms opens Conversation actions menu -> Rename
    act(() => {
      rowBtn.dispatchEvent(Object.assign(new Event('pointerdown', { bubbles: true }), { pointerId: 2, clientX: 100, clientY: 200 }))
    })
    const menu = await screen.findByRole('menu', { name: 'Conversation actions' })
    await user.click(within(menu).getByRole('menuitem', { name: 'Rename' }))

    const renameInput = screen.getByLabelText('Rename conversation title')
    await user.clear(renameInput)
    await user.type(renameInput, 'Renamed Via Long Press')
    await user.click(screen.getByRole('button', { name: 'Save conversation title' }))
    await waitFor(() => {
      expect(screen.getByText('Renamed Via Long Press')).toBeInTheDocument()
    })

    // Long press again -> Delete
    const updatedRowBtn = screen.getByRole('button', { name: /^Renamed Via Long Press/i })
    act(() => {
      updatedRowBtn.dispatchEvent(Object.assign(new Event('pointerdown', { bubbles: true }), { pointerId: 3, clientX: 100, clientY: 200 }))
    })
    const menu2 = await screen.findByRole('menu', { name: 'Conversation actions' })
    await user.click(within(menu2).getByRole('menuitem', { name: 'Delete' }))
    await user.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => {
      expect(screen.queryByText('Renamed Via Long Press')).not.toBeInTheDocument()
    })
  })

  it('supports drag-down-to-close on ChatModelSheet and rapid tab switching without breaking CoreSphere', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_part4_5')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')
    Element.prototype.scrollIntoView = vi.fn()

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({ mode: 'local', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.endsWith('/models')) {
        return new Response(JSON.stringify({ models: [] }), { status: 200 })
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(JSON.stringify({}), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })

    // Rapid tab switching: Home -> Sunday -> Tasks -> Home
    await user.click(screen.getByRole('button', { name: 'Sunday' }))
    await user.click(screen.getByRole('button', { name: 'Tasks' }))
    await user.click(screen.getByRole('button', { name: 'Home' }))
    expect(screen.getByTestId('core-sphere')).toBeInTheDocument()

    // Open Model & Connection sheet and drag down to dismiss
    await user.click(screen.getByRole('button', { name: 'Sunday' }))
    await user.click(screen.getByRole('button', { name: 'Model and connection' }))
    const sheetDialog = await screen.findByRole('dialog', { name: 'Model and connection' })
    const sheetPanel = sheetDialog.lastElementChild as HTMLElement

    act(() => {
      sheetPanel.dispatchEvent(Object.assign(new Event('pointerdown', { bubbles: true }), { pointerId: 1, clientX: 180, clientY: 500 }))
      sheetPanel.dispatchEvent(Object.assign(new Event('pointermove', { bubbles: true }), { pointerId: 1, clientX: 180, clientY: 680 }))
      sheetPanel.dispatchEvent(Object.assign(new Event('pointerup', { bubbles: true }), { pointerId: 1, clientX: 180, clientY: 680 }))
    })

    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Model and connection' })).not.toBeInTheDocument()
    })
  })
})
