import { describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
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
      window.dispatchEvent(new Event('offline'))
    })
    await user.type(screen.getByPlaceholderText('Message Sunday...'), 'Offline check')
    await user.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(screen.getByText('Unsent draft')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
    })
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
})
