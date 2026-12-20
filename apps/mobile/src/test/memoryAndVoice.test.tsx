import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../App'
import { MemoryBklitAtlas } from '../components/MemoryBklitAtlas'
import { encodeWavBlob } from '../components/VoiceSheet'

function dispatchPointer(
  el: Element,
  type: 'pointerdown' | 'pointermove' | 'pointerup' | 'pointercancel',
  opts: { pointerId?: number; pointerType?: string; clientX: number; clientY: number },
) {
  const evt = new MouseEvent(type, {
    bubbles: true,
    cancelable: true,
    clientX: opts.clientX,
    clientY: opts.clientY,
  })
  Object.defineProperty(evt, 'pointerId', { value: opts.pointerId ?? 1 })
  Object.defineProperty(evt, 'pointerType', { value: opts.pointerType ?? 'touch' })
  fireEvent(el, evt)
}

describe('Sunday Mobile Phase F — Memory Sync, Voice & Attachment Guards', () => {
  it('encodes valid 44-byte RIFF/WAVE header for PCM buffers', () => {
    const buf = new Float32Array([0, 0.5, -0.5])
    const blob = encodeWavBlob([buf], 16000)
    expect(blob.type).toBe('audio/wav')
    expect(blob.size).toBe(44 + 3 * 2)
  })

  it('browses, creates, updates with optimistic version, and deletes canonical memory items', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_mem_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    let items = [
      {
        id: 'mem-1',
        content: 'User prefers concise TypeScript diffs.',
        memory_type: 'preference',
        version: 2,
      },
    ]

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
      if (url.endsWith('/tasks')) return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      if (url.endsWith('/devices')) return new Response(JSON.stringify({ devices: [] }), { status: 200 })
      if (url.includes('/memory/profile')) {
        return new Response(JSON.stringify({ available: true, unfinished_goals: ['Ship Sunday Mobile'] }), { status: 200 })
      }
      if (url.endsWith('/memory/graph')) {
        return new Response(
          JSON.stringify({
            available: true,
            user_name: 'Mobile',
            hubs: [{ id: 'hub:preferences', key: 'Preferences', category: 'Goal', theme: 'orange', icon: 'sliders', child_count: 1 }],
            nodes: [
              {
                id: 'hub:preferences',
                label: 'Preferences',
                kind: 'hub',
                hub_key: 'Preferences',
                category: 'Goal',
                theme: 'orange',
                content: 'Preferences hub',
                memory_type: 'hub',
                confidence: 1,
                importance: 0.9,
              },
              {
                id: 'mem-1',
                memory_id: 'mem-1',
                label: 'TypeScript diffs',
                kind: 'memory',
                hub_key: 'Preferences',
                category: 'Goal',
                theme: 'orange',
                content: 'User prefers concise TypeScript diffs.',
                memory_type: 'preference',
                confidence: 0.95,
                importance: 0.9,
              },
            ],
            edges: [],
            core_memory_blocks: { human: 'Mobile owner', active_goals: 'Ship Atlas', persona: '', scratchpad: '' },
            stats: { total_memories: items.length, total_connections: 2 },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/memory/core-blocks') && init?.method === 'POST') {
        return new Response(JSON.stringify({ updated: true }), { status: 200 })
      }
      if (url.includes('/memory/items') && (!init?.method || init.method === 'GET')) {
        return new Response(JSON.stringify({ available: true, items }), { status: 200 })
      }
      if (url.endsWith('/memory/items') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as { content: string; memory_type: string }
        const created = { id: 'mem-2', content: body.content, memory_type: body.memory_type, version: 1 }
        items = [created, ...items]
        return new Response(JSON.stringify({ created: true, item: created }), { status: 200 })
      }
      if (url.endsWith('/memory/items/mem-1') && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body)) as { content: string; expected_version?: number }
        expect(body.expected_version).toBe(2)
        items = items.map((m) => (m.id === 'mem-1' ? { ...m, content: body.content, version: 3 } : m))
        return new Response(JSON.stringify({ updated: true }), { status: 200 })
      }
      if (url.endsWith('/memory/items/mem-1') && init?.method === 'DELETE') {
        items = items.filter((m) => m.id !== 'mem-1')
        return new Response(JSON.stringify({ deleted: true, id: 'mem-1' }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Memory' }))

    await waitFor(() => {
      expect(screen.getByTestId('mobile-bklit-atlas')).toBeInTheDocument()
      expect(screen.getByTestId('bklit-sunburst')).toBeInTheDocument()
      expect(screen.getByTestId('bklit-radar')).toBeInTheDocument()
      expect(screen.getByTestId('bklit-ring')).toBeInTheDocument()
      expect(screen.getByText('User prefers concise TypeScript diffs.')).toBeInTheDocument()
      expect(screen.getByText(/Ship Sunday Mobile/i)).toBeInTheDocument()
    })

    // Create memory
    await user.type(screen.getByPlaceholderText(/Remember fact, preference/i), 'Always run Vitest before Vite build')
    await user.click(screen.getByRole('button', { name: 'Save memory' }))
    await waitFor(() => {
      expect(screen.getByText('Always run Vitest before Vite build')).toBeInTheDocument()
    })

    // Edit mem-1 with optimistic version=2
    await user.click(screen.getByRole('button', { name: 'Edit memory mem-1' }))
    const editArea = screen.getByDisplayValue('User prefers concise TypeScript diffs.')
    await user.clear(editArea)
    await user.type(editArea, 'User prefers strict TypeScript diffs.')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => {
      expect(screen.getByText('User prefers strict TypeScript diffs.')).toBeInTheDocument()
    })

    // Delete mem-1
    await user.click(screen.getByRole('button', { name: 'Delete memory mem-1' }))
    await waitFor(() => {
      expect(screen.queryByText('User prefers strict TypeScript diffs.')).not.toBeInTheDocument()
    })

    // Switch to Hermes blocks and save Human block
    await user.click(screen.getByRole('button', { name: 'Hermes' }))
    expect(await screen.findByTestId('mobile-hermes-blocks')).toBeInTheDocument()
    await user.click(screen.getAllByRole('button', { name: 'Save Block' })[0])
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([u, o]) => String(u).endsWith('/memory/core-blocks') && o?.method === 'POST')).toBe(true)
    })
  })

  it('supports radial thumb-scrubbing on Mobile Sunburst and Composition Donut', async () => {
    const onFocusHubChange = vi.fn()
    const onSelectNode = vi.fn()
    const user = userEvent.setup()

    render(
      <MemoryBklitAtlas
        userName="Alex"
        rootNode={{
          id: 'root:user',
          label: 'Alex',
          kind: 'root',
          hub_key: 'Root',
          category: 'Person',
          theme: 'orange',
          content: 'Owner profile',
          memory_type: 'profile',
          confidence: 1,
          importance: 1,
        }}
        hubNodes={[
          {
            id: 'hub:projects',
            label: 'Projects',
            kind: 'hub',
            hub_key: 'Projects',
            category: 'Work',
            theme: 'cyan',
            content: 'Projects hub',
            memory_type: 'hub',
            confidence: 1,
            importance: 0.9,
          },
          {
            id: 'hub:personal',
            label: 'Personal',
            kind: 'hub',
            hub_key: 'Personal',
            category: 'Personal',
            theme: 'orange',
            content: 'Personal hub',
            memory_type: 'hub',
            confidence: 1,
            importance: 0.9,
          },
        ]}
        leafNodes={[
          {
            id: 'leaf-1',
            label: 'Sunday Core Engine',
            kind: 'memory',
            hub_key: 'Projects',
            category: 'Work',
            theme: 'cyan',
            content: 'Sunday Core Engine ships desktop and mobile.',
            memory_type: 'semantic',
            confidence: 0.92,
            importance: 0.88,
          },
          {
            id: 'leaf-2',
            label: 'Late night espresso',
            kind: 'memory',
            hub_key: 'Personal',
            category: 'Personal',
            theme: 'orange',
            content: 'Late night espresso while debugging shaders.',
            memory_type: 'episodic',
            confidence: 0.84,
            importance: 0.75,
          },
        ]}
        totalMemories={2}
        totalConnections={4}
        selectedId={null}
        focusedHubKey={null}
        onFocusHubChange={onFocusHubChange}
        onSelectNode={onSelectNode}
      />,
    )

    const sunburstSvg = screen.getByTestId('mobile-sunburst-svg') as unknown as SVGSVGElement
    vi.spyOn(sunburstSvg, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      width: 320,
      height: 270,
      right: 320,
      bottom: 270,
      toJSON: () => ({}),
    })

    // Start scrubbing outer ring near ~90deg (right side -> leaf-1 in Projects)
    dispatchPointer(sunburstSvg, 'pointerdown', { pointerId: 1, pointerType: 'touch', clientX: 256, clientY: 135 })
    const readout1 = screen.getByTestId('mobile-sunburst-readout')
    expect(within(readout1).getByText('Sunday Core Engine')).toBeInTheDocument()

    // Glide thumb around to ~270deg (left side -> leaf-2 in Personal)
    dispatchPointer(sunburstSvg, 'pointermove', { pointerId: 1, pointerType: 'touch', clientX: 64, clientY: 135 })
    expect(within(screen.getByTestId('mobile-sunburst-readout')).getByText('Late night espresso')).toBeInTheDocument()

    // Lift thumb (>6px drag keeps readout pinned so user can inspect)
    dispatchPointer(sunburstSvg, 'pointerup', { pointerId: 1, pointerType: 'touch', clientX: 64, clientY: 135 })
    expect(within(screen.getByTestId('mobile-sunburst-readout')).getByText('Late night espresso')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Inspect' }))
    expect(onSelectNode).toHaveBeenCalledWith(expect.objectContaining({ id: 'leaf-2' }))

    // Scrub inner hub ring on the right side (~90deg, dist=58 -> Projects hub: 1 of 2 = 50% of total) and tap Filter
    dispatchPointer(sunburstSvg, 'pointerdown', { pointerId: 2, pointerType: 'touch', clientX: 218, clientY: 135 })
    dispatchPointer(sunburstSvg, 'pointermove', { pointerId: 2, pointerType: 'touch', clientX: 210, clientY: 145 })
    dispatchPointer(sunburstSvg, 'pointerup', { pointerId: 2, pointerType: 'touch', clientX: 210, clientY: 145 })
    expect(screen.getByTestId('mobile-sunburst-center-value')).toHaveTextContent('50%')
    const hubReadout = screen.getByTestId('mobile-sunburst-readout')
    expect(within(hubReadout).getByText('Projects')).toBeInTheDocument()
    expect(within(hubReadout).getByText(/1 mem · 50% of total/i)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Filter' }))
    expect(onFocusHubChange).toHaveBeenCalledWith('Projects')

    // Scrub Memory Composition Donut
    const compSvg = screen.getByTestId('mobile-composition-svg') as unknown as SVGSVGElement
    vi.spyOn(compSvg, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      width: 120,
      height: 120,
      right: 120,
      bottom: 120,
      toJSON: () => ({}),
    })

    // Right side (~90deg, dist=42 -> first slice: semantic 50%)
    dispatchPointer(compSvg, 'pointerdown', { pointerId: 3, pointerType: 'touch', clientX: 102, clientY: 60 })
    const ringCard = screen.getByTestId('bklit-ring')
    expect(within(ringCard).getByTestId('mobile-composition-pct')).toHaveTextContent('50%')
    expect(within(ringCard).getByTestId('mobile-composition-label')).toHaveTextContent('semantic')

    // Glide thumb to left side (~270deg -> second slice: episodic 50%)
    dispatchPointer(compSvg, 'pointermove', { pointerId: 3, pointerType: 'touch', clientX: 18, clientY: 60 })
    expect(within(ringCard).getByTestId('mobile-composition-label')).toHaveTextContent('episodic')
    dispatchPointer(compSvg, 'pointerup', { pointerId: 3, pointerType: 'touch', clientX: 18, clientY: 60 })

    // Tap composition legend chip toggles back
    await user.click(screen.getByRole('button', { name: /semantic/i }))
    expect(within(ringCard).getByTestId('mobile-composition-label')).toHaveTextContent('semantic')
  })

  it('supports session recall search, markdown export, and voice barge-in + localStorage prefs', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_mem_sess_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })

    let bargeInCalled = false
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
            offline_lock: 'unlocked',
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.includes('/memory/items')) {
        return new Response(JSON.stringify({ available: true, items: [] }), { status: 200 })
      }
      if (url.endsWith('/memory/profile') || url.endsWith('/memory/graph')) {
        return new Response(JSON.stringify({ available: true, nodes: [], edges: [] }), { status: 200 })
      }
      if (url.includes('/memory/sessions/search')) {
        return new Response(
          JSON.stringify({
            results: [{ session_id: 'sess-9', role: 'assistant', content: 'Configured Android fingerprint unlock.' }],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/memory/sessions/sess-9/summary')) {
        return new Response(JSON.stringify({ summary: 'Summary: Fingerprint unlock configured.' }), { status: 200 })
      }
      if (url.endsWith('/memory/export/markdown')) {
        return new Response(
          JSON.stringify({ available: true, user_md: 'Owner: Farhan', memory_md: '- Prefers fingerprint', daily_md: '' }),
          { status: 200 },
        )
      }
      if (url.endsWith('/voice/barge-in') && method === 'POST') {
        bargeInCalled = true
        return new Response(JSON.stringify({ interrupted: true }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await user.click(screen.getByRole('button', { name: 'Settings' }))
    await user.click(screen.getByRole('button', { name: 'Shared Memory' }))
    await user.click(screen.getByRole('button', { name: 'Sessions' }))
    await user.type(screen.getByPlaceholderText('Search past conversations...'), 'fingerprint')
    await user.click(screen.getByRole('button', { name: 'Recall' }))
    await waitFor(() => {
      expect(screen.getByText(/Configured Android fingerprint unlock/i)).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Summarize' }))
    await waitFor(() => {
      expect(screen.getByText(/Summary: Fingerprint unlock configured/i)).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: 'Export memory markdown' }))
    await waitFor(() => {
      expect(screen.getByText(/Memory Markdown copied to clipboard/i)).toBeInTheDocument()
    })

    const { bargeInVoice, setVoicePreferences, getVoicePreferences } = await import('../components/VoiceSheet')
    setVoicePreferences({ autoSpeak: true, preferPhoneMic: true })
    expect(getVoicePreferences().autoSpeak).toBe(true)
    await bargeInVoice('sess-9')
    expect(bargeInCalled).toBe(true)
  })
})
