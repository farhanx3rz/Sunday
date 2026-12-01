import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { OrbSettingsPanel } from '../components/OrbSettingsPanel'

describe('OrbSettingsPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('loads Orb config, shortcuts, and watches and handles updates', async () => {
    const calls: Array<{ url: string; method?: string; body?: unknown }> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = init?.method || 'GET'
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      calls.push({ url, method, body })

      if (url.endsWith('/voice/wake-config') && method === 'GET') {
        return new Response(
          JSON.stringify({
            enabled: true,
            always_on: true,
            hold_to_talk: false,
            autostart_windows: true,
            orb_position: 'bottom_right',
            idle_timeout_seconds: 5,
            wake_monitor_running: true,
            live_partials_enabled: true,
            live_fast_enabled: true,
            speculative_enabled: true,
            screen_prewarm_enabled: true,
            learned_shortcuts_enabled: true,
            point_ring_enabled: true,
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/voice/wake-config') && method === 'POST') {
        return new Response(JSON.stringify({ ...body }), { status: 200 })
      }
      if (url.endsWith('/voice/shortcuts') && method === 'GET') {
        return new Response(
          JSON.stringify({
            shortcuts: [
              {
                key: 'focus mode',
                trigger: 'focus mode',
                commands: ['open vscode'],
                summary: 'Opened VS Code.',
                user_defined: true,
                used: '2026-11-26',
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/voice/shortcuts') && method === 'POST') {
        return new Response(
          JSON.stringify({
            saved: true,
            shortcuts: [
              {
                key: 'focus mode',
                trigger: 'focus mode',
                commands: ['open vscode'],
                summary: 'Opened VS Code.',
                user_defined: true,
                used: '2026-11-26',
              },
              {
                key: body.trigger,
                trigger: body.trigger,
                commands: [body.command],
                summary: 'Done.',
                user_defined: true,
                used: '2026-11-26',
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/voice/shortcuts/delete') && method === 'POST') {
        return new Response(JSON.stringify({ removed: true, shortcuts: [] }), { status: 200 })
      }
      if (url.endsWith('/voice/watches')) {
        return new Response(
          JSON.stringify({
            watches: [
              {
                id: 'w1',
                target_phrase: 'shipped',
                window_title: 'Order Page',
                follow_up: '',
                poll_interval_s: 5,
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/voice/watches/stop')) {
        return new Response(JSON.stringify({ stopped: 1 }), { status: 200 })
      }
      if (url.endsWith('/voice/status')) {
        return new Response(JSON.stringify({ stt: { available: true, engine: 'Faster-Whisper (base.en)' } }), { status: 200 })
      }
      if (url.endsWith('/voice/metrics')) {
        return new Response(
          JSON.stringify({
            total_asks: 2,
            median_ms: 42.0,
            instant_pct: 50.0,
            speculative_hits: 1,
            asks: [
              {
                label: '#1',
                transcript: 'open brave',
                action: 'focus_app',
                route_type: 'fast',
                total_ms: 22.0,
                stt_ms: 14.0,
                route_ms: 8.0,
                fast_ms: 22.0,
                speculative_ms: 0,
                llm_ms: 0,
              },
              {
                label: '#2',
                transcript: 'explain this',
                action: 'conversation_answer',
                route_type: 'speculative',
                total_ms: 62.0,
                stt_ms: 20.0,
                route_ms: 42.0,
                fast_ms: 0,
                speculative_ms: 62.0,
                llm_ms: 0,
              },
            ],
          }),
          { status: 200 },
        )
      }
      return new Response('{}', { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const onToggleAlwaysOn = vi.fn()
    const onToggleHoldToTalk = vi.fn()

    const { getByText, getByLabelText, queryByText } = render(
      <OrbSettingsPanel
        authenticated
        backendUrl="http://127.0.0.1:8000"
        alwaysOn
        alwaysOnBusy={false}
        onToggleAlwaysOn={onToggleAlwaysOn}
        holdToTalk={false}
        holdToTalkBusy={false}
        onToggleHoldToTalk={onToggleHoldToTalk}
      />,
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(getByText('Sunday Orb Settings')).toBeTruthy()
    expect(getByText('Faster-Whisper (base.en)')).toBeTruthy()
    expect(getByText('42 ms')).toBeTruthy()
    expect(getByText('50%')).toBeTruthy()
    expect(getByText('focus mode')).toBeTruthy()
    expect(getByText(/Watching for/)).toBeTruthy()

    // Toggle speculative start-ahead
    await act(async () => {
      fireEvent.click(getByLabelText('Toggle speculative start-ahead'))
      await Promise.resolve()
    })
    expect(calls.some((c) => c.url.endsWith('/voice/wake-config') && c.method === 'POST' && (c.body as any).speculative_enabled === false)).toBe(true)

    // Add a macro
    await act(async () => {
      fireEvent.change(getByLabelText('Shortcut trigger phrase'), { target: { value: 'research mode' } })
      fireEvent.change(getByLabelText('Shortcut command'), { target: { value: 'open brave' } })
      fireEvent.click(getByText('Add Macro'))
      await Promise.resolve()
    })
    expect(getByText('research mode')).toBeTruthy()

    // Stop all watches
    await act(async () => {
      fireEvent.click(getByText('Stop All Watches'))
      await Promise.resolve()
    })
    expect(queryByText(/Order Page/)).toBeNull()

    // Select Voice UI theme and pluggable Voice I/O engine
    await act(async () => {
      fireEvent.click(getByText('Jarvis HUD'))
      await Promise.resolve()
    })
    expect(calls.some((c) => c.url.endsWith('/voice/wake-config') && c.method === 'POST' && (c.body as any).orb_theme === 'jarvis_hud')).toBe(true)

    await act(async () => {
      fireEvent.click(getByText('Vosk WASM / Local'))
      await Promise.resolve()
    })
    expect(calls.some((c) => c.url.endsWith('/voice/wake-config') && c.method === 'POST' && (c.body as any).stt_engine === 'vosk_local')).toBe(true)
  })
})
