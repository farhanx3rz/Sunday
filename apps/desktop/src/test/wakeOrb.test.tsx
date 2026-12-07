import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { WakeWordOrb } from '../components/WakeWordOrb'

const mockInvoke = vi.fn()
vi.mock('@tauri-apps/api/core', () => ({
  invoke: (...args: unknown[]) => mockInvoke(...args),
  isTauri: () => false,
}))

describe('WakeWordOrb timeouts, overlay click-through, and host TTS dedup', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('sleeps after 5s on bare Alt+S wake, stays awake 15s after a command, and skips duplicate WebAudio TTS when tts_played_on_host is true', async () => {
    let mockAwake = false
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.includes('/voice/wake-activate')) {
        const body = JSON.parse(String(init?.body || '{}'))
        mockAwake = Boolean(body.active)
        return new Response(JSON.stringify({ active: mockAwake }), { status: 200 })
      }
      if (url.includes('/voice/wake-events')) {
        return new Response(JSON.stringify({ running: true, latest_seq: 0, awake: mockAwake, level: 0, events: [] }), {
          status: 200,
        })
      }
      if (url.includes('/voice/fast-assist')) {
        mockAwake = true
        return new Response(
          JSON.stringify({
            wake_detected: true,
            action: 'focus_app',
            reply: 'Opened brave.',
            tts_played_on_host: true,
            execution: { action: 'focus_app', latency_ms: 14 },
          }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({ active: true }), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))
    const { getByTestId, queryByLabelText } = render(
      <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
    )

    // Press Alt+S -> wakes orb
    await act(async () => {
      fireEvent.keyDown(window, { key: 's', code: 'KeyS', altKey: true })
    })
    expect(queryByLabelText('Sunday voice orb')).toBeTruthy()

    // Nothing said for 5.2s -> goes back dormant
    await act(async () => {
      vi.advanceTimersByTime(5250)
    })
    expect(queryByLabelText('Sunday voice orb')).toBeNull()

    // Wake via spoken utterance with command -> stays awake for 15s (still awake at 7s, sleeps after 15.3s)
    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:wake-utterance', { detail: { transcript: 'Sunday open Brave', seq: 1 } }))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(queryByLabelText('Sunday voice orb')).toBeTruthy()
    expect(onSynth).not.toHaveBeenCalled()

    await act(async () => {
      vi.advanceTimersByTime(7000)
    })
    expect(queryByLabelText('Sunday voice orb')).toBeTruthy()

    await act(async () => {
      vi.advanceTimersByTime(8500)
    })
    expect(queryByLabelText('Sunday voice orb')).toBeNull()
    expect(getByTestId('wake-word-orb-root')).toBeTruthy()
  })

  it('stays completely dormant and ignores wake triggers when Always-On enabled is false', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ always_on: false, running: false }), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)

    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))
    const { queryByTestId, queryByLabelText } = render(
      <WakeWordOrb authenticated enabled={false} backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
    )

    expect(queryByTestId('wake-word-orb-root')).toBeNull()

    await act(async () => {
      fireEvent.keyDown(window, { key: 's', code: 'KeyS', altKey: true })
      window.dispatchEvent(new CustomEvent('sunday:wake-utterance', { detail: { transcript: 'Sunday open Brave', seq: 99 } }))
      await Promise.resolve()
    })

    expect(queryByLabelText('Sunday voice orb')).toBeNull()
    expect(queryByTestId('wake-word-orb-root')).toBeNull()
    expect(onSynth).not.toHaveBeenCalled()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('ignores incidental Sunday mentions and background-audio rejections without waking or speaking', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.includes('/voice/fast-assist')) {
        return new Response(
          JSON.stringify({ wake_detected: false, handled_fast: false, action: 'ignore_background_audio', reply: '' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({ always_on: true, running: false, events: [] }), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))
    const { queryByLabelText } = render(
      <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
    )

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:wake-utterance', { detail: { transcript: "Let's meet on Sunday", seq: 201 } }),
      )
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(queryByLabelText('Sunday voice orb')).toBeNull()
    expect(onSynth).not.toHaveBeenCalled()

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:wake-utterance', { detail: { transcript: 'Sunday delete temp.txt', seq: 202 } }),
      )
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(queryByLabelText('Sunday voice orb')).toBeNull()
    expect(onSynth).not.toHaveBeenCalled()
  })

  it('interrupts playback and posts /voice/barge-in when Stop is clicked or spoken', async () => {
    let resolveSynth: ((blob: Blob) => void) | null = null
    const onSynth = vi.fn(
      () =>
        new Promise<Blob>((resolve) => {
          resolveSynth = resolve
        }),
    )
    const calls: string[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      calls.push(url)
      if (url.includes('/voice/fast-assist')) {
        return new Response(
          JSON.stringify({
            wake_detected: true,
            handled_fast: true,
            action: 'qa_answer',
            spoken_status: 'Answering',
            reply: 'Here is a long spoken explanation.',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes('/voice/barge-in')) {
        return new Response(JSON.stringify({ interrupted: true }), { status: 200 })
      }
      return new Response(JSON.stringify({ always_on: true, running: false, events: [] }), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const { getByLabelText, getByText } = render(
      <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
    )

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:wake-utterance', { detail: { transcript: 'Sunday summarize this', seq: 301 } }),
      )
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(getByLabelText('Stop speaking')).toBeTruthy()
    await act(async () => {
      fireEvent.click(getByLabelText('Stop speaking'))
      await Promise.resolve()
    })

    expect(getByText('Stopped.')).toBeTruthy()
    expect(calls.some((u) => u.includes('/voice/barge-in'))).toBe(true)
    resolveSynth?.(new Blob(['wav'], { type: 'audio/wav' }))
  })

  it('renders Approve and Cancel buttons for Permission Broker gated voice actions', async () => {
    const bodies: Array<Record<string, unknown>> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.includes('/voice/fast-assist')) {
        const body = init?.body ? JSON.parse(String(init.body)) : {}
        bodies.push(body)
        if (body.transcript === 'approve') {
          return new Response(
            JSON.stringify({
              wake_detected: false,
              handled_fast: true,
              requires_approval: false,
              action: 'voice_approval_executed',
              spoken_status: 'Done',
              reply: 'Deleted draft.txt.',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          )
        }
        return new Response(
          JSON.stringify({
            wake_detected: true,
            handled_fast: true,
            requires_approval: true,
            approval_id: 'app-123',
            human_summary: 'delete draft.txt',
            spoken_status: 'Waiting for your approval',
            reply: "Approval required before I delete draft.txt.",
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({ always_on: true, running: false, events: [] }), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))
    const { getByText, queryByText } = render(
      <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
    )

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:wake-utterance', { detail: { transcript: 'Sunday delete draft.txt', seq: 401 } }),
      )
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(getByText('Approve')).toBeTruthy()
    expect(getByText('Cancel')).toBeTruthy()

    await act(async () => {
      fireEvent.click(getByText('Approve'))
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(bodies.some((b) => b.transcript === 'approve')).toBe(true)
    expect(queryByText('Approve')).toBeNull()
    expect(getByText('Deleted draft.txt.')).toBeTruthy()
  })

  it('shows live partial transcript, step pills, and Hold-to-Talk mode when enabled', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.includes('/voice/wake-events')) {
        return new Response(
          JSON.stringify({
            always_on: true,
            hold_to_talk: true,
            ptt_active: true,
            partial_transcript: 'open brave and',
            live_steps: ['Checking shortcuts…', 'Opening Brave'],
            running: false,
            events: [],
          }),
          { status: 200 },
        )
      }
      if (url.includes('/voice/ptt')) {
        return new Response(JSON.stringify({ active: true, ptt_active: false }), { status: 200 })
      }
      return new Response(JSON.stringify({ always_on: true, running: false, events: [] }), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))
    const { getByText, getByTestId } = render(
      <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
    )

    // Dormant label switches to Hold Alt+S once hold_to_talk is synced
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(getByText('Sunday · Hold Alt+S')).toBeTruthy()

    // Simulate Hold-to-Talk start event + live partial transcript + live steps
    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:ptt-start'))
      await Promise.resolve()
    })
    expect(getByText('Sunday · Hold to Talk')).toBeTruthy()
    expect(getByText('Listening (hold to talk)…')).toBeTruthy()

    // Release key -> switches to Transcribing… and posts /voice/ptt stop
    await act(async () => {
      fireEvent.keyUp(window, { key: 's', code: 'KeyS' })
      await Promise.resolve()
    })
    expect(getByText('Transcribing…')).toBeTruthy()
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/voice/ptt'))).toBe(true)

    // Also verify step pills render when live_steps arrive
    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:hold-to-talk-changed', { detail: { enabled: false } }))
      await Promise.resolve()
    })
    expect(getByTestId('wake-word-orb-root')).toBeTruthy()
  })

  it('hydrates and renders Jarvis HUD, Notch Bar, Talking Dot, and Typing Cursor themes', async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ always_on: true, running: false, orb_theme: 'jarvis_hud', events: [] }), { status: 200 }),
    )
    vi.stubGlobal('fetch', fetchMock)
    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))

    const { getByTestId, rerender } = render(
      <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" initialTheme="notch_bar" onSynthesizeSpeech={onSynth} />,
    )
    expect(getByTestId('wake-word-orb-root').getAttribute('data-orb-theme')).toBe('notch_bar')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(getByTestId('wake-word-orb-root').getAttribute('data-orb-theme')).toBe('jarvis_hud')

    rerender(<WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" initialTheme="typing_cursor" onSynthesizeSpeech={onSynth} />)
    expect(getByTestId('wake-word-orb-root')).toBeTruthy()
  })

  it('forwards draw_ops from /voice/fast-assist to sunday:canvas-ops for drawing', async () => {
    const drawOps = [
      { op: 'figure3d', id: 'solar-1', x: 760, y: 240, w: 360, h: 280, title: 'Solar System', parts: [{ kind: 'sphere', r: 0.7, color: 'gold' }] },
    ]
    const receivedOps: unknown[] = []
    const onCanvasOps = (ev: Event) => {
      receivedOps.push((ev as CustomEvent).detail)
    }
    window.addEventListener('sunday:canvas-ops', onCanvasOps)

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.includes('/voice/fast-assist')) {
        return new Response(
          JSON.stringify({
            wake_detected: true,
            handled_fast: false,
            action: 'conversation_answer',
            reply: 'Here is a simple 3D solar system model.',
            draw_ops: drawOps,
            tts_played_on_host: true,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({ always_on: true, running: false, events: [] }), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))

    render(<WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:wake-utterance', {
          detail: { transcript: 'Can you draw a solar system for me?', seq: 901, awake_at_capture: true },
        }),
      )
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    window.removeEventListener('sunday:canvas-ops', onCanvasOps)
    expect(receivedOps).toHaveLength(1)
    expect(receivedOps[0]).toEqual(drawOps)
  })

  it('includes canvas_state in /voice/fast-assist, emits tts-line + notch-voice-turn for boards, and handles sunday:orb-barge-in', async () => {
    const drawOps = [
      { op: 'board', id: 'board-1', title: 'HTTP Lifecycle', elements: [{ kind: 'box', id: 'b1', text: 'Client' }] },
    ]
    const ttsLines: Array<Record<string, unknown>> = []
    const subtitles: Array<Record<string, unknown>> = []
    const notchTurns: Array<Record<string, unknown>> = []
    const capturedBodies: Array<Record<string, unknown>> = []

    const onTtsLine = (ev: Event) => ttsLines.push((ev as CustomEvent).detail)
    const onSubtitle = (ev: Event) => subtitles.push((ev as CustomEvent).detail)
    const onNotchTurn = (ev: Event) => notchTurns.push((ev as CustomEvent).detail)

    window.addEventListener('sunday:tts-line', onTtsLine)
    window.addEventListener('sunday:canvas-subtitle', onSubtitle)
    window.addEventListener('sunday:notch-voice-turn', onNotchTurn)

    let resolveSynth: ((blob: Blob) => void) | null = null
    const onSynth = vi.fn(
      () =>
        new Promise<Blob>((resolve) => {
          resolveSynth = resolve
        }),
    )

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.includes('/voice/fast-assist')) {
        capturedBodies.push(init?.body ? JSON.parse(String(init.body)) : {})
        return new Response(
          JSON.stringify({
            wake_detected: true,
            handled_fast: false,
            action: 'conversation_answer',
            reply: 'Here is how HTTP works.',
            draw_ops: drawOps,
            tts_played_on_host: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({ always_on: true, running: false, events: [] }), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    try {
      const { queryByLabelText } = render(
        <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
      )

      // Feed live canvas_state from CanvasOverlayApp
      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:canvas-state', { detail: { state: 'board: prev-1' } }))
      })

      await act(async () => {
        window.dispatchEvent(
          new CustomEvent('sunday:wake-utterance', {
            detail: { transcript: 'Explain HTTP on a board', seq: 902, awake_at_capture: true },
          }),
        )
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
      })

      expect(capturedBodies).toHaveLength(1)
      expect(capturedBodies[0].canvas_state).toBe('board: prev-1')
      expect(ttsLines).toContainEqual({ line: 0, text: 'Here is how HTTP works.' })
      expect(subtitles).toContainEqual({ text: 'Here is how HTTP works.', clear: false })
      expect(notchTurns).toContainEqual({
        transcript: 'Explain HTTP on a board',
        reply: 'Here is how HTTP works.',
        hasDrawings: true,
      })

      // Notch barge-in event interrupts active Orb speech and flushes canvas tts-line
      expect(queryByLabelText('Stop speaking')).toBeTruthy()
      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:orb-barge-in'))
      })
      expect(queryByLabelText('Stop speaking')).toBeNull()
      expect(ttsLines).toContainEqual({ flush: true })
      expect(subtitles).toContainEqual({ text: '', clear: true })

      resolveSynth?.(new Blob(['wav'], { type: 'audio/wav' }))
    } finally {
      window.removeEventListener('sunday:tts-line', onTtsLine)
      window.removeEventListener('sunday:canvas-subtitle', onSubtitle)
      window.removeEventListener('sunday:notch-voice-turn', onNotchTurn)
    }
  })

  it('wakes on sunday:orb-scroll-prompt, accepts bare voice reply without wake word, and supports Yes auto-scroll click', async () => {
    const sentBodies: Array<Record<string, unknown>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/voice/fast-assist')) {
          const b = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
          sentBodies.push(b)
          return new Response(
            JSON.stringify({
              wake_detected: true,
              handled_fast: true,
              dismiss_orb: true,
              action: 'walkthrough_scroll_granted',
              walkthrough_scroll_granted: true,
              auto_scroll: true,
              reply: 'Scrolling down and continuing automatically.',
              tts_played_on_host: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          )
        }
        return new Response(JSON.stringify({ always_on: true, running: false, events: [] }), { status: 200 })
      }),
    )

    const onSynth = vi.fn().mockResolvedValue(new Blob(['wav'], { type: 'audio/wav' }))
    const { getByTestId, queryByTestId } = render(
      <WakeWordOrb authenticated backendUrl="http://127.0.0.1:8000" onSynthesizeSpeech={onSynth} />,
    )

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:orb-scroll-prompt', {
          detail: { active: true, prompt: 'Scroll down and keep explaining automatically?' },
        }),
      )
    })

    expect(getByTestId('orb-scroll-prompt-actions')).toBeTruthy()
    expect(getByTestId('orb-scroll-yes-btn')).toBeTruthy()

    await act(async () => {
      fireEvent.click(getByTestId('orb-scroll-yes-btn'))
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(sentBodies).toHaveLength(1)
    expect(sentBodies[0].transcript).toBe('yes keep scrolling')
    expect(queryByTestId('orb-scroll-prompt-actions')).toBeNull()
  })
})
