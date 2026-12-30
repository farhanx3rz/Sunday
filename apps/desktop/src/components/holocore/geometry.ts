/**
 * Procedural geometry for Sunday's holographic core.
 *
 * All structure is generated deterministically from a seed so the core looks
 * identical on every launch. Density is driven by a clustered field on the
 * sphere so circuitry gathers into dense districts separated by quiet voids —
 * never a uniform particle shell.
 */

export type V3 = [number, number, number]

export function mulberry32(seed: number) {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const UP: V3 = [0, 1, 0]

export const v3 = {
  add: (a: V3, b: V3): V3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]],
  scale: (a: V3, s: number): V3 => [a[0] * s, a[1] * s, a[2] * s],
  dot: (a: V3, b: V3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  cross: (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
  len: (a: V3) => Math.hypot(a[0], a[1], a[2]),
  norm: (a: V3): V3 => {
    const l = Math.hypot(a[0], a[1], a[2]) || 1
    return [a[0] / l, a[1] / l, a[2] / l]
  },
  rotate: (p: V3, k: V3, ang: number): V3 => {
    const c = Math.cos(ang)
    const s = Math.sin(ang)
    const kx = v3.cross(k, p)
    const d = v3.dot(k, p) * (1 - c)
    return [p[0] * c + kx[0] * s + k[0] * d, p[1] * c + kx[1] * s + k[1] * d, p[2] * c + kx[2] * s + k[2] * d]
  },
}

export function randomUnit(rand: () => number): V3 {
  const u = rand() * 2 - 1
  const t = rand() * Math.PI * 2
  const s = Math.sqrt(1 - u * u)
  return [s * Math.cos(t), u, s * Math.sin(t)]
}

/** Clustered density on the unit sphere (0..1). */
export function makeDensityField(rand: () => number) {
  const blobs: Array<{ c: V3; w: number; k: number }> = []
  for (let i = 0; i < 30; i++) {
    blobs.push({ c: randomUnit(rand), w: 0.35 + rand() * 0.75, k: 3 + rand() * 9 })
  }
  // Quiet bands keep the structure from reading as a uniform shell.
  const voids: Array<{ c: V3; k: number }> = []
  for (let i = 0; i < 7; i++) voids.push({ c: randomUnit(rand), k: 10 + rand() * 14 })
  return (d: V3) => {
    let v = 0.08
    for (const b of blobs) v += b.w * Math.exp(-(1 - v3.dot(d, b.c)) * b.k)
    for (const q of voids) v *= 1 - 0.8 * Math.exp(-(1 - v3.dot(d, q.c)) * q.k)
    return Math.min(1, v)
  }
}

export interface LineBuf {
  pos: number[]
  bright: number[]
  seed: number[]
}
export interface NodeBuf {
  pos: number[]
  size: number[]
  bright: number[]
  seed: number[]
}
export interface PulseBuf {
  p0: number[]
  axis: number[]
  params: number[] // span, type, speed, phase
}
export interface BlockSpec {
  pos: V3
  x: V3
  y: V3
  z: V3
  data: [number, number, number, number]
}

export const newLines = (): LineBuf => ({ pos: [], bright: [], seed: [] })
export const newNodes = (): NodeBuf => ({ pos: [], size: [], bright: [], seed: [] })
export const newPulses = (): PulseBuf => ({ p0: [], axis: [], params: [] })

function pushSeg(buf: LineBuf, a: V3, b: V3, ba: number, bb: number, seed: number) {
  buf.pos.push(a[0], a[1], a[2], b[0], b[1], b[2])
  buf.bright.push(ba, bb)
  buf.seed.push(seed, seed)
}
function pushNode(buf: NodeBuf, p: V3, size: number, bright: number, seed: number) {
  buf.pos.push(p[0], p[1], p[2])
  buf.size.push(size)
  buf.bright.push(bright)
  buf.seed.push(seed)
}
function pushArcPulse(buf: PulseBuf, p0: V3, axis: V3, span: number, speed: number, phase: number) {
  buf.p0.push(p0[0], p0[1], p0[2])
  buf.axis.push(axis[0], axis[1], axis[2])
  buf.params.push(span, 0, speed, phase)
}
function pushLinePulse(buf: PulseBuf, a: V3, b: V3, speed: number, phase: number) {
  buf.p0.push(a[0], a[1], a[2])
  buf.axis.push(b[0], b[1], b[2])
  buf.params.push(0, 1, speed, phase)
}

function sampleDir(rand: () => number, density: (d: V3) => number, latLimit = 1.3): V3 {
  let d: V3 = [0, 0, 1]
  for (let i = 0; i < 40; i++) {
    d = randomUnit(rand)
    if (Math.abs(Math.asin(d[1])) > latLimit) continue
    if (rand() < density(d)) return d
  }
  return d
}

function stepAxis(p: V3, type: 'lon' | 'lat'): V3 {
  return type === 'lon' ? UP : v3.norm(v3.cross(p, UP))
}

export interface CircuitShell {
  r: number
  traces: number
  blocks: number
  bright: number
}

export interface CircuitResult {
  lines: LineBuf
  pads: NodeBuf
  pulses: PulseBuf
  blocks: BlockSpec[]
}

/** Orthogonal PCB-style traces, buses, pads and blocks across nested shells. */
export function buildCircuits(
  rand: () => number,
  density: (d: V3) => number,
  shells: CircuitShell[],
  scale: number,
): CircuitResult {
  const lines = newLines()
  const pads = newNodes()
  const pulses = newPulses()
  const blocks: BlockSpec[] = []

  for (const shell of shells) {
    const r = shell.r
    const nTraces = Math.round(shell.traces * scale)
    for (let i = 0; i < nTraces; i++) {
      const d0 = sampleDir(rand, density)
      const dens = density(d0)
      const steps = 2 + Math.floor(rand() * 4)
      const plan: Array<{ type: 'lon' | 'lat'; ang: number }> = []
      let type: 'lon' | 'lat' = rand() < 0.58 ? 'lon' : 'lat'
      for (let s = 0; s < steps; s++) {
        const ang = (0.02 + Math.pow(rand(), 1.7) * 0.24) * (rand() < 0.5 ? -1 : 1)
        plan.push({ type, ang })
        if (rand() < 0.82) type = type === 'lon' ? 'lat' : 'lon'
      }
      const bus = rand() < 0.3 ? 2 + Math.floor(rand() * 5) : 1
      const spacing = 0.011 + rand() * 0.006
      const perp: 'lon' | 'lat' = plan[0].type === 'lon' ? 'lat' : 'lon'
      const baseB = (0.14 + 0.86 * Math.pow(rand(), 1.8)) * (0.35 + 0.85 * dens) * shell.bright
      const seed = rand()
      for (let b = 0; b < bus; b++) {
        let p = v3.rotate(d0, stepAxis(d0, perp), (b - (bus - 1) / 2) * spacing)
        const lb = baseB * (0.75 + rand() * 0.4)
        if (rand() < 0.6) pushNode(pads, v3.scale(p, r), 1.6 + rand() * 1.6, lb * 1.4, rand())
        for (const st of plan) {
          const k = stepAxis(p, st.type)
          const n = Math.max(2, Math.ceil(Math.abs(st.ang) / 0.016))
          let prev = v3.scale(p, r)
          for (let j = 1; j <= n; j++) {
            const q = v3.scale(v3.rotate(p, k, (st.ang * j) / n), r)
            pushSeg(lines, prev, q, lb, lb, seed)
            prev = q
          }
          if (rand() < Math.min(0.55, Math.abs(st.ang) * 3.2) * (0.5 + dens)) {
            const len = Math.abs(st.ang) * r
            pushArcPulse(pulses, v3.scale(p, r), k, st.ang, Math.min(1.4, 0.16 / Math.max(0.02, len)), rand())
          }
          p = v3.rotate(p, k, st.ang)
          if (rand() < 0.12) pushNode(pads, v3.scale(p, r), 1.2 + rand(), lb, rand())
        }
        pushNode(pads, v3.scale(p, r), 1.8 + rand() * 2.2, lb * 1.6, rand())
      }
    }

    // Long latitude/meridian slices: the horizontal banding of the reference.
    const nSlices = Math.round(shell.traces * 0.08 * scale)
    for (let i = 0; i < nSlices; i++) {
      const d0 = sampleDir(rand, density, 1.15)
      const type: 'lon' | 'lat' = rand() < 0.78 ? 'lon' : 'lat'
      const ang = (0.25 + rand() * 1.1) * (rand() < 0.5 ? -1 : 1)
      const k = stepAxis(d0, type)
      const n = Math.ceil(Math.abs(ang) / 0.014)
      const b = (0.12 + 0.4 * Math.pow(rand(), 2)) * shell.bright
      const seed = rand()
      let prev = v3.scale(d0, r)
      for (let j = 1; j <= n; j++) {
        const q = v3.scale(v3.rotate(d0, k, (ang * j) / n), r)
        pushSeg(lines, prev, q, b, b, seed)
        prev = q
      }
      if (rand() < 0.45) pushArcPulse(pulses, v3.scale(d0, r), k, ang, 0.18 / (Math.abs(ang) * r), rand())
    }

    // Blocks, bars, chips.
    const nBlocks = Math.round(shell.blocks * scale)
    for (let i = 0; i < nBlocks; i++) {
      const d = sampleDir(rand, density, 1.32)
      const dens = density(d)
      const e = v3.norm(v3.cross(UP, d))
      const n = v3.cross(d, e)
      const kr = rand()
      let kind: number
      let w: number
      let h: number
      if (kr < 0.3) {
        kind = 0.1
        w = 0.02 + Math.pow(rand(), 1.5) * 0.09
        h = 0.0035 + rand() * 0.006
      } else if (kr < 0.62) {
        kind = 0.4
        w = 0.025 + Math.pow(rand(), 1.6) * 0.07
        h = w * (0.35 + rand() * 0.6)
      } else if (kr < 0.82) {
        kind = 0.7
        w = 0.03 + Math.pow(rand(), 1.4) * 0.07
        h = w * (0.3 + rand() * 0.5)
      } else {
        kind = 0.9
        w = 0.02 + Math.pow(rand(), 2) * 0.06
        h = w * (0.4 + rand() * 0.8)
      }
      // occasional vertical orientation
      const vertical = rand() < 0.22
      const ax = vertical ? n : e
      const ay = vertical ? v3.scale(e, -1) : n
      const sz = r / 0.95
      blocks.push({
        pos: v3.scale(d, r * 1.002),
        x: v3.scale(ax, w * sz),
        y: v3.scale(ay, h * sz),
        z: d,
        data: [
          (0.18 + 0.82 * Math.pow(rand(), 1.5)) * (0.35 + 0.85 * dens) * shell.bright,
          rand(),
          kind,
          0.35 + rand() * 0.65,
        ],
      })
    }
  }
  return { lines, pads, pulses, blocks }
}

/** Scattered illuminated nodes across the shells. */
export function buildShellNodes(rand: () => number, density: (d: V3) => number, radii: number[], count: number) {
  const nodes = newNodes()
  for (let i = 0; i < count; i++) {
    const d = sampleDir(rand, density, 1.45)
    const r = radii[Math.floor(rand() * radii.length)] * (1 + (rand() - 0.5) * 0.01)
    const big = rand() < 0.06
    pushNode(nodes, v3.scale(d, r), big ? 3 + rand() * 2.5 : 0.9 + rand() * 1.5, (0.2 + Math.pow(rand(), 2) * 0.9) * (big ? 1.6 : 1), rand())
  }
  return nodes
}

/** Inner machinery: radial spokes, inter-shell vias, arterial filaments and their pulses. */
export function buildInner(rand: () => number, density: (d: V3) => number, shellRadii: number[], scale: number) {
  const lines = newLines()
  const nodes = newNodes()
  const pulses = newPulses()
  const nSpokes = Math.round(92 * scale)
  for (let i = 0; i < nSpokes; i++) {
    const d = sampleDir(rand, density, 1.5)
    const r0 = 0.12 + rand() * 0.04
    const r1 = 0.4 + rand() * 0.34
    const b = 0.14 + Math.pow(rand(), 2) * 0.48
    pushSeg(lines, v3.scale(d, r0), v3.scale(d, r1), b * 1.45, b * 0.28, rand())
    if (rand() < 0.72) pushLinePulse(pulses, v3.scale(d, r0), v3.scale(d, r1), 0.38 + rand() * 0.52, rand())
    if (rand() < 0.45) pushNode(nodes, v3.scale(d, r1), 1.4 + rand() * 1.6, b * 1.55, rand())
  }
  const nVias = Math.round(215 * scale)
  for (let i = 0; i < nVias; i++) {
    const d = sampleDir(rand, density, 1.35)
    const s = Math.floor(rand() * (shellRadii.length - 1))
    const a = v3.scale(d, shellRadii[s])
    const c = v3.scale(d, shellRadii[s + 1])
    const b = 0.14 + Math.pow(rand(), 2) * 0.52
    pushSeg(lines, a, c, b, b, rand())
    pushNode(nodes, a, 1.2 + rand(), b * 1.4, rand())
    pushNode(nodes, c, 1.2 + rand(), b * 1.4, rand())
    if (rand() < 0.45) {
      const fwd = rand() < 0.5
      pushLinePulse(pulses, fwd ? a : c, fwd ? c : a, 0.6 + rand() * 0.6, rand())
    }
  }
  // Curved arterial conduits linking deep nucleus shells to outer circuit districts
  const nArteries = Math.round(28 * scale)
  for (let i = 0; i < nArteries; i++) {
    const d0 = sampleDir(rand, density, 1.38)
    const axis = v3.norm(v3.cross(d0, randomUnit(rand)))
    const sweep = (0.18 + rand() * 0.42) * (rand() < 0.5 ? 1 : -1)
    const rStart = 0.18 + rand() * 0.08
    const rEnd = shellRadii[shellRadii.length - 1]
    const steps = 10
    const b = 0.22 + Math.pow(rand(), 1.6) * 0.46
    const seed = rand()
    let prev = v3.scale(d0, rStart)
    for (let s = 1; s <= steps; s++) {
      const u = s / steps
      const ease = u * u * (3 - 2 * u)
      const dir = v3.rotate(d0, axis, sweep * ease)
      const rr = rStart + (rEnd - rStart) * u
      const cur = v3.scale(dir, rr)
      const segB = b * (1.15 - 0.45 * u)
      pushSeg(lines, prev, cur, segB, segB * 0.9, seed)
      prev = cur
    }
    pushNode(nodes, prev, 1.8 + rand() * 1.4, b * 1.5, rand())
    pushLinePulse(pulses, v3.scale(d0, rStart), prev, 0.42 + rand() * 0.48, rand())
  }
  return { lines, nodes, pulses }
}

/** A toothed mechanical ring in the local XY plane. */
export function buildGear(radius: number, teeth: number, depth: number, bright: number) {
  const lines = newLines()
  const step = (Math.PI * 2) / teeth
  for (let i = 0; i < teeth; i++) {
    const a0 = i * step
    const a1 = a0 + step * 0.45
    const a2 = a0 + step
    const p = (a: number, r: number): V3 => [Math.cos(a) * r, Math.sin(a) * r, 0]
    pushSeg(lines, p(a0, radius), p(a0, radius + depth), bright, bright, 0.3)
    pushSeg(lines, p(a0, radius + depth), p(a1, radius + depth), bright, bright, 0.3)
    pushSeg(lines, p(a1, radius + depth), p(a1, radius), bright, bright, 0.3)
    pushSeg(lines, p(a1, radius), p(a2, radius), bright * 0.7, bright * 0.7, 0.3)
  }
  return lines
}

/** Tick marks around a ring in the local XY plane. */
export function buildTicks(radius: number, count: number, len: number, majorEvery: number, bright: number, from = 0, span = Math.PI * 2) {
  const lines = newLines()
  for (let i = 0; i <= count; i++) {
    const a = from + (span * i) / count
    const major = i % majorEvery === 0
    const l = major ? len * 2.2 : len
    const c = Math.cos(a)
    const s = Math.sin(a)
    pushSeg(lines, [c * radius, s * radius, 0], [c * (radius + l), s * (radius + l), 0], bright * (major ? 1.4 : 0.8), bright * 0.3, 0.5)
  }
  return lines
}

/** Light streaks leaving the sphere, with a node at some tips. */
export function buildStreaks(rand: () => number, count: number) {
  const lines = newLines()
  const nodes = newNodes()
  for (let i = 0; i < count; i++) {
    let d: V3
    if (rand() < 0.55) {
      const a = rand() * Math.PI * 2
      const y = (rand() - 0.5) * 0.5
      d = v3.norm([Math.cos(a), y, Math.sin(a)])
    } else {
      d = randomUnit(rand)
      if (d[1] < 0) d[1] *= -0.6
      if (rand() < 0.5 && d[0] < 0) d[0] *= -1
    }
    const r0 = 0.98 + rand() * 0.04
    const r1 = 1.12 + Math.pow(rand(), 1.6) * 0.95
    const b = 0.18 + Math.pow(rand(), 2) * 0.6
    pushSeg(lines, v3.scale(d, r0), v3.scale(d, r1), b, 0, rand())
    if (rand() < 0.35) pushNode(nodes, v3.scale(d, r1 * 0.97), 1.8 + rand() * 2, b * 1.8, rand())
  }
  return { lines, nodes }
}

/** Floating nodes in the outer orbital zone. */
export function buildOuterNodes(rand: () => number, count: number) {
  const nodes = newNodes()
  for (let i = 0; i < count; i++) {
    const a = rand() * Math.PI * 2
    const r = 1.04 + Math.pow(rand(), 1.4) * 0.6
    const tilt = (rand() - 0.5) * 0.9
    const p: V3 = [Math.cos(a) * r, Math.sin(a) * r * 0.98 + tilt * 0.2, (rand() - 0.5) * 0.5]
    pushNode(nodes, p, 1 + rand() * 2.4, 0.15 + Math.pow(rand(), 2.5) * 1.1, rand())
  }
  return nodes
}

export interface GlassSpec {
  pos: V3
  x: V3
  y: V3
  data: [number, number, number, number]
}

/** Translucent holographic fragments: tangent plates and protruding fins. */
export function buildGlass(rand: () => number, density: (d: V3) => number, scale: number): GlassSpec[] {
  const out: GlassSpec[] = []
  const nPlates = Math.round(22 * scale)
  for (let i = 0; i < nPlates; i++) {
    let d = sampleDir(rand, density, 1.2)
    if (d[1] < -0.3 && rand() < 0.6) d = [d[0], -d[1], d[2]]
    const e = v3.norm(v3.cross(UP, d))
    const n = v3.cross(d, e)
    const tilt = (rand() - 0.5) * 0.25
    const ex = v3.rotate(e, d, tilt)
    const ny = v3.rotate(n, d, tilt)
    const w = 0.08 + Math.pow(rand(), 1.4) * 0.22
    const h = 0.05 + Math.pow(rand(), 1.4) * 0.16
    const r = 0.9 + rand() * 0.24
    out.push({
      pos: v3.scale(d, r),
      x: v3.scale(ex, w),
      y: v3.scale(ny, h),
      data: [0.45 + rand() * 0.55, rand(), rand() < 0.55 ? 1 : 0, rand() < 0.3 ? 1 : 0],
    })
  }
  const nFins = Math.round(9 * scale)
  for (let i = 0; i < nFins; i++) {
    const lat = 0.55 + rand() * 0.7
    const lon = -0.3 + rand() * 1.7 + (rand() < 0.3 ? Math.PI : 0)
    const d: V3 = [Math.cos(lat) * Math.sin(lon), Math.sin(lat), Math.cos(lat) * Math.cos(lon)]
    const e = v3.norm(v3.cross(UP, d))
    const h = 0.14 + rand() * 0.24
    const w = 0.1 + rand() * 0.2
    out.push({
      pos: v3.scale(d, 0.98 + h * 0.5),
      x: v3.scale(e, w),
      y: v3.scale(d, h),
      data: [0.55 + rand() * 0.45, rand(), 1, 0],
    })
  }
  return out
}

export function buildDust(rand: () => number, count: number, box: V3) {
  const pos: number[] = []
  const seed: number[] = []
  const size: number[] = []
  for (let i = 0; i < count; i++) {
    pos.push((rand() * 2 - 1) * box[0], (rand() * 2 - 1) * box[1], (rand() * 2 - 1) * box[2])
    seed.push(rand())
    size.push(0.12 + Math.pow(rand(), 3.2) * 1.1)
  }
  return { pos, seed, size }
}
