import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, act, fireEvent } from '@testing-library/react'
import { CanvasOverlayApp } from '../canvas/CanvasOverlayApp'

vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn().mockResolvedValue(undefined),
  isTauri: () => false,
}))

vi.mock('@tauri-apps/api/event', () => ({
  emit: vi.fn().mockResolvedValue(undefined),
  listen: vi.fn().mockResolvedValue(() => {}),
}))

describe('CanvasOverlayApp Clicky whiteboard 2D/3D rendering and idle transparency', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders nothing visible when idle, renders Clicky 2D boards and 3D stages with callouts, and returns to idle on clear', async () => {
    const { getByTestId, queryByTestId, getByText } = render(<CanvasOverlayApp />)

    // Completely transparent/invisible when idle
    expect(getByTestId('canvas-idle-empty')).toBeTruthy()
    expect(queryByTestId('canvas-active-overlay')).toBeNull()

    // Dispatch Clicky whiteboard card + 3D studio card + pointer ring
    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'board',
              id: 'b1',
              x: 120,
              y: 120,
              w: 460,
              h: 360,
              app: 'antigravity',
              headline: "Where's that file?",
              elements: [
                {
                  kind: 'tree',
                  x: 36,
                  y: 90,
                  w: 190,
                  h: 190,
                  title: 'Explorer',
                  items: [{ label: 'providers', depth: 2, active: true, tone: 'mint' }],
                },
                { kind: 'box', x: 260, y: 180, w: 150, h: 56, label: 'Voice', icon: 'wave', fill: 'blue' },
              ],
            },
            {
              op: 'figure3d',
              id: 'f1',
              x: 680,
              y: 120,
              w: 460,
              h: 380,
              app: 'screen overlay',
              headline: 'How does it line up?',
              parts: [{ kind: 'box', w: 1.8, h: 1.1, d: 0.16, color: 'slate' }],
              callouts: [{ from: [210, 150], to: [320, 150], label: 'App pixels' }],
            },
            {
              op: 'figure3d',
              id: 'f_free',
              framed: false,
              x: 420,
              y: 220,
              w: 420,
              h: 360,
              title: 'Orbital System',
              parts: [
                { kind: 'sphere', r: 0.5, color: 'sun', glow: true },
                { kind: 'orbit_ring', r: 1.1, color: 'slate' },
                { kind: 'sphere', r: 0.14, color: 'sky', orbit_radius: 1.1, orbit_speed: 0.8 },
              ],
            },
            {
              op: 'reference_card',
              id: 'ref1',
              x: 1320,
              y: 180,
              w: 280,
              h: 240,
              title: 'Solar System',
              facts: ['8 planets', 'Hot core'],
            },
          ],
        }),
      )
    })

    expect(getByTestId('canvas-active-overlay')).toBeTruthy()
    expect(getByTestId('clicky-board-b1')).toBeTruthy()
    expect(getByTestId('clicky-board-f1')).toBeTruthy()
    expect(getByTestId('stage3d-f1')).toBeTruthy()
    expect(getByTestId('stage3d-floating-f_free')).toBeTruthy()
    expect(queryByTestId('clicky-board-f_free')).toBeNull()
    expect(getByTestId('reference-card-ref1')).toBeTruthy()
    expect(getByText("Where's that file?")).toBeTruthy()
    expect(getByText('antigravity')).toBeTruthy()
    expect(getByText('providers')).toBeTruthy()
    expect(getByText('How does it line up?')).toBeTruthy()
    expect(getByText('App pixels')).toBeTruthy()
    expect(getByText('Solar System')).toBeTruthy()

    // Incremental board_add appends new handwritten step & bottom-center live subtitle renders
    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: {
            op: 'board_add',
            board_id: 'b1',
            elements: [{ kind: 'box', x: 260, y: 260, w: 160, h: 48, label: 'Permissions', fill: 'mint' }],
          },
        }),
      )
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-subtitle', {
          detail: { text: 'Permissions control who can edit records.' },
        }),
      )
    })
    expect(getByText('Permissions')).toBeTruthy()
    expect(getByTestId('canvas-subtitle-bar')).toBeTruthy()
    expect(getByText('Permissions control who can edit records.')).toBeTruthy()

    // Clear returns overlay cleanly to idle with invisible pen tip
    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
    expect(getByTestId('canvas-idle-empty')).toBeTruthy()
    expect(queryByTestId('active-pen-tip')).toBeNull()
    expect(queryByTestId('canvas-active-overlay')).toBeNull()
  })

  it('renders Polaroid reference tape, glowing screen underline, Aqua gel badges, and Studio 3D PBR figure safely', async () => {
    const { getByTestId, getByText, queryByTestId } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            { op: 'underline', id: 'u1', from: [120, 180], to: [320, 180], tone: 'sky' },
            { op: 'label', id: 'lbl1', x: 240, y: 230, label: 'Aqua Pill', tone: 'blue' },
            { op: 'num', id: 'num1', x: 160, y: 290, step: 2, tone: 'blue' },
            {
              op: 'reference_card',
              id: 'ref1',
              title: 'Saturn V',
              photo_query: 'Saturn V',
              facts: ['Three-stage heavy-lift rocket', '110.6 m tall'],
              tone: 'blue',
            },
            {
              op: 'figure3d',
              id: 'fig3d',
              title: 'Turbine Cutaway',
              parts: [
                {
                  kind: 'cyl',
                  pos: [0, 0, 0],
                  size: [0.6, 1.2, 0.6],
                  mat: 'steel',
                  bevel: 0.08,
                  cut: 'front',
                  around: { count: 4, radius: 0.9 },
                },
                {
                  kind: 'arrow',
                  from: [-1.2, 0, 0],
                  to: [1.2, 0, 0],
                  tone: 'sky',
                },
                {
                  kind: 'box',
                  pos: [0.5, 0.4, 0],
                  size: [0.4, 0.4, 0.4],
                  mat: 'paint:crimson',
                  mirror: 'x',
                },
                {
                  kind: 'wedge',
                  pos: [0, 0.2, 0],
                  w: 0.7,
                  top_w: 0.9,
                  h: 0.5,
                  d: 0.4,
                  mat: 'paint:crimson',
                },
                {
                  kind: 'ellipsoid',
                  pos: [0, 1.0, 0],
                  size: [0.45, 0.5, 0.48],
                  mat: 'paint:crimson',
                },
                {
                  kind: 'visor',
                  pos: [0, 1.0, 0.04],
                  r: 0.22,
                  h: 0.24,
                  d: 0.05,
                  arc: 110,
                  mat: 'gold',
                },
                {
                  kind: 'disc',
                  pos: [0, 0.45, 0.24],
                  r: 0.11,
                  d: 0.04,
                  mat: 'glow:sky',
                },
                {
                  kind: 'coil',
                  pos: [0, 0.45, 0],
                  radius: 0.24,
                  mat: 'copper',
                },
                {
                  kind: 'fin',
                  pos: [0.3, 0.1, 0],
                  width: 0.14,
                  height: 0.28,
                  depth: 0.06,
                  mat: 'steel',
                },
              ],
            },
          ],
        }),
      )
    })

    expect(getByTestId('reference-card-ref1')).toBeTruthy()
    expect(getByTestId('reference-tape-ref1')).toBeTruthy()
    expect(getByTestId('stage3d-canvas-wrap-fig3d')).toBeTruthy()
    expect(document.getElementById('sunday-3d-sticker-fig3d')).toBeTruthy()
    expect(getByText('Saturn V')).toBeTruthy()
    expect(getByText('Aqua Pill')).toBeTruthy()
    expect(getByText('2')).toBeTruthy()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
    expect(queryByTestId('reference-card-ref1')).toBeNull()
    expect(getByTestId('canvas-idle-empty')).toBeTruthy()
  })

  it('renders orbital 3D scene with projected part labels and tts-line staging without throwing', async () => {
    const { getByTestId, getByText, queryByTestId } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'solar1',
              framed: false,
              title: 'Solar System',
              parts: [
                { kind: 'sphere', pos: [0, 0, 0], r: 0.45, mat: 'glow:amber', line: 0 },
                { kind: 'orbit_ring', r: 1.2, tube: 0.01, axis: 'y', line: 1 },
                { kind: 'sphere', r: 0.14, orbit_radius: 1.2, orbit_speed: 0.8, mat: 'paint:sky', label: 'Earth', line: 1 },
                { kind: 'sphere', r: 0.2, orbit_radius: 1.9, orbit_speed: 0.4, mat: 'paint:gold', label: 'Saturn', line: 2 },
              ],
            },
          ],
        }),
      )
    })

    expect(getByTestId('stage3d-solar1')).toBeTruthy()
    expect(getByTestId('stage3d-canvas-wrap-solar1').style.filter).toBe('')
    expect(getByText('Earth')).toBeTruthy()
    expect(getByText('Saturn')).toBeTruthy()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { line: 1, text: 'Earth orbits inside.' } }))
    })
    expect(getByText('Earth orbits inside.')).toBeTruthy()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
    expect(queryByTestId('stage3d-solar1')).toBeNull()
  })

  it('renders all 9 Solar System labels (no 4-label cap) and falls back to part.name when label is omitted', async () => {
    const { getByTestId, getByText, queryByTestId } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'solar_full',
              framed: false,
              title: 'Complete Solar System',
              parts: [
                { kind: 'sphere', pos: [0, 0, 0], r: 0.45, mat: 'glow:amber', name: 'Sun' },
                { kind: 'orbit_ring', r: 0.8, label: 'Ignored Orbit Track' },
                { kind: 'sphere', r: 0.06, orbit_radius: 0.8, mat: 'matte:slate', label: 'Mercury' },
                { kind: 'sphere', r: 0.09, orbit_radius: 1.05, mat: 'paint:amber', label: 'Venus' },
                { kind: 'sphere', r: 0.1, orbit_radius: 1.3, mat: 'paint:sky', label: 'Earth' },
                { kind: 'sphere', r: 0.08, orbit_radius: 1.55, mat: 'paint:crimson', label: 'Mars' },
                { kind: 'sphere', r: 0.22, orbit_radius: 1.95, mat: 'paint:gold', label: 'Jupiter' },
                { kind: 'sphere', r: 0.18, orbit_radius: 2.35, mat: 'paint:cream', label: 'Saturn' },
                { kind: 'torus', r: 0.3, tube: 0.03, orbit_radius: 2.35, mat: 'gold' },
                { kind: 'sphere', r: 0.14, orbit_radius: 2.75, mat: 'paint:cyan', label: 'Uranus' },
                { kind: 'sphere', r: 0.14, orbit_radius: 3.1, mat: 'paint:cobalt', name: 'Neptune' },
              ],
            },
          ],
        }),
      )
    })

    expect(getByTestId('stage3d-solar_full')).toBeTruthy()
    for (const bodyName of ['Sun', 'Mercury', 'Venus', 'Earth', 'Mars', 'Jupiter', 'Saturn', 'Uranus', 'Neptune']) {
      expect(getByText(bodyName)).toBeTruthy()
    }
    expect(() => getByText('Ignored Orbit Track')).toThrow()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
    expect(queryByTestId('stage3d-solar_full')).toBeNull()
  })

  it('renders Mobius/knot/DNA 3D primitives, screen highlight wipe, graph/timeline diagrams, and avoids covering highlighted text', async () => {
    const { getByTestId, getByText, queryByTestId } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'highlight',
              id: 'hl_screen',
              x: 40,
              y: 120,
              w: 440,
              h: 96,
              tone: 'butter',
              label: 'Selected Clause',
            },
            {
              op: 'board',
              id: 'b_auto',
              x: 40,
              y: 120,
              w: 440,
              h: 320,
              app: 'explainer',
              headline: 'Distributed Sync',
              elements: [{ kind: 'box', x: 32, y: 90, w: 160, h: 48, label: 'Node A', fill: 'blue' }],
            },
            {
              op: 'timeline',
              id: 'tl1',
              x: 980,
              y: 120,
              w: 440,
              h: 300,
              headline: 'Request Steps',
              events: [
                { date: 't=0', label: 'Query' },
                { date: 't=1', label: 'Replicate' },
              ],
            },
            {
              op: 'graph',
              id: 'g1',
              x: 980,
              y: 460,
              w: 440,
              h: 300,
              headline: 'Latency Curve',
              points: [
                { x: 1, y: 20, label: 'Local' },
                { x: 2, y: 45, label: 'Cross-Region' },
              ],
            },
            {
              op: 'figure3d',
              id: 'topo3d',
              framed: false,
              x: 520,
              y: 260,
              w: 420,
              h: 360,
              title: 'Topology',
              parts: [
                { kind: 'mobius', r: 0.9, w: 0.36, d: 0.04, twists: 1, mat: 'mint' },
                { kind: 'mobius', pos: [0, 0, 0.25], r: 0.65, w: 0.24, inverted: true, mat: 'sky' },
                { kind: 'torus_knot', pos: [1.2, 0, 0], r: 0.4, p: 2, q: 3, mat: 'gold' },
                { kind: 'dna', pos: [-1.2, 0, 0], r: 0.3, h: 1.6, mat: 'paint:cyan' },
              ],
            },
          ],
        }),
      )
    })

    expect(getByTestId('canvas-highlight-hl_screen')).toBeTruthy()
    expect(getByText('Selected Clause')).toBeTruthy()
    expect(getByTestId('clicky-board-b_auto')).toBeTruthy()
    // Board placed near highlighted rect (40,120,440,96) must shift so it does not cover y=120..216
    const boardEl = getByTestId('clicky-board-b_auto') as HTMLElement
    const boardTop = parseFloat(boardEl.style.top)
    const boardLeft = parseFloat(boardEl.style.left)
    const coversHighlight = boardLeft < 480 && boardLeft + 440 > 40 && boardTop < 216 && boardTop + 320 > 120
    expect(coversHighlight).toBe(false)

    expect(getByTestId('clicky-board-tl1')).toBeTruthy()
    expect(getByText('Request Steps')).toBeTruthy()
    expect(getByText('Replicate')).toBeTruthy()
    expect(getByTestId('clicky-board-g1')).toBeTruthy()
    expect(getByText('Latency Curve')).toBeTruthy()
    expect(getByTestId('stage3d-topo3d')).toBeTruthy()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
    expect(queryByTestId('canvas-highlight-hl_screen')).toBeNull()
  })

  it('caps non-orbital concentric 3D labels to 6 and mounts around.radius and gear thickness safely', async () => {
    const { getByTestId, queryByText, getByText } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'coaxial_test',
              framed: false,
              x: 420,
              y: 180,
              w: 520,
              h: 440,
              title: 'Coaxial Assembly',
              parts: [
                { kind: 'gear', teeth: 12, r: 0.9, w: 1.5, mat: 'titanium', label: 'Outer Ring' },
                { kind: 'torus', r: 0.72, tube: 0.08, mat: 'copper', label: 'Induction Winding' },
                { kind: 'box', pos: [0, 0, 0], size: [0.12, 0.2, 0.14], mat: 'steel', around: { count: 8, radius: 0.7, axis: 'z' }, label: 'Confinement Coil' },
                { kind: 'tube', r: 0.55, inner: 0.42, h: 0.16, mat: 'silver', label: 'Alloy Frame' },
                { kind: 'cyl', r: 0.4, h: 0.2, mat: 'gunmetal', label: 'Stabilizer Struts' },
                { kind: 'sphere', r: 0.22, mat: 'glow:sky', label: 'Energy Core' },
                { kind: 'ring', r: 0.34, tube: 0.04, mat: 'glow:cyan', label: 'Ionization Ring' },
                { kind: 'fin', r: 0.5, h: 0.12, mat: 'titanium', label: 'Emitter Fins' },
              ],
            },
          ],
        }),
      )
    })

    expect(getByTestId('stage3d-coaxial_test')).toBeTruthy()
    expect(getByText('Outer Ring')).toBeTruthy()
    expect(getByText('Energy Core')).toBeTruthy()
    // Non-orbital scenes cap projected labels at 6 so 7th and 8th concentric labels do not stack
    expect(queryByText('Ionization Ring')).toBeNull()
    expect(queryByText('Emitter Fins')).toBeNull()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
  })

  it('normalizes shape/type aliases without feDropShadow and skips empty figure3d parts', async () => {
    const { getByTestId, queryByTestId, getByText } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'empty_fig',
              framed: false,
              parts: [],
            },
            {
              op: 'figure3d',
              id: 'aliased_fig',
              framed: false,
              x: 360,
              y: 160,
              w: 480,
              h: 400,
              parts: [
                { shape: 'tube', r: 1.0, h: 0.25, mat: 'titanium', label: 'Housing Ring' },
                { type: 'fan', r: 0.7, teeth: 12, d: 0.14, mat: 'steel', label: 'Compressor Fan' },
                { type: 'sphere', r: 0.3, mat: 'glow:cyan', label: 'Core' },
              ],
            },
          ],
        }),
      )
    })

    // Empty figure3d parts must not mount a fallback 14-tooth steel gear
    expect(queryByTestId('stage3d-empty_fig')).toBeNull()
    expect(getByTestId('stage3d-aliased_fig')).toBeTruthy()
    expect(getByText('Housing Ring')).toBeTruthy()
    expect(getByText('Core')).toBeTruthy()

    const filterEl = document.getElementById('sunday-3d-sticker-aliased_fig')
    expect(filterEl).toBeTruthy()
    expect(filterEl?.querySelector('feDropShadow')).toBeNull()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
  })

  it('stages 3 simultaneous boards across tts-line beats without 1350ms premature dump and without overlapping each other or screen highlights', async () => {
    vi.useFakeTimers()
    try {
      const { getByTestId, queryByTestId } = render(<CanvasOverlayApp />)
      const hlRect = { x: 40, y: 120, w: 460, h: 96 }

      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { line: 0, text: 'Mental model.' } }))
        window.dispatchEvent(
          new CustomEvent('sunday:canvas-ops', {
            detail: [
              {
                op: 'highlight',
                id: 'hl_multi',
                x: hlRect.x,
                y: hlRect.y,
                w: hlRect.w,
                h: hlRect.h,
                line: 0,
                label: 'Key Paragraph',
              },
              {
                op: 'board',
                id: 'b1',
                x: 40,
                y: 120,
                w: 440,
                h: 300,
                line: 0,
                headline: 'Mental Model',
                elements: [{ kind: 'box', x: 30, y: 80, w: 180, h: 48, label: 'Leader' }],
              },
              {
                op: 'board',
                id: 'b2',
                x: 40,
                y: 120,
                w: 440,
                h: 300,
                line: 1,
                headline: 'Replication Flow',
                elements: [{ kind: 'box', x: 30, y: 80, w: 180, h: 48, label: 'AppendEntries' }],
              },
              {
                op: 'board',
                id: 'b3',
                x: 40,
                y: 120,
                w: 440,
                h: 300,
                line: 2,
                headline: 'Split-Vote Safety',
                elements: [{ kind: 'box', x: 30, y: 80, w: 180, h: 48, label: 'Majority Quorum' }],
              },
            ],
          }),
        )
      })

      // Line 0 renders immediately; line 1 and line 2 are held
      expect(getByTestId('canvas-highlight-hl_multi')).toBeTruthy()
      expect(getByTestId('clicky-board-b1')).toBeTruthy()
      expect(queryByTestId('clicky-board-b2')).toBeNull()
      expect(queryByTestId('clicky-board-b3')).toBeNull()

      // Advance past old 1350ms fallback timer -> b2 and b3 must remain HELD
      await act(async () => {
        vi.advanceTimersByTime(1500)
      })
      expect(queryByTestId('clicky-board-b2')).toBeNull()
      expect(queryByTestId('clicky-board-b3')).toBeNull()

      // Release line 1 and line 2 via sunday:tts-line
      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { line: 1, text: 'Step one.' } }))
      })
      expect(getByTestId('clicky-board-b2')).toBeTruthy()
      expect(queryByTestId('clicky-board-b3')).toBeNull()

      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { line: 2, text: 'Step two.' } }))
      })
      expect(getByTestId('clicky-board-b1')).toBeTruthy()
      expect(getByTestId('clicky-board-b2')).toBeTruthy()
      expect(getByTestId('clicky-board-b3')).toBeTruthy()

      const rects = ['b1', 'b2', 'b3'].map((id) => {
        const el = getByTestId(`clicky-board-${id}`) as HTMLElement
        return {
          id,
          x: parseFloat(el.style.left),
          y: parseFloat(el.style.top),
          w: parseFloat(el.style.width),
          h: parseFloat(el.style.minHeight || el.style.height),
        }
      })

      const rectsOverlap = (
        a: { x: number; y: number; w: number; h: number },
        b: { x: number; y: number; w: number; h: number },
      ) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y

      // Zero overlap between any pair of boards and zero overlap with the highlighted screen rect
      for (let i = 0; i < rects.length; i++) {
        expect(rectsOverlap(rects[i], hlRect)).toBe(false)
        for (let j = i + 1; j < rects.length; j++) {
          expect(rectsOverlap(rects[i], rects[j])).toBe(false)
        }
      }

      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('mounts coaxial Arc Reactor parts, centers follow-up board beside it, stacks board in front, and brings clicked item to front', async () => {
    const { fireEvent } = await import('@testing-library/react')
    const { getByTestId } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'arc_reactor',
              framed: false,
              title: 'Arc Reactor',
              parts: [
                { kind: 'tube', r: 1.15, inner: 0.92, h: 0.22, mat: 'titanium', label: 'Outer Frame' },
                { kind: 'torus', r: 0.78, tube: 0.08, rot: [0, Math.PI / 2, 0], mat: 'glow:cyan', label: 'Plasma Ring' },
                { kind: 'torus', r: 0.16, tube: 0.035, mat: 'copper', around: { count: 10, radius: 0.78, axis: 'z' }, label: 'Copper Coils' },
                { kind: 'cyl', r: 0.03, h: 0.52, mat: 'steel', around: { count: 8, radius: 0.5, axis: 'z' }, label: 'Radial Struts' },
                { kind: 'sphere', r: 0.26, mat: 'glow:sky', motion: 'pulse', label: 'Palladium Core' },
              ],
            },
            {
              op: 'board',
              id: 'arc_board',
              x: 40,
              y: 120,
              w: 460,
              h: 380,
              app: 'guide',
              headline: 'Arc Reactor Output',
              elements: [{ kind: 'box', x: 32, y: 80, w: 180, h: 52, label: '3 GW Peak', fill: 'blue' }],
            },
          ],
        }),
      )
    })

    const figEl = getByTestId('stage3d-floating-arc_reactor') as HTMLElement
    const boardEl = getByTestId('clicky-board-arc_board') as HTMLElement

    const fx = parseFloat(figEl.style.left)
    const fw = parseFloat(figEl.style.width)
    const bx = parseFloat(boardEl.style.left)
    const bw = parseFloat(boardEl.style.width)

    // Centered non-overlapping pair with board stacked in front of figure3d
    expect(fx + fw).toBeLessThan(bx)
    expect(Math.round((fx + bx + bw) / 2)).toBe(960)
    expect(Number(boardEl.style.zIndex)).toBeGreaterThan(Number(figEl.style.zIndex))

    // Focusing the 3D reactor brings it in front of the board
    await act(async () => {
      fireEvent.pointerDown(figEl)
    })
    expect(Number(figEl.style.zIndex)).toBeGreaterThan(Number(boardEl.style.zIndex))

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
  })

  it('renders in-place cutaway car engine with coupled kinematics, polyline callouts, zero banner/scrubber clutter, and clickable post-turn followups', async () => {
    const { fireEvent, within } = await import('@testing-library/react')
    const { getByTestId, getByText, queryByTestId } = render(<CanvasOverlayApp />)
    const seenFollowups: string[] = []
    const onFu = (ev: Event) => {
      const p = (ev as CustomEvent<{ prompt?: string }>).detail?.prompt
      if (p) seenFollowups.push(p)
    }
    window.addEventListener('sunday:followup-prompt', onFu)

    try {
      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { line: 0, text: 'The cutaway cylinder block houses the bore.' } }))
        window.dispatchEvent(
          new CustomEvent('sunday:canvas-ops', {
            detail: [
              {
                op: 'figure3d',
                id: 'engine_3d',
                framed: false,
                title: '4-Stroke Car Engine',
                parts: [
                  { kind: 'cutaway_block', pos: [0, 0.75, 0], w: 1.5, h: 1.3, d: 1.3, inner: 0.52, mat: 'aluminum', line: 0, label: 'Cylinder Block' },
                  { kind: 'cyl', pos: [0, 0.55, 0], r: 0.46, h: 0.38, mat: 'steel', motion: 'crank_piston', crank_center: [0, -0.75, 0], crank_r: 0.28, rod_len: 0.92, piston_offset: 0.35, line: 1, label: 'Piston' },
                  { kind: 'crankshaft', pos: [0, -0.75, 0], r: 0.38, crank_r: 0.28, mat: 'gunmetal', motion: 'crank_shaft', line: 1, label: 'Crankshaft' },
                  { kind: 'cyl', pos: [0, 0, 0], r: 0.07, h: 0.92, mat: 'titanium', motion: 'crank_rod', crank_center: [0, -0.75, 0], crank_r: 0.28, rod_len: 0.92, line: 2, label: 'Connecting Rod' },
                  { kind: 'cyl', pos: [-0.24, 1.48, 0], r: 0.05, h: 0.34, mat: 'chrome', motion: 'valve_intake', line: 3, label: 'Intake valve' },
                  { kind: 'cyl', pos: [0.24, 1.48, 0], r: 0.05, h: 0.34, mat: 'chrome', motion: 'valve_exhaust', line: 3, label: 'Exhaust valve' },
                  { kind: 'sphere', pos: [0, 1.22, 0], r: 0.22, mat: 'glow:orange', motion: 'spark_flash', line: 4 },
                ],
              },
              {
                op: 'followups',
                items: ['Show all four cylinders firing', 'Quiz me on the four strokes', 'Show how power reaches the wheels'],
              },
            ],
          }),
        )
      })

      // Clean single-stage layout: no banner or scrubber clutter, centered 760x560 stage
      const stageWrap = getByTestId('stage3d-floating-engine_3d') as HTMLElement
      expect(stageWrap.style.left).toBe('580px')
      expect(stageWrap.style.width).toBe('760px')
      expect(queryByTestId('stage3d-stage-banner-engine_3d')).toBeNull()
      expect(queryByTestId('stage3d-stage-scrubber-engine_3d')).toBeNull()
      expect(getByText('Cylinder Block')).toBeTruthy()
      expect(getByText('Piston')).toBeTruthy()
      expect(getByText('Crankshaft')).toBeTruthy()
      expect(stageWrap.querySelector('polyline')).toBeTruthy()

      // Follow-up chips stay hidden until TTS finishes (flush)
      expect(queryByTestId('canvas-followup-chips')).toBeNull()

      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { flush: true } }))
      })

      const fuBar = getByTestId('canvas-followup-chips')
      expect(within(fuBar).getByText('Done')).toBeTruthy()
      const chip = within(fuBar).getByText(/Show all four cylinders firing/)
      await act(async () => {
        fireEvent.click(chip)
      })
      expect(seenFollowups).toEqual(['Show all four cylinders firing'])
      expect(queryByTestId('canvas-followup-chips')).toBeNull()

      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
      })
    } finally {
      window.removeEventListener('sunday:followup-prompt', onFu)
    }
  })

  it('mounts universal auto-cutaway opaque housing, from/to beam links, and upright cutaway_block cleanly', async () => {
    const { getByTestId, getByText } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'universal_cutaway_test',
              framed: false,
              title: 'Universal Assembly',
              parts: [
                { kind: 'box', pos: [0, 0, 0], w: 1.6, h: 1.6, d: 1.4, mat: 'aluminum', label: 'Outer Housing' },
                { kind: 'cyl', pos: [0, 0, 0], r: 0.25, h: 0.6, mat: 'copper', label: 'Inner Core' },
                { kind: 'beam', from: [-0.5, -0.4, 0], to: [0.5, 0.4, 0], w: 0.08, d: 0.08, mat: 'steel', label: 'Cross Brace' },
                { kind: 'cutaway_block', pos: [0, 0.9, 0], w: 1.0, h: 0.8, d: 1.0, inner: 0.35, rot: [Math.PI / 2, 0, 0], mat: 'titanium', label: 'Upper Chamber' },
              ],
            },
          ],
        }),
      )
    })

    expect(getByTestId('stage3d-floating-universal_cutaway_test')).toBeTruthy()
    expect(getByText('Outer Housing')).toBeTruthy()
    expect(getByText('Inner Core')).toBeTruthy()
    expect(getByText('Cross Brace')).toBeTruthy()
    expect(getByText('Upper Chamber')).toBeTruthy()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
  })

  it('mounts <<<FIGURE3D>>> JS program figure3d ops with beat, group, blob, label, readout, and tick', async () => {
    const { getByTestId, getByText } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'js_prog_3d',
              framed: false,
              title: 'Live Pump',
              code: `
                f.beat(0)
                const housing = f.cyl({ r: 0.7, h: 1.2, thick: 0.08, cut: true, mat: 'aluminum' })
                const chamber = f.group((f) => {
                  f.blob({ balls: [[0, 0, 0, 0.25], [0.2, 0.15, 0, 0.2]], mat: 'paint:crimson' })
                })
                f.label(housing, 'Pump Housing')
                f.label(chamber, 'Fluid Core')
                f.tick((t) => {
                  chamber.rot = [0, t * 30, 0]
                  f.readout({ Flow: 'Active' })
                })
              `,
            },
          ],
        }),
      )
    })

    expect(getByTestId('stage3d-floating-js_prog_3d')).toBeTruthy()
    expect(getByTestId('stage3d-readout-js_prog_3d')).toBeTruthy()
    expect(getByText('Pump Housing')).toBeTruthy()
    expect(getByText('Fluid Core')).toBeTruthy()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
  })

  it('supports Pin/Unpin dock, Fullscreen zoom + Escape, ActionButtons, Clear-All pill, and new foleyAudio cues', async () => {
    const { foleyAudio } = await import('../canvas/foleyAudio')
    for (const cue of ['part_pop', 'slide', 'pin_tuck', 'pin_unpin', 'copy_tick', 'page_clear', 'agent_launch', 'agent_done', 'agent_needs_you', 'question_chime'] as const) {
      expect(() => foleyAudio.play(cue)).not.toThrow()
    }

    const seenFollowups: string[] = []
    const onFu = (ev: Event) => {
      const prompt = (ev as CustomEvent<{ prompt?: string }>).detail?.prompt
      if (prompt) seenFollowups.push(prompt)
    }
    window.addEventListener('sunday:followup-prompt', onFu)

    try {
      const { getByTestId, queryByTestId } = render(<CanvasOverlayApp />)

      await act(async () => {
        window.dispatchEvent(
          new CustomEvent('sunday:canvas-ops', {
            detail: [
              {
                op: 'board',
                id: 'board_pin_test',
                x: 200,
                y: 200,
                w: 440,
                h: 340,
                headline: 'Pinned Architecture',
                elements: [{ kind: 'box', x: 32, y: 90, w: 160, h: 48, label: 'Core', fill: 'blue' }],
              },
              {
                op: 'action_button',
                id: 'act_ask',
                kind: 'ask',
                x: 240,
                y: 620,
                label: 'Explain Deeper',
                value: 'Explain the Core in detail',
              },
            ],
          }),
        )
      })

      // Fullscreen zoom on board
      const zoomBtn = getByTestId('card-zoom-board_pin_test')
      await act(async () => {
        fireEvent.click(zoomBtn)
      })
      expect(getByTestId('canvas-fullscreen-backdrop')).toBeTruthy()
      const boardEl = getByTestId('clicky-board-board_pin_test') as HTMLElement
      expect(boardEl.style.width).toBe('1120px')

      // Escape exits fullscreen
      await act(async () => {
        fireEvent.keyDown(window, { key: 'Escape' })
      })
      expect(queryByTestId('canvas-fullscreen-backdrop')).toBeNull()
      expect(boardEl.style.width).toBe('440px')

      // Pin board to edge dock, then unpin
      await act(async () => {
        fireEvent.click(getByTestId('card-pin-board_pin_test'))
      })
      expect(queryByTestId('clicky-board-board_pin_test')).toBeNull()
      expect(getByTestId('pinned-edge-dock')).toBeTruthy()
      const pinTab = getByTestId('pinned-tab-board_pin_test')

      await act(async () => {
        fireEvent.click(pinTab)
      })
      expect(queryByTestId('pinned-edge-dock')).toBeNull()
      expect(getByTestId('clicky-board-board_pin_test')).toBeTruthy()

      // Action button triggers followup prompt
      await act(async () => {
        fireEvent.click(getByTestId('action-btn-act_ask'))
      })
      expect(seenFollowups).toEqual(['Explain the Core in detail'])

      // Clear-All pill clears everything
      await act(async () => {
        fireEvent.click(getByTestId('canvas-clear-btn'))
      })
      expect(queryByTestId('clicky-board-board_pin_test')).toBeNull()
      expect(queryByTestId('canvas-clear-btn')).toBeNull()
    } finally {
      window.removeEventListener('sunday:followup-prompt', onFu)
    }
  })

  it('mounts Stage3DOverlay for figure3d JS code and surfaces a dismissible diagnostic pill on compile error', async () => {
    const { getByTestId, queryByTestId } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            {
              op: 'figure3d',
              id: 'prog_ok',
              framed: false,
              x: 420,
              y: 180,
              w: 640,
              h: 480,
              code: 'const f = figure(); f.cyl({ r: 0.4, h: 0.8, mat: "steel", label: "Shaft" })',
            },
            {
              op: 'figure3d',
              id: 'prog_bad',
              framed: false,
              x: 120,
              y: 120,
              w: 420,
              h: 320,
              code: 'const broken = ((((;',
            },
          ],
        }),
      )
    })

    expect(getByTestId('stage3d-floating-prog_ok')).toBeTruthy()
    expect(getByTestId('stage3d-error-prog_bad')).toBeTruthy()

    await act(async () => {
      fireEvent.click(getByTestId('stage3d-error-close-prog_bad'))
    })
    expect(queryByTestId('stage3d-error-prog_bad')).toBeNull()

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'clear' } }))
    })
  })

  it('renders table boards, bidirectional labeled arrows, scroll_cue pills, and handles scroll/stale window events + clear signal', async () => {
    let clearedCount = 0
    const onCleared = () => {
      clearedCount += 1
    }
    window.addEventListener('sunday:canvas-cleared', onCleared)
    try {
      const { getByTestId, queryByTestId, getByText } = render(<CanvasOverlayApp />)
      await act(async () => {
        window.dispatchEvent(
          new CustomEvent('sunday:canvas-ops', {
            detail: [
              {
                op: 'board',
                id: 'tbl_b1',
                x: 1560,
                y: 110,
                w: 310,
                h: 290,
                app: 'Topic 3',
                headline: "Prisoner's Dilemma",
                elements: [
                  {
                    kind: 'table',
                    x: 16,
                    y: 44,
                    w: 270,
                    h: 170,
                    colHeaders: ['B silent', 'B talks'],
                    rowHeaders: ['A silent', 'A talks'],
                    cells: [
                      [{ text: '3, 3', highlight: 'blue' }, '1, 4'],
                      ['4, 1', { text: '2, 2', highlight: 'coral' }],
                    ],
                  },
                  {
                    kind: 'arrow',
                    from: [40, 232],
                    to: [240, 232],
                    bidirectional: true,
                    curve: -18,
                    label: 'Shared state',
                  },
                ],
              },
              { op: 'frame', id: 'nn1', replace_group: 'layers', x: 600, y: 240, w: 120, h: 200 },
              { op: 'scroll_cue', id: 'sc_next', x: 1320, y: 860, label: 'Scroll to topic 4' },
            ],
          }),
        )
      })

      expect(getByTestId('board-table-tbl_b1-0')).toBeTruthy()
      expect(getByText('3, 3')).toBeTruthy()
      expect(getByText('Shared state')).toBeTruthy()
      expect(getByTestId('canvas-frame-nn1')).toBeTruthy()
      expect(getByTestId('canvas-scroll-cue-sc_next')).toBeTruthy()
      expect(getByText('Scroll to topic 4')).toBeTruthy()

      // Window stale event clears anchored frame & scroll_cue while keeping Topic 3 board
      await act(async () => {
        window.dispatchEvent(new CustomEvent('sunday:canvas-stale', { detail: { keep_notes: true } }))
      })
      expect(queryByTestId('canvas-frame-nn1')).toBeNull()
      expect(queryByTestId('canvas-scroll-cue-sc_next')).toBeNull()
      expect(getByTestId('clicky-board-tbl_b1')).toBeTruthy()

      // Clicking Clear dispatches sunday:canvas-cleared
      await act(async () => {
        fireEvent.click(getByTestId('canvas-clear-btn'))
      })
      expect(clearedCount).toBe(1)
      expect(queryByTestId('clicky-board-tbl_b1')).toBeNull()
    } finally {
      window.removeEventListener('sunday:canvas-cleared', onCleared)
    }
  })

  it('subtly fades out old boards and 3D figures on transition_topic and purges them after 460ms', async () => {
    vi.useFakeTimers()
    try {
      const { getByTestId, queryByTestId } = render(<CanvasOverlayApp />)
      await act(async () => {
        window.dispatchEvent(
          new CustomEvent('sunday:canvas-ops', {
            detail: [
              {
                op: 'board',
                id: 'old_b1',
                x: 1500,
                y: 96,
                w: 390,
                h: 420,
                headline: 'Topic 1',
                elements: [{ kind: 'box', x: 24, y: 72, w: 180, h: 52, label: 'Long detailed concept label that wraps cleanly inside box' }],
              },
              {
                op: 'figure3d',
                id: 'old_fig1',
                framed: false,
                x: 280,
                y: 96,
                w: 380,
                h: 360,
                code: 'f.sphere({ r: 0.6 })',
              },
            ],
          }),
        )
      })

      expect(getByTestId('clicky-board-old_b1').getAttribute('data-erasing')).toBeNull()
      expect(getByTestId('stage3d-floating-old_fig1').getAttribute('data-erasing')).toBeNull()

      await act(async () => {
        window.dispatchEvent(
          new CustomEvent('sunday:canvas-ops', {
            detail: [
              { op: 'transition_topic' },
              { op: 'board', id: 'new_b2', x: 1500, y: 96, w: 390, h: 420, headline: 'Topic 2', elements: [] },
            ],
          }),
        )
      })

      expect(getByTestId('clicky-board-old_b1').getAttribute('data-erasing')).toBe('true')
      expect(getByTestId('stage3d-floating-old_fig1').getAttribute('data-erasing')).toBe('true')
      expect(getByTestId('clicky-board-new_b2')).toBeTruthy()
      expect(getByTestId('clicky-board-new_b2').getAttribute('data-erasing')).toBeNull()

      await act(async () => {
        vi.advanceTimersByTime(500)
      })
      expect(queryByTestId('clicky-board-old_b1')).toBeNull()
      expect(queryByTestId('stage3d-floating-old_fig1')).toBeNull()
      expect(getByTestId('clicky-board-new_b2')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not wipe SpeechPacer when transition_topic arrives with only erasing items on canvas', async () => {
    const { getByTestId } = render(<CanvasOverlayApp />)

    // Sentence 0 already started before the model emits transition_topic on an empty/erasing canvas
    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { line: 0, text: 'First beat' } }))
    })
    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: [
            { op: 'transition_topic' },
            { op: 'board', id: 'synced_b0', line: 0, x: 1500, y: 96, w: 390, h: 420, headline: 'Synced Board', elements: [] },
          ],
        }),
      )
    })

    // Because maxReleased was preserved across transition_topic on an empty canvas, line 0 renders immediately
    expect(getByTestId('clicky-board-synced_b0')).toBeTruthy()
  })

  it('renders Skydive-style cursor_intent reticle and takeback_flash immediately without SpeechPacer delay', async () => {
    const { getByTestId, queryByTestId } = render(<CanvasOverlayApp />)

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: {
            op: 'cursor_intent',
            x: 320,
            y: 240,
            w: 96,
            h: 40,
            label: 'Save',
            tier: 'uia',
            action: 'click',
          },
        }),
      )
    })

    const reticle = getByTestId('canvas-live-intent')
    expect(reticle).toBeTruthy()
    expect(reticle.textContent).toContain('Save')
    expect(reticle.textContent).toContain('uia')

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('sunday:canvas-ops', {
          detail: { op: 'takeback_flash', reason: 'escape_pressed' },
        }),
      )
    })

    expect(queryByTestId('canvas-live-intent')).toBeNull()
    const flash = getByTestId('canvas-takeback-flash')
    expect(flash.textContent).toContain('escape_pressed')

    await act(async () => {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: { op: 'live_clear' } }))
    })
    expect(queryByTestId('canvas-takeback-flash')).toBeNull()
  })
})
