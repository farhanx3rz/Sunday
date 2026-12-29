/**
 * NeuralCoreFallback - Canvas 2D rendition of Sunday's holographic core.
 *
 * Used only when WebGL2 is unavailable (older GPUs, lost contexts, test
 * environments). The primary renderer is the Three.js scene in NeuralCore.tsx.
 */
import { useEffect, useMemo, useRef, useState } from 'react'

import { HoloCoreController, type HoloActivityEvent, type IntelligenceMode } from './holocore/HoloCoreController'

type CoreState =
  | 'idle'
  | 'activating'
  | 'thinking'
  | 'retrieving'
  | 'executing'
  | 'responding'
  | 'completed'
  | 'error'
  | 'offline'
  | 'standby'
  | 'connecting'
  | 'connected'
  | 'failed'

interface CoreAnchor {
  key: string
  label: string
}

export interface NeuralCoreFallbackProps {
  state: CoreState
  intelligenceMode?: IntelligenceMode
  abliterated?: boolean
  eventSignal?: HoloActivityEvent | null
  variant?: 'hero' | 'ambient' | 'compact'
  anchors?: CoreAnchor[]
  highlight?: string | null
  onAnchorClick?: (key: string) => void
  onAnchorHover?: (key: string | null) => void
  paused?: boolean
  zoom?: number
  resetSignal?: number
  className?: string
  ariaLabel?: string
}

type V3 = [number, number, number]

interface Tract {
  start: number
  len: number
  kind: 'circuit' | 'ribbon' | 'radial' | 'lattice'
}

interface Fiber {
  a: V3
  c: V3
  b: V3
  kind: 'conduit' | 'arc'
}

interface OrbitalRing {
  radius: number
  tiltX: number
  tiltZ: number
  omega: number
  phase: number
  layer: 'gimbal' | 'inner' | 'shell' | 'outer'
  lineWidth: number
  alpha: number
  arcCount: number
  arcSpan: number
  ticks: number
  nodeIndices: number[]
}

interface HoloShard {
  corners: [V3, V3, V3, V3]
  center: V3
  normal: V3
  driftOmega: number
  driftPhase: number
  radialAmp: number
  kind: 'fin' | 'plate'
  bars: number
  anchorIdx: number
  anchorW: number
}

interface Geometry {
  pos: Float32Array
  nrm: Float32Array
  coreProx: Float32Array
  anchorIdx: Int8Array
  anchorW: Float32Array
  tracts: Tract[]
  nodes: Int32Array
  nodeSize: Float32Array
  nodePhase: Float32Array
  fibers: Fiber[]
  rings: OrbitalRing[]
  shards: HoloShard[]
  pedestalDots: Float32Array
  dust: Float32Array
  motes: Float32Array
  anchors: V3[]
  count: number
}

interface Pulse {
  kind: 'tract' | 'fiber' | 'ring'
  idx: number
  t: number
  speed: number
  dir: 1 | -1
}

const CORE: V3 = [0, 0.02, 0]
const PEDESTAL_Y = -1.07

const ANCHOR_SEEDS: V3[] = [
  [-0.56, 0.54, 0.48], // upper-left front sector
  [0.56, 0.54, 0.48], // upper-right front sector
  [-0.64, 0.46, -0.44], // upper-left back sector
  [0.64, 0.46, -0.44], // upper-right back sector
  [-0.86, -0.22, 0.28], // lower-left lateral sector
  [0.86, -0.22, 0.28], // lower-right lateral sector
]

