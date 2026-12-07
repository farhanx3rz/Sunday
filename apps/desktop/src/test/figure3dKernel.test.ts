import { describe, expect, it } from 'vitest'
import { buildKernelGeometry, compileFigure3DProgram } from '../canvas/figure3dKernel'
import { resolvePartMaterialParams } from '../canvas/Stage3DOverlay'

describe('figure3dKernel geometry & sandboxed figure() compiler', () => {
  it('builds valid non-empty geometries for all universal primitives', () => {
    const cases: Array<[string, Record<string, unknown>]> = [
      ['box', { w: 1, h: 0.6, d: 0.8, bevel: 0.05 }],
      ['cyl', { r: 0.4, h: 1.2, bevel: 0.04 }],
      ['cone', { r: 0.5, h: 1.0, bevel: 0.03 }],
      ['tube', { r: 0.8, inner: 0.55, h: 0.4, bevel: 0.03 }],
      ['sphere', { r: 0.6, dome: true }],
      ['torus', { r: 0.9, tube: 0.14 }],
      ['capsule', { r: 0.25, h: 0.8 }],
      ['lathe', { profile: [[0, -0.5], [0.4, -0.5], [0.2, 0.2], [0.5, 0.5], [0, 0.5]] }],
      ['extrude', { shape: [[0, 0], [1, 0], [1, 1], [0, 1]], holes: [[[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]], depth: 0.2 }],
      ['extrude', { d: 'M 0 0 L 40 0 C 50 0 50 40 40 40 A 20 20 0 0 1 0 40 Z', depth: 0.25 }],
      ['pipe', { points: [[0, 0, 0], [0.5, 0.6, 0.2], [1.0, 0.2, -0.3]], r: 0.06 }],
      ['arrow', { points: [[-0.5, 0, 0], [0, 0.4, 0], [0.6, 0.1, 0]], r: 0.04 }],
      ['spring', { r: 0.3, h: 1.0, coils: 5, wire: 0.04 }],
      ['gear', { teeth: 12, r: 0.7, w: 0.2, hole: 0.15 }],
      ['blob', { balls: [[0, 0, 0, 0.4], [0.3, 0.2, 0, 0.3]], sticks: [[[0, 0, 0], [0, -0.5, 0], 0.18, 0.12]], blend: 0.15 }],
      ['poly', { r: 0.5, faces: 12 }],
      ['surface', { grid: [[[0, 0, 0], [1, 0, 0]], [[0, 0.4, 1], [1, 0.4, 1]]] }],
    ]

    for (const [kind, recipe] of cases) {
      const geo = buildKernelGeometry(kind, recipe)
      const pos = geo.attributes.position
      const norm = geo.attributes.normal
      expect(pos.count).toBeGreaterThan(0)
      expect(norm.count).toBe(pos.count)
    }
  })

  it('solidifies thin shells (`thick`) with inner wall and stitched rims', () => {
    const thin = buildKernelGeometry('sphere', { r: 0.6, dome: true, seg: 16 })
    const solid = buildKernelGeometry('sphere', { r: 0.6, dome: true, seg: 16, thick: 0.08 })
    expect(solid.attributes.position.count).toBeGreaterThan(thin.attributes.position.count * 2)
  })

  it('compiles beat, group, from/to, double-turn guard, right-angle scale remap, around, mirror, label, move, view, readout, and tick', () => {
    const prog = compileFigure3DProgram(`
      f.beat(0)
      const shell = f.cyl({ r: 0.8, h: 1.4, axis: 'x', rot: [0, 0, -90], thick: 0.06, cut: true, mat: 'aluminum' })
      const fuselage = f.box({ w: 1, h: 1, d: 1, rot: [90, 0, 0], scale: [1, 0.5, 1] })
      const strut = f.cyl({ from: [0, -0.5, 0], to: [0, 0.5, 0], r: 0.06, around: { count: 4, axis: 'y', radius: 0.4 }, mirror: 'x' })
      const grp = f.group((f) => {
        f.blob({ balls: [[0, 0, 0, 0.3], [0.2, 0.2, 0, 0.25]], mat: 'paint:crimson' })
      }, { at: [0, 0.2, 0] })
      f.label(shell, 'Outer Shell')
      f.beat(1)
      f.move(grp, { to: [0, 0.6, 0], secs: 0.5 })
      f.view({ turn: 25, tilt: 15, zoom: 1.2, spin: 0.3 })
      f.tick((t) => {
        grp.pos = [0, 0.2 + sin(t) * 0.1, 0]
        grp.rot = [0, t * 45, 0]
        grp.glow = 0.75
        grp.color = 'gold'
        f.readout({ Angle: Math.round(t * 45) + '°' })
      })
    `)

    expect(prog.error).toBeUndefined()
    expect(prog.nodes.length).toBeGreaterThanOrEqual(5)
    expect(prog.warnings.some((w) => w.includes('double turn'))).toBe(true)

    const shellNode = prog.nodes[0]
    expect(shellNode.cut).toEqual({ axis: [0, 0, 1], at: 0, cameraFacing: true })

    const fuselageNode = prog.nodes[1]
    expect(fuselageNode.recipe.stretch).toEqual([1, 1, 0.5])

    const strutNode = prog.nodes[2]
    expect(strutNode.placements.length).toBe(8)

    expect(prog.labels.map((l) => l.text)).toEqual(['Outer Shell'])
    expect(prog.moves.length).toBe(1)
    expect(prog.views.length).toBe(1)
    expect(prog.ticks.length).toBe(1)

    prog.ticks[0].fn(1.0, 0.016)
    const grpNode = prog.nodes.find((n) => n.kind === 'group')!
    expect(grpNode.live.pos?.[1]).toBeCloseTo(0.2 + Math.sin(1) * 0.1, 4)
    expect(grpNode.live.rotDeg).toEqual([0, 45, 0])
    expect(grpNode.live.glow).toBe(0.75)
    expect(grpNode.live.color).toBe('gold')
    expect(prog.readoutState.hasEverBeenSet).toBe(true)
    expect(prog.readoutState.values.Angle).toBe('45°')
  })

  it('rejects unsafe sandbox escape attempts cleanly', () => {
    const blocked1 = compileFigure3DProgram(`window.location = 'https://example.com'`)
    expect(blocked1.error).toBeTruthy()
    expect(blocked1.nodes.length).toBe(0)

    const blocked2 = compileFigure3DProgram(`fetch('https://example.com')`)
    expect(blocked2.error).toBeTruthy()

    const blocked3 = compileFigure3DProgram(`({}).constructor['constructor']('return 1')()`)
    expect(blocked3.error).toBeTruthy()
  })

  it('allows comments/labels mentioning window/process/self/document and supports figure()/say()/wedge/unknown shapes', () => {
    const prog = compileFigure3DProgram(`
      // Keep the window process self-contained and document every part
      const f2 = figure()
      say('First beat')
      const base = f2.wedge({ w: 1.2, h: 0.6, d: 0.9, top_w: 0.7, mat: 'steel', label: 'Process Window' })
      const custom = f2.custom_bracket({ pos: { x: 0, y: 0.4, z: 0 }, mat: 'aluminum' })
      f2.label(custom, 'Document Holder')
    `)

    expect(prog.error).toBeUndefined()
    expect(prog.nodes.length).toBe(2)
    expect(prog.nodes[0].kind).toBe('wedge')
    expect(prog.nodes[1].placements[0].pos).toEqual([0, 0.4, 0])
    expect(prog.labels.map((l) => l.text)).toEqual(['Process Window', 'Document Holder'])
  })

  it('supports const shadowing of sandbox globals, group(opts, fn), group handle builders, fenced code, and position/rotation/visible aliases', () => {
    const prog = compileFigure3DProgram([
      '```js',
      'const f = figure()',
      'const PI = Math.PI',
      'const rad = 0.4',
      'const max = 4',
      'const { sin, cos } = Math',
      "const window = f.box({ w: 0.4, h: 0.3, d: 0.05, mat: 'glass' })",
      'const g1 = f.group({ at: [0.5, 0, 0] }, (g) => {',
      '  g.cyl({ r: 0.2, h: 0.5 })',
      '  g.custom_valve({ r: 0.1 })',
      '})',
      'const g2 = f.group({ at: [-0.5, 0, 0] })',
      'g2.cyl({ radiusBottom: 0.2, radiusTop: 0.1, h: 0.5 })',
      'f.tick((t) => {',
      '  g1.position = [0.5, sin(t) * 0.1, 0]',
      '  g1.rotation = [0, t * 30, 0]',
      '  window.visible = cos(t) > -2',
      '})',
      '```',
    ].join('\n'))

    expect(prog.error).toBeUndefined()
    expect(prog.nodes.length).toBe(6)
    const g1Node = prog.nodes.find((n) => n.kind === 'group' && n.placements[0].pos[0] === 0.5)!
    const g1Children = prog.nodes.filter((n) => n.parentId === g1Node.id)
    expect(g1Children.length).toBe(2)
    expect(g1Children.map((c) => c.kind)).toEqual(['cyl', 'custom_valve'])

    const g2Node = prog.nodes.find((n) => n.kind === 'group' && n.placements[0].pos[0] === -0.5)!
    const g2Children = prog.nodes.filter((n) => n.parentId === g2Node.id)
    expect(g2Children.length).toBe(1)

    prog.ticks[0].fn(1.0, 0.016)
    expect(g1Node.live.pos?.[1]).toBeCloseTo(Math.sin(1) * 0.1, 4)
    expect(g1Node.live.rotDeg).toEqual([0, 30, 0])
  })

  it('executes under strict CSP without calling Function or eval, and animates real engine motion specs', () => {
    const origFunction = globalThis.Function
    const blockedFunction = function () {
      throw new Error('CSP unsafe-eval violation: Function() must not be called')
    }
    ;(globalThis as unknown as { Function: unknown }).Function = blockedFunction
    try {
      const prog = compileFigure3DProgram(`
        f.beat(0)
        const block = f.group((f) => {
          f.cutaway_block({ w: 1.2, h: 1.6, d: 1.2, inner: 0.6, mat: "aluminum" })
          f.cyl({ r: 0.31, h: 1.5, pos: [0, 0.8, 0], mat: "steel", cut: true })
        })
        const piston = f.cyl({ r: 0.29, h: 0.4, pos: [0, 0, 0], mat: "steel", motion: "crank_piston", crank_center: [0, -0.8, 0], crank_r: 0.35, rod_len: 0.9 })
        const crank = f.crankshaft({ pos: [0, -0.8, 0], crank_r: 0.35, mat: "steel", motion: "crank_shaft" })
        const rod = f.cyl({ r: 0.06, h: 0.9, pos: [0, -0.35, 0], mat: "titanium", motion: "crank_rod", crank_center: [0, -0.8, 0], crank_r: 0.35, rod_len: 0.9 })
        const valves = f.group((f) => {
          f.cyl({ r: 0.12, h: 0.4, pos: [-0.2, 1.5, 0], mat: "titanium", motion: "valve_intake", crank_center: [0, -0.8, 0], crank_r: 0.35, rod_len: 0.9 })
          f.cyl({ r: 0.12, h: 0.4, pos: [0.2, 1.5, 0], mat: "titanium", motion: "valve_exhaust", crank_center: [0, -0.8, 0], crank_r: 0.35, rod_len: 0.9 })
        })
        const spark = f.sphere({ r: 0.14, pos: [0, 1.2, 0], mat: "glow:amber", motion: "spark_flash" })
        f.tick((t) => {
          const degAngle = Math.round((t * 120) % 360)
          f.readout({ Angle: \`\${degAngle}°\` })
        })
      `)

      expect(prog.error).toBeUndefined()
      expect(prog.nodes.length).toBe(10)
      expect(prog.ticks.length).toBeGreaterThanOrEqual(6)

      for (const tk of prog.ticks) tk.fn(0.7, 0.016)
      const pistonNode = prog.nodes.find((n) => n.kind === 'cyl' && n.recipe.r === 0.29)!
      const crankNode = prog.nodes.find((n) => n.kind === 'crankshaft')!
      expect(pistonNode.live.pos?.[1]).not.toBe(0)
      expect(crankNode.live.rotDeg?.[2]).toBeLessThan(0)
      expect(prog.readoutState.values.Angle).toBe('84°')
    } finally {
      ;(globalThis as unknown as { Function: unknown }).Function = origFunction
    }
  })

  it('supports loops, conditionals, destructuring, spread, surface callbacks, and infinite-loop step guard', () => {
    const prog = compileFigure3DProgram(`
      const pts = []
      for (let i = 0; i < 4; i++) {
        const y = i % 2 === 0 ? 0.1 : -0.1
        pts.push([i * 0.3, y, 0])
      }
      const [first, ...rest] = pts
      f.pipe({ points: [first, ...rest], r: 0.04, mat: 'copper' })
      let sum = 0
      for (const p of pts) {
        if (p[1] > 0) sum += 1
        else sum += 2
      }
      f.surface((u, v) => [u - 0.5, sin(u * PI) * 0.2, v - 0.5], { u: [0, 1], v: [0, 1], segments: 4, rows: 4 })
      f.readout({ Sum: \`\${sum}\` })
    `)

    expect(prog.error).toBeUndefined()
    expect(prog.nodes.length).toBe(2)
    expect(prog.readoutState.values.Sum).toBe('6')

    const loopGuard = compileFigure3DProgram(`while (true) {}`)
    expect(loopGuard.error).toContain('step limit')
  })

  it('builds hollow tube geometry for thick cylinders with crisp split normals, ignores redundant cut on cutaway_block, and supports array scale in tick', () => {
    const thickCylGeo = buildKernelGeometry('cyl', { r: 0.9, h: 1.8, thick: 0.1 })
    const pos = thickCylGeo.attributes.position
    const norm = thickCylGeo.attributes.normal
    expect(pos.count).toBeGreaterThan(0)
    expect(norm.count).toBe(pos.count)

    let hasFlatRimNormal = false
    let hasRadialWallNormal = false
    for (let i = 0; i < norm.count; i++) {
      const ny = Math.abs(norm.getY(i))
      if (ny > 0.99) hasFlatRimNormal = true
      if (ny < 0.05) hasRadialWallNormal = true
    }
    expect(hasFlatRimNormal).toBe(true)
    expect(hasRadialWallNormal).toBe(true)

    const prog = compileFigure3DProgram(`
      const blk = f.cutaway_block({ w: 1.2, h: 1.4, d: 1.1, inner: 0.55, cut: 'front', mat: 'aluminum' })
      const core = f.disc({ r: 0.5, h: 0.1, mat: 'glow:sky' })
      f.tick((t) => {
        core.scale = [1.2, 0.8, 1.0]
      })
    `)
    expect(prog.error).toBeUndefined()
    expect(prog.nodes[0].cut).toBeNull()
    prog.ticks[0].fn(0.5, 0.016)
    expect(prog.nodes[1].live.scale).toEqual([1.2, 0.8, 1.0])
  })

  it('compiles single-line semicolon-free JS and keeps crank_rod axis upright', () => {
    const prog = compileFigure3DProgram(
      "f.beat(0) const a = f.cyl({ r: 0.5, h: 1 }) f.torus({ r: 0.5, tube: 0.05 }) const rod = f.cyl({ from: [0, -0.2, 0], to: [0.1, 0.7, 0], motion: 'crank_rod', rod_len: 0.9, r: 0.06 })",
    )
    expect(prog.error).toBeUndefined()
    expect(prog.nodes.length).toBe(3)
    expect(prog.nodes[2].recipe.axis).toBe('y')
    expect(prog.nodes[2].recipe.h).toBe(0.9)
  })

  it('respects thick on f.tube, aligns around tangent/radial, and resolves dark metal & bare tone PBR presets', () => {
    const tubeGeo = buildKernelGeometry('tube', { r: 1.25, h: 0.22, thick: 0.12, axis: 'z' })
    const pos = tubeGeo.attributes.position
    let minR = Infinity
    let maxR = 0
    for (let i = 0; i < pos.count; i++) {
      const rr = Math.hypot(pos.getX(i), pos.getY(i))
      if (rr < minR) minR = rr
      if (rr > maxR) maxR = rr
    }
    expect(minR).toBeCloseTo(1.13, 2)
    expect(maxR).toBeCloseTo(1.25, 2)

    const prog = compileFigure3DProgram(`
      const coils = f.torus({ r: 0.16, tube: 0.03, axis: 'y', pos: [0, 0.78, 0], around: { count: 10, axis: 'z', align: 'tangent' } });
      const spokes = f.cyl({ r: 0.03, h: 0.4, pos: [0, 0.78, 0], around: { count: 6, axis: 'z', align: 'radial' } });
    `)
    expect(prog.error).toBeUndefined()
    expect(prog.nodes[0].placements).toHaveLength(10)
    expect(prog.nodes[0].recipe.axis).toEqual([-1, 0, 0])
    expect(prog.nodes[1].placements).toHaveLength(6)
    expect(prog.nodes[1].recipe.axis).toEqual([0, 1, 0])

    const gunmetal = resolvePartMaterialParams({ kind: 'tube', mat: 'gunmetal' }, false)
    expect(gunmetal.color.toUpperCase()).toBe('#2A303A')
    expect(gunmetal.metalness).toBeGreaterThanOrEqual(0.7)

    const crimson = resolvePartMaterialParams({ kind: 'box', mat: 'crimson' }, false)
    expect(crimson.color.toUpperCase()).toBe('#A81C1C')

    const clampedProg = compileFigure3DProgram(`
      const giantCoils = f.torus({ r: 0.66, tube: 0.028, axis: 'z', around: { count: 12, axis: 'z', radius: 0.66, align: 'tangent' } });
    `)
    expect(clampedProg.error).toBeUndefined()
    expect(Number(clampedProg.nodes[0].recipe.r)).toBeLessThan(0.25)
    expect(clampedProg.warnings.some((w) => w.includes('tangent wrap radius clamped'))).toBe(true)

    const mobiusGeo = buildKernelGeometry('mobius', { r: 0.7, w: 0.25, twists: 1 })
    expect(mobiusGeo.attributes.position.count).toBeGreaterThan(200)
    const shellGeo = buildKernelGeometry('shell', { r: 0.8, thick: 0.06 })
    expect(shellGeo.attributes.position.count).toBeGreaterThan(200)

    const helpersProg = compileFigure3DProgram(`
      const cGrp = f.copies({ count: 3, step: [1, 0, 0] }, () => { f.cyl({ r: 0.1, h: 0.4 }); });
      const aGrp = f.around({ count: 4, axis: 'z', radius: 0.5 }, () => { f.box({ w: 0.1, h: 0.1, d: 0.1 }); });
      const mGrp = f.mirror('x', () => { f.box({ name: 'wing', pos: [0.5, 0, 0] }); });
      const p = f.box({ name: 'rotor', w: 0.2, h: 0.2, d: 0.2, show: 0.35, glow: 'amber' });
      const hidden = f.cyl({ r: 0.1, h: 0.2, show: false });
      p.rot[2] = 45;
      f.label('rotor', 'Main Rotor');
      const nope = f.find('nonexistent_part');
      const found = f.find('rotor');
      const reTest = /abc/.test('zabc');
    `)
    expect(helpersProg.error).toBeUndefined()
    const groupNodes = helpersProg.nodes.filter((n) => n.kind === 'group')
    expect(groupNodes).toHaveLength(3)
    expect(groupNodes[0].placements).toHaveLength(3)
    expect(groupNodes[1].placements).toHaveLength(4)
    expect(groupNodes[2].placements).toHaveLength(2)
    const rotorNode = helpersProg.nodes.find((n) => n.name === 'rotor')!
    expect(rotorNode.opacity).toBeCloseTo(0.35, 2)
    expect(rotorNode.glow).toBe(true)
    expect(rotorNode.emissive).toBe('amber')
    expect(rotorNode.placements[0].rotDeg[2]).toBe(45)
    expect(helpersProg.nodes.find((n) => n.kind === 'cyl' && n.live.show === false)).toBeTruthy()
    expect(helpersProg.labels.find((l) => l.text === 'Main Rotor')?.targetId).toBe(rotorNode.id)
    expect(helpersProg.nodes.some((n) => n.kind === 'find')).toBe(false)

    const concrete = resolvePartMaterialParams({ kind: 'box', mat: 'concrete' }, false)
    expect(concrete.color.toUpperCase()).toBe('#8D939B')
    const glowTranslucent = resolvePartMaterialParams({ kind: 'sphere', mat: 'glow:sky', opacity: 0.35 }, false)
    expect(glowTranslucent.opacity).toBeCloseTo(0.35, 2)
    expect(glowTranslucent.isGlass).toBe(false)
  })
})
