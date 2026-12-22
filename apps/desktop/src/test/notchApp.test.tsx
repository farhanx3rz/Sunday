import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { NotchApp } from '../notch/NotchApp'

const mockInvoke = vi.fn(async (cmd: string) => {
  if (cmd === 'get_backend_url') return 'http://127.0.0.1:8000'
  if (cmd === 'get_stored_token') return null
  return undefined
})
const eventHandlers = new Map<string, (ev: { payload: unknown }) => void>()

vi.mock('@tauri-apps/api/core', () => ({
  invoke: (...args: unknown[]) => mockInvoke(...args),
  isTauri: () => true,
}))

vi.mock('@tauri-apps/api/event', () => ({
  emit: vi.fn().mockResolvedValue(undefined),
  listen: vi.fn(async (eventName: string, cb: (ev: { payload: unknown }) => void) => {
    eventHandlers.set(eventName, cb)
    return () => {
      eventHandlers.delete(eventName)
    }
  }),
}))

describe('NotchApp fluid Clicky morphing, hover micro-expand, live bars, and real PTT mic', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    eventHandlers.clear()
    mockInvoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'get_backend_url') return 'http://127.0.0.1:8000'
      if (cmd === 'get_stored_token') return null
      return undefined
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/voice/wake-events')) {
          return new Response(
            JSON.stringify({ running: true, awake: true, level: 0.72, partial_transcript: 'Draw a quick diagram' }),
            { status: 200 },
          )
        }
        if (url.includes('/voice/ptt')) {
          return new Response(JSON.stringify({ ok: true }), { status: 200 })
        }
        return new Response(JSON.stringify({ cards: [], tasks: [] }), { status: 200 })
      }),
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('morphs idle 116x22 -> hover 154x26 -> expanded 396x452 -> slim status pill 276x32 and triggers /voice/ptt', async () => {
    const { getByTestId, queryByTestId, getByText, queryByText, getByLabelText } = render(<NotchApp />)

    const pill = getByTestId('notch-collapsed-pill')
    expect(pill).toBeTruthy()
    expect(queryByTestId('notch-expanded-panel')).toBeNull()
    expect(mockInvoke).toHaveBeenCalledWith('set_notch_interactive_rect', { width: 116, height: 22 })

    // Hover micro-expand -> 154x26 with quiet mic indicator
    await act(async () => {
      fireEvent.mouseEnter(pill.parentElement!)
    })
    expect(getByTestId('notch-hover-mic')).toBeTruthy()
    expect(mockInvoke).toHaveBeenCalledWith('set_notch_interactive_rect', { width: 154, height: 26 })

    // 1-click expands Peek panel -> 396x452
    await act(async () => {
      fireEvent.click(pill)
    })
    expect(getByTestId('notch-expanded-panel')).toBeTruthy()
    expect(mockInvoke).toHaveBeenCalledWith('set_notch_expanded', {
      expanded: true,
      width: 396,
      height: 452,
    })
    expect(mockInvoke).toHaveBeenCalledWith('set_notch_interactive_rect', { width: 396, height: 452 })

    // Clean Clicky chrome with no slop badges
    expect(queryByText('DeepSeek')).toBeNull()
    expect(getByText('Ready')).toBeTruthy()
    expect(getByText('Alt+S')).toBeTruthy()

    // Toggle real Mic PTT start -> posts /voice/ptt and hydrates live waveform when collapsed
    await act(async () => {
      fireEvent.click(getByLabelText('Voice Hold'))
      await Promise.resolve()
      await Promise.resolve()
    })
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    const pttStartCall = fetchMock.mock.calls.find(
      ([u, init]) => String(u).includes('/voice/ptt') && String((init as RequestInit)?.body || '').includes('start'),
    )
    expect(pttStartCall).toBeTruthy()

    // Switch tabs
    await act(async () => {
      fireEvent.click(getByText(/Brief \(/))
      fireEvent.click(getByText(/Jobs \(/))
      fireEvent.click(getByText('Ask'))
    })

    // Collapse while listening -> morphs into slim 276x32 status pill with live amplitude bars
    await act(async () => {
      fireEvent.keyDown(window, { key: 'Escape' })
    })
    expect(queryByTestId('notch-expanded-panel')).toBeNull()
    expect(getByTestId('notch-status-pill')).toBeTruthy()
    expect(getByTestId('notch-live-bars')).toBeTruthy()
    expect(mockInvoke).toHaveBeenCalledWith('set_notch_interactive_rect', { width: 276, height: 32 })

    // Re-expand, stop Voice Hold PTT, and close via X button
    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })
    await act(async () => {
      fireEvent.click(getByLabelText('Voice Hold'))
      await Promise.resolve()
    })
    const pttStopCall = fetchMock.mock.calls.find(
      ([u, init]) => String(u).includes('/voice/ptt') && String((init as RequestInit)?.body || '').includes('stop'),
    )
    expect(pttStopCall).toBeTruthy()

    await act(async () => {
      fireEvent.click(getByTestId('notch-collapse-btn'))
    })
    expect(queryByTestId('notch-expanded-panel')).toBeNull()
  })

  it('never sends a Cloud stored token to 127.0.0.1:8000 and uses sunday:local-token instead', async () => {
    mockInvoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'get_backend_url') return 'https://cloud.example.com'
      if (cmd === 'get_stored_token') return 'cloud-secret-token-should-never-hit-local'
      return undefined
    })

    render(<NotchApp />)
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    const cloudTokenCalls = fetchMock.mock.calls.filter(([, init]) => {
      const headers = (init as RequestInit | undefined)?.headers as Record<string, string> | undefined
      return headers?.Authorization?.includes('cloud-secret-token-should-never-hit-local')
    })
    expect(cloudTokenCalls).toHaveLength(0)
    expect(fetchMock).not.toHaveBeenCalled()

    await act(async () => {
      eventHandlers.get('sunday:local-token')?.({
        payload: { token: 'local-desktop-token-123', authenticated: true },
      })
      await Promise.resolve()
      await Promise.resolve()
    })

    const deckCall = fetchMock.mock.calls.find(([u]) => String(u).includes('/proactive/deck'))
    expect(deckCall).toBeTruthy()
    const authHeader = ((deckCall?.[1] as RequestInit | undefined)?.headers as Record<string, string> | undefined)?.Authorization
    expect(authHeader).toBe('Bearer local-desktop-token-123')
  })

  it('runs brief, streams Run suggestion with background_handoff=false, and formats Markdown replies cleanly', async () => {
    const encoder = new TextEncoder()
    const streamPayload =
      'data: ' +
      JSON.stringify({ type: 'delta', text: '## Screen Focus\n\n- **Active**: `App.tsx` debugging\n- Next step: run tests' }) +
      '\n\n'

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/proactive/brief') && init?.method === 'POST') {
          return new Response(
            JSON.stringify({
              id: 'pc_live1',
              kind: 'morning_brief',
              title: 'Live Screen Brief',
              summary: 'Active window: Antigravity IDE',
              suggested_prompt: 'Summarize what is on my screen',
            }),
            { status: 200 },
          )
        }
        if (url.includes('/proactive/cards/') && url.includes('/accept')) {
          return new Response(JSON.stringify({ accepted: true }), { status: 200 })
        }
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(streamPayload))
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        return new Response(JSON.stringify({ cards: [], tasks: [] }), { status: 200 })
      }),
    )

    const { getByTestId, getByText } = render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:local-token')?.({
        payload: { token: 'local-tok-abc', authenticated: true },
      })
      fireEvent.click(getByTestId('notch-collapsed-pill'))
      await Promise.resolve()
    })

    // Open Brief tab and click Run brief
    await act(async () => {
      fireEvent.click(getByText(/Brief \(/))
    })
    await act(async () => {
      fireEvent.click(getByTestId('notch-run-brief-btn'))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(getByText('Live Screen Brief')).toBeTruthy()

    // Click Run suggestion -> accepts card, switches to Ask, streams with background_handoff=false, renders Markdown
    await act(async () => {
      fireEvent.click(getByText('Run suggestion'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    const convCall = fetchMock.mock.calls.find(([u]) => String(u).includes('/conversation/stream'))
    expect(convCall).toBeTruthy()
    const body = JSON.parse(String((convCall?.[1] as RequestInit)?.body || '{}'))
    expect(body.background_handoff).toBe(false)
    expect(body.include_screen_context).toBe(true)

    expect(getByTestId('notch-formatted-reply')).toBeTruthy()
    expect(getByText('Screen Focus')).toBeTruthy()
    expect(getByText('App.tsx')).toBeTruthy()
  })

  it('auto-collapses into slim Speaking pill with red Stop button when draw_op streams in and stops cleanly on click', async () => {
    const encoder = new TextEncoder()
    const streamPayload =
      'data: ' +
      JSON.stringify({
        type: 'draw_op',
        op: { op: 'figure3d', id: 'f1', framed: false, parts: [{ kind: 'sphere', r: 0.6, color: 'sun' }] },
      }) +
      '\n\n' +
      'data: ' +
      JSON.stringify({ type: 'subtitle', line: 0, text: 'Here is a glowing core floating cleanly.' }) +
      '\n\n'

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(streamPayload))
            },
          })
          return new Response(stream, { status: 200 })
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    const { getByTestId, queryByTestId, getByPlaceholderText, getByLabelText } = render(<NotchApp />)
    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })
    expect(getByTestId('notch-expanded-panel')).toBeTruthy()

    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'Draw a core' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    // Auto-collapsed to slim pill with Stop button
    expect(queryByTestId('notch-expanded-panel')).toBeNull()
    const stopBtn = getByTestId('notch-stop-btn')
    expect(stopBtn).toBeTruthy()
    expect(mockInvoke).toHaveBeenCalledWith('dispatch_canvas_subtitle', {
      text: 'Here is a glowing core floating cleanly.',
      speaking: true,
      clear: false,
    })

    // Clicking red Stop triggers /voice/barge-in and clears subtitle
    await act(async () => {
      fireEvent.click(stopBtn)
      await Promise.resolve()
      await Promise.resolve()
    })
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/voice/barge-in'))).toBe(true)
    expect(mockInvoke).toHaveBeenCalledWith('dispatch_canvas_subtitle', {
      text: '',
      speaking: false,
      clear: true,
    })
  })

  it('forwards sunday:canvas-state as canvas_state in /conversation/stream requests', async () => {
    const encoder = new TextEncoder()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode('data: ' + JSON.stringify({ type: 'delta', text: 'Updated.' }) + '\n\n'))
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        return new Response(JSON.stringify({ cards: [], tasks: [] }), { status: 200 })
      }),
    )

    const { getByTestId, getByPlaceholderText, getByLabelText } = render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:canvas-state')?.({
        payload: { state: 'reactor: figure3d at (690,270) (540x480) "Arc Reactor"' },
      })
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'also show its working' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    const convCall = fetchMock.mock.calls.find(([u]) => String(u).includes('/conversation/stream'))
    expect(convCall).toBeTruthy()
    const body = JSON.parse(String((convCall?.[1] as RequestInit)?.body || '{}'))
    expect(body.canvas_state).toBe('reactor: figure3d at (690,270) (540x480) "Arc Reactor"')
  })

  it('triggers /conversation/stream when sunday:followup-prompt event fires', async () => {
    const encoder = new TextEncoder()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode('data: ' + JSON.stringify({ type: 'delta', text: 'Four cylinders firing.' }) + '\n\n'))
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        return new Response(JSON.stringify({ cards: [], tasks: [] }), { status: 200 })
      }),
    )

    render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:followup-prompt')?.({
        payload: { prompt: 'Show all four cylinders firing' },
      })
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    const convCall = fetchMock.mock.calls.find(([u]) => String(u).includes('/conversation/stream'))
    expect(convCall).toBeTruthy()
    const body = JSON.parse(String((convCall?.[1] as RequestInit)?.body || '{}'))
    expect(body.message).toBe('Show all four cylinders firing')
  })

  it('mute button silences speech, resets Speaking to Ready, calls /voice/barge-in, and echoed canvas-ops do not stick Speaking', async () => {
    const encoder = new TextEncoder()
    const streamPayload =
      'data: ' +
      JSON.stringify({
        type: 'draw_op',
        op: { op: 'figure3d', id: 'f_mute', framed: false, code: 'f.cyl({ r: 0.5, h: 1 })' },
      }) +
      '\n\n' +
      'data: ' +
      JSON.stringify({ type: 'subtitle', line: 0, text: 'Watch the cylinder.' }) +
      '\n\n'

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(streamPayload))
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    const { getByTestId, queryByTestId, getByText, getByPlaceholderText, getByLabelText } = render(<NotchApp />)
    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    // Click Mute before sending: status must stay Ready (not stuck Speaking) and /voice/barge-in must fire
    await act(async () => {
      fireEvent.click(getByTestId('notch-mute-btn'))
      await Promise.resolve()
      await Promise.resolve()
    })
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/voice/barge-in'))).toBe(true)

    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'Draw a cylinder' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    // Stream completed while muted: must NOT be stuck in Speaking pill
    expect(queryByTestId('notch-status-pill')).toBeNull()

    // Re-expand and verify echoed sunday:canvas-ops does not flip Ready -> Speaking
    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
      eventHandlers.get('sunday:canvas-ops')?.({
        payload: { op: 'figure3d', id: 'echo_1', parts: [{ kind: 'box' }] },
      })
    })
    expect(getByText('Ready')).toBeTruthy()
  })

  it('scrolls to bottom when re-opening notch at bottom, and restores saved scrollTop when scrolled up', async () => {
    const encoder = new TextEncoder()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(
                encoder.encode('data: ' + JSON.stringify({ type: 'token', text: 'Reply line' }) + '\n\n'),
              )
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        return new Response(JSON.stringify({ cards: [], tasks: [] }), { status: 200 })
      }),
    )

    const scrollIntoViewMock = vi.fn()
    const origScrollIntoView = HTMLElement.prototype.scrollIntoView
    HTMLElement.prototype.scrollIntoView = scrollIntoViewMock

    try {
      const { getByTestId, getByPlaceholderText, getByLabelText } = render(<NotchApp />)

      // Open notch and send a message
      await act(async () => {
        fireEvent.click(getByTestId('notch-collapsed-pill'))
      })
      await act(async () => {
        fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'Hello notch' } })
        fireEvent.click(getByLabelText('Send'))
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
      })

      const thread = getByTestId('notch-chat-thread')
      Object.defineProperty(thread, 'scrollHeight', { configurable: true, value: 800 })
      Object.defineProperty(thread, 'clientHeight', { configurable: true, value: 260 })

      // Collapse and re-open while pinned at bottom -> should scroll to bottom (scrollHeight = 800, not 0)
      scrollIntoViewMock.mockClear()
      await act(async () => {
        fireEvent.click(getByTestId('notch-collapse-btn'))
      })
      await act(async () => {
        fireEvent.click(getByTestId('notch-collapsed-pill'))
      })

      const reopenedThread = getByTestId('notch-chat-thread')
      expect(scrollIntoViewMock).toHaveBeenCalledWith({ behavior: 'auto', block: 'end' })

      // Simulate user scrolling up to scrollTop = 140
      Object.defineProperty(reopenedThread, 'scrollHeight', { configurable: true, value: 800 })
      Object.defineProperty(reopenedThread, 'clientHeight', { configurable: true, value: 260 })
      reopenedThread.scrollTop = 140
      await act(async () => {
        fireEvent.scroll(reopenedThread)
      })

      // Collapse and re-open again -> should restore scrollTop = 140 instead of resetting to 0 or jumping to bottom
      scrollIntoViewMock.mockClear()
      await act(async () => {
        fireEvent.click(getByTestId('notch-collapse-btn'))
      })
      await act(async () => {
        fireEvent.click(getByTestId('notch-collapsed-pill'))
      })

      const restoredThread = getByTestId('notch-chat-thread')
      Object.defineProperty(restoredThread, 'scrollHeight', { configurable: true, value: 800 })
      Object.defineProperty(restoredThread, 'clientHeight', { configurable: true, value: 260 })
      // Trigger rAF / layout sync
      await act(async () => {
        await new Promise((r) => setTimeout(r, 25))
      })
      expect(restoredThread.scrollTop).toBe(140)
      expect(scrollIntoViewMock).not.toHaveBeenCalled()
    } finally {
      HTMLElement.prototype.scrollIntoView = origScrollIntoView
    }
  })

  it('allows clearing individual finished jobs and clearing all past jobs while keeping running jobs', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        const method = (init?.method || 'GET').toUpperCase()
        if (url.includes('/tasks/past-logs') && method === 'DELETE') {
          return new Response(JSON.stringify({ deleted: 1, deleted_ids: ['job-done-2'] }), { status: 200 })
        }
        if (url.includes('/tasks/job-done-1') && method === 'DELETE') {
          return new Response(JSON.stringify({ deleted: true, task_id: 'job-done-1' }), { status: 200 })
        }
        if (url.includes('/tasks?limit=8') && method === 'GET') {
          return new Response(
            JSON.stringify({
              tasks: [
                { id: 'job-run-1', user_request: 'Active scan', status: 'running' },
                { id: 'job-done-1', user_request: 'Old summary', status: 'completed' },
                { id: 'job-done-2', user_request: 'Failed export', status: 'failed' },
              ],
            }),
            { status: 200 },
          )
        }
        if (url.includes('/proactive/deck')) {
          return new Response(JSON.stringify({ cards: [] }), { status: 200 })
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    const { getByTestId, queryByTestId, getByText } = render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:local-token')?.({ payload: { token: 'local-tok-123' } })
      await Promise.resolve()
    })

    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
      await Promise.resolve()
      await Promise.resolve()
    })

    await act(async () => {
      fireEvent.click(getByText(/Jobs \(3\)/))
    })

    // Running job has no clear button; finished jobs do
    expect(queryByTestId('notch-clear-job-job-run-1')).toBeNull()
    expect(getByTestId('notch-clear-job-job-done-1')).toBeTruthy()
    expect(getByTestId('notch-clear-job-job-done-2')).toBeTruthy()

    // Clear a single job
    await act(async () => {
      fireEvent.click(getByTestId('notch-clear-job-job-done-1'))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(queryByTestId('notch-job-job-done-1')).toBeNull()
    expect(getByTestId('notch-job-job-done-2')).toBeTruthy()
    expect(getByTestId('notch-job-job-run-1')).toBeTruthy()

    // Clear all remaining past jobs
    await act(async () => {
      fireEvent.click(getByTestId('notch-clear-jobs-btn'))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(queryByTestId('notch-job-job-done-2')).toBeNull()
    expect(getByTestId('notch-job-job-run-1')).toBeTruthy()
    expect(queryByTestId('notch-clear-jobs-btn')).toBeNull()
  })

  it('syncs Orb voice turns with drawings into the Notch chat thread and shows Clear screen', async () => {
    const { getByTestId, getByText } = render(<NotchApp />)

    await act(async () => {
      eventHandlers.get('sunday:notch-voice-turn')?.({
        payload: {
          transcript: 'Draw an arc reactor',
          reply: 'Here is the 3D arc reactor model.',
          hasDrawings: true,
        },
      })
    })

    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    expect(getByText('Draw an arc reactor')).toBeTruthy()
    expect(getByText('Here is the 3D arc reactor model.')).toBeTruthy()
    expect(getByText('Clear screen')).toBeTruthy()
  })

  it('collapses stripped-directive blank lines in FormattedReply and uses an auto-growing textarea composer with normal fontFeatureSettings', async () => {
    const { getByTestId, getByPlaceholderText } = render(<NotchApp />)

    await act(async () => {
      eventHandlers.get('sunday:notch-voice-turn')?.({
        payload: {
          transcript: 'Test',
          reply: 'First sentence.\n\n\n\nSecond sentence   with   spaces.',
          hasDrawings: false,
        },
      })
    })

    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    const formatted = getByTestId('notch-formatted-reply')
    expect(formatted.textContent).toContain('First sentence.')
    expect(formatted.textContent).toContain('Second sentence with spaces.')
    expect(formatted.children.length).toBe(3)

    const composer = getByPlaceholderText('Ask Sunday') as HTMLTextAreaElement
    expect(composer.tagName).toBe('TEXTAREA')
    expect(composer.style.fontFeatureSettings).toBe('normal')

    await act(async () => {
      fireEvent.change(composer, { target: { value: 'Hello via textarea' } })
      fireEvent.keyDown(composer, { key: 'Enter', shiftKey: false })
      await Promise.resolve()
    })

    expect(getByTestId('notch-chat-thread').textContent).toContain('Hello via textarea')
  })

  it('starts scroll-watch with auto_continue for walkthrough prompts, auto-continues on canvas.scroll_settled, and stops on clear', async () => {
    const encoder = new TextEncoder()
    let streamCount = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          streamCount += 1
          const op =
            streamCount === 1
              ? { op: 'scroll_cue', id: 'sc1', line: 0, label: 'Scroll to topic 2', x: 1320, y: 860 }
              : { op: 'keep_notes_only' }
          const payload =
            'data: ' +
            JSON.stringify({ type: 'draw_op', op }) +
            '\n\n' +
            'data: ' +
            JSON.stringify({ type: 'subtitle', line: 0, text: `Topic ${streamCount} explained.` }) +
            '\n\n'
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(payload))
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        return new Response(JSON.stringify({ tracking: true }), { status: 200 })
      }),
    )

    class MockWebSocket {
      static instances: MockWebSocket[] = []
      onmessage: ((ev: { data: string }) => void) | null = null
      onerror: (() => void) | null = null
      onclose: (() => void) | null = null
      constructor(_url: string, _protos?: string[]) {
        MockWebSocket.instances.push(this)
      }
      close() {}
    }
    vi.stubGlobal('WebSocket', MockWebSocket)

    const { getByTestId, getByPlaceholderText, getByLabelText } = render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:local-token')?.({ payload: { token: 'tok-walk-1', authenticated: true } })
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), {
        target: { value: 'Explain all 10 topics on my screen' },
      })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    const startCall = fetchMock.mock.calls.find(([u]) => String(u).includes('/canvas/scroll-watch/start'))
    expect(startCall).toBeTruthy()
    const startBody = JSON.parse(String((startCall?.[1] as RequestInit)?.body || '{}'))
    expect(startBody.auto_continue).toBe(true)

    expect(MockWebSocket.instances.length).toBeGreaterThan(0)
    const ws = MockWebSocket.instances[MockWebSocket.instances.length - 1]
    await act(async () => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'canvas.scroll_settled', payload: { direction: 'down', cumulative_dy: -320 } }) })
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    const convCalls = fetchMock.mock.calls.filter(([u]) => String(u).includes('/conversation/stream'))
    expect(convCalls.length).toBe(2)
    const secondBody = JSON.parse(String((convCalls[1][1] as RequestInit)?.body || '{}'))
    expect(secondBody.force_fresh_screen).toBe(true)
    expect(secondBody.scroll_continuation).toBe(true)

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-cleared'))
      await Promise.resolve()
    })
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/canvas/scroll-watch/stop'))).toBe(true)
  })

  it('prompts for auto-scroll permission on "Explain everything on my page", scrolls smoothly on Notch "yes keep scrolling", and stops at page end', async () => {
    const encoder = new TextEncoder()
    let streamNum = 0
    let scrollCalls = 0
    const canvasOps: Array<Record<string, unknown>> = []
    const onOps = (ev: Event) => {
      const d = (ev as CustomEvent<Record<string, unknown>>).detail
      if (d) canvasOps.push(d)
    }
    window.addEventListener('sunday:canvas-ops', onOps)

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          streamNum += 1
          const payload =
            'data: ' +
            JSON.stringify({ type: 'subtitle', line: 0, text: `Section ${streamNum} explained.` }) +
            '\n\n'
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(payload))
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        if (url.includes('/canvas/walkthrough/scroll-next')) {
          scrollCalls += 1
          return new Response(
            JSON.stringify(
              scrollCalls === 1
                ? { scrolled: true, reached_end: false, dy: -220, step: 1 }
                : { scrolled: false, reached_end: true, dy: 0, step: 1 },
            ),
            { status: 200 },
          )
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    try {
      const { getByTestId, getByPlaceholderText, getByLabelText, queryByTestId } = render(<NotchApp />)
      await act(async () => {
        eventHandlers.get('sunday:local-token')?.({ payload: { token: 'tok-page-1', authenticated: true } })
        fireEvent.click(getByTestId('notch-collapsed-pill'))
      })

      await act(async () => {
        fireEvent.change(getByPlaceholderText('Ask Sunday'), {
          target: { value: 'Explain everything on my page' },
        })
        fireEvent.click(getByLabelText('Send'))
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
      })

      // Should ask permission in Notch & call /canvas/walkthrough/prompt-scroll
      expect(getByTestId('notch-scroll-permission-banner')).toBeTruthy()
      const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
      expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/canvas/walkthrough/prompt-scroll'))).toBe(true)

      // User grants permission by typing in the Notch
      await act(async () => {
        fireEvent.change(getByPlaceholderText('Ask Sunday'), {
          target: { value: 'yes keep scrolling' },
        })
        fireEvent.click(getByLabelText('Send'))
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
      })

      expect(queryByTestId('notch-scroll-permission-banner')).toBeNull()
      expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/canvas/walkthrough/permission'))).toBe(true)
      expect(mockInvoke).toHaveBeenCalledWith('dispatch_canvas_ops', { ops: { op: 'transition_topic' } })
      expect(scrollCalls).toBeGreaterThanOrEqual(1)
      expect(streamNum).toBeGreaterThanOrEqual(2)
    } finally {
      window.removeEventListener('sunday:canvas-ops', onOps)
    }
  })

  it('toggles TTS voice provider between ElevenLabs (EL) and Kokoro', async () => {
    const { getByTestId } = render(<NotchApp />)
    await act(async () => {
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    const btn = getByTestId('notch-tts-provider-btn')
    expect(btn.textContent).toBe('EL')

    await act(async () => {
      fireEvent.click(btn)
    })
    expect(btn.textContent).toBe('Kokoro')

    await act(async () => {
      fireEvent.click(btn)
    })
    expect(btn.textContent).toBe('EL')
  })

  it('keeps "Explain everything on my screen" scoped without scroll prompt, and remembers auto-scroll across new pages until stopped', async () => {
    const encoder = new TextEncoder()
    let promptScrollCalls = 0
    let scrollNextCalls = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(
                encoder.encode('data: ' + JSON.stringify({ type: 'delta', text: 'Explaining visible topic.' }) + '\n\n'),
              )
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        if (url.includes('/canvas/walkthrough/prompt-scroll')) {
          promptScrollCalls += 1
          return new Response(JSON.stringify({ ok: true }), { status: 200 })
        }
        if (url.includes('/canvas/walkthrough/scroll-next')) {
          scrollNextCalls += 1
          return new Response(
            JSON.stringify(
              scrollNextCalls >= 2
                ? { scrolled: false, reached_end: true, dy: 0, step: 1 }
                : { scrolled: true, reached_end: false, dy: -200, step: 1 },
            ),
            { status: 200 },
          )
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    const { getByTestId, getByPlaceholderText, getByLabelText, queryByTestId } = render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:local-token')?.({ payload: { token: 'tok-remember-1', authenticated: true } })
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    // 1. "Explain everything on my screen" must NOT ask to scroll
    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'Explain everything on my screen' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(promptScrollCalls).toBe(0)
    expect(queryByTestId('notch-scroll-permission-banner')).toBeNull()

    // 2. "Explain everything on my page" asks once, user grants "yes keep scrolling"
    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'Explain everything on my page' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(promptScrollCalls).toBe(2)
    expect(getByTestId('notch-scroll-permission-banner')).toBeTruthy()

    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'yes keep scrolling' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(scrollNextCalls).toBeGreaterThanOrEqual(1)

    // 3. Starting a brand new page walkthrough remembers approval and does NOT prompt again
    scrollNextCalls = 0
    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'Explain everything on this page' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(promptScrollCalls).toBe(2)
    expect(scrollNextCalls).toBeGreaterThanOrEqual(1)
  })

  it('never asks to scroll or auto-scrolls when /conversation/stream emits an error without content', async () => {
    const encoder = new TextEncoder()
    let promptScrollCalls = 0
    let scrollNextCalls = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/conversation/stream')) {
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(
                encoder.encode('data: ' + JSON.stringify({ type: 'error', message: 'Upstream HTTP 503' }) + '\n\n'),
              )
              controller.close()
            },
          })
          return new Response(stream, { status: 200 })
        }
        if (url.includes('/canvas/walkthrough/prompt-scroll')) {
          promptScrollCalls += 1
          return new Response(JSON.stringify({ ok: true }), { status: 200 })
        }
        if (url.includes('/canvas/walkthrough/scroll-next')) {
          scrollNextCalls += 1
          return new Response(JSON.stringify({ scrolled: true, reached_end: false }), { status: 200 })
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    const { getByTestId, getByPlaceholderText, getByLabelText, queryByTestId, getByText } = render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:local-token')?.({ payload: { token: 'tok-err-1', authenticated: true } })
      fireEvent.click(getByTestId('notch-collapsed-pill'))
    })

    await act(async () => {
      fireEvent.change(getByPlaceholderText('Ask Sunday'), { target: { value: 'Explain everything on this page' } })
      fireEvent.click(getByLabelText('Send'))
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(getByText('Upstream HTTP 503')).toBeTruthy()
    expect(promptScrollCalls).toBe(0)
    expect(scrollNextCalls).toBe(0)
    expect(queryByTestId('notch-scroll-permission-banner')).toBeNull()
  })

  it('handles live.intent, voice.live_partial, live.takeback, and Stop Live button over WS /events', async () => {
    const wsInstances: Array<{ onmessage?: ((ev: MessageEvent) => void) | null; close: () => void }> = []
    class FakeWebSocket {
      onmessage: ((ev: MessageEvent) => void) | null = null
      onerror: (() => void) | null = null
      onclose: (() => void) | null = null
      constructor() {
        wsInstances.push(this)
      }
      close() {}
    }
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket)

    const stopCalls: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/companion/live/stop')) stopCalls.push(url)
        return new Response(JSON.stringify({ ok: true }), { status: 200 })
      }),
    )

    const { getByTestId, queryByTestId } = render(<NotchApp />)
    await act(async () => {
      eventHandlers.get('sunday:local-token')?.({ payload: { token: 'tok-live-1', authenticated: true } })
      await Promise.resolve()
    })

    const ws = wsInstances[wsInstances.length - 1]
    expect(ws).toBeTruthy()

    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'live.intent',
          payload: { session_id: 'live_abc', x: 100, y: 120, w: 80, h: 36, label: 'Export', tier: 'uia' },
        }),
      } as MessageEvent)
    })

    expect(mockInvoke).toHaveBeenCalledWith('dispatch_canvas_ops', {
      ops: expect.objectContaining({ op: 'cursor_intent', label: 'Export', tier: 'uia' }),
    })
    const stopBtn = getByTestId('notch-stop-live-btn')
    expect(stopBtn).toBeTruthy()

    await act(async () => {
      fireEvent.click(stopBtn)
      await Promise.resolve()
    })
    expect(stopCalls.length).toBe(1)

    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'live.takeback',
          payload: { session_id: 'live_abc', reason: 'cursor_moved_45px' },
        }),
      } as MessageEvent)
    })
    expect(queryByTestId('notch-stop-live-btn')).toBeNull()
    expect(mockInvoke).toHaveBeenCalledWith('dispatch_canvas_ops', {
      ops: expect.objectContaining({ op: 'takeback_flash', reason: 'cursor_moved_45px' }),
    })
  })
})
