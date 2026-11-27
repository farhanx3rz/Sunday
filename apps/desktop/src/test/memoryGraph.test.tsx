import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryGraphPanel } from '../components/MemoryGraphPanel'
import type { MemoryGraphResponse } from '../types'

vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn().mockRejectedValue(new Error('No Tauri runtime')),
  isTauri: () => false,
}))

function makeMockGraph(): MemoryGraphResponse {
  return {
    available: true,
    user_name: 'Farhan',
    hubs: [
      { id: 'hub:projects', key: 'Projects', category: 'Project', theme: 'cyan', icon: 'code', child_count: 2 },
      { id: 'hub:interests', key: 'Interests', category: 'Topic', theme: 'cyan', icon: 'heart', child_count: 2 },
      { id: 'hub:academics', key: 'Academics', category: 'Topic', theme: 'cyan', icon: 'graduation', child_count: 0 },
      { id: 'hub:personal', key: 'Personal', category: 'Person', theme: 'cyan', icon: 'user', child_count: 1 },
      { id: 'hub:preferences', key: 'Preferences', category: 'Goal', theme: 'orange', icon: 'sliders', child_count: 1 },
      { id: 'hub:tech_tools', key: 'Tech & Tools', category: 'Topic', theme: 'cyan', icon: 'layers', child_count: 1 },
    ],
    nodes: [
      {
        id: 'root:user',
        label: 'Farhan',
        kind: 'root',
        hub_key: 'Root',
        category: 'Person',
        theme: 'orange',
        icon: 'user',
        content: 'Primary owner profile for Farhan',
        memory_type: 'profile',
        confidence: 1,
        importance: 1,
      },
      { id: 'hub:projects', label: 'Projects', kind: 'hub', hub_key: 'Projects', category: 'Project', theme: 'cyan', icon: 'code', content: 'Projects hub', memory_type: 'hub', confidence: 1, importance: 0.9 },
      { id: 'hub:interests', label: 'Interests', kind: 'hub', hub_key: 'Interests', category: 'Topic', theme: 'cyan', icon: 'heart', content: 'Interests hub', memory_type: 'hub', confidence: 1, importance: 0.9 },
      { id: 'hub:academics', label: 'Academics', kind: 'hub', hub_key: 'Academics', category: 'Topic', theme: 'cyan', icon: 'graduation', content: 'Academics hub', memory_type: 'hub', confidence: 1, importance: 0.9 },
      { id: 'hub:personal', label: 'Personal', kind: 'hub', hub_key: 'Personal', category: 'Person', theme: 'cyan', icon: 'user', content: 'Personal hub', memory_type: 'hub', confidence: 1, importance: 0.9 },
      { id: 'hub:preferences', label: 'Preferences', kind: 'hub', hub_key: 'Preferences', category: 'Goal', theme: 'orange', icon: 'sliders', content: 'Preferences hub', memory_type: 'hub', confidence: 1, importance: 0.9 },
      { id: 'hub:tech_tools', label: 'Tech & Tools', kind: 'hub', hub_key: 'Tech & Tools', category: 'Topic', theme: 'cyan', icon: 'layers', content: 'Tech & Tools hub', memory_type: 'hub', confidence: 1, importance: 0.9 },
      {
        id: 'mem:1',
        memory_id: '11111111-1111-1111-1111-111111111111',
        label: 'Sunday Core',
        kind: 'memory',
        hub_key: 'Projects',
        sub_cluster: 'Core Architecture',
        category: 'Project',
        theme: 'cyan',
        content: 'Central authoritative backend for Sunday.',
        memory_type: 'semantic',
        project_tag: 'Sunday',
        confidence: 0.95,
        importance: 0.9,
        version: 1,
        entities: ['Sunday Core', 'Orchestrator'],
        triples: [
          { subject: 'Sunday Core', predicate: 'contains', object: 'Orchestrator', category: 'Project', confidence: 0.96 },
        ],
      },
      {
        id: 'mem:2',
        memory_id: '22222222-2222-2222-2222-222222222222',
        label: 'Cloud API',
        kind: 'memory',
        hub_key: 'Projects',
        sub_cluster: 'Core Architecture',
        category: 'Project',
        theme: 'cyan',
        content: 'Built with FastAPI and WebSocket interfaces.',
        memory_type: 'semantic',
        confidence: 0.9,
        importance: 0.85,
        version: 1,
        entities: ['FastAPI'],
        triples: [],
      },
      {
        id: 'mem:3',
        memory_id: '33333333-3333-3333-3333-333333333333',
        label: 'AI Agents',
        kind: 'memory',
        hub_key: 'Interests',
        sub_cluster: 'AI & Agents',
        category: 'Topic',
        theme: 'cyan',
        content: 'Autonomous agents and agentic workflows.',
        memory_type: 'semantic',
        confidence: 0.9,
        importance: 0.8,
        version: 1,
        entities: ['AI Agents'],
        triples: [],
      },
      {
        id: 'mem:4',
        memory_id: '44444444-4444-4444-4444-444444444444',
        label: 'GraphRAG',
        kind: 'memory',
        hub_key: 'Interests',
        sub_cluster: 'Memory & Graphs',
        category: 'Topic',
        theme: 'cyan',
        content: 'Knowledge graphs, GraphRAG, and retrieval-augmented generation.',
        memory_type: 'semantic',
        confidence: 0.9,
        importance: 0.8,
        version: 1,
        entities: ['GraphRAG'],
        triples: [],
      },
      {
        id: 'mem:5',
        memory_id: '55555555-5555-5555-5555-555555555555',
        label: 'PostgreSQL',
        kind: 'memory',
        hub_key: 'Tech & Tools',
        sub_cluster: 'Memory & Data',
        category: 'Topic',
        theme: 'cyan',
        content: 'Canonical persistence via PostgreSQL and pgvector.',
        memory_type: 'semantic',
        confidence: 0.9,
        importance: 0.8,
        version: 1,
        entities: ['PostgreSQL'],
        triples: [],
      },
      {
        id: 'mem:6',
        memory_id: '66666666-6666-6666-6666-666666666666',
        label: 'Created Sunday',
        kind: 'memory',
        hub_key: 'Personal',
        sub_cluster: 'Identity & Values',
        category: 'Person',
        theme: 'cyan',
        content: 'Created Sunday as a long-term personal AI assistant.',
        memory_type: 'semantic',
        confidence: 0.92,
        importance: 0.9,
        version: 1,
        entities: ['Sunday'],
        triples: [],
      },
      {
        id: 'mem:7',
        memory_id: '77777777-7777-7777-7777-777777777777',
        label: 'Dark themes',
        kind: 'memory',
        hub_key: 'Preferences',
        sub_cluster: 'Design & UI',
        category: 'Goal',
        theme: 'orange',
        content: 'Dark themes are preferred with carefully chosen accents.',
        memory_type: 'preference',
        confidence: 0.9,
        importance: 0.84,
        version: 1,
        entities: ['Dark Themes'],
        triples: [],
      },
    ],
    edges: [
      { id: 'edge:root->hub:projects', source: 'root:user', target: 'hub:projects', relation_type: 'has_domain', confidence: 1, kind: 'hub_spoke' },
      { id: 'edge:root->hub:interests', source: 'root:user', target: 'hub:interests', relation_type: 'has_domain', confidence: 1, kind: 'hub_spoke' },
      { id: 'rel:1', source: 'mem:1', target: 'mem:5', relation_type: 'uses', confidence: 0.95, kind: 'relation' },
    ],
    core_memory_blocks: {
      human: '- Created Sunday as a long-term personal AI assistant.',
      active_goals: '- Build coherent cognitive agent',
      persona: 'Dark themes are preferred.',
      scratchpad: '',
    },
    triples: [],
    stats: { total_memories: 7, total_connections: 14, last_sync: new Date().toISOString() },
  }
}

