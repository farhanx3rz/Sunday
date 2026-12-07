import { describe, it, expect, vi } from 'vitest'
import {
  CanvasStore,
  DRAW_TONES,
  SpeechPacer,
  avoidOverlapPlacement,
  catmullRom,
  handBowSegments,
  pointsToSvgPath,
  taperedStrokePolygonPath,
  wobblyEllipsePoints,
} from '../canvas/drawEngine2D'

describe('drawEngine2D CanvasStore, geometry, and SpeechPacer', () => {
  it('supports stateful draw ops (ring, move, recolor, scale, erase, keep_notes_only, scroll & stale)', () => {
    const store = new CanvasStore()
    store.applyOp({ op: 'ring', id: 'r1', x: 200, y: 150, r: 45, tone: 'sky', label: 'Target' })
    store.applyOp({ op: 'sticky', id: 'n1', x: 500, y: 120, w: 220, h: 140, title: 'Note', text: 'Keep me' })

    expect(store.getItems()).toHaveLength(2)

    // Move ring
    store.applyOp({ op: 'move', id: 'r1', dx: 40, dy: -20 })
    const moved = store.getItems().find((i) => i.id === 'r1')!
    expect(moved.dx).toBe(40)
    expect(moved.dy).toBe(-20)

    // Recolor + scale
    store.applyOp({ op: 'recolor', id: 'r1', color: 'gold' })
    store.applyOp({ op: 'scale', id: 'r1', k: 1.5 })
    const updated = store.getItems().find((i) => i.id === 'r1')!
    expect(updated.op.color).toBe('gold')
    expect(updated.scale).toBe(1.5)

    // Scroll delta shifts anchored ring but leaves floating sticky note pinned
    store.applyScrollDelta(0, -120)
    const afterScrollRing = store.getItems().find((i) => i.id === 'r1')!
    const afterScrollSticky = store.getItems().find((i) => i.id === 'n1')!
    expect(afterScrollRing.dy).toBe(-140)
    expect(afterScrollSticky.dy).toBe(0)

    // Serialize state for LLM
    const serialized = store.serializeStateForModel()
    expect(serialized).toContain('r1: ring at (240,10)')
    expect(serialized).toContain('n1: sticky at (500,120)')

    // keep_notes_only removes anchored screen ink while keeping floating note
    store.applyOp({ op: 'keep_notes_only' })
    expect(store.getItems().map((i) => i.id)).toEqual(['n1'])

    // Add another anchored arrow, then applyStaleScreen(true)
    store.applyOp({ op: 'arrow', id: 'a1', from: [10, 10], to: [100, 100] })
    store.applyStaleScreen(true)
    expect(store.getItems().map((i) => i.id)).toEqual(['n1'])

    // Erase sticky note
    store.applyOp({ op: 'erase', id: 'n1' })
    expect(store.getItems()).toHaveLength(0)
  })

  it('queues line-synced ops in SpeechPacer and releases on line or flush', () => {
    const pacer = new SpeechPacer()
    const released: string[] = []

    pacer.enqueue({ op: 'ring', id: 'p0' }, (op) => released.push(op.id!))
    pacer.enqueue({ op: 'ring', id: 'p1', line: 1 }, (op) => released.push(op.id!))
    pacer.enqueue({ op: 'arrow', id: 'p2', line: 2 }, (op) => released.push(op.id!))

    // Unlined op releases immediately; lined ops wait
    expect(released).toEqual(['p0'])

    pacer.releaseLine(1, (op) => released.push(op.id!))
    expect(released).toEqual(['p0', 'p1'])

    // Subsequent ops on an already-released line release right away
    pacer.enqueue({ op: 'label', id: 'p1b', line: 1 }, (op) => released.push(op.id!))
    expect(released).toEqual(['p0', 'p1', 'p1b'])

    pacer.flushAll((op) => released.push(op.id!))
    expect(released).toEqual(['p0', 'p1', 'p1b', 'p2'])

    pacer.reset()
    released.length = 0
    pacer.enqueue({ op: 'board_add', board_id: 'b1', line: 1, elements: [] }, () => released.push('held'))
    expect(released).toEqual([])
  })

  it('appends elements via board_add and avoids overlap for reference_card', () => {
    const store = new CanvasStore()
    store.applyOp({
      op: 'board',
      id: 'b1',
      x: 100,
      y: 100,
      w: 460,
      h: 360,
      elements: [{ kind: 'box', x: 30, y: 80, w: 140, h: 48, label: 'Step 1' }],
    })
    store.applyOp({
      op: 'board_add',
      board_id: 'b1',
      elements: [{ kind: 'arrow', from: [170, 104], to: [240, 104] }],
    })
    const board = store.getItems().find((i) => i.id === 'b1')!
    expect(board.op.elements).toHaveLength(2)

    store.applyOp({
      op: 'reference_card',
      id: 'ref1',
      x: 100,
      y: 100,
      w: 280,
      h: 240,
      title: 'Specs',
    })
    const ref = store.getItems().find((i) => i.id === 'ref1')!
    expect(ref.anchoredToScreen).toBe(false)
    expect(ref.op.x === 100 && ref.op.y === 100).toBe(false)
  })

  it('generates deterministic organic paths and avoids occupied rects', () => {
    const ellipse = wobblyEllipsePoints(100, 100, 50, 30, 'seed-1')
    expect(ellipse.length).toBeGreaterThan(10)
    const bowed = handBowSegments([[0, 0], [100, 0]], false, 'seed-2', 1.2)
    const smooth = catmullRom(bowed, false, 6)
    const d = pointsToSvgPath(smooth)
    expect(d.startsWith('M')).toBe(true)
    expect(DRAW_TONES.sky).toBeTruthy()

    const placed = avoidOverlapPlacement([100, 100, 180, 120], [[100, 100, 180, 120]], { width: 1920, height: 1080 })
    const overlapsOriginal =
      placed[0] < 100 + 180 + 6 &&
      placed[0] + placed[2] + 6 > 100 &&
      placed[1] < 100 + 120 + 6 &&
      placed[1] + placed[3] + 6 > 100
    expect(overlapsOriginal).toBe(false)
  })

  it('generates clean-room pen-style handBowSegments and taperedStrokePolygonPath ribbons', () => {
    const pts: Array<[number, number]> = [
      [0, 0],
      [100, 10],
      [200, 0],
    ]
    const bowed = handBowSegments(pts, false, 'seed-pen', 1.2, 'pen')
    expect(bowed.length).toBeGreaterThan(3)

    const ribbon = taperedStrokePolygonPath(bowed, 3.2, 0.85)
    expect(ribbon.startsWith('M')).toBe(true)
    expect(ribbon.includes(' L')).toBe(true)
    expect(ribbon.endsWith(' Z')).toBe(true)

    expect(taperedStrokePolygonPath([[0, 0]], 3.0, 1)).toBe('')
  })

  it('normalizes ClickyWhiteboardCard layout to prevent headline collisions and expand tight boxes', async () => {
    const { normalizeBoardLayout } = await import('../canvas/ClickyWhiteboardCard')
    const laid = normalizeBoardLayout(
      [
        { kind: 'box', x: 30, y: 72, w: 60, h: 32, label: 'SuperLongArchitectureNodeTitle' },
        { kind: 'arrow', from: [320, 96], to: [480, 96], tone: 'cobalt' },
      ],
      460,
      340,
      true,
    )
    expect(laid.elements[0].y).toBeGreaterThanOrEqual(14)
    expect(laid.elements[0].w).toBeGreaterThan(260)
    expect(laid.elements[0].h).toBeGreaterThanOrEqual(46)
    expect(laid.viewW).toBeGreaterThanOrEqual(504)
  })

  it('places 4 simultaneous boards and 2 screen highlight regions without any board overlap or covering highlighted text', () => {
    const store = new CanvasStore()
    store.applyOp({ op: 'highlight', id: 'hl1', x: 700, y: 240, w: 520, h: 90, tone: 'butter' })
    store.applyOp({ op: 'highlight', id: 'hl2', x: 700, y: 420, w: 520, h: 90, tone: 'sky' })

    const boards = ['b1', 'b2', 'b3', 'b4']
    for (const bid of boards) {
      store.applyOp({
        op: 'board',
        id: bid,
        x: 700,
        y: 240,
        w: 440,
        h: 320,
        headline: `Board ${bid}`,
        elements: [],
      })
    }

    const items = store.getItems()
    const hlRects = items
      .filter((it) => it.op.op === 'highlight')
      .map((it) => [it.op.x ?? 0, it.op.y ?? 0, it.op.w ?? 200, it.op.h ?? 40])
    const boardRects = items
      .filter((it) => it.op.op === 'board')
      .map((it) => [it.op.x ?? 0, it.op.y ?? 0, it.op.w ?? 460, it.op.h ?? 380])

    expect(boardRects).toHaveLength(4)
    const intersects = (a: number[], b: number[]) =>
      a[0] < b[0] + b[2] && a[0] + a[2] > b[0] && a[1] < b[1] + b[3] && a[1] + a[3] > b[1]

    for (let i = 0; i < boardRects.length; i++) {
      for (const hr of hlRects) {
        expect(intersects(boardRects[i], hr)).toBe(false)
      }
      for (let j = i + 1; j < boardRects.length; j++) {
        expect(intersects(boardRects[i], boardRects[j])).toBe(false)
      }
    }
  })

  it('centers standalone figure3d, pairs figure3d + board in front, centers 3-item hero layout, ignores followups, and tracks zIndex/userMoved', () => {
    const store = new CanvasStore()

    // 1. Solo figure3d centers on 1920x1080 virtual stage (760x560)
    store.applyOp({ op: 'figure3d', id: 'reactor', framed: false, parts: [{ kind: 'torus', r: 1.0 }] })
    const solo = store.getItems().find((i) => i.id === 'reactor')!
    expect(solo.op.x).toBe(580)
    expect(solo.op.y).toBe(230)
    expect(store.serializeStateForModel()).toContain('reactor: figure3d at (580,230) (760x560)')

    // followups op does not pollute CanvasStore items
    store.applyOp({ op: 'followups', items: ['Show details', 'Quiz me'] })
    expect(store.getItems()).toHaveLength(1)

    // 2. Follow-up board sits beside figure3d (centered pair) and gets a higher zIndex
    store.applyOp({ op: 'board', id: 'workings', headline: 'Power Output', elements: [] })
    const afterPair = store.getItems()
    const reactor2 = afterPair.find((i) => i.id === 'reactor')!
    const board2 = afterPair.find((i) => i.id === 'workings')!
    expect(board2.zIndex).toBeGreaterThan(reactor2.zIndex)
    // Centered pair: 760 + 36 + 460 = 1256; startX = (1920 - 1256) / 2 = 332
    expect(reactor2.op.x).toBe(332)
    expect(board2.op.x).toBe(1128)
    expect((reactor2.op.x ?? 0) + 760).toBeLessThan(board2.op.x ?? 0)

    // 3. Adding a reference_card forms a centered 3-item row with figure3d in the middle
    store.applyOp({ op: 'reference_card', id: 'ref1', title: 'Arc Reactor' })
    const afterThree = store.getItems()
    const b3 = afterThree.find((i) => i.id === 'workings')!
    const f3 = afterThree.find((i) => i.id === 'reactor')!
    const r3 = afterThree.find((i) => i.id === 'ref1')!
    expect((b3.op.x ?? 0) + 460).toBeLessThan(f3.op.x ?? 0)
    expect((f3.op.x ?? 0) + 760).toBeLessThan(r3.op.x ?? 0)

    // 4. bringToFront and move bump zIndex and preserve user-dragged position
    store.bringToFront('reactor')
    expect(store.getItems().find((i) => i.id === 'reactor')!.zIndex).toBeGreaterThan(
      store.getItems().find((i) => i.id === 'ref1')!.zIndex,
    )
    store.applyOp({ op: 'move', id: 'workings', dx: 40, dy: 20 })
    const movedBoard = store.getItems().find((i) => i.id === 'workings')!
    expect(movedBoard.userMoved).toBe(true)
    expect(movedBoard.dx).toBe(40)
    expect(movedBoard.dy).toBe(20)
  })

  it('auto-scales and tiles 2 figure3d stages + 2 boards cleanly without overlap inside 1920x1080 safe bounds', () => {
    const store = new CanvasStore()
    store.applyOp({ op: 'figure3d', id: 'figA', framed: false, code: 'f.box({ w: 1 })' })
    store.applyOp({ op: 'figure3d', id: 'figB', framed: false, code: 'f.sphere({ r: 0.6 })' })
    store.applyOp({ op: 'board', id: 'bA', headline: 'Stage 1', elements: [] })
    store.applyOp({ op: 'board', id: 'bB', headline: 'Stage 2', elements: [] })

    const items = store.getItems()
    expect(items).toHaveLength(4)
    const rects = items.map((it) => {
      const def = it.op.op === 'figure3d' ? [760, 560] : [460, 380]
      return [
        it.op.x ?? 0,
        it.op.y ?? 0,
        Math.round((it.op.w ?? def[0]) * it.scale),
        Math.round((it.op.h ?? def[1]) * it.scale),
      ] as [number, number, number, number]
    })
    for (let i = 0; i < rects.length; i++) {
      const [x, y, w, h] = rects[i]
      expect(x).toBeGreaterThanOrEqual(0)
      expect(y).toBeGreaterThanOrEqual(84)
      expect(x + w).toBeLessThanOrEqual(1920)
      expect(y + h).toBeLessThanOrEqual(960)
      for (let j = i + 1; j < rects.length; j++) {
        const [bx, by, bw, bh] = rects[j]
        const overlaps = x < bx + bw && x + w > bx && y < by + bh && y + h > by
        expect(overlaps).toBe(false)
      }
    }
  })

  it('separates horizontally colliding widened boxes and snaps connecting arrows in normalizeBoardLayout', async () => {
    const { normalizeBoardLayout } = await import('../canvas/ClickyWhiteboardCard')
    const laid = normalizeBoardLayout(
      [
        { kind: 'box', x: 30, y: 80, w: 120, h: 52, label: 'Intake Valve Open' },
        { kind: 'arrow', from: [152, 106], to: [188, 106], tone: 'cobalt' },
        { kind: 'box', x: 160, y: 80, w: 120, h: 52, label: 'Fuel-Air Draw' },
      ],
      460,
      340,
      true,
    )
    const box1 = laid.elements[0]
    const arrow = laid.elements[1]
    const box2 = laid.elements[2]
    expect((box2.x ?? 0) - ((box1.x ?? 0) + (box1.w ?? 0))).toBeGreaterThanOrEqual(36)
    expect(arrow.from?.[0]).toBe((box1.x ?? 0) + (box1.w ?? 0) + 4)
    expect(arrow.to?.[0]).toBe((box2.x ?? 0) - 4)
  })

  it('preserves side-margin board positions across keep_notes_only, removes scroll_cue, and swaps replace_group frames', () => {
    const store = new CanvasStore()
    store.applyOp({ op: 'underline', id: 'u1', x: 580, y: 200, w: 280, h: 12 })
    store.applyOp({ op: 'scroll_cue', id: 'sc1', x: 1320, y: 860, label: 'Scroll to topic 2' })
    store.applyOp({ op: 'board', id: 'b1', x: 32, y: 110, w: 300, h: 290, headline: 'Topic 1' })
    store.applyOp({ op: 'frame', id: 'f1', replace_group: 'nn_stage', x: 640, y: 320, w: 120, h: 260 })
    store.applyOp({ op: 'frame', id: 'f2', replace_group: 'nn_stage', x: 820, y: 320, w: 160, h: 260 })

    // f2 replaced f1 in the same replace_group
    expect(store.getItems().some((i) => i.id === 'f1')).toBe(false)
    expect(store.getItems().some((i) => i.id === 'f2')).toBe(true)

    // keep_notes_only clears underline, scroll_cue, and frame while preserving b1 in the left margin
    store.applyOp({ op: 'keep_notes_only' })
    const remaining = store.getItems()
    expect(remaining.map((i) => i.id)).toEqual(['b1'])
    expect(remaining[0].op.x).toBe(32)

    // Adding a second margin board or 3D figure keeps b1 pinned in the margin (does NOT reflow to center)
    store.applyOp({ op: 'figure3d', id: 'bh1', framed: false, x: 1580, y: 110, w: 310, h: 290, code: 'f.sphere({ r: 0.5 })' })
    const afterAdd = store.getItems()
    const b1 = afterAdd.find((i) => i.id === 'b1')!
    const bh1 = afterAdd.find((i) => i.id === 'bh1')!
    expect(b1.op.x).toBe(32)
    expect(bh1.op.x).toBe(1580)
  })

  it('keeps sidebar-safe leftX in avoidMarginOverlapPlacement when stacking margin boards', async () => {
    const { avoidMarginOverlapPlacement } = await import('../canvas/drawEngine2D')
    const placed = avoidMarginOverlapPlacement(
      [350, 100, 330, 290],
      [[350, 100, 330, 290]],
      { width: 1920, height: 1080 },
    )
    expect(placed[0]).toBeGreaterThanOrEqual(260)
    expect(placed[1]).toBeGreaterThanOrEqual(400)
  })

  it('marks items erasing, excludes them from collision & serialization, and preserves hasScreenSession', () => {
    const store = new CanvasStore()
    store.applyOp({ op: 'underline', id: 'u1', x: 700, y: 200, w: 300, h: 10 })
    store.applyOp({ op: 'board', id: 'b1', x: 1520, y: 96, w: 380, h: 400, headline: 'Topic 1' })

    const fading = store.markAllErasing({ includeFloating: true })
    expect(fading).toEqual(['u1', 'b1'])
    expect(store.serializeStateForModel()).toBe('')

    // New topic board can reuse the prime right-margin slot immediately without colliding with erasing b1
    store.applyOp({ op: 'board', id: 'b2', x: 1520, y: 96, w: 380, h: 400, headline: 'Topic 2' })
    const b2 = store.getItems().find((it) => it.id === 'b2')!
    expect(b2.op.x).toBe(1520)
    expect(b2.op.y).toBe(96)

    store.purgeErasing(new Set(fading))
    expect(store.getItems().map((it) => it.id)).toEqual(['b2'])
  })

  it('releases all queued ops with line <= released line in SpeechPacer and immediately releases late enqueues', async () => {
    const { SpeechPacer } = await import('../canvas/drawEngine2D')
    const pacer = new SpeechPacer()
    const released: string[] = []

    pacer.enqueue({ op: 'board', id: 'b0', line: 0 }, (op) => released.push(String(op.id)))
    pacer.enqueue({ op: 'board', id: 'b1', line: 1 }, (op) => released.push(String(op.id)))
    pacer.enqueue({ op: 'board', id: 'b2', line: 2 }, (op) => released.push(String(op.id)))
    pacer.enqueue({ op: 'board', id: 'b3', line: 3 }, (op) => released.push(String(op.id)))
    expect(released).toEqual([])

    // Jumping straight to line 2 releases 0, 1, and 2 in order without trapping earlier lines
    pacer.releaseLine(2, (op) => released.push(String(op.id)))
    expect(released).toEqual(['b0', 'b1', 'b2'])
    expect(pacer.hasPending()).toBe(true)

    // Enqueueing a late op with line <= maxReleased releases immediately
    pacer.enqueue({ op: 'highlight', id: 'h1', line: 1 }, (op) => released.push(String(op.id)))
    expect(released).toEqual(['b0', 'b1', 'b2', 'h1'])
  })
})