function mulberry32(seed: number) {
  return function () {
    let t = (seed += 0x6d2b79f5)
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

function sph(r: number, theta: number, phi: number): V3 {
  const cp = Math.cos(phi)
  return [r * cp * Math.cos(theta), r * Math.sin(phi), r * cp * Math.sin(theta)]
}

function norm3(v: V3): V3 {
  const m = Math.hypot(v[0], v[1], v[2]) || 1
  return [v[0] / m, v[1] / m, v[2] / m]
}

function cross3(a: V3, b: V3): V3 {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ]
}

function rotateAxis(v: V3, tiltX: number, tiltZ: number): V3 {
  const cx = Math.cos(tiltX)
  const sx = Math.sin(tiltX)
  const cz = Math.cos(tiltZ)
  const sz = Math.sin(tiltZ)
  // Rotate around X, then Z
  const y1 = v[1] * cx - v[2] * sx
  const z1 = v[1] * sx + v[2] * cx
  const x2 = v[0] * cz - y1 * sz
  const y2 = v[0] * sz + y1 * cz
  return [x2, y2, z1]
}

function buildGeometry(density: number, seed = 2077): Geometry {
  const rand = mulberry32(seed)
  const pos: number[] = []
  const nrm: number[] = []
  const tracts: Tract[] = []
  const nodes: number[] = []
  const nodeSize: number[] = []
  const nodePhase: number[] = []

  const push = (p: V3, n?: V3) => {
    const nn = n ?? norm3(p)
    pos.push(p[0], p[1], p[2])
    nrm.push(nn[0], nn[1], nn[2])
    return pos.length / 3 - 1
  }

  const addNode = (idx: number, sz: number) => {
    nodes.push(idx)
    nodeSize.push(sz)
    nodePhase.push(rand() * Math.PI * 2)
  }

  // 1. Stepped orthogonal spherical PCB circuitry across inner (0.72) & outer (0.94) shells.
  const pcbCount = Math.round(118 * density)
  for (let k = 0; k < pcbCount; k++) {
    const shellR = k % 3 === 0 ? 0.72 : 0.94 + (rand() - 0.5) * 0.03
    let th = rand() * Math.PI * 2
    let ph = (rand() - 0.5) * Math.PI * 0.84
    const segs = 4 + Math.floor(rand() * 5)
    const start = pos.length / 3
    let len = 0

    for (let s = 0; s < segs; s++) {
      const horiz = s % 2 === 0
      const delta = (rand() > 0.5 ? 1 : -1) * (horiz ? 0.14 + rand() * 0.34 : 0.08 + rand() * 0.2)
      const subSteps = 6
      for (let i = s === 0 ? 0 : 1; i <= subSteps; i++) {
        const frac = i / subSteps
        const cth = horiz ? th + delta * frac : th
        const cph = horiz ? ph : Math.max(-1.35, Math.min(1.35, ph + delta * frac))
        const p = sph(shellR, cth, cph)
        const idx = push(p)
        len++
        // Illuminate crisp PCB elbows & midpoint pads
        if ((i === subSteps || i === 0) && rand() < 0.92) {
          addNode(idx, i === subSteps && s === segs - 1 ? 1.55 + rand() * 0.8 : 0.85 + rand() * 0.55)
        } else if (rand() < 0.26) {
          addNode(idx, 0.55 + rand() * 0.45)
        }
      }
      if (horiz) th += delta
      else ph = Math.max(-1.35, Math.min(1.35, ph + delta))

      // Occasional crisp L-stub branch
      if (rand() < 0.38) {
        const bStart = pos.length / 3
        const p0 = sph(shellR, th, ph)
        const bTh = th + (rand() > 0.5 ? 1 : -1) * (0.06 + rand() * 0.12)
        const bPh = Math.max(-1.35, Math.min(1.35, ph + (rand() - 0.5) * 0.06))
        const p1 = sph(shellR + (rand() - 0.5) * 0.03, bTh, bPh)
        const i0 = push(p0)
        const i1 = push(p1)
        tracts.push({ start: bStart, len: 2, kind: 'circuit' })
        addNode(i0, 0.6)
        addNode(i1, 1.35 + rand() * 0.7)
      }
    }
    tracts.push({ start, len, kind: 'circuit' })
  }

  // 2. Meridian ladder clusters (paired meridians linked by horizontal circuit rungs).
  const clusterCount = Math.round(14 * Math.max(0.7, density))
  for (let c = 0; c < clusterCount; c++) {
    const thBase = (c / clusterCount) * Math.PI * 2 + (rand() - 0.5) * 0.16
    const width = 0.075 + rand() * 0.055
    const rShell = c % 2 === 0 ? 0.96 : 0.79
    const phMin = -1.05 + rand() * 0.35
    const phMax = 0.55 + rand() * 0.55
    const rungCount = 8 + Math.floor(rand() * 8)

    // Left & right meridian rails
    for (const side of [-width * 0.5, width * 0.5]) {
      const start = pos.length / 3
      const railSteps = 14
      for (let i = 0; i <= railSteps; i++) {
        const ph = phMin + ((phMax - phMin) * i) / railSteps
        const idx = push(sph(rShell, thBase + side, ph))
        if (i % 3 === 0) addNode(idx, 0.75 + rand() * 0.45)
      }
      tracts.push({ start, len: railSteps + 1, kind: 'lattice' })
    }

    // Horizontal ladder rungs
    for (let r = 0; r < rungCount; r++) {
      const ph = phMin + ((phMax - phMin) * r) / Math.max(1, rungCount - 1)
      const start = pos.length / 3
      const i0 = push(sph(rShell, thBase - width * 0.5, ph))
      const i1 = push(sph(rShell, thBase + width * 0.5, ph))
      tracts.push({ start, len: 2, kind: 'lattice' })
      if (rand() < 0.65) addNode(rand() > 0.5 ? i0 : i1, 0.8 + rand() * 0.5)
    }
  }

  // 3. Inner geodesic wireframe sphere (r = 0.50) + latitude circuit rings.
  const latAngles = [-0.88, -0.44, 0, 0.44, 0.88]
  for (const ph of latAngles) {
    const r = 0.94
    const segs = 36
    const start = pos.length / 3
    for (let i = 0; i <= segs; i++) {
      const th = (i / segs) * Math.PI * 2
      const idx = push(sph(r, th, ph))
      if (i % 3 === 0 && rand() < 0.75) addNode(idx, 0.8 + rand() * 0.6)
    }
    tracts.push({ start, len: segs + 1, kind: 'lattice' })
  }

  // Geodesic diamond mesh at r = 0.54
  const geoRings = 5
  const geoSlices = Math.round(14 * Math.max(0.75, density))
  for (let i = 0; i < geoRings; i++) {
    const ph0 = -1.05 + (i / geoRings) * 2.1
    const ph1 = -1.05 + ((i + 1) / geoRings) * 2.1
    for (let j = 0; j < geoSlices; j++) {
      const th0 = (j / geoSlices) * Math.PI * 2 + (i % 2) * (Math.PI / geoSlices)
      const th1 = ((j + 1) / geoSlices) * Math.PI * 2 + (i % 2) * (Math.PI / geoSlices)
      const pA = sph(0.54, th0, ph0)
      const pB = sph(0.54, th1, ph0)
      const pC = sph(0.54, (th0 + th1) * 0.5, ph1)

      const s1 = pos.length / 3
      const iA = push(pA)
      const iB = push(pB)
      tracts.push({ start: s1, len: 2, kind: 'lattice' })

      const s2 = pos.length / 3
      push(pA)
      const iC = push(pC)
      tracts.push({ start: s2, len: 2, kind: 'lattice' })
      if (rand() < 0.65) addNode(iA, 0.95 + rand() * 0.55)
      if (rand() < 0.4) addNode(iB, 0.7)
      if (rand() < 0.45) addNode(iC, 0.85)
    }
  }

  // 4. Signature diagonal energy ribbon (5 closely tracked tilted elliptical bands cutting across core).
  const ribbonTracks = 5
  for (let rt = 0; rt < ribbonTracks; rt++) {
    const r = 0.53 + rt * 0.019
    const tiltX = 0.34 + (rt - 2) * 0.025
    const tiltZ = -0.58 + (rt - 2) * 0.032 // diagonal lower-left -> upper-right in screen view
    const segs = 64
    const start = pos.length / 3
    for (let i = 0; i <= segs; i++) {
      const a = (i / segs) * Math.PI * 2
      const base: V3 = [Math.cos(a) * r, 0, Math.sin(a) * r]
      const p = rotateAxis(base, tiltX, tiltZ)
      const idx = push([p[0] + CORE[0], p[1] + CORE[1], p[2] + CORE[2]])
      if (i % 6 === 0 && rand() < 0.7) addNode(idx, 1.05 + rand() * 0.7)
    }
    tracts.push({ start, len: segs + 1, kind: 'ribbon' })
  }

  // 5. Dense dense core circuitry cluster nodes & micro-arcs around [0, 0.02, 0].
  const coreNodes = Math.round(140 * density)
  for (let k = 0; k < coreNodes; k++) {
    const r = 0.06 + Math.cbrt(rand()) * 0.22
    const th = rand() * Math.PI * 2
    const ph = Math.acos(2 * rand() - 1) - Math.PI * 0.5
    const p = sph(r, th, ph)
    const idx = push([p[0] + CORE[0], p[1] + CORE[1], p[2] + CORE[2]])
    addNode(idx, 0.95 + rand() * 1.1)
  }

  // 6. Radial outward circuitry needles / spokes projecting past the sphere to glowing tips (r = 0.88 -> 1.38).
  const needleCount = Math.round(92 * density)
  for (let k = 0; k < needleCount; k++) {
    const th = rand() * Math.PI * 2
    const ph = (rand() - 0.5) * Math.PI * 0.88
    const r0 = 0.82 + rand() * 0.16
    const r1 = 1.08 + rand() * 0.32
    const p0 = sph(r0, th, ph)
    const p1 = sph(r1, th, ph)
    const start = pos.length / 3
    const i0 = push(p0)
    const i1 = push(p1)
    tracts.push({ start, len: 2, kind: 'radial' })
    addNode(i0, 0.65)
    addNode(i1, 1.7 + rand() * 0.9)
  }

  // 7. Curved internal neural conduits (core -> middle/outer shell + inter-shell bridges).
  const fibers: Fiber[] = []
  const conduitCount = Math.round(78 * density)
  for (let k = 0; k < conduitCount; k++) {
    const th = rand() * Math.PI * 2
    const ph = (rand() - 0.5) * Math.PI * 0.86
    const a: V3 = [CORE[0] + (rand() - 0.5) * 0.1, CORE[1] + (rand() - 0.5) * 0.1, CORE[2] + (rand() - 0.5) * 0.1]
    const b = sph(0.92 + rand() * 0.06, th, ph)
    const mid = sph(0.48, th + (rand() - 0.5) * 0.45, ph + (rand() - 0.5) * 0.35)
    fibers.push({ a, c: mid, b, kind: 'conduit' })
  }
  const arcCount = Math.round(42 * density)
  for (let k = 0; k < arcCount; k++) {
    const th1 = rand() * Math.PI * 2
    const ph1 = (rand() - 0.5) * Math.PI * 0.78
    const th2 = th1 + (rand() > 0.5 ? 1 : -1) * (0.45 + rand() * 0.9)
    const ph2 = Math.max(-1.25, Math.min(1.25, ph1 + (rand() - 0.5) * 0.6))
    const rShell = rand() > 0.4 ? 0.95 : 0.74
    const a = sph(rShell, th1, ph1)
    const b = sph(rShell, th2, ph2)
    const c = sph(rShell * (1.1 + rand() * 0.14), (th1 + th2) * 0.5, (ph1 + ph2) * 0.5)
    fibers.push({ a, c, b, kind: 'arc' })
  }

  // 8. Surface & atmospheric particle scatter across shells (rich micro-particle density).
  const surfaceSwarm = Math.round(980 * density)
  for (let k = 0; k < surfaceSwarm; k++) {
    const band = rand()
    const r = band < 0.2 ? 0.34 + rand() * 0.22 : band < 0.6 ? 0.68 + rand() * 0.16 : 0.9 + rand() * 0.14
    const th = rand() * Math.PI * 2
    const ph = Math.acos(2 * rand() - 1) - Math.PI * 0.5
    const idx = push(sph(r, th, ph))
    addNode(idx, band > 0.65 && rand() < 0.1 ? 1.8 + rand() * 0.9 : 0.55 + rand() * 0.75)
  }

  // 9. Concentric 3D orbital rings (14 independent rings across gimbal, inner, shell, outer layers).
  const ringSpecs: Array<Omit<OrbitalRing, 'nodeIndices'>> = [
    // Inner gimbal rings
    { radius: 0.16, tiltX: 0.55, tiltZ: 0.25, omega: 0.65, phase: 0.2, layer: 'gimbal', lineWidth: 1.35, alpha: 0.92, arcCount: 2, arcSpan: 1.8, ticks: 0 },
    { radius: 0.22, tiltX: -0.45, tiltZ: 0.85, omega: -0.52, phase: 1.7, layer: 'gimbal', lineWidth: 1.2, alpha: 0.85, arcCount: 3, arcSpan: 1.2, ticks: 12 },
    { radius: 0.31, tiltX: 0.92, tiltZ: -0.35, omega: 0.38, phase: 0.9, layer: 'gimbal', lineWidth: 1.1, alpha: 0.76, arcCount: 2, arcSpan: 1.6, ticks: 16 },
    // Mid-interior structural rings
    { radius: 0.44, tiltX: 0.28, tiltZ: -0.56, omega: -0.26, phase: 2.3, layer: 'inner', lineWidth: 1.05, alpha: 0.62, arcCount: 3, arcSpan: 1.3, ticks: 24 },
    { radius: 0.55, tiltX: -0.72, tiltZ: 0.44, omega: 0.22, phase: 0.4, layer: 'inner', lineWidth: 1.25, alpha: 0.68, arcCount: 2, arcSpan: 2.1, ticks: 24 },
    { radius: 0.66, tiltX: 0.18, tiltZ: 0.12, omega: -0.18, phase: 3.1, layer: 'inner', lineWidth: 0.95, alpha: 0.54, arcCount: 4, arcSpan: 0.9, ticks: 32 },
    // Main spherical equatorial / meridian wireframe rings
    { radius: 0.81, tiltX: 0.42, tiltZ: -0.22, omega: 0.14, phase: 1.1, layer: 'shell', lineWidth: 1.1, alpha: 0.56, arcCount: 3, arcSpan: 1.4, ticks: 36 },
    { radius: 0.91, tiltX: 1.18, tiltZ: 0.26, omega: -0.12, phase: 2.8, layer: 'shell', lineWidth: 1.05, alpha: 0.52, arcCount: 2, arcSpan: 1.9, ticks: 40 },
    { radius: 0.97, tiltX: -0.22, tiltZ: 0.78, omega: 0.1, phase: 0.6, layer: 'shell', lineWidth: 1.0, alpha: 0.48, arcCount: 3, arcSpan: 1.5, ticks: 36 },
    { radius: 1.02, tiltX: 0.08, tiltZ: -0.06, omega: -0.09, phase: 4.1, layer: 'shell', lineWidth: 0.9, alpha: 0.42, arcCount: 4, arcSpan: 1.0, ticks: 48 },
    // Outer sweeping halo arcs
    { radius: 1.12, tiltX: 0.18, tiltZ: -0.32, omega: 0.11, phase: 1.5, layer: 'outer', lineWidth: 1.15, alpha: 0.5, arcCount: 3, arcSpan: 1.35, ticks: 24 },
    { radius: 1.21, tiltX: -0.24, tiltZ: 0.19, omega: -0.08, phase: 0.3, layer: 'outer', lineWidth: 1.0, alpha: 0.4, arcCount: 2, arcSpan: 1.75, ticks: 0 },
    { radius: 1.29, tiltX: 0.12, tiltZ: 0.08, omega: 0.06, phase: 2.6, layer: 'outer', lineWidth: 0.9, alpha: 0.34, arcCount: 3, arcSpan: 1.25, ticks: 0 },
    { radius: 1.35, tiltX: -0.1, tiltZ: -0.14, omega: -0.05, phase: 4.8, layer: 'outer', lineWidth: 0.85, alpha: 0.28, arcCount: 2, arcSpan: 1.6, ticks: 0 },
  ]
  const rings: OrbitalRing[] = ringSpecs.map((spec) => {
    const ringNodes: number[] = []
    const ptsPerRing = spec.layer === 'outer' ? 5 : 4
    for (let i = 0; i < ptsPerRing; i++) {
      const a = spec.phase + (i / ptsPerRing) * Math.PI * 2 + rand() * 0.3
      const p = rotateAxis([Math.cos(a) * spec.radius, 0, Math.sin(a) * spec.radius], spec.tiltX, spec.tiltZ)
      const idx = push(p)
      ringNodes.push(idx)
      addNode(idx, spec.layer === 'outer' ? 1.75 + rand() * 0.75 : 1.3 + rand() * 0.5)
    }
    return { ...spec, nodeIndices: ringNodes }
  })

  // 10. Floating 3D holographic glass data shards & cantilevered outer fin plates (~44 quads).
  const shards: HoloShard[] = []
  const finCount = Math.round(10 * Math.max(0.7, density))
  for (let k = 0; k < finCount; k++) {
    // Cantilevered plates radiating steeply from upper-right, upper-left, and lateral rim (matching reference)
    const presetAngle =
      k < 4
        ? 0.92 + k * 0.21 + (rand() - 0.5) * 0.08 // upper-right prominent fins
        : k < 7
        ? 2.25 + (k - 4) * 0.25 + (rand() - 0.5) * 0.1 // upper-left fins
        : -0.35 + (k - 7) * 0.35 // lower lateral fins
    const th = (k % 2 === 0 ? 0.18 : -0.22) + (rand() - 0.5) * 1.4
    const dir = norm3([Math.cos(presetAngle) * Math.cos(th), Math.sin(presetAngle), Math.cos(presetAngle) * Math.sin(th)])
    const tan = norm3(cross3(dir, [0, 1, 0]))
    const r0 = 0.84 + rand() * 0.1
    const r1 = r0 + 0.2 + rand() * 0.16
    const hw0 = 0.072 + rand() * 0.06
    const hw1 = hw0 * (1.08 + rand() * 0.28)
    const c0: V3 = [dir[0] * r0 - tan[0] * hw0, dir[1] * r0 - tan[1] * hw0, dir[2] * r0 - tan[2] * hw0]
    const c1: V3 = [dir[0] * r0 + tan[0] * hw0, dir[1] * r0 + tan[1] * hw0, dir[2] * r0 + tan[2] * hw0]
    const c2: V3 = [dir[0] * r1 + tan[0] * hw1, dir[1] * r1 + tan[1] * hw1, dir[2] * r1 + tan[2] * hw1]
    const c3: V3 = [dir[0] * r1 - tan[0] * hw1, dir[1] * r1 - tan[1] * hw1, dir[2] * r1 - tan[2] * hw1]
    const center: V3 = [dir[0] * ((r0 + r1) * 0.5), dir[1] * ((r0 + r1) * 0.5), dir[2] * ((r0 + r1) * 0.5)]
    const normal = norm3(cross3(dir, tan))
    shards.push({
      corners: [c0, c1, c2, c3],
      center,
      normal,
      driftOmega: (rand() > 0.5 ? 1 : -1) * (0.04 + rand() * 0.06),
      driftPhase: rand() * Math.PI * 2,
      radialAmp: 0.015 + rand() * 0.015,
      kind: 'fin',
      bars: 2 + Math.floor(rand() * 3),
      anchorIdx: -1,
      anchorW: 0,
    })
  }

  const plateCount = Math.round(34 * density)
  for (let k = 0; k < plateCount; k++) {
    const r = 0.58 + rand() * 0.44
    const th = rand() * Math.PI * 2
    const ph = (rand() - 0.5) * Math.PI * 0.82
    const n = norm3(sph(1, th, ph))
    const u = norm3(cross3(Math.abs(n[1]) > 0.9 ? [1, 0, 0] : [0, 1, 0], n))
    const v = norm3(cross3(n, u))
    const hw = 0.075 + rand() * 0.08
    const hh = 0.048 + rand() * 0.055
    const center: V3 = [n[0] * r, n[1] * r, n[2] * r]
    const mk = (su: number, sv: number): V3 => [
      center[0] + u[0] * su * hw + v[0] * sv * hh,
      center[1] + u[1] * su * hw + v[1] * sv * hh,
      center[2] + u[2] * su * hw + v[2] * sv * hh,
    ]
    shards.push({
      corners: [mk(-1, -1), mk(1, -1), mk(1, 1), mk(-1, 1)],
      center,
      normal: n,
      driftOmega: (rand() > 0.5 ? 1 : -1) * (0.05 + rand() * 0.09),
      driftPhase: rand() * Math.PI * 2,
      radialAmp: 0.012 + rand() * 0.02,
      kind: 'plate',
      bars: 1 + Math.floor(rand() * 3),
      anchorIdx: -1,
      anchorW: 0,
    })
  }

  // 11. Anchors mapped onto primary outer shell nodes + vertex/shard weighting.
  const count = pos.length / 3
  const posArr = new Float32Array(pos)
  const nrmArr = new Float32Array(nrm)

  const anchors: V3[] = ANCHOR_SEEDS.map((seedPt) => {
    const sNorm = norm3(seedPt)
    return [sNorm[0] * 0.95, sNorm[1] * 0.95, sNorm[2] * 0.95]
  })

  const coreProx = new Float32Array(count)
  const anchorIdx = new Int8Array(count).fill(-1)
  const anchorW = new Float32Array(count)
  for (let i = 0; i < count; i++) {
    const x = posArr[i * 3]
    const y = posArr[i * 3 + 1]
    const z = posArr[i * 3 + 2]
    const dc = (x - CORE[0]) ** 2 + (y - CORE[1]) ** 2 + (z - CORE[2]) ** 2
    coreProx[i] = Math.exp(-dc / 0.24)
    let bi = -1
    let bw = 0
    anchors.forEach((a, ai) => {
      const d = Math.hypot(x - a[0], y - a[1], z - a[2])
      const w = 1 - d / 0.65
      if (w > bw) {
        bw = w
        bi = ai
      }
    })
    anchorIdx[i] = bi
    anchorW[i] = Math.max(0, bw)
  }

  for (const sh of shards) {
    let bi = -1
    let bw = 0
    anchors.forEach((a, ai) => {
      const d = Math.hypot(sh.center[0] - a[0], sh.center[1] - a[1], sh.center[2] - a[2])
      const w = 1 - d / 0.72
      if (w > bw) {
        bw = w
        bi = ai
      }
    })
    sh.anchorIdx = bi
    sh.anchorW = Math.max(0, bw)
  }

  // 12. Pedestal perimeter dots (y = PEDESTAL_Y).
  const pDotsN = Math.round(44 * Math.max(0.7, density))
  const pedestalDots = new Float32Array(pDotsN * 3)
  for (let k = 0; k < pDotsN; k++) {
    const r = k < 16 ? 1.48 : k < 30 ? 1.06 : 0.72
    const th = rand() * Math.PI * 2
    pedestalDots[k * 3] = Math.cos(th) * r
    pedestalDots[k * 3 + 1] = PEDESTAL_Y
    pedestalDots[k * 3 + 2] = Math.sin(th) * r
  }

  // 13. Interior volumetric dust & ambient foreground/background bokeh motes.
  const dustN = Math.round(280 * density)
  const dust = new Float32Array(dustN * 3)
  for (let k = 0; k < dustN; k++) {
    const r = Math.cbrt(rand()) * 1.05
    const th = rand() * Math.PI * 2
    const ph = Math.acos(2 * rand() - 1) - Math.PI * 0.5
    const p = sph(r, th, ph)
    dust[k * 3] = p[0]
    dust[k * 3 + 1] = p[1]
    dust[k * 3 + 2] = p[2]
  }

  const moteN = Math.round(72 * density)
  const motes = new Float32Array(moteN * 4)
  for (let k = 0; k < moteN; k++) {
    const th = rand() * Math.PI * 2
    const r = 1.18 + rand() * 0.85
    motes[k * 4] = Math.cos(th) * r
    motes[k * 4 + 1] = -1.1 + rand() * 2.35
    motes[k * 4 + 2] = Math.sin(th) * r
    motes[k * 4 + 3] = 0.25 + rand() * 0.85
  }

  return {
    pos: posArr,
    nrm: nrmArr,
    coreProx,
    anchorIdx,
    anchorW,
    tracts,
    nodes: new Int32Array(nodes),
    nodeSize: new Float32Array(nodeSize),
    nodePhase: new Float32Array(nodePhase),
    fibers,
    rings,
    shards,
    pedestalDots,
    dust,
    motes,
    anchors,
    count,
  }
}

function makeSprite(size: number, stops: Array<[number, string]>): HTMLCanvasElement | null {
  if (typeof document === 'undefined') return null
  const c = document.createElement('canvas')
  c.width = size
  c.height = size
  const g = c.getContext('2d')
  if (!g) return null
  const grad = g.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
  stops.forEach(([o, col]) => grad.addColorStop(o, col))
  g.fillStyle = grad
  g.fillRect(0, 0, size, size)
  return c
}

interface StateTargets {
  core: number
  energy: number
  tractPulses: number
  fiberPulses: number
  ringPulses: number
  fiberDir: 1 | -1
  speed: number
  warmth: number // 1 = rich amber-gold, 0 = desaturated
  danger: number // 0..1 ember red shift
  breath: number
}

const TARGETS: Record<CoreState, StateTargets> = {
  idle: { core: 0.9, energy: 0.92, tractPulses: 46, fiberPulses: 16, ringPulses: 18, fiberDir: 1, speed: 0.65, warmth: 1, danger: 0, breath: 1 },
  activating: { core: 1.28, energy: 1.14, tractPulses: 82, fiberPulses: 32, ringPulses: 34, fiberDir: 1, speed: 1.25, warmth: 1, danger: 0, breath: 1.45 },
  thinking: { core: 1.12, energy: 1.08, tractPulses: 76, fiberPulses: 28, ringPulses: 28, fiberDir: 1, speed: 1.1, warmth: 1, danger: 0, breath: 1.3 },
  retrieving: { core: 1.10, energy: 1.06, tractPulses: 84, fiberPulses: 34, ringPulses: 28, fiberDir: -1, speed: 1.22, warmth: 1, danger: 0, breath: 1.25 },
  executing: { core: 1.25, energy: 1.18, tractPulses: 102, fiberPulses: 38, ringPulses: 36, fiberDir: -1, speed: 1.48, warmth: 1, danger: 0, breath: 1.5 },
  responding: { core: 1.16, energy: 1.08, tractPulses: 68, fiberPulses: 26, ringPulses: 24, fiberDir: 1, speed: 0.98, warmth: 1, danger: 0, breath: 1.32 },
  completed: { core: 1.22, energy: 1.12, tractPulses: 86, fiberPulses: 30, ringPulses: 36, fiberDir: 1, speed: 0.95, warmth: 1, danger: 0, breath: 1.18 },
  error: { core: 0.72, energy: 0.82, tractPulses: 22, fiberPulses: 8, ringPulses: 8, fiberDir: 1, speed: 0.48, warmth: 0.9, danger: 1, breath: 0.9 },
  offline: { core: 0.36, energy: 0.48, tractPulses: 8, fiberPulses: 3, ringPulses: 4, fiberDir: 1, speed: 0.3, warmth: 0.3, danger: 0, breath: 0.6 },
  standby: { core: 0.66, energy: 0.76, tractPulses: 24, fiberPulses: 8, ringPulses: 10, fiberDir: 1, speed: 0.45, warmth: 0.88, danger: 0, breath: 0.9 },
  connecting: { core: 1.0, energy: 1.0, tractPulses: 58, fiberPulses: 26, ringPulses: 24, fiberDir: 1, speed: 1.1, warmth: 1, danger: 0, breath: 1.35 },
  connected: { core: 1.18, energy: 1.1, tractPulses: 70, fiberPulses: 24, ringPulses: 28, fiberDir: -1, speed: 1.15, warmth: 1, danger: 0, breath: 1.1 },
  failed: { core: 0.56, energy: 0.7, tractPulses: 16, fiberPulses: 4, ringPulses: 6, fiberDir: 1, speed: 0.38, warmth: 0.9, danger: 0.85, breath: 0.75 },
}

function mixColor(warmth: number, danger: number, base: V3, theme = 0, blueBase?: V3): V3 {
  const b0 = blueBase
    ? [
        base[0] + (blueBase[0] - base[0]) * theme,
        base[1] + (blueBase[1] - base[1]) * theme,
        base[2] + (blueBase[2] - base[2]) * theme,
      ]
    : base
  const grey = (b0[0] + b0[1] + b0[2]) / 3
  let r = grey + (b0[0] - grey) * warmth
  let g = grey + (b0[1] - grey) * warmth
  let b = grey + (b0[2] - grey) * warmth
  r = r + (255 - r) * danger * 0.42
  g = g * (1 - danger * 0.55)
  b = b * (1 - danger * 0.62)
  return [r, g, b]
}

const BIN_BASE: V3[] = [
  [152, 56, 8],
  [214, 92, 14],
  [248, 136, 24],
  [255, 178, 48],
  [255, 214, 108],
  [255, 244, 198],
]

const BIN_BLUE: V3[] = [
  [12, 52, 148],
  [18, 98, 224],
  [24, 152, 255],
  [58, 198, 255],
  [128, 228, 255],
  [220, 246, 255],
]

const BIN_RED: V3[] = [
  [132, 10, 16],
  [196, 18, 26],
  [238, 34, 44],
  [255, 68, 76],
  [255, 134, 138],
  [255, 218, 220],
]

function blendV3(a: V3, b: V3, t: number): V3 {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
}

export function NeuralCoreFallback({
  state,
  intelligenceMode = 'local',
  abliterated = false,
  eventSignal = null,
  variant = 'hero',
  anchors,
  highlight = null,
  onAnchorClick,
  onAnchorHover,
  paused = false,
  zoom = 1,
  resetSignal = 0,
  className = '',
  ariaLabel = 'Sunday spherical holographic core',
}: NeuralCoreFallbackProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const wrapRef = useRef<HTMLDivElement>(null)
  const density = variant === 'hero' ? 1 : variant === 'ambient' ? 0.76 : 0.55
  const geo = useMemo(() => buildGeometry(density), [density])
  const [hovered, setHovered] = useState<string | null>(null)
  const [hoverPos, setHoverPos] = useState<{ x: number; y: number } | null>(null)
  const ctrlRef = useRef<HoloCoreController | null>(null)
  if (!ctrlRef.current) {
    ctrlRef.current = new HoloCoreController()
  }

  const live = useRef({
    state,
    intelligenceMode,
    abliterated,
    highlight,
    paused,
    zoom,
    anchors,
    hovered: null as string | null,
  })
  live.current.state = state
  live.current.intelligenceMode = intelligenceMode
  live.current.abliterated = abliterated
  live.current.highlight = highlight
  live.current.paused = paused
  live.current.zoom = zoom
  live.current.anchors = anchors
  live.current.hovered = hovered

  const cam = useRef({
    yaw: 0.42,
    pitch: 0.17,
    vYaw: 0,
    px: 0,
    py: 0,
    tpx: 0,
    tpy: 0,
    dragging: false,
    lastX: 0,
    lastY: 0,
    moved: 0,
  })
  const projectedAnchors = useRef<Array<{ key: string; x: number; y: number; z: number }>>([])
  const redrawRef = useRef<() => void>(() => {})

  useEffect(() => {
    cam.current.yaw = 0.42
    cam.current.pitch = 0.17
    cam.current.vYaw = 0
  }, [resetSignal])

  useEffect(() => {
    const canvas = canvasRef.current
    const wrap = wrapRef.current
    if (!canvas || !wrap) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const reduced =
      typeof window !== 'undefined' && window.matchMedia
        ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
        : false
    const motionScale = reduced ? 0.25 : 1

    const glowAmber = makeSprite(64, [
      [0, 'rgba(255,248,225,1)'],
      [0.16, 'rgba(255,198,86,0.88)'],
      [0.44, 'rgba(245,132,20,0.30)'],
      [1, 'rgba(210,85,0,0)'],
    ])
    const dotAmber = makeSprite(16, [
      [0, 'rgba(255,250,235,1)'],
      [0.45, 'rgba(255,200,98,0.9)'],
      [1, 'rgba(255,140,20,0)'],
    ])
    const bokehAmber = makeSprite(32, [
      [0, 'rgba(255,200,105,0.45)'],
      [0.5, 'rgba(245,138,28,0.22)'],
      [1, 'rgba(200,90,10,0)'],
    ])
    const glowBlue = makeSprite(64, [
      [0, 'rgba(225,248,255,1)'],
      [0.16, 'rgba(92,208,255,0.88)'],
      [0.44, 'rgba(24,132,255,0.30)'],
      [1, 'rgba(8,52,180,0)'],
    ])
    const dotBlue = makeSprite(16, [
      [0, 'rgba(232,250,255,1)'],
      [0.45, 'rgba(92,212,255,0.9)'],
      [1, 'rgba(20,136,255,0)'],
    ])
    const bokehBlue = makeSprite(32, [
      [0, 'rgba(105,212,255,0.45)'],
      [0.5, 'rgba(28,138,255,0.22)'],
      [1, 'rgba(10,72,190,0)'],
    ])
    const glowRed = makeSprite(64, [
      [0, 'rgba(255,228,230,1)'],
      [0.16, 'rgba(255,78,86,0.88)'],
      [0.44, 'rgba(220,24,38,0.32)'],
      [1, 'rgba(130,8,18,0)'],
    ])
    const dotRed = makeSprite(16, [
      [0, 'rgba(255,234,236,1)'],
      [0.45, 'rgba(255,82,92,0.9)'],
      [1, 'rgba(215,24,36,0)'],
    ])
    const bokehRed = makeSprite(32, [
      [0, 'rgba(255,88,96,0.45)'],
      [0.5, 'rgba(220,28,42,0.22)'],
      [1, 'rgba(135,10,20,0)'],
    ])

    let w = 0
    let h = 0
    let dpr = 1
    const resize = () => {
      const rect = wrap.getBoundingClientRect()
      const cw = rect.width > 10 ? rect.width : wrap.clientWidth
      const ch = rect.height > 10 ? rect.height : wrap.clientHeight
      dpr = Math.min(2, window.devicePixelRatio || 1)
      w = Math.max(240, cw > 10 ? cw : 680)
      h = Math.max(180, ch > 10 ? ch : 460)
      canvas.width = Math.round(w * dpr)
      canvas.height = Math.round(h * dpr)
      canvas.style.width = `${w}px`
      canvas.style.height = `${h}px`
    }
    resize()
    const ro =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(() => {
            resize()
            redrawRef.current()
          })
        : null
    ro?.observe(wrap)

    const N = geo.count
    const proj = new Float32Array(N * 3)
    const light = new Float32Array(N)
    const BINS = BIN_BASE.length
    const binBuf: Float32Array[] = Array.from({ length: BINS }, () => new Float32Array(N * 4))
    const binLen = new Int32Array(BINS)

    const anim: StateTargets & { hl: number[] } = {
      ...TARGETS[live.current.state],
      hl: [0, 0, 0, 0, 0, 0],
    }
    let animTheme = live.current.intelligenceMode === 'online' ? 1 : 0
    let animAbliterated = live.current.abliterated ? 1 : 0
    const pulses: Pulse[] = []
    let t0 = performance.now()
    let time = 0
    let raf = 0
    let visible = true

    const L: V3 = norm3([-0.42, 0.58, 0.7])

    const spawn = (kind: 'tract' | 'fiber' | 'ring', dir: 1 | -1, initialT = 0) => {
      if (kind === 'tract' && geo.tracts.length) {
        const idx = Math.floor(Math.random() * geo.tracts.length)
        pulses.push({
          kind,
          idx,
          t: initialT,
          speed: (geo.tracts[idx].kind === 'ribbon' ? 0.34 : 0.16) + Math.random() * 0.24,
          dir: Math.random() > 0.5 ? 1 : -1,
        })
      } else if (kind === 'fiber' && geo.fibers.length) {
        const idx = Math.floor(Math.random() * geo.fibers.length)
        pulses.push({ kind, idx, t: initialT, speed: 0.32 + Math.random() * 0.36, dir })
      } else if (kind === 'ring' && geo.rings.length) {
        const idx = Math.floor(Math.random() * geo.rings.length)
        pulses.push({ kind, idx, t: initialT, speed: 0.22 + Math.random() * 0.3, dir: Math.random() > 0.5 ? 1 : -1 })
      }
    }

    for (let i = 0; i < Math.round(anim.tractPulses); i++) spawn('tract', 1, Math.random())
    for (let i = 0; i < Math.round(anim.fiberPulses); i++) spawn('fiber', anim.fiberDir, Math.random())
    for (let i = 0; i < Math.round(anim.ringPulses); i++) spawn('ring', 1, Math.random())

    const tmp = new Float32Array(3)
    const shardProj = [new Float32Array(3), new Float32Array(3), new Float32Array(3), new Float32Array(3)]
    const barL = new Float32Array(3)
    const barR = new Float32Array(3)

    const draw = (now: number) => {
      if (
        (wrap.clientWidth > 10 && Math.abs(wrap.clientWidth - w) > 2) ||
        (wrap.clientHeight > 10 && Math.abs(wrap.clientHeight - h) > 2)
      ) {
        resize()
      }
      const dt = Math.min(0.05, Math.max(0, (now - t0) / 1000))
      t0 = now
      const ctrl = ctrlRef.current!
      ctrl.setBaseState(live.current.state)
      ctrl.setIntelligenceMode(live.current.intelligenceMode)
      ctrl.setAbliterated(live.current.abliterated)
      ctrl.step(dt, now / 1000, live.current.paused, reduced)
      const life = ctrl.life

      const targetTheme = live.current.intelligenceMode === 'online' ? 1 : 0
      animTheme += (targetTheme - animTheme) * (1 - Math.exp(-dt * 3.2))
      if (Math.abs(targetTheme - animTheme) < 0.0005) animTheme = targetTheme
      const targetAbliterated = live.current.abliterated ? 1 : 0
      animAbliterated += (targetAbliterated - animAbliterated) * (1 - Math.exp(-dt * 3.2))
      if (Math.abs(targetAbliterated - animAbliterated) < 0.0005) animAbliterated = targetAbliterated
      const glow = animAbliterated >= 0.5 ? glowRed : animTheme >= 0.5 ? glowBlue : glowAmber
      const dot = animAbliterated >= 0.5 ? dotRed : animTheme >= 0.5 ? dotBlue : dotAmber
      const bokeh = animAbliterated >= 0.5 ? bokehRed : animTheme >= 0.5 ? bokehBlue : bokehAmber

      const effectiveState = ctrl.effectiveState
      const target = TARGETS[effectiveState] ?? TARGETS[live.current.state]
      const k = 1 - Math.exp(-dt * 2.8)
      ;(Object.keys(target) as Array<keyof StateTargets>).forEach((key) => {
        const tv = target[key] as number
        ;(anim as unknown as Record<string, number>)[key] += (tv - (anim[key] as number)) * k
      })
      anim.fiberDir = target.fiberDir

      const hlKey = live.current.hovered ?? live.current.highlight
      const anchorList = live.current.anchors ?? []
      for (let i = 0; i < 6; i++) {
        const want = (anchorList[i] && anchorList[i].key === hlKey) || ctrl.activeSector === i ? 1 : 0
        anim.hl[i] += (want - anim.hl[i]) * (1 - Math.exp(-dt * 6.5))
      }

      if (!live.current.paused) {
        time += dt * anim.speed * (1 + life.surge * 0.25 + life.voice * 0.15) * motionScale
      }

      // Camera: smooth orbital rotation + mouse parallax + inertial drag.
      const c = cam.current
      if (!c.dragging) {
        if (!live.current.paused) {
          const driftMod = 0.72 + 0.38 * Math.sin((now / 1000) * 0.23) + 0.2 * Math.cos((now / 1000) * 0.41 + 1.1)
          c.yaw += dt * 0.075 * driftMod * motionScale + c.vYaw * dt
        } else {
          c.yaw += c.vYaw * dt
        }
        c.vYaw *= Math.pow(0.04, dt)
      }
      c.px += (c.tpx - c.px) * (1 - Math.exp(-dt * 3))
      c.py += (c.tpy - c.py) * (1 - Math.exp(-dt * 3))
      const yaw = c.yaw + c.px * 0.24
      const pitch = c.pitch + Math.sin((now / 7800) * motionScale) * 0.035 + c.py * 0.11
      const cy = Math.cos(yaw)
      const sy = Math.sin(yaw)
      const cp = Math.cos(pitch)
      const sp = Math.sin(pitch)

      const breath =
        1 +
        (life.breath * 0.014 * life.breathDepth + life.spring * 0.032 - life.focus * 0.015 + life.release * 0.018) *
          motionScale
      const scaleFactor = variant === 'hero' ? 0.325 : variant === 'ambient' ? 0.335 : 0.34
      const unit = Math.min(w, h) * scaleFactor * live.current.zoom * breath
      const tremorX = life.tremor > 1e-3 ? Math.sin(now * 0.037) * 3.5 * life.tremor : 0
      const hoverBob = (Math.sin(life.breathPhase - 0.25) * 4.5 * life.breathDepth + life.spring * 6.0) * motionScale
      const cx = w * (variant === 'hero' && w >= 640 ? 0.58 : 0.5) + tremorX
      const ccy = h * (variant === 'hero' ? 0.49 : variant === 'compact' ? 0.47 : 0.46) - hoverBob
      const D = 4.5

      const project = (x: number, y: number, z: number, out: Float32Array, o: number) => {
        const x1 = x * cy + z * sy
        const z1 = -x * sy + z * cy
        const y1 = y * cp - z1 * sp
        const z2 = y * sp + z1 * cp
        const f = (unit * D) / (D - z2)
        out[o] = cx + x1 * f
        out[o + 1] = ccy - y1 * f
        out[o + 2] = z2
      }

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, w, h)

      const ablitMix70 = animAbliterated * 0.70
      const warmBase = blendV3(
        mixColor(anim.warmth, anim.danger, [255, 162, 42], animTheme, [32, 168, 255]),
        mixColor(anim.warmth, anim.danger, [242, 44, 54]),
        ablitMix70,
      )
      const goldBright = blendV3(
        mixColor(anim.warmth, anim.danger, [255, 224, 152], animTheme, [196, 244, 255]),
        mixColor(anim.warmth, anim.danger, [255, 162, 168]),
        ablitMix70,
      )
      const deepAmber = blendV3(
        mixColor(anim.warmth, anim.danger, [215, 96, 16], animTheme, [12, 72, 214]),
        mixColor(anim.warmth, anim.danger, [175, 18, 28]),
        ablitMix70,
      )

      // Background atmospheric radial depth behind sphere (controlled, never washes out lattice).
      const bgGlow = ctx.createRadialGradient(cx, ccy, 0, cx, ccy, unit * 1.9)
      bgGlow.addColorStop(0, `rgba(${warmBase[0] | 0},${warmBase[1] | 0},${warmBase[2] | 0},${0.16 * anim.energy})`)
      bgGlow.addColorStop(0.38, `rgba(${deepAmber[0] | 0},${deepAmber[1] | 0},${deepAmber[2] | 0},${0.075 * anim.energy})`)
      bgGlow.addColorStop(1, 'rgba(0,0,0,0)')
      ctx.fillStyle = bgGlow
      ctx.beginPath()
      ctx.arc(cx, ccy, unit * 1.9, 0, Math.PI * 2)
      ctx.fill()

      // =========================================================================
      // LAYER 1: Circular Illuminated Energy Platform & Vertical Light Column
      // =========================================================================
      ctx.save()
      ctx.globalCompositeOperation = 'lighter'

      // Platform glow disc in 3D space
      project(0, PEDESTAL_Y, 0, tmp, 0)
      const pedX = tmp[0]
      const pedY = tmp[1]
      const pedTilt = Math.max(0.18, Math.sin(Math.abs(pitch) + 0.16))
      ctx.save()
      ctx.translate(pedX, pedY)
      ctx.scale(1, pedTilt)
      const pDisc = ctx.createRadialGradient(0, 0, 0, 0, 0, unit * 1.52)
      pDisc.addColorStop(0, `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${0.42 * anim.core})`)
      pDisc.addColorStop(0.28, `rgba(${warmBase[0] | 0},${warmBase[1] | 0},${warmBase[2] | 0},${0.22 * anim.energy})`)
      pDisc.addColorStop(0.65, `rgba(${deepAmber[0] | 0},${deepAmber[1] | 0},${deepAmber[2] | 0},${0.08 * anim.energy})`)
      pDisc.addColorStop(1, 'rgba(0,0,0,0)')
      ctx.fillStyle = pDisc
      ctx.beginPath()
      ctx.arc(0, 0, unit * 1.52, 0, Math.PI * 2)
      ctx.fill()
      ctx.restore()

      // Concentric 3D platform rings (additive glow pass + crisp hairline pass)
      const drawHorizRing = (radius: number, segs: number, lwRing: number, alphaRing: number, color: V3, glowPass = false) => {
        ctx.beginPath()
        for (let i = 0; i <= segs; i++) {
          const a = (i / segs) * Math.PI * 2
          project(Math.cos(a) * radius, PEDESTAL_Y, Math.sin(a) * radius, tmp, 0)
          if (i === 0) ctx.moveTo(tmp[0], tmp[1])
          else ctx.lineTo(tmp[0], tmp[1])
        }
        if (glowPass) {
          ctx.strokeStyle = `rgba(${color[0] | 0},${color[1] | 0},${color[2] | 0},${Math.min(1, alphaRing * 0.32)})`
          ctx.lineWidth = lwRing * 4.2
          ctx.stroke()
        }
        ctx.strokeStyle = `rgba(${color[0] | 0},${color[1] | 0},${color[2] | 0},${Math.min(1, alphaRing)})`
        ctx.lineWidth = lwRing
        ctx.stroke()
      }

      drawHorizRing(0.2, 36, Math.max(1.6, unit * 0.009), 0.96 * anim.core, goldBright, true)
      drawHorizRing(0.32, 42, Math.max(1.3, unit * 0.007), 0.85 * anim.energy, goldBright, true)
      drawHorizRing(0.55, 56, Math.max(1.1, unit * 0.0055), 0.65 * anim.energy, warmBase, false)
      drawHorizRing(0.76, 64, Math.max(2.4, unit * 0.012), 0.92 * anim.energy, warmBase, true)
      drawHorizRing(0.95, 72, Math.max(1.3, unit * 0.007), 0.72 * anim.energy, goldBright, true)
      drawHorizRing(1.08, 72, Math.max(0.95, unit * 0.0045), 0.48 * anim.energy, warmBase, false)
      drawHorizRing(1.48, 84, Math.max(0.9, unit * 0.0045), 0.42 * anim.energy, goldBright, false)

      // 72 rotating radial tick segments on pedestal
      ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${0.48 * anim.energy})`
      ctx.lineWidth = Math.max(0.75, unit * 0.0038)
      ctx.beginPath()
      const pedSpin = time * 0.14
      for (let i = 0; i < 72; i++) {
        const a = pedSpin + (i / 72) * Math.PI * 2
        const rIn = i % 3 === 0 ? 0.64 : 0.78
        const rOut = i % 6 === 0 ? 1.04 : 0.91
        project(Math.cos(a) * rIn, PEDESTAL_Y, Math.sin(a) * rIn, tmp, 0)
        ctx.moveTo(tmp[0], tmp[1])
        project(Math.cos(a) * rOut, PEDESTAL_Y, Math.sin(a) * rOut, tmp, 0)
        ctx.lineTo(tmp[0], tmp[1])
      }
      ctx.stroke()

      // Pedestal bright rotating arc sweeps
      for (let s = 0; s < 3; s++) {
        const a0 = -pedSpin * 1.4 + (s * Math.PI * 2) / 3
        const rArc = 0.84 + s * 0.1
        ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${0.78 * anim.energy})`
        ctx.lineWidth = Math.max(1.3, unit * 0.007)
        ctx.beginPath()
        for (let j = 0; j <= 18; j++) {
          const a = a0 + (j / 18) * 0.9
          project(Math.cos(a) * rArc, PEDESTAL_Y, Math.sin(a) * rArc, tmp, 0)
          if (j === 0) ctx.moveTo(tmp[0], tmp[1])
          else ctx.lineTo(tmp[0], tmp[1])
        }
        ctx.stroke()
      }

      // Vertical cylindrical light column rising from platform center into sphere lower pole
      const colTopY = -0.68
      project(0, colTopY, 0, tmp, 0)
      const colTopX = tmp[0]
      const colTopScreenY = tmp[1]
      const colGrad = ctx.createLinearGradient(pedX, pedY, colTopX, colTopScreenY)
      colGrad.addColorStop(0, `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${0.45 * anim.core})`)
      colGrad.addColorStop(0.55, `rgba(${warmBase[0] | 0},${warmBase[1] | 0},${warmBase[2] | 0},${0.22 * anim.core})`)
      colGrad.addColorStop(1, 'rgba(0,0,0,0)')
      ctx.fillStyle = colGrad
      const colHalfW = unit * 0.2
      ctx.fillRect(pedX - colHalfW, colTopScreenY, colHalfW * 2, Math.max(4, pedY - colTopScreenY))

      ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${0.44 * anim.core})`
      ctx.lineWidth = Math.max(0.75, unit * 0.0036)
      ctx.beginPath()
      for (let i = 0; i < 28; i++) {
        const a = (i / 28) * Math.PI * 2 + pedSpin * 0.6
        const rc = i % 2 === 0 ? 0.19 : 0.11
        project(Math.cos(a) * rc, PEDESTAL_Y, Math.sin(a) * rc, tmp, 0)
        ctx.moveTo(tmp[0], tmp[1])
        project(Math.cos(a) * rc * 0.88, colTopY, Math.sin(a) * rc * 0.88, tmp, 0)
        ctx.lineTo(tmp[0], tmp[1])
      }
      ctx.stroke()

      if (dot) {
        for (let p = 0; p < geo.pedestalDots.length / 3; p++) {
          project(geo.pedestalDots[p * 3], geo.pedestalDots[p * 3 + 1], geo.pedestalDots[p * 3 + 2], tmp, 0)
          const depth = Math.min(1, Math.max(0.2, (tmp[2] + 1.5) / 3))
          const sz = Math.max(1.5, unit * 0.011 * depth)
          ctx.globalAlpha = 0.65 * depth * anim.energy
          ctx.drawImage(dot, tmp[0] - sz, tmp[1] - sz, sz * 2, sz * 2)
        }
      }
      ctx.restore()

      // =========================================================================
      // PROJECT VERTICES & COMPUTE LIGHTING
      // =========================================================================
      const pos = geo.pos
      const nrm = geo.nrm
      for (let i = 0; i < N; i++) {
        const o = i * 3
        project(pos[o], pos[o + 1], pos[o + 2], proj, o)
        const nx = nrm[o]
        const ny = nrm[o + 1]
        const nz = nrm[o + 2]
        const nx1 = nx * cy + nz * sy
        const nz1 = -nx * sy + nz * cy
        const ny1 = ny * cp - nz1 * sp
        const nz2 = ny * sp + nz1 * cp
        const diff = Math.max(0, nx1 * L[0] + ny1 * L[1] + nz2 * L[2])
        const rim = Math.pow(1 - Math.min(1, Math.abs(nz2)), 2.2)
        const depth = 0.38 + 0.62 * Math.min(1, Math.max(0, (proj[o + 2] + 1.4) / 2.8))
        let b = (0.3 + 0.52 * diff + 0.42 * rim) * depth * anim.energy
        b += geo.coreProx[i] * 0.18 * anim.core
        const ai = geo.anchorIdx[i]
        if (ai >= 0) b += anim.hl[ai] * geo.anchorW[i] * 0.9
        light[i] = b
      }

      // =========================================================================
      // LAYER 2 & 3: Internal Volumetric Dust & White-Matter Conduits
      // =========================================================================
      ctx.globalCompositeOperation = 'lighter'
      if (dot) {
        for (let k2 = 0; k2 < geo.dust.length / 3; k2++) {
          project(geo.dust[k2 * 3], geo.dust[k2 * 3 + 1], geo.dust[k2 * 3 + 2], tmp, 0)
          const depth = Math.min(1, Math.max(0, (tmp[2] + 1.2) / 2.4))
          ctx.globalAlpha = (0.1 + depth * 0.2) * anim.energy
          const sz = 1.4 + depth * 1.6
          ctx.drawImage(dot, tmp[0] - sz / 2, tmp[1] - sz / 2, sz, sz)
        }
      }

      const conduitCol = mixColor(anim.warmth, anim.danger, [255, 168, 56], animTheme, [42, 184, 255])
      const fiberPt = (f: Fiber, t: number, out: Float32Array) => {
        const u = 1 - t
        project(
          u * u * f.a[0] + 2 * u * t * f.c[0] + t * t * f.b[0],
          u * u * f.a[1] + 2 * u * t * f.c[1] + t * t * f.b[1],
          u * u * f.a[2] + 2 * u * t * f.c[2] + t * t * f.b[2],
          out,
          0,
        )
      }
      ctx.globalAlpha = 1
      ctx.lineWidth = Math.max(0.68, unit / 260)
      ctx.strokeStyle = `rgba(${conduitCol[0] | 0},${conduitCol[1] | 0},${conduitCol[2] | 0},${0.11 + 0.09 * anim.core})`
      ctx.beginPath()
      for (const f of geo.fibers) {
        for (let s = 0; s <= 10; s++) {
          fiberPt(f, s / 10, tmp)
          if (s === 0) ctx.moveTo(tmp[0], tmp[1])
          else ctx.lineTo(tmp[0], tmp[1])
        }
      }
      ctx.stroke()

      // =========================================================================
      // LAYER 4: Spherical PCB Circuitry, Ladders, Ribbons & Radial Filaments
      // =========================================================================
      binLen.fill(0)
      for (const tr of geo.tracts) {
        const boost = tr.kind === 'ribbon' ? 0.24 : tr.kind === 'radial' ? 0.14 : 0.02
        for (let i = 0; i < tr.len - 1; i++) {
          const a = tr.start + i
          const b = a + 1
          const lv = (light[a] + light[b]) * 0.5 + boost
          const bin = Math.min(BINS - 1, Math.max(0, Math.floor(lv * BINS * 0.8)))
          const buf = binBuf[bin]
          const o = binLen[bin]
          buf[o] = proj[a * 3]
          buf[o + 1] = proj[a * 3 + 1]
          buf[o + 2] = proj[b * 3]
          buf[o + 3] = proj[b * 3 + 1]
          binLen[bin] = o + 4
        }
      }
      const lw = Math.max(0.8, unit / 215)
      for (let bi = 0; bi < BINS; bi++) {
        const n = binLen[bi]
        if (!n) continue
        const baseCol = mixColor(anim.warmth, anim.danger, BIN_BASE[bi], animTheme, BIN_BLUE[bi])
        const flowWeight = animAbliterated > 0.01
          ? animAbliterated * Math.min(1, Math.max(0, 0.70 + 0.30 * Math.sin(time * 0.9 + bi * 1.15)))
          : 0
        const col = flowWeight > 0 ? blendV3(baseCol, mixColor(anim.warmth, anim.danger, BIN_RED[bi]), flowWeight) : baseCol
        const alpha = 0.26 + (bi / (BINS - 1)) * 0.56
        ctx.strokeStyle = `rgba(${col[0] | 0},${col[1] | 0},${col[2] | 0},${alpha})`
        ctx.lineWidth = lw * (0.68 + bi * 0.13)
        ctx.beginPath()
        const buf = binBuf[bi]
        for (let o = 0; o < n; o += 4) {
          ctx.moveTo(buf[o], buf[o + 1])
          ctx.lineTo(buf[o + 2], buf[o + 3])
        }
        ctx.stroke()
      }

      // Dedicated glowing under-pass on the signature diagonal plasma ribbon tracks
      ctx.strokeStyle = `rgba(${warmBase[0] | 0},${warmBase[1] | 0},${warmBase[2] | 0},${0.16 * anim.core})`
      ctx.lineWidth = lw * 2.6
      ctx.beginPath()
      for (const tr of geo.tracts) {
        if (tr.kind !== 'ribbon') continue
        for (let i = 0; i < tr.len; i++) {
          const idx = tr.start + i
          if (i === 0) ctx.moveTo(proj[idx * 3], proj[idx * 3 + 1])
          else ctx.lineTo(proj[idx * 3], proj[idx * 3 + 1])
        }
      }
      ctx.stroke()

      // =========================================================================
      // LAYER 3B: Independently Rotating Concentric 3D Orbital Rings
      // =========================================================================
      const ringColBase = blendV3(
        mixColor(anim.warmth, anim.danger, [255, 198, 92], animTheme, [82, 212, 255]),
        mixColor(anim.warmth, anim.danger, [248, 56, 66]),
        ablitMix70,
      )
      for (let ri = 0; ri < geo.rings.length; ri++) {
        const ring = geo.rings[ri]
        const rotAngle = ring.phase + time * ring.omega
        const rAlpha = ring.alpha * (ring.layer === 'gimbal' ? anim.core : anim.energy)
        const ringFlow = animAbliterated > 0.01
          ? animAbliterated * Math.min(1, Math.max(0, 0.70 + 0.30 * Math.sin(time * 0.85 + ri * 0.9)))
          : 0
        const ringCol = ringFlow > 0
          ? blendV3(mixColor(anim.warmth, anim.danger, [255, 198, 92], animTheme, [82, 212, 255]), mixColor(anim.warmth, anim.danger, [248, 56, 66]), ringFlow)
          : ringColBase

        // Subtle continuous wireframe ring
        ctx.strokeStyle = `rgba(${ringCol[0] | 0},${ringCol[1] | 0},${ringCol[2] | 0},${rAlpha * 0.42})`
        ctx.lineWidth = Math.max(0.65, lw * ring.lineWidth * 0.72)
        ctx.beginPath()
        const segs = 48
        for (let s = 0; s <= segs; s++) {
          const a = rotAngle + (s / segs) * Math.PI * 2
          const p = rotateAxis([Math.cos(a) * ring.radius, 0, Math.sin(a) * ring.radius], ring.tiltX, ring.tiltZ)
          project(p[0], p[1], p[2], tmp, 0)
          if (s === 0) ctx.moveTo(tmp[0], tmp[1])
          else ctx.lineTo(tmp[0], tmp[1])
        }
        ctx.stroke()

        // Bright segmented sweeping arcs on the ring
        ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${Math.min(1, rAlpha * 0.95)})`
        ctx.lineWidth = Math.max(0.9, lw * ring.lineWidth * 1.15)
        ctx.beginPath()
        for (let ac = 0; ac < ring.arcCount; ac++) {
          const aStart = rotAngle * 1.35 + (ac * Math.PI * 2) / ring.arcCount
          const aSegs = 14
          for (let s = 0; s <= aSegs; s++) {
            const a = aStart + (s / aSegs) * ring.arcSpan
            const p = rotateAxis([Math.cos(a) * ring.radius, 0, Math.sin(a) * ring.radius], ring.tiltX, ring.tiltZ)
            project(p[0], p[1], p[2], tmp, 0)
            if (s === 0) ctx.moveTo(tmp[0], tmp[1])
            else ctx.lineTo(tmp[0], tmp[1])
          }
        }
        ctx.stroke()

        // Degree ticks along ring
        if (ring.ticks > 0) {
          ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${rAlpha * 0.55})`
          ctx.lineWidth = Math.max(0.6, lw * 0.65)
          ctx.beginPath()
          for (let t = 0; t < ring.ticks; t++) {
            const a = rotAngle + (t / ring.ticks) * Math.PI * 2
            const rInner = ring.radius * 0.965
            const rOuter = ring.radius * (t % 4 === 0 ? 1.045 : 1.015)
            const p0 = rotateAxis([Math.cos(a) * rInner, 0, Math.sin(a) * rInner], ring.tiltX, ring.tiltZ)
            const p1 = rotateAxis([Math.cos(a) * rOuter, 0, Math.sin(a) * rOuter], ring.tiltX, ring.tiltZ)
            project(p0[0], p0[1], p0[2], tmp, 0)
            ctx.moveTo(tmp[0], tmp[1])
            project(p1[0], p1[1], p1[2], tmp, 0)
            ctx.lineTo(tmp[0], tmp[1])
          }
          ctx.stroke()
        }
      }

      // =========================================================================
      // LAYER 5: Floating 3D Holographic Glass Shards & Data Fragments
      // =========================================================================
      ctx.save()
      ctx.globalCompositeOperation = 'source-over'
      for (let si = 0; si < geo.shards.length; si++) {
        const sh = geo.shards[si]
        const dAng = time * sh.driftOmega
        const cda = Math.cos(dAng)
        const sda = Math.sin(dAng)
        const rPulse = 1 + Math.sin(time * 1.1 + sh.driftPhase) * sh.radialAmp

        let avgZ = 0
        for (let ci = 0; ci < 4; ci++) {
          const pt = sh.corners[ci]
          const rx = (pt[0] * cda + pt[2] * sda) * rPulse
          const ry = pt[1] * rPulse
          const rz = (-pt[0] * sda + pt[2] * cda) * rPulse
          project(rx, ry, rz, shardProj[ci], 0)
          avgZ += shardProj[ci][2]
        }
        avgZ *= 0.25

        const depthF = Math.min(1, Math.max(0.22, (avgZ + 1.35) / 2.7))
        const hlBoost = sh.anchorIdx >= 0 ? anim.hl[sh.anchorIdx] * sh.anchorW * 0.65 : 0
        const finBoost = sh.kind === 'fin' ? 1.28 : 0.95
        const fillAlpha = Math.min(0.28, (0.065 + depthF * 0.08 + hlBoost * 0.08) * finBoost * anim.energy)
        const edgeAlpha = Math.min(0.95, (0.28 + depthF * 0.52 + hlBoost * 0.45) * finBoost * anim.energy)

        ctx.beginPath()
        ctx.moveTo(shardProj[0][0], shardProj[0][1])
        ctx.lineTo(shardProj[1][0], shardProj[1][1])
        ctx.lineTo(shardProj[2][0], shardProj[2][1])
        ctx.lineTo(shardProj[3][0], shardProj[3][1])
        ctx.closePath()

        // Cool-ice glass tint on data plates (matches reference shards) blended with warm amber in error/active
        ctx.fillStyle =
          anim.danger > 0.4
            ? `rgba(255,110,80,${fillAlpha})`
            : `rgba(175,205,245,${fillAlpha * 0.85})`
        ctx.fill()

        ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${edgeAlpha})`
        ctx.lineWidth = Math.max(0.6, lw * (sh.kind === 'fin' ? 0.95 : 0.72))
        ctx.stroke()

        // Internal micro data bars inside larger / foreground shards
        if (depthF > 0.35 && sh.bars > 0) {
          ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${edgeAlpha * 0.55})`
          ctx.lineWidth = Math.max(0.5, lw * 0.55)
          ctx.beginPath()
          for (let b = 1; b <= sh.bars; b++) {
            const frac = b / (sh.bars + 1)
            const c0 = sh.corners[0]
            const c3 = sh.corners[3]
            const c1 = sh.corners[1]
            const c2 = sh.corners[2]
            const lx0 = c0[0] + (c3[0] - c0[0]) * frac
            const ly0 = c0[1] + (c3[1] - c0[1]) * frac
            const lz0 = c0[2] + (c3[2] - c0[2]) * frac
            const rx0 = c1[0] + (c2[0] - c1[0]) * frac
            const ry0 = c1[1] + (c2[1] - c1[1]) * frac
            const rz0 = c1[2] + (c2[2] - c1[2]) * frac
            // Shorten bar width nicely inside plate margins
            const mx0 = lx0 + (rx0 - lx0) * 0.14
            const my0 = ly0 + (ry0 - ly0) * 0.14
            const mz0 = lz0 + (rz0 - lz0) * 0.14
            const mx1 = lx0 + (rx0 - lx0) * (0.55 + ((b * 17) % 30) / 100)
            const my1 = ly0 + (ry0 - ly0) * (0.55 + ((b * 17) % 30) / 100)
            const mz1 = lz0 + (rz0 - lz0) * (0.55 + ((b * 17) % 30) / 100)
            project((mx0 * cda + mz0 * sda) * rPulse, my0 * rPulse, (-mx0 * sda + mz0 * cda) * rPulse, barL, 0)
            project((mx1 * cda + mz1 * sda) * rPulse, my1 * rPulse, (-mx1 * sda + mz1 * cda) * rPulse, barR, 0)
            ctx.moveTo(barL[0], barL[1])
            ctx.lineTo(barR[0], barR[1])
          }
          ctx.stroke()
        }
      }
      ctx.restore()

      // =========================================================================
      // LAYER 6A: Illuminated Circuit Nodes (~2,200+)
      // =========================================================================
      ctx.globalCompositeOperation = 'lighter'
      if (dot && glow) {
        for (let k2 = 0; k2 < geo.nodes.length; k2++) {
          const i = geo.nodes[k2]
          const lv = light[i]
          if (lv < 0.08) continue
          const flick = 0.82 + 0.18 * Math.sin(time * 2.5 + geo.nodePhase[k2])
          const size = geo.nodeSize[k2] * lw * (1.1 + lv * 1.15)
          ctx.globalAlpha = Math.min(0.95, lv * 1.02 * flick)
          ctx.drawImage(dot, proj[i * 3] - size, proj[i * 3 + 1] - size, size * 2, size * 2)
          if (lv > 0.65 && geo.nodeSize[k2] > 1.45) {
            const gs = size * 3.0
            ctx.globalAlpha = Math.min(0.45, (lv - 0.5) * flick)
            ctx.drawImage(glow, proj[i * 3] - gs, proj[i * 3 + 1] - gs, gs * 2, gs * 2)
          }
        }
      }

      // =========================================================================
      // LAYER 6B: Traveling Synaptic Circuit & Orbital Ring Pulses
      // =========================================================================
      const want = {
        tract: Math.round(anim.tractPulses),
        fiber: Math.round(anim.fiberPulses),
        ring: Math.round(anim.ringPulses),
      }
      let tractCount = 0
      let fiberCount = 0
      let ringCount = 0
      for (const p of pulses) {
        if (p.kind === 'tract') tractCount++
        else if (p.kind === 'fiber') fiberCount++
        else ringCount++
      }
      if (!live.current.paused) {
        if (tractCount < want.tract && Math.random() < Math.min(1, dt * 28)) spawn('tract', 1)
        if (fiberCount < want.fiber && Math.random() < Math.min(1, dt * 18)) spawn('fiber', anim.fiberDir)
        if (ringCount < want.ring && Math.random() < Math.min(1, dt * 16)) spawn('ring', 1)
      }
      if (glow) {
        for (let pi = pulses.length - 1; pi >= 0; pi--) {
          const p = pulses[pi]
          if (!live.current.paused) {
            p.t += dt * p.speed * anim.speed * 1.45 * motionScale
          }
          if (p.t >= 1) {
            pulses.splice(pi, 1)
            continue
          }
          const ease = p.t < 0.14 ? p.t / 0.14 : p.t > 0.86 ? (1 - p.t) / 0.14 : 1
          const tail = 5
          for (let s = 0; s < tail; s++) {
            const tt = p.t - s * 0.017
            if (tt < 0) break
            let x = 0
            let y = 0
            if (p.kind === 'tract') {
              const tr = geo.tracts[p.idx]
              const tp = p.dir === 1 ? tt : 1 - tt
              const f = tp * (tr.len - 1)
              const i0 = tr.start + Math.floor(f)
              const i1 = Math.min(tr.start + tr.len - 1, i0 + 1)
              const fr = f - Math.floor(f)
              x = proj[i0 * 3] + (proj[i1 * 3] - proj[i0 * 3]) * fr
              y = proj[i0 * 3 + 1] + (proj[i1 * 3 + 1] - proj[i0 * 3 + 1]) * fr
            } else if (p.kind === 'fiber') {
              const fb = geo.fibers[p.idx]
              fiberPt(fb, p.dir === 1 ? tt : 1 - tt, tmp)
              x = tmp[0]
              y = tmp[1]
            } else {
              const rng = geo.rings[p.idx]
              const a = rng.phase + time * rng.omega + (p.dir === 1 ? tt : 1 - tt) * Math.PI * 2
              const rp = rotateAxis([Math.cos(a) * rng.radius, 0, Math.sin(a) * rng.radius], rng.tiltX, rng.tiltZ)
              project(rp[0], rp[1], rp[2], tmp, 0)
              x = tmp[0]
              y = tmp[1]
            }
            const a = ease * (1 - s / tail)
            const gs = lw * (s === 0 ? 6.4 : 4.0 - s * 0.45)
            ctx.globalAlpha = Math.min(1, a * 0.92)
            ctx.drawImage(glow, x - gs, y - gs, gs * 2, gs * 2)
          }
        }
      }

      // =========================================================================
      // LAYER 2B: Brilliant Controlled Central Energy Nucleus
      // =========================================================================
      project(CORE[0], CORE[1], CORE[2], tmp, 0)
      const coreX = tmp[0]
      const coreY = tmp[1]
      const ci =
        anim.core *
        (1 +
          life.heartbeat * 0.25 +
          Math.sin((now / 1000) * 1.25 * anim.breath * motionScale) * 0.065 +
          life.awareness * 0.08 +
          life.voice * 0.1)
      const coreHalo = ctx.createRadialGradient(coreX, coreY, 0, coreX, coreY, unit * 0.42)
      coreHalo.addColorStop(0, `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${Math.min(0.88, 0.48 * ci)})`)
      coreHalo.addColorStop(0.24, `rgba(${warmBase[0] | 0},${warmBase[1] | 0},${warmBase[2] | 0},${0.22 * ci})`)
      coreHalo.addColorStop(0.6, `rgba(${deepAmber[0] | 0},${deepAmber[1] | 0},${deepAmber[2] | 0},${0.06 * ci})`)
      coreHalo.addColorStop(1, 'rgba(0,0,0,0)')
      ctx.globalAlpha = 1
      ctx.fillStyle = coreHalo
      ctx.beginPath()
      ctx.arc(coreX, coreY, unit * 0.42, 0, Math.PI * 2)
      ctx.fill()

      // Radial event wave / circulatory pulse ring
      if (ctrl.waveIntensity > 0.01 || life.surge > 0.05) {
        const waveR = ctrl.waveIntensity > 0.01 ? ctrl.waveRadius : 0.08 + Math.min(1, life.beatAge / 1.05) * 1.15
        const waveAlpha = Math.min(
          0.55,
          ctrl.waveIntensity * 0.42 + life.surge * 0.18 * (1 - Math.min(1, life.beatAge / 1.1)),
        )
        if (waveAlpha > 0.01) {
          ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},${waveAlpha})`
          ctx.lineWidth = Math.max(1.2, unit * 0.008)
          ctx.beginPath()
          ctx.arc(coreX, coreY, unit * waveR * 0.82, 0, Math.PI * 2)
          ctx.stroke()
        }
      }

      if (glow) {
        const gs = unit * 0.1 * (0.85 + ci * 0.22)
        ctx.globalAlpha = Math.min(0.95, 0.78 * ci)
        ctx.drawImage(glow, coreX - gs, coreY - gs, gs * 2, gs * 2)

        // Controlled diagonal plasma lens flare echoing the sweeping orbital ribbon
        ctx.save()
        ctx.translate(coreX, coreY)
        ctx.rotate(-0.46)
        ctx.scale(1, 0.04)
        const st = unit * 0.44 * (0.7 + ci * 0.3)
        ctx.globalAlpha = 0.28 * ci
        ctx.drawImage(glow, -st, -st, st * 2, st * 2)
        ctx.restore()
      }

      // =========================================================================
      // LAYER 6C: Ambient Bokeh & Floating Particles Around Sphere
      // =========================================================================
      if (dot && bokeh) {
        for (let m = 0; m < geo.motes.length / 4; m++) {
          const mx = geo.motes[m * 4]
          const mz = geo.motes[m * 4 + 2]
          const sp2 = geo.motes[m * 4 + 3]
          let my = geo.motes[m * 4 + 1] + ((now / 1000) * 0.032 * sp2 * motionScale) % 2.35
          if (my > 1.25) my -= 2.35
          project(mx, my, mz, tmp, 0)
          const depth = Math.min(1, Math.max(0, (tmp[2] + 2) / 4))
          const fade = Math.min(1, (1.3 - Math.abs(my - 0.1)) * 1.2)
          ctx.globalAlpha = Math.max(0, 0.34 * depth * fade * anim.energy)
          const isBokeh = m % 4 === 0
          const sz = (isBokeh ? 5.5 : 1.7) + depth * (isBokeh ? 6.5 : 2.1)
          ctx.drawImage(isBokeh ? bokeh : dot, tmp[0] - sz / 2, tmp[1] - sz / 2, sz, sz)
        }
      }

      // =========================================================================
      // INTERACTIVE SUBSYSTEM ANCHORS
      // =========================================================================
      const pa: Array<{ key: string; x: number; y: number; z: number }> = []
      if (anchorList.length) {
        anchorList.slice(0, 6).forEach((a, i) => {
          const g = geo.anchors[i]
          project(g[0], g[1], g[2], tmp, 0)
          pa.push({ key: a.key, x: tmp[0], y: tmp[1], z: tmp[2] })
          const front = Math.min(1, Math.max(0.1, (tmp[2] + 0.4) / 0.9))
          const lv = anim.hl[i]
          ctx.globalCompositeOperation = 'source-over'
          ctx.globalAlpha = (0.38 + lv * 0.62) * front
          ctx.strokeStyle = `rgba(${goldBright[0] | 0},${goldBright[1] | 0},${goldBright[2] | 0},0.92)`
          ctx.lineWidth = 1
          ctx.beginPath()
          ctx.arc(tmp[0], tmp[1], 4 + lv * 4.5, 0, Math.PI * 2)
          ctx.stroke()
          ctx.fillStyle = animTheme >= 0.5 ? 'rgba(220,248,255,1)' : 'rgba(255,244,215,1)'
          ctx.beginPath()
          ctx.arc(tmp[0], tmp[1], 1.5 + lv * 1.1, 0, Math.PI * 2)
          ctx.fill()
        })
      }
      projectedAnchors.current = pa

      ctx.globalAlpha = 1
      ctx.globalCompositeOperation = 'source-over'
    }

    redrawRef.current = () => draw(performance.now())

    const loop = (now: number) => {
      draw(now)
      if (visible) raf = requestAnimationFrame(loop)
    }
    const start = () => {
      cancelAnimationFrame(raf)
      t0 = performance.now()
      raf = requestAnimationFrame(loop)
    }

    let io: IntersectionObserver | null = null
    if (typeof IntersectionObserver !== 'undefined') {
      io = new IntersectionObserver((entries) => {
        const v = entries.some((e) => e.isIntersecting)
        if (v !== visible) {
          visible = v
          if (visible) start()
        }
      })
      io.observe(wrap)
    }
    const onVis = () => {
      visible = document.visibilityState !== 'hidden'
      if (visible) start()
    }
    document.addEventListener('visibilitychange', onVis)

    start()
    return () => {
      cancelAnimationFrame(raf)
      ro?.disconnect()
      io?.disconnect()
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [geo, variant])

  useEffect(() => {
    ctrlRef.current?.setBaseState(state)
    redrawRef.current()
  }, [state, highlight])

  useEffect(() => {
    ctrlRef.current?.setIntelligenceMode(intelligenceMode)
  }, [intelligenceMode])

  useEffect(() => {
    ctrlRef.current?.setAbliterated(abliterated)
  }, [abliterated])

  useEffect(() => {
    if (eventSignal) ctrlRef.current?.dispatch(eventSignal)
  }, [eventSignal])

  const interactive = variant === 'hero'

  const hitTest = (x: number, y: number): string | null => {
    let best: string | null = null
    let bd = 20
    for (const a of projectedAnchors.current) {
      if (a.z < -0.3) continue
      const d = Math.hypot(a.x - x, a.y - y)
      if (d < bd) {
        bd = d
        best = a.key
      }
    }
    return best
  }

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const x = e.clientX - rect.left
    const y = e.clientY - rect.top
    const c = cam.current
    if (c.dragging) {
      const dx = e.clientX - c.lastX
      const dy = e.clientY - c.lastY
      c.moved += Math.abs(dx) + Math.abs(dy)
      c.yaw += dx * 0.008
      c.vYaw = dx * 0.5
      c.pitch = Math.max(-0.22, Math.min(0.62, c.pitch + dy * 0.005))
      c.lastX = e.clientX
      c.lastY = e.clientY
      return
    }
    c.tpx = (x / Math.max(1, rect.width) - 0.5) * 2
    c.tpy = (y / Math.max(1, rect.height) - 0.5) * 2
    ctrlRef.current?.notice(0.45)
    if (anchors?.length) {
      const hit = hitTest(x, y)
      if (hit !== hovered) {
        setHovered(hit)
        onAnchorHover?.(hit)
      }
      setHoverPos(hit ? { x, y } : null)
    }
  }

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const c = cam.current
    c.dragging = true
    c.moved = 0
    c.lastX = e.clientX
    c.lastY = e.clientY
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId)
    } catch {
      /* ignore */
    }
  }

  const endDrag = () => {
    cam.current.dragging = false
  }

  const onClick = () => {
    if (cam.current.moved > 6) return
    if (hovered && onAnchorClick) onAnchorClick(hovered)
  }

  const hoveredLabel = anchors?.find((a) => a.key === hovered)?.label

  return (
    <div
      ref={wrapRef}
      className={`relative w-full h-full ${variant === 'hero' ? 'min-h-[320px]' : 'min-h-[200px]'} ${className}`}
    >
      <canvas
        ref={canvasRef}
        role="img"
        aria-label={ariaLabel}
        className={`block w-full h-full ${
          interactive ? (hovered ? 'cursor-pointer' : 'cursor-grab active:cursor-grabbing') : 'pointer-events-none'
        } touch-none`}
        onPointerMove={interactive ? onPointerMove : undefined}
        onPointerDown={interactive ? onPointerDown : undefined}
        onPointerUp={interactive ? endDrag : undefined}
        onPointerCancel={interactive ? endDrag : undefined}
        onPointerLeave={
          interactive
            ? () => {
                endDrag()
                cam.current.tpx = 0
                cam.current.tpy = 0
                if (hovered) {
                  setHovered(null)
                  onAnchorHover?.(null)
                }
                setHoverPos(null)
              }
            : undefined
        }
        onClick={interactive ? onClick : undefined}
      />
      {interactive && hoveredLabel && hoverPos && (
        <div
          className="pointer-events-none absolute z-10 -translate-x-1/2 -translate-y-[calc(100%+14px)] whitespace-nowrap rounded-md bg-[#15131c]/95 px-2.5 py-1 text-[12px] text-white/90 shadow-lg ring-1 ring-white/10"
          style={{ left: hoverPos.x, top: hoverPos.y }}
        >
          {hoveredLabel}
        </div>
      )}
    </div>
  )
}

export default NeuralCoreFallback