describe('MemoryGraphPanel Figma Make Base, Flowy 3D Graph, Non-Overlapping Layout & Fast Search', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    window.sessionStorage.setItem('sunday_session_token', 'test_token')
  })

  it('renders Figma Make 3D workspace cleanly without overlapping extended nodes, toggles 2D/3D/motion/List/Hermes, and preserves API actions', async () => {
    const mockGraph = makeMockGraph()
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()

      if (url.endsWith('/memory/graph') && method === 'GET') {
        return new Response(JSON.stringify(mockGraph), { status: 200 })
      }
      if (url.endsWith('/memory/cognify') && method === 'POST') {
        return new Response(JSON.stringify({ cognified: true, links_created: 3 }), { status: 200 })
      }
      if (url.endsWith('/memory/items') && method === 'POST') {
        return new Response(JSON.stringify({ created: true, memory_id: 'mem-new' }), { status: 200 })
      }
      if (url.includes('/memory/items/11111111') && method === 'PATCH') {
        return new Response(JSON.stringify({ updated: true }), { status: 200 })
      }
      if (url.endsWith('/memory/core-blocks') && method === 'POST') {
        return new Response(JSON.stringify({ updated: true, block: 'human' }), { status: 200 })
      }
      return new Response('{}', { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<MemoryGraphPanel authenticated={true} backendUrl="http://127.0.0.1:8000" userName="Farhan" />)

    // Default view is now the Bklit-UI Memory Atlas; switch to Graph to test 3D/2D canvas
    await screen.findByTestId('memory-bklit-atlas')
    fireEvent.click(screen.getByRole('button', { name: 'Graph' }))

    const stage = await screen.findByTestId('memory-graph-stage')
    expect(stage).toHaveAttribute('data-dimension-mode', '3d')
    expect(await screen.findByText('AI & Agents (1)', {}, { timeout: 2000 })).toBeInTheDocument()
    expect(screen.getByText('AI Agents')).toBeInTheDocument()
    expect(screen.getByText(/CONNECTED NODES \(2\)/i)).toBeInTheDocument()
    expect(screen.getByText('Focus on node')).toBeInTheDocument()

    // Toggle 2D -> 3D and motion pause button
    fireEvent.click(screen.getByRole('button', { name: '2D' }))
    expect(screen.getByTestId('memory-graph-stage')).toHaveAttribute('data-dimension-mode', '2d')
    fireEvent.click(screen.getByRole('button', { name: '3D' }))
    expect(screen.getByTestId('memory-graph-stage')).toHaveAttribute('data-dimension-mode', '3d')

    fireEvent.click(screen.getByRole('button', { name: /A living, growing mind/i }))
    expect(screen.getByRole('button', { name: /Motion paused/i })).toBeInTheDocument()

    // Expand All spreads extended nodes without collisions
    fireEvent.click(screen.getByRole('button', { name: /Expand All/i }))
    expect(await screen.findByText('Sunday Core')).toBeInTheDocument()
    expect(screen.getByText('PostgreSQL')).toBeInTheDocument()

    const projectedBtns = Array.from(stage.querySelectorAll<HTMLElement>('[data-node-id]'))
    expect(projectedBtns.length).toBeGreaterThanOrEqual(10)
    for (let i = 0; i < projectedBtns.length; i++) {
      const xi = Number(projectedBtns[i].dataset.x)
      const yi = Number(projectedBtns[i].dataset.y)
      for (let j = i + 1; j < projectedBtns.length; j++) {
        const xj = Number(projectedBtns[j].dataset.x)
        const yj = Number(projectedBtns[j].dataset.y)
        expect(Math.hypot(xj - xi, yj - yi)).toBeGreaterThan(14)
      }
    }

    // Selecting Sunday Core opens inspector & saves edit via PATCH
    fireEvent.click(screen.getByText('Sunday Core'))
    expect(await screen.findByText(/RELATIONSHIP TRIPLES/i)).toBeInTheDocument()
    const editor = screen.getByDisplayValue('Central authoritative backend for Sunday.')
    fireEvent.change(editor, { target: { value: 'Central authoritative backend for Sunday Core.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Edit' }))
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([u, o]) => String(u).includes('/memory/items/11111111') && o?.method === 'PATCH')).toBe(true)
    })

    // Instant client-side search works in 0ms without redundant GETs
    const graphCallsBeforeSearch = fetchMock.mock.calls.filter(([u]) => String(u).endsWith('/memory/graph')).length
    fireEvent.change(screen.getByPlaceholderText('Search memories, entities, or relationships...'), {
      target: { value: 'PostgreSQL' },
    })
    expect(await screen.findByText('1 hit')).toBeInTheDocument()
    expect(stage.querySelector('[data-node-id="mem:5"]')).toBeInTheDocument()
    const graphCallsAfterSearch = fetchMock.mock.calls.filter(([u]) => String(u).endsWith('/memory/graph')).length
    expect(graphCallsAfterSearch).toBe(graphCallsBeforeSearch)
    fireEvent.click(screen.getByRole('button', { name: 'Clear memory search' }))

    // Switch to List view & back to Graph
    fireEvent.click(screen.getByRole('button', { name: 'List' }))
    expect(await screen.findByText(/Showing/i)).toBeInTheDocument()
    expect(screen.getByText('Dark themes')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Graph' }))

    // Zoom in updates percentage readout
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    expect(screen.getByText('120%')).toBeInTheDocument()

    // Trigger Cognify Graph
    fireEvent.click(screen.getByRole('button', { name: /Cognify Graph/i }))
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([u, o]) => String(u).endsWith('/memory/cognify') && o?.method === 'POST')).toBe(true)
    })

    // Add Node modal submits POST /memory/items
    fireEvent.click(screen.getByRole('button', { name: /Add Node/i }))
    const modalArea = await screen.findByPlaceholderText(/Building Sunday using FastAPI/i)
    fireEvent.change(modalArea, { target: { value: 'Using Kokoro TTS locally' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save & Link' }))
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([u, o]) => String(u).endsWith('/memory/items') && o?.method === 'POST')).toBe(true)
    })

    // Switch to Hermes Working Memory view and save block
    fireEvent.click(screen.getByRole('button', { name: /Hermes Working Memory/i }))
    expect(await screen.findByText('Human Block (Hermes Core)')).toBeInTheDocument()
    const humanArea = screen.getByDisplayValue('- Created Sunday as a long-term personal AI assistant.')
    fireEvent.change(humanArea, { target: { value: '- Created Sunday + Memory Graph' } })
    fireEvent.click(screen.getAllByRole('button', { name: 'Save Block' })[0])
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([u, o]) => String(u).endsWith('/memory/core-blocks') && o?.method === 'POST')).toBe(true)
    })
  })

  it('keeps inspector visible for collapsed List items, supports Recent Memories jump, dynamic universe label, ref hydration across view switches, and surfaces delete/cognify errors', async () => {
    const mockGraph = makeMockGraph()
    mockGraph.user_name = 'Alice'
    mockGraph.nodes[0].label = 'Alice'

    let failDelete = true
    let failCognify = true

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()
      if (url.endsWith('/memory/graph') && method === 'GET') {
        return new Response(JSON.stringify(mockGraph), { status: 200 })
      }
      if (url.endsWith('/memory/cognify') && method === 'POST') {
        return new Response('boom', { status: failCognify ? 500 : 200 })
      }
      if (url.includes('/memory/items/') && method === 'DELETE') {
        return new Response('delete failed', { status: failDelete ? 500 : 200 })
      }
      return new Response('{}', { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<MemoryGraphPanel authenticated={true} backendUrl="http://127.0.0.1:8000" userName="Alice" />)

    // Dynamic owner core button (not hardcoded FARHAN) in default Atlas view
    await screen.findByTestId('memory-bklit-atlas')
    expect(screen.getByTestId('bklit-sunburst')).toBeInTheDocument()
    expect(screen.getByTestId('bklit-radar')).toBeInTheDocument()
    expect(screen.getByTestId('bklit-ring')).toBeInTheDocument()
    expect(await screen.findByText('Core: Alice')).toBeInTheDocument()

    // Switch to List view and click a collapsed memory (Projects -> Sunday Core)
    fireEvent.click(screen.getByRole('button', { name: 'List' }))
    const sundayCard = await screen.findByText('Sunday Core')
    fireEvent.click(sundayCard)

    // Inspector remains open with full editing + delete controls + triples
    expect(await screen.findByDisplayValue('Central authoritative backend for Sunday.')).toBeInTheDocument()
    expect(screen.getByText(/RELATIONSHIP TRIPLES/i)).toBeInTheDocument()

    // Delete failure surfaces explicit error banner
    fireEvent.click(screen.getByTitle('Delete memory'))
    expect(await screen.findByText(/Failed to delete memory \(500\)/i)).toBeInTheDocument()

    // Click a Recent Memories card inside Inspector -> keeps inspector open
    const matches = await screen.findAllByText('Built with FastAPI and WebSocket interfaces.')
    const recentBtn = matches[matches.length - 1].closest('button')
    expect(recentBtn).not.toBeNull()
    fireEvent.click(recentBtn!)
    expect(await screen.findByDisplayValue('Built with FastAPI and WebSocket interfaces.')).toBeInTheDocument()

    // Switch back to Graph view and verify dynamic universe label + non-zero projected coords
    fireEvent.click(screen.getByRole('button', { name: 'Graph' }))
    const stage = await screen.findByTestId('memory-graph-stage')
    expect(screen.getByText(/ALICE'S UNIVERSE/i)).toBeInTheDocument()
    await waitFor(() => {
      const rootBtn = stage.querySelector<HTMLElement>('[data-node-id="root:user"]')
      expect(rootBtn).not.toBeNull()
      expect(Number(rootBtn?.dataset.x)).toBeGreaterThan(50)
      expect(Number(rootBtn?.dataset.y)).toBeGreaterThan(50)
    })

    // Switch Graph -> Hermes -> Graph and check node positions stay hydrated
    fireEvent.click(screen.getByRole('button', { name: /Hermes Working Memory/i }))
    expect(await screen.findByText('Human Block (Hermes Core)')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Hermes Working Memory/i }))
    const stageAfterHermes = await screen.findByTestId('memory-graph-stage')
    await waitFor(() => {
      const rootBtn = stageAfterHermes.querySelector<HTMLElement>('[data-node-id="root:user"]')
      expect(Number(rootBtn?.dataset.x)).toBeGreaterThan(50)
    })

    // Cognify failure surfaces explicit error banner
    fireEvent.click(screen.getByRole('button', { name: /Cognify Graph/i }))
    expect(await screen.findByText(/Graph synthesis failed \(500\)/i)).toBeInTheDocument()
  })

  it('supports interactive Bklit Atlas filtering, searching, and opening Inspector on selection', async () => {
    const mockGraph = makeMockGraph()
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = (init?.method || 'GET').toUpperCase()
      if (url.endsWith('/memory/graph') && method === 'GET') {
        return new Response(JSON.stringify(mockGraph), { status: 200 })
      }
      return new Response('{}', { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<MemoryGraphPanel authenticated={true} backendUrl="http://127.0.0.1:8000" userName="Farhan" />)

    const atlas = await screen.findByTestId('memory-bklit-atlas')
    expect(atlas).toBeInTheDocument()
    expect(screen.getByText('Memory Sunburst')).toBeInTheDocument()
    expect(screen.getByText('Domain Balance Radar')).toBeInTheDocument()
    expect(screen.getByText('Memory Composition')).toBeInTheDocument()

    // Hover & click Sunburst hub and leaf slices (ensures no undefined key crashes and shows share %)
    const hubSlice = screen.getByTestId('sunburst-hub-hub:projects')
    const leafSlice = screen.getByTestId('sunburst-leaf-mem:1')
    fireEvent.mouseEnter(hubSlice)
    expect(screen.getByTestId('sunburst-center-value')).toHaveTextContent('29%')
    expect(screen.getByText(/2 memories · 29%/i)).toBeInTheDocument()
    fireEvent.mouseLeave(hubSlice)

    fireEvent.mouseEnter(leafSlice)
    expect(screen.getByTestId('sunburst-center-value')).toHaveTextContent('95%')
    expect(screen.getByText(/Projects · semantic · 95% conf/i)).toBeInTheDocument()
    fireEvent.mouseLeave(leafSlice)

    fireEvent.click(hubSlice)
    expect(screen.getByText('Domain: Projects')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Domain: Projects'))

    // Search narrows down Ranked Memory cards
    fireEvent.change(screen.getByPlaceholderText('Search memories, entities, or relationships...'), {
      target: { value: 'PostgreSQL' },
    })
    expect(await screen.findByText('1 hit')).toBeInTheDocument()

    // Clicking the memory bar opens full content in Inspector
    fireEvent.click(screen.getByText('PostgreSQL'))
    expect(await screen.findByDisplayValue('Canonical persistence via PostgreSQL and pgvector.')).toBeInTheDocument()
  })
})
