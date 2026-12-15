import * as THREE from 'three'
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js'
import { mergeVertices } from 'three/examples/jsm/utils/BufferGeometryUtils.js'
import { runSandboxedJS } from './figure3dInterpreter'

export const MAX_VERTICES = 120000
const MAX_PARTS = 220
const MAX_LABELS = 14
const MAX_TICKS = 12

const num = (v: unknown, d: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : d)
const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v))
const posNum = (v: unknown, d: number): number => Math.max(1e-4, num(v, d))
const r3 = (v: number): number => Math.round(v * 1000) / 1000

const vec3 = (p: unknown): THREE.Vector3 | null => {
  if (Array.isArray(p) && p.length >= 3 && typeof p[0] === 'number' && typeof p[1] === 'number' && typeof p[2] === 'number' &&
    Number.isFinite(p[0]) && Number.isFinite(p[1]) && Number.isFinite(p[2])) {
    return new THREE.Vector3(p[0], p[1], p[2])
  }
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    const o = p as Record<string, unknown>
    if (typeof o.x === 'number' && typeof o.y === 'number' && typeof o.z === 'number' &&
      Number.isFinite(o.x) && Number.isFinite(o.y) && Number.isFinite(o.z)) {
      return new THREE.Vector3(o.x, o.y, o.z)
    }
  }
  return null
}

const arr3 = (p: unknown, fallback: [number, number, number] | null = null): [number, number, number] | null => {
  if (Array.isArray(p) && p.length >= 3 && typeof p[0] === 'number' && typeof p[1] === 'number' && typeof p[2] === 'number' &&
    Number.isFinite(p[0]) && Number.isFinite(p[1]) && Number.isFinite(p[2])) {
    return [p[0], p[1], p[2]]
  }
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    const o = p as Record<string, unknown>
    if (typeof o.x === 'number' && typeof o.y === 'number' && typeof o.z === 'number' &&
      Number.isFinite(o.x) && Number.isFinite(o.y) && Number.isFinite(o.z)) {
      return [o.x, o.y, o.z]
    }
  }
  return fallback
}

const vec2 = (p: unknown): THREE.Vector2 | null =>
  Array.isArray(p) && p.length >= 2 && typeof p[0] === 'number' && typeof p[1] === 'number' &&
  Number.isFinite(p[0]) && Number.isFinite(p[1])
    ? new THREE.Vector2(p[0], p[1])
    : null

const AXES_MAP: Record<string, [number, number, number]> = {
  x: [1, 0, 0],
  y: [0, 1, 0],
  z: [0, 0, 1],
}

export function parseKernelAxis(axis: unknown): THREE.Vector3 | null {
  if (typeof axis === 'string') {
    const m = /^\s*([+-]?)\s*([xyz])\s*$/i.exec(axis)
    if (!m) return null
    const a = AXES_MAP[m[2].toLowerCase()]
    return new THREE.Vector3(a[0], a[1], a[2]).multiplyScalar(m[1] === '-' ? -1 : 1)
  }
  const v = vec3(axis)
  return v && v.lengthSq() > 1e-12 ? v.normalize() : null
}

function turnTo(geometry: THREE.BufferGeometry, axis: unknown, natural: 'x' | 'y' | 'z' = 'y'): THREE.BufferGeometry {
  const to = parseKernelAxis(axis)
  const from = new THREE.Vector3(...AXES_MAP[natural])
  if (!to || to.distanceToSquared(from) < 1e-12) return geometry
  return geometry.applyQuaternion(new THREE.Quaternion().setFromUnitVectors(from, to))
}

function roundCorner(points: Array<[number, number]>, prev: [number, number], corner: [number, number], next: [number, number], b: number) {
  const ax = prev[0] - corner[0]
  const ay = prev[1] - corner[1]
  const bx = next[0] - corner[0]
  const by = next[1] - corner[1]
  const la = Math.hypot(ax, ay) || 1
  const lb = Math.hypot(bx, by) || 1
  const sx = corner[0] + (ax / la) * b
  const sy = corner[1] + (ay / la) * b
  const ex = corner[0] + (bx / lb) * b
  const ey = corner[1] + (by / lb) * b
  const steps = 4
  for (let i = 0; i <= steps; i++) {
    const t = i / steps
    const u = 1 - t
    points.push([
      u * u * sx + 2 * u * t * corner[0] + t * t * ex,
      u * u * sy + 2 * u * t * corner[1] + t * t * ey,
    ])
  }
}

function roundOutline(outline: Array<[number, number]>, rounded: number[], b: number): THREE.Vector2[] {
  const points: Array<[number, number]> = []
  outline.forEach((p, i) => {
    if (rounded.includes(i) && i > 0 && i < outline.length - 1) {
      roundCorner(points, outline[i - 1], p, outline[i + 1], b)
    } else {
      points.push(p)
    }
  })
  return points.map(([x, y]) => new THREE.Vector2(Math.max(0, x), y))
}

export function mergeKernelGeometries(geometries: THREE.BufferGeometry[]): THREE.BufferGeometry {
  const positions: number[] = []
  const normals: number[] = []
  const uvs: number[] = []
  const indices: number[] = []

  for (const g of geometries) {
    if (!g.attributes.normal) g.computeVertexNormals()
    const base = positions.length / 3
    const p = g.attributes.position
    const n = g.attributes.normal
    const uv = g.attributes.uv
    for (let i = 0; i < p.count; i++) {
      positions.push(p.getX(i), p.getY(i), p.getZ(i))
      normals.push(n.getX(i), n.getY(i), n.getZ(i))
      uvs.push(uv ? uv.getX(i) : 0, uv ? uv.getY(i) : 0)
    }
    if (g.index) {
      const idx = g.index.array
      for (let i = 0; i < idx.length; i++) indices.push(base + idx[i])
    } else {
      for (let i = 0; i < p.count; i++) indices.push(base + i)
    }
  }

  const out = new THREE.BufferGeometry()
  out.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
  out.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3))
  out.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2))
  out.setIndex(indices)
  return out
}

export function rewindGeometry(g: THREE.BufferGeometry): THREE.BufferGeometry {
  if (g.index) {
    const idx = g.index.array as Uint16Array | Uint32Array
    for (let i = 0; i + 2 < idx.length; i += 3) {
      const tmp = idx[i + 1]
      idx[i + 1] = idx[i + 2]
      idx[i + 2] = tmp
    }
    g.index.needsUpdate = true
    return g
  }
  for (const name of Object.keys(g.attributes)) {
    const attr = g.attributes[name]
    const size = attr.itemSize
    const array = attr.array as Float32Array
    for (let v = 0; v + 2 < attr.count; v += 3) {
      for (let k = 0; k < size; k++) {
        const one = (v + 1) * size + k
        const two = (v + 2) * size + k
        const tmp = array[one]
        array[one] = array[two]
        array[two] = tmp
      }
    }
    attr.needsUpdate = true
  }
  return g
}

export function orientSurfaceShell(g: THREE.BufferGeometry, rows: THREE.Vector3[][], columns: number): void {
  const lastRow = rows.length - 1
  const lastCol = columns - 1
  const wrapsU = rows.every((row) => row[0].equals(row[lastCol]))
  const wrapsV = rows[0].slice(0, columns).every((p, i) => p.equals(rows[lastRow][i]))
  if (!wrapsU && !wrapsV) return

  let farRing: THREE.Vector3[] | undefined
  if (!(wrapsU && wrapsV)) {
    const ringAt = wrapsU ? (j: number) => rows[j].slice(0, columns) : (i: number) => rows.map((row) => row[i])
    const last = wrapsU ? lastRow : lastCol
    const extent = (ring: THREE.Vector3[]) => new THREE.Box3().setFromPoints(ring).getSize(new THREE.Vector3()).length()
    const middleWidth = extent(ringAt(Math.floor(last / 2)))
    farRing = ringAt(last)
    if (middleWidth === 0 || Math.max(extent(ringAt(0)), extent(farRing)) > 0.1 * middleWidth) return
  }

  const origin = rows[0][0]
  const a = new THREE.Vector3()
  const b = new THREE.Vector3()
  const c = new THREE.Vector3()
  let sum = 0
  let magnitude = 0
  const accumulate = (p: THREE.Vector3, q: THREE.Vector3, r: THREE.Vector3) => {
    const volume = a.subVectors(p, origin).dot(b.subVectors(q, origin).cross(c.subVectors(r, origin)))
    sum += volume
    magnitude += Math.abs(volume)
  }
  const index = g.index?.array
  if (!index) return
  const point = (idx: number) => rows[Math.floor(idx / columns)][idx % columns]
  for (let i = 0; i < index.length; i += 3) {
    accumulate(point(index[i]), point(index[i + 1]), point(index[i + 2]))
  }
  if (farRing) {
    for (let i = 1; i + 1 < farRing.length; i++) {
      if (wrapsU) accumulate(farRing[0], farRing[i + 1], farRing[i])
      else accumulate(farRing[0], farRing[i], farRing[i + 1])
    }
  }
  if (sum < -1e-10 * magnitude) rewindGeometry(g)
}

/**
 * Blender-style Solidify modifier: offsets a surface inward along welded area-weighted vertex normals
 * and stitches boundary rims so open shells & cutaways have real wall thickness.
 */
export function solidifyGeometry(g: THREE.BufferGeometry, thickness: number): THREE.BufferGeometry {
  if (!g.attributes.normal) g.computeVertexNormals()
  const p = g.attributes.position
  const count = p.count
  const index = g.index ? Array.from(g.index.array) : Array.from({ length: count }, (_, i) => i)
  const triangles = index.length - (index.length % 3)

  const ids = new Uint32Array(count)
  const keys = new Map<string, number>()
  const welded: Array<[number, number, number, number, number, number]> = []
  for (let i = 0; i < count; i++) {
    const key = `${Math.round(p.getX(i) * 1e5)},${Math.round(p.getY(i) * 1e5)},${Math.round(p.getZ(i) * 1e5)}`
    let id = keys.get(key)
    if (id === undefined) {
      id = welded.length
      keys.set(key, id)
      welded.push([p.getX(i), p.getY(i), p.getZ(i), 0, 0, 0])
    }
    ids[i] = id
  }
  for (let t = 0; t < triangles; t += 3) {
    const a = welded[ids[index[t]]]
    const b = welded[ids[index[t + 1]]]
    const c = welded[ids[index[t + 2]]]
    const ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2]
    const vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2]
    const nx = uy * vz - uz * vy
    const ny = uz * vx - ux * vz
    const nz = ux * vy - uy * vx
    for (const w of [a, b, c]) {
      w[3] += nx
      w[4] += ny
      w[5] += nz
    }
  }
  for (const w of welded) {
    const len = Math.hypot(w[3], w[4], w[5]) || 1
    w[3] /= len
    w[4] /= len
    w[5] /= len
  }
  const inward = (w: [number, number, number, number, number, number]): [number, number, number] => [
    w[0] - w[3] * thickness,
    w[1] - w[4] * thickness,
    w[2] - w[5] * thickness,
  ]

  const inner = g.clone()
  const ip = inner.attributes.position
  const inn = inner.attributes.normal
  for (let i = 0; i < count; i++) {
    const pt = inward(welded[ids[i]])
    ip.setXYZ(i, pt[0], pt[1], pt[2])
    inn.setXYZ(i, -inn.getX(i), -inn.getY(i), -inn.getZ(i))
  }
  ip.needsUpdate = true
  inn.needsUpdate = true
  rewindGeometry(inner)

  const edges = new Map<number, [number, number, number]>()
  for (let t = 0; t < triangles; t += 3) {
    for (let k = 0; k < 3; k++) {
      const a = ids[index[t + k]]
      const b = ids[index[t + ((k + 1) % 3)]]
      if (a === b) continue
      const key = a < b ? a * welded.length + b : b * welded.length + a
      const e = edges.get(key)
      if (e) e[2]++
      else edges.set(key, [a, b, 1])
    }
  }
  const rim: number[] = []
  for (const [a, b, uses] of edges.values()) {
    if (uses !== 1) continue
    const A = welded[a]
    const B = welded[b]
    const Ai = inward(A)
    const Bi = inward(B)
    rim.push(
      A[0], A[1], A[2], Ai[0], Ai[1], Ai[2], Bi[0], Bi[1], Bi[2],
      A[0], A[1], A[2], Bi[0], Bi[1], Bi[2], B[0], B[1], B[2],
    )
  }
  const pieces: THREE.BufferGeometry[] = [g, inner]
  if (rim.length > 0) {
    const r = new THREE.BufferGeometry()
    r.setAttribute('position', new THREE.Float32BufferAttribute(rim, 3))
    r.computeVertexNormals()
    pieces.push(r)
  }
  return mergeKernelGeometries(pieces)
}

/**
 * Surface Nets SDF metaball mesher for organic shapes (`blob({ balls, sticks, blend })`).
 */
export function buildSoftMetaballGeometry(o: Record<string, unknown>): THREE.BufferGeometry | null {
  const SOFT_STRIDE = 13
  const list: number[][] = []
  const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

  const balls = Array.isArray(o.balls) ? o.balls.slice(0, 64) : []
  for (const b of balls) {
    const v = Array.isArray(b)
      ? b
      : b && typeof b === 'object'
        ? [...(Array.isArray((b as Record<string, unknown>).at) ? ((b as Record<string, unknown>).at as number[]) : [0, 0, 0]), (b as Record<string, unknown>).r]
        : null
    if (v && v.length >= 4 && v.slice(0, 4).every(finite) && (v[3] as number) > 0) {
      list.push([0, v[0] as number, v[1] as number, v[2] as number, 0, 0, 0, 0, v[3] as number, v[3] as number])
    }
  }

  const sticks = Array.isArray(o.sticks) ? o.sticks.slice(0, 64) : []
  for (const s of sticks) {
    let v: unknown[] | null = null
    if (Array.isArray(s) && s.length >= 7 && typeof s[0] === 'number') v = s
    else if (Array.isArray(s) && Array.isArray(s[0]) && Array.isArray(s[1])) v = [...s[0], ...s[1], s[2], s[3]]
    else if (s && typeof s === 'object' && Array.isArray((s as Record<string, unknown>).from) && Array.isArray((s as Record<string, unknown>).to)) {
      const so = s as Record<string, unknown>
      v = [...(so.from as number[]), ...(so.to as number[]), so.r, so.r2]
    }
    if (!v || !v.slice(0, 7).every(finite) || (v[6] as number) <= 0) continue
    const r1 = v[6] as number
    const r2 = finite(v[7]) && v[7] > 0 ? v[7] : r1
    const dx = (v[3] as number) - (v[0] as number)
    const dy = (v[4] as number) - (v[1] as number)
    const dz = (v[5] as number) - (v[2] as number)
    const dd = dx * dx + dy * dy + dz * dz
    list.push([1, v[0] as number, v[1] as number, v[2] as number, dx, dy, dz, dd > 1e-12 ? 1 / dd : 0, r1, r2])
  }

  if (!list.length) return null
  const count = list.length
  const P = new Float64Array(count * SOFT_STRIDE)
  let meanRadius = 0
  const lo = [Infinity, Infinity, Infinity]
  const hi = [-Infinity, -Infinity, -Infinity]
  list.forEach((q, i) => {
    for (let j = 0; j < 10; j++) P[i * SOFT_STRIDE + j] = q[j]
    const reach = Math.max(q[8], q[9])
    P[i * SOFT_STRIDE + 10] = reach
    meanRadius += (q[8] + q[9]) / 2
    for (let a = 0; a < 3; a++) {
      lo[a] = Math.min(lo[a], q[1 + a] - reach, q[1 + a] + q[4 + a] - reach)
      hi[a] = Math.max(hi[a], q[1 + a] + reach, q[1 + a] + q[4 + a] + reach)
    }
  })
  meanRadius /= count
  const k = clamp(num(o.blend, meanRadius * 0.5), 0, meanRadius * 4)
  const quarterK = k * 0.25
  const invK = k > 0 ? 1 / k : 0
  const everyone = Int32Array.from({ length: count }, (_, i) => i)
  let only = everyone
  let onlyCount = count

  const field = (x: number, y: number, z: number): number => {
    let best = 1e9
    for (let j = 0; j < onlyCount; j++) {
      const off = only[j] * SOFT_STRIDE
      const px = x - P[off + 1]
      const py = y - P[off + 2]
      const pz = z - P[off + 3]
      let d: number
      if (P[off] === 0) {
        d = Math.sqrt(px * px + py * py + pz * pz) - P[off + 8]
      } else {
        const dx = P[off + 4], dy = P[off + 5], dz = P[off + 6]
        let h = (px * dx + py * dy + pz * dz) * P[off + 7]
        h = h < 0 ? 0 : h > 1 ? 1 : h
        const qx = px - dx * h, qy = py - dy * h, qz = pz - dz * h
        d = Math.sqrt(qx * qx + qy * qy + qz * qz) - (P[off + 8] + (P[off + 9] - P[off + 8]) * h)
      }
      if (d < best + k) {
        if (k > 0 && best < 1e8) {
          let m = k - (best > d ? best - d : d - best)
          m = m > 0 ? m * invK : 0
          best = (best < d ? best : d) - m * m * quarterK
        } else if (d < best) {
          best = d
        }
      }
    }
    return best
  }

  const margin = k * 0.3 + meanRadius * 0.15
  for (let a = 0; a < 3; a++) {
    lo[a] -= margin
    hi[a] += margin
  }
  let rate = 1
  for (const q of list) {
    if (q[0] === 1 && q[7] > 0) rate = Math.max(rate, Math.sqrt(1 + (q[9] - q[8]) * (q[9] - q[8]) * q[7]))
  }
  rate *= 1.05

  const lists = [0, 1, 2, 3, 4, 5].map(() => new Int32Array(count))
  const listCounts = new Int32Array(6)
  const nearCentre = new Float64Array(count)
  const focus = (depth: number, x: number, y: number, z: number, reach: number) => {
    const from = depth === 0 ? everyone : lists[depth - 1]
    const fromCount = depth === 0 ? count : listCounts[depth - 1]
    let best = 1e9
    for (let j = 0; j < fromCount; j++) {
      const off = from[j] * SOFT_STRIDE
      const px = x - P[off + 1], py = y - P[off + 2], pz = z - P[off + 3]
      let d: number
      if (P[off] === 0) {
        d = Math.sqrt(px * px + py * py + pz * pz) - P[off + 8]
      } else {
        let h = (px * P[off + 4] + py * P[off + 5] + pz * P[off + 6]) * P[off + 7]
        h = h < 0 ? 0 : h > 1 ? 1 : h
        const qx = px - P[off + 4] * h, qy = py - P[off + 5] * h, qz = pz - P[off + 6] * h
        d = Math.sqrt(qx * qx + qy * qy + qz * qz) - (P[off + 8] + (P[off + 9] - P[off + 8]) * h)
      }
      nearCentre[j] = d
      if (d < best) best = d
    }
    const into = lists[depth]
    const cutoff = best + 2 * rate * reach + k
    let n = 0
    for (let j = 0; j < fromCount; j++) if (nearCentre[j] < cutoff) into[n++] = from[j]
    listCounts[depth] = n
    only = into
    onlyCount = n
  }

  const span = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
  const step = Math.max(1e-4, span / 48)
  const nx = Math.max(2, Math.ceil((hi[0] - lo[0]) / step) + 1)
  const ny = Math.max(2, Math.ceil((hi[1] - lo[1]) / step) + 1)
  const nz = Math.max(2, Math.ceil((hi[2] - lo[2]) / step) + 1)
  const cx = nx - 1
  const cy = ny - 1
  const cz = nz - 1

  const values = new Float32Array(nx * ny * nz)
  const sampled = new Uint8Array(nx * ny * nz)
  const sample = (x: number, y: number, z: number) => {
    const i = x + nx * (y + ny * z)
    if (!sampled[i]) {
      values[i] = field(lo[0] + x * step, lo[1] + y * step, lo[2] + z * step)
      sampled[i] = 1
    }
    return values[i]
  }
  const cellPoint = new Int32Array(cx * cy * cz).fill(-1)
  const positions: number[] = []
  const normals: number[] = []
  const crossed: number[] = []
  const indices: number[] = []
  const corner = new Float64Array(8)
  const EDGE_A = [0, 2, 4, 6, 0, 1, 4, 5, 0, 1, 2, 3]
  const EDGE_B = [1, 3, 5, 7, 2, 3, 6, 7, 4, 5, 6, 7]
  const e = step * 0.5

  const crossCell = (x: number, y: number, z: number) => {
    let sx = 0, sy = 0, sz = 0, crossings = 0
    for (let m = 0; m < 12; m++) {
      const a = EDGE_A[m], b = EDGE_B[m]
      const va = corner[a], vb = corner[b]
      if ((va < 0) === (vb < 0)) continue
      const t = va / (va - vb)
      sx += (a & 1) + ((b & 1) - (a & 1)) * t
      sy += ((a >> 1) & 1) + (((b >> 1) & 1) - ((a >> 1) & 1)) * t
      sz += (a >> 2) + ((b >> 2) - (a >> 2)) * t
      crossings++
    }
    if (crossings === 0) return
    const px = lo[0] + (x + sx / crossings) * step
    const py = lo[1] + (y + sy / crossings) * step
    const pz = lo[2] + (z + sz / crossings) * step
    const ga = field(px + e, py - e, pz - e)
    const gb = field(px - e, py - e, pz + e)
    const gc = field(px - e, py + e, pz - e)
    const gd = field(px + e, py + e, pz + e)
    const gx = ga - gb - gc + gd
    const gy = -ga - gb + gc + gd
    const gz = -ga + gb - gc + gd
    const gl = Math.sqrt(gx * gx + gy * gy + gz * gz) || 1
    cellPoint[x + cx * (y + cy * z)] = positions.length / 3
    positions.push(px, py, pz)
    normals.push(gx / gl, gy / gl, gz / gl)
    crossed.push(x, y, z)
  }

  const visit = (x0: number, y0: number, z0: number, size: number, depth: number) => {
    const x1 = Math.min(x0 + size, cx)
    const y1 = Math.min(y0 + size, cy)
    const z1 = Math.min(z0 + size, cz)
    if (x0 >= x1 || y0 >= y1 || z0 >= z1) return
    const dx = x1 - x0, dy = y1 - y0, dz = z1 - z0
    const halfDiag = 0.5 * step * Math.sqrt(dx * dx + dy * dy + dz * dz)
    if (size > 1) {
      focus(depth, lo[0] + (x0 + x1) * 0.5 * step, lo[1] + (y0 + y1) * 0.5 * step, lo[2] + (z0 + z1) * 0.5 * step, halfDiag + step)
    }
    let inside = 0
    let nearest = 1e9
    for (let c = 0; c < 8; c++) {
      const v = sample(c & 1 ? x1 : x0, (c >> 1) & 1 ? y1 : y0, c >> 2 ? z1 : z0)
      corner[c] = v
      if (v < 0) inside++
      const m = v < 0 ? -v : v
      if (m < nearest) nearest = m
    }
    if (size === 1) {
      if (inside !== 0 && inside !== 8) crossCell(x0, y0, z0)
      return
    }
    if ((inside === 0 || inside === 8) && nearest > halfDiag * rate) return
    const half = size >> 1
    for (let c = 0; c < 8; c++) {
      visit(x0 + (c & 1) * half, y0 + ((c >> 1) & 1) * half, z0 + (c >> 2) * half, half, depth + 1)
    }
  }

  const ROOT = 8
  for (let z = 0; z < cz; z += ROOT) {
    for (let y = 0; y < cy; y += ROOT) {
      for (let x = 0; x < cx; x += ROOT) {
        visit(x, y, z, ROOT, 0)
      }
    }
  }

  const cell = (x: number, y: number, z: number) =>
    x < 0 || y < 0 || z < 0 || x >= cx || y >= cy || z >= cz ? -1 : cellPoint[x + cx * (y + cy * z)]
  const quad = (a: number, b: number, c: number, d: number, outward: boolean) => {
    if (a < 0 || b < 0 || c < 0 || d < 0) return
    if (outward) indices.push(a, b, c, a, c, d)
    else indices.push(a, c, b, a, d, c)
  }

  for (let i = 0; i < crossed.length; i += 3) {
    const x = crossed[i], y = crossed[i + 1], z = crossed[i + 2]
    const base = x + nx * (y + ny * z)
    const here = values[base] < 0
    if ((values[base + 1] < 0) !== here) quad(cell(x, y - 1, z - 1), cell(x, y, z - 1), cell(x, y, z), cell(x, y - 1, z), here)
    if ((values[base + nx] < 0) !== here) quad(cell(x - 1, y, z - 1), cell(x - 1, y, z), cell(x, y, z), cell(x, y, z - 1), here)
    if ((values[base + nx * ny] < 0) !== here) quad(cell(x - 1, y - 1, z), cell(x, y - 1, z), cell(x, y, z), cell(x - 1, y, z), here)
  }

  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3))
  geo.setIndex(indices)
  return geo
}

function arcToShapePath(
  path: THREE.ShapePath,
  x1: number,
  y1: number,
  rxInput: number,
  ryInput: number,
  phi: number,
  large: number,
  sweep: number,
  x2: number,
  y2: number,
  P: (px: number, py: number) => [number, number],
) {
  let rx = rxInput
  let ry = ryInput
  if (!rx || !ry) {
    path.lineTo(...P(x2, y2))
    return
  }
  const cos = Math.cos(phi)
  const sin = Math.sin(phi)
  const dx = (x1 - x2) / 2
  const dy = (y1 - y2) / 2
  const x1p = cos * dx + sin * dy
  const y1p = -sin * dx + cos * dy
  const lambda = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
  if (lambda > 1) {
    rx *= Math.sqrt(lambda)
    ry *= Math.sqrt(lambda)
  }
  const sign = (large ? 1 : 0) === (sweep ? 1 : 0) ? -1 : 1
  const num_ = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
  const den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
  const coef = sign * Math.sqrt(Math.max(0, num_ / (den || 1)))
  const cxp = coef * ((rx * y1p) / ry)
  const cyp = coef * (-(ry * x1p) / rx)
  const cx = cos * cxp - sin * cyp + (x1 + x2) / 2
  const cy = sin * cxp + cos * cyp + (y1 + y2) / 2
  const angle = (ux: number, uy: number, vx: number, vy: number) => Math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
  const t1 = angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
  let dt = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
  if (!sweep && dt > 0) dt -= 2 * Math.PI
  else if (sweep && dt < 0) dt += 2 * Math.PI
  const n = Math.max(1, Math.ceil(Math.abs(dt) / (Math.PI / 2)))
  const step = dt / n
  const k = (4 / 3) * Math.tan(step / 4)
  for (let s = 0; s < n; s++) {
    const a = t1 + s * step
    const b = a + step
    const evalPt = (t: number): [number, number] => [
      cx + rx * Math.cos(t) * cos - ry * Math.sin(t) * sin,
      cy + rx * Math.cos(t) * sin + ry * Math.sin(t) * cos,
    ]
    const deriv = (t: number): [number, number] => [
      -rx * Math.sin(t) * cos - ry * Math.cos(t) * sin,
      -rx * Math.sin(t) * sin + ry * Math.cos(t) * cos,
    ]
    const [ax_, ay_] = evalPt(a)
    const [bx, by] = evalPt(b)
    const [dax, day] = deriv(a)
    const [dbx, dby] = deriv(b)
    path.bezierCurveTo(...P(ax_ + k * dax, ay_ + k * day), ...P(bx - k * dbx, by - k * dby), ...P(bx, by))
  }
}

export function parseSvgPathToShapes(d: string, unit = 0.01): THREE.Shape[] {
  const path = new THREE.ShapePath()
  const tokens = d.slice(0, 20000).match(/[a-zA-Z]|-?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?/g) || []
  let i = 0
  let cmd = ''
  let x = 0, y = 0, sx = 0, sy = 0
  let lastCx: number | null = null
  let lastCy: number | null = null
  let lastKind = ''
  const P = (px: number, py: number): [number, number] => [px * unit, -py * unit]
  const nextNum = () => {
    const t = tokens[i++]
    return t === undefined ? NaN : parseFloat(t)
  }
  const isNum = () => i < tokens.length && !/^[a-zA-Z]$/.test(tokens[i])
  let guard = 0
  while (i < tokens.length && guard++ < 20000) {
    if (/^[a-zA-Z]$/.test(tokens[i])) cmd = tokens[i++]
    else if (!cmd) {
      i++
      continue
    }
    const rel = cmd === cmd.toLowerCase()
    const C = cmd.toUpperCase()
    const ax = (v: number) => (rel ? x + v : v)
    const ay = (v: number) => (rel ? y + v : v)
    if (C === 'Z') {
      if (path.currentPath) path.currentPath.closePath()
      x = sx
      y = sy
      lastKind = 'Z'
      continue
    }
    if (!isNum()) continue
    if (C === 'M') {
      x = ax(nextNum())
      y = ay(nextNum())
      sx = x
      sy = y
      path.moveTo(...P(x, y))
      cmd = rel ? 'l' : 'L'
      lastKind = 'M'
    } else if (C === 'L') {
      x = ax(nextNum())
      y = ay(nextNum())
      path.lineTo(...P(x, y))
      lastKind = 'L'
    } else if (C === 'H') {
      x = rel ? x + nextNum() : nextNum()
      path.lineTo(...P(x, y))
      lastKind = 'L'
    } else if (C === 'V') {
      y = rel ? y + nextNum() : nextNum()
      path.lineTo(...P(x, y))
      lastKind = 'L'
    } else if (C === 'C' || C === 'S') {
      let c1x: number, c1y: number
      if (C === 'C') {
        c1x = ax(nextNum())
        c1y = ay(nextNum())
      } else {
        c1x = lastKind === 'C' && lastCx !== null ? 2 * x - lastCx : x
        c1y = lastKind === 'C' && lastCy !== null ? 2 * y - lastCy : y
      }
      const c2x = ax(nextNum()), c2y = ay(nextNum()), ex = ax(nextNum()), ey = ay(nextNum())
      path.bezierCurveTo(...P(c1x, c1y), ...P(c2x, c2y), ...P(ex, ey))
      lastCx = c2x
      lastCy = c2y
      x = ex
      y = ey
      lastKind = 'C'
    } else if (C === 'Q' || C === 'T') {
      let qx: number, qy: number
      if (C === 'Q') {
        qx = ax(nextNum())
        qy = ay(nextNum())
      } else {
        qx = lastKind === 'Q' && lastCx !== null ? 2 * x - lastCx : x
        qy = lastKind === 'Q' && lastCy !== null ? 2 * y - lastCy : y
      }
      const ex = ax(nextNum()), ey = ay(nextNum())
      path.quadraticCurveTo(...P(qx, qy), ...P(ex, ey))
      lastCx = qx
      lastCy = qy
      x = ex
      y = ey
      lastKind = 'Q'
    } else if (C === 'A') {
      const rx = Math.abs(nextNum())
      const ry = Math.abs(nextNum())
      const rot = (nextNum() * Math.PI) / 180
      const large = nextNum()
      const sweep = nextNum()
      const ex = ax(nextNum())
      const ey = ay(nextNum())
      arcToShapePath(path, x, y, rx, ry, rot, large, sweep, ex, ey, P)
      x = ex
      y = ey
      lastKind = 'A'
    } else {
      i++
    }
    if (!Number.isFinite(x) || !Number.isFinite(y)) break
  }
  return path.toShapes(true)
}

function shapesFromRecipe(o: Record<string, unknown>): THREE.Shape[] {
  if (typeof o.d === 'string' && o.d.trim()) {
    const shapes = parseSvgPathToShapes(o.d, num(o.unit, 0.01))
    if (shapes.length > 0) return shapes
  }
  const pts = (Array.isArray(o.shape) ? o.shape : []).map(vec2).filter((v): v is THREE.Vector2 => Boolean(v)).slice(0, 2000)
  const s = new THREE.Shape(pts.length >= 3 ? pts : [new THREE.Vector2(0, 0), new THREE.Vector2(1, 0), new THREE.Vector2(1, 1)])
  if (Array.isArray(o.holes)) {
    for (const hole of o.holes) {
      const hp = (Array.isArray(hole) ? hole : []).map(vec2).filter((v): v is THREE.Vector2 => Boolean(v))
      if (hp.length >= 3) s.holes.push(new THREE.Path(hp))
    }
  }
  return [s]
}

function buildCrispHollowTube(
  rBottom: number,
  rTop: number,
  innerBottom: number,
  innerTop: number,
  h: number,
  seg: number,
  arcRad: number,
): THREE.BufferGeometry {
  const outer = new THREE.CylinderGeometry(rTop, rBottom, h, seg, 1, true, 0, arcRad)
  outer.computeVertexNormals()

  const inner = rewindGeometry(new THREE.CylinderGeometry(innerTop, innerBottom, h, seg, 1, true, 0, arcRad))
  inner.computeVertexNormals()

  const topCap = new THREE.RingGeometry(Math.max(0.001, innerTop), Math.max(0.002, rTop), seg, 1, 0, arcRad)
  topCap.rotateX(-Math.PI / 2)
  topCap.translate(0, h / 2, 0)
  topCap.computeVertexNormals()

  const botCap = new THREE.RingGeometry(Math.max(0.001, innerBottom), Math.max(0.002, rBottom), seg, 1, 0, arcRad)
  botCap.rotateX(Math.PI / 2)
  botCap.translate(0, -h / 2, 0)
  botCap.computeVertexNormals()

  return mergeKernelGeometries([outer, inner, topCap, botCap])
}

export function buildKernelGeometry(kindRaw: string, recipe: Record<string, unknown>): THREE.BufferGeometry {
  const kind = kindRaw.trim().toLowerCase()
  const bevelOf = (limit: number) => Math.min(Math.max(0, num(recipe.bevel, 0)), limit)
  const latheOf = (points: THREE.Vector2[]) =>
    new THREE.LatheGeometry(
      points,
      clamp(Math.round(num(recipe.seg, 56)), 8, 128),
      0,
      (clamp(num(recipe.arc, 360), 1, 360) * Math.PI) / 180,
    )

  let geo: THREE.BufferGeometry
  let skipSolidify = false
  switch (kind) {
    case 'box':
    case 'cube':
    case 'block':
    case 'beam':
    case 'link':
    case 'arm':
    case 'slab':
    case 'frame':
    case 'panel':
    case 'blade': {
      const s = Array.isArray(recipe.size) ? recipe.size : [recipe.w ?? recipe.width, recipe.h ?? recipe.height ?? recipe.length, recipe.d ?? recipe.depth ?? recipe.thickness]
      const w = posNum(s[0], 1)
      const h = posNum(s[1], 1)
      const d = posNum(s[2], 1)
      const r = Math.min(num(recipe.r, num(recipe.bevel, 0)), Math.min(w, h, d) * 0.45)
      geo = turnTo(r > 0.0005 ? new RoundedBoxGeometry(w, h, d, 3, r) : new THREE.BoxGeometry(w, h, d), recipe.axis, 'y')
      break
    }
    case 'cyl':
    case 'cylinder':
    case 'rod':
    case 'shaft':
    case 'bar':
    case 'strut':
    case 'piston':
    case 'pillar':
    case 'post': {
      const r = posNum(recipe.r ?? recipe.radius ?? recipe.radiusBottom ?? recipe.r1, 0.5)
      const top = Math.max(0, num(recipe.top ?? recipe.radiusTop ?? recipe.r2, r))
      const seg = clamp(Math.round(num(recipe.seg, 48)), 3, 128)
      const h = posNum(recipe.h ?? recipe.height ?? recipe.length, 1)
      const arc = (clamp(num(recipe.arc, 360), 1, 360) * Math.PI) / 180
      const wallThick = num(recipe.thick, 0)
      if (wallThick > 0 && recipe.open !== true && top > 0.02) {
        const inner = clamp(r - wallThick, 0.01, r * 0.96)
        const topInner = clamp(top - wallThick, 0.01, Math.max(0.02, top * 0.96))
        geo = turnTo(buildCrispHollowTube(r, top, inner, topInner, h, seg, arc), recipe.axis, 'y')
        skipSolidify = true
      } else {
        const b = recipe.open === true ? 0 : bevelOf(Math.min(Math.min(r, top || r) * 0.45, h * 0.45))
        if (b > 0.0005) {
          const outline: Array<[number, number]> = [[0, -h / 2], [r, -h / 2], [top, h / 2], [0, h / 2]]
          geo = turnTo(latheOf(roundOutline(outline, top > 0 ? [1, 2] : [1], b)), recipe.axis, 'y')
        } else {
          geo = turnTo(new THREE.CylinderGeometry(top, r, h, seg, 1, recipe.open === true, 0, arc), recipe.axis, 'y')
        }
      }
      break
    }
    case 'cone':
    case 'pyramid':
    case 'spike':
    case 'nozzle': {
      const rBot = posNum(recipe.r1 ?? recipe.radiusBottom ?? recipe.r ?? recipe.radius, 0.5)
      const rawTop = recipe.r2 ?? recipe.radiusTop ?? recipe.top
      const rTop = rawTop !== undefined ? Math.max(0, num(rawTop, 0)) : 0
      const h = posNum(recipe.h ?? recipe.height ?? recipe.length, 1)
      const b = bevelOf(Math.min(Math.max(rBot, rTop), h) * 0.45)
      if (b > 0.0005 && rTop <= 0.001) {
        geo = turnTo(latheOf(roundOutline([[0, -h / 2], [rBot, -h / 2], [0, h / 2]], [1], b)), recipe.axis, 'y')
      } else {
        geo = turnTo(new THREE.CylinderGeometry(rTop, rBot, h, clamp(Math.round(num(recipe.seg, 48)), 3, 128)), recipe.axis, 'y')
      }
      break
    }
    case 'tube': {
      const r = posNum(recipe.r ?? recipe.radius, 1)
      const thickVal =
        recipe.thick !== undefined
          ? num(recipe.thick, 0)
          : recipe.thickness !== undefined
            ? num(recipe.thickness, 0)
            : recipe.tube !== undefined
              ? num(recipe.tube, 0)
              : 0
      const defaultInner = thickVal > 0 ? Math.max(0.005, r - thickVal) : r * 0.8
      const inner = clamp(num(recipe.inner, defaultInner), 0, r * 0.999)
      const h = posNum(recipe.h ?? recipe.height ?? recipe.length ?? recipe.d ?? recipe.depth, 1)
      const b = bevelOf(Math.min((r - inner) * 0.45, h * 0.45))
      if (b > 0.0005) {
        const outline: Array<[number, number]> = [
          [inner, -h / 2 + b * 2],
          [inner, -h / 2],
          [r, -h / 2],
          [r, h / 2],
          [inner, h / 2],
          [inner, -h / 2 + b * 2],
        ]
        geo = turnTo(latheOf(roundOutline(outline, [1, 2, 3, 4], b)), recipe.axis, 'y')
      } else {
        const seg = clamp(Math.round(num(recipe.seg, 56)), 8, 128)
        const arc = (clamp(num(recipe.arc, 360), 1, 360) * Math.PI) / 180
        geo = turnTo(buildCrispHollowTube(r, r, inner, inner, h, seg, arc), recipe.axis, 'y')
      }
      skipSolidify = true
      break
    }
    case 'cutaway_block':
    case 'cylinder_block':
    case 'chamber':
    case 'cutaway_cyl': {
      const sizeArr = Array.isArray(recipe.size) ? recipe.size : null
      const radAlias = recipe.r !== undefined || recipe.radius !== undefined ? posNum(recipe.r ?? recipe.radius, 0.6) : 0
      const fallbackW = radAlias > 0 ? radAlias * 2 : 1.4
      const fallbackD = radAlias > 0 ? radAlias * 2 : 1.2
      const blockW = Math.max(0.24, num(recipe.w ?? recipe.width ?? sizeArr?.[0], fallbackW))
      const blockD = Math.max(0.24, num(recipe.d ?? recipe.depth ?? recipe.thickness ?? sizeArr?.[2], fallbackD))
      const blockH = Math.max(0.2, num(recipe.h ?? recipe.height ?? recipe.length ?? sizeArr?.[1], 1.25))
      const hx = blockW / 2
      const hz = blockD / 2
      const boreR = Math.min(hx * 0.82, hz * 0.82, Math.max(0.08, num(recipe.inner, Math.min(hx, hz) * 0.65)))
      const shape = new THREE.Shape()
      shape.moveTo(-hx, -hz)
      shape.lineTo(-hx, hz)
      shape.lineTo(hx, hz)
      shape.lineTo(hx, -hz)
      shape.lineTo(boreR, -hz)
      shape.lineTo(boreR, 0)
      shape.absarc(0, 0, boreR, 0, Math.PI, false)
      shape.lineTo(-boreR, -hz)
      shape.closePath()
      const eg = new THREE.ExtrudeGeometry(shape, {
        depth: blockH,
        bevelEnabled: true,
        bevelThickness: 0.015,
        bevelSize: 0.012,
        bevelSegments: 2,
        curveSegments: 32,
      })
      eg.translate(0, 0, -blockH / 2)
      eg.rotateX(-Math.PI / 2)
      eg.computeVertexNormals()
      geo = turnTo(eg, recipe.axis, 'y')
      break
    }
    case 'crank':
    case 'crankshaft': {
      const r = posNum(recipe.r ?? recipe.radius, 0.38)
      const mainR = Math.max(0.04, r * 0.24)
      const crankThrow = Math.max(0.08, num(recipe.crank_r, r * 0.72))
      const pinR = Math.max(0.035, r * 0.2)
      const shaftLen = Math.max(0.25, num(recipe.d ?? recipe.depth ?? recipe.h, 0.52))
      const mainShaft = new THREE.CylinderGeometry(mainR, mainR, shaftLen, 24)
      mainShaft.rotateX(Math.PI / 2)
      const web = new RoundedBoxGeometry(mainR * 2.1, crankThrow + mainR * 1.4, shaftLen * 0.24, 2, 0.015)
      web.translate(0, crankThrow * 0.5, 0)
      const counterweight = new RoundedBoxGeometry(mainR * 2.5, crankThrow * 0.55, shaftLen * 0.26, 2, 0.015)
      counterweight.translate(0, -crankThrow * 0.35, 0)
      const crankpin = new THREE.CylinderGeometry(pinR, pinR, shaftLen * 0.55, 24)
      crankpin.rotateX(Math.PI / 2)
      crankpin.translate(0, crankThrow, 0)
      geo = turnTo(mergeKernelGeometries([mainShaft, web, counterweight, crankpin]), recipe.axis, 'z')
      break
    }
    case 'disc':
    case 'coin': {
      const r = posNum(recipe.r ?? recipe.radius, 0.5)
      const thick = Math.max(0.02, num(recipe.d ?? recipe.depth ?? recipe.thickness ?? recipe.h, 0.06))
      const topR = recipe.top !== undefined ? Math.max(0, num(recipe.top, r)) : r
      const b = Math.min(Math.max(0, num(recipe.bevel, Math.min(r, thick) * 0.2)), Math.min(r, thick) * 0.42)
      const discAxis = recipe.axis ?? 'z'
      if (b > 0.002) {
        const pts = roundOutline([[0, -thick / 2], [r, -thick / 2], [topR, thick / 2], [0, thick / 2]], topR > 0 ? [1, 2] : [1], b)
        geo = turnTo(new THREE.LatheGeometry(pts, 44), discAxis, 'y')
      } else {
        geo = turnTo(new THREE.CylinderGeometry(topR, r, thick, 40), discAxis, 'y')
      }
      break
    }
    case 'arrow': {
      const pts = (Array.isArray(recipe.points) ? recipe.points : []).map(vec3).filter((v): v is THREE.Vector3 => Boolean(v)).slice(0, 200)
      if (pts.length < 2) pts.splice(0, pts.length, new THREE.Vector3(0, 0, 0), new THREE.Vector3(1, 0, 0))
      const r = posNum(recipe.r, 0.04)
      const curve = new THREE.CatmullRomCurve3(pts, false, 'centripetal', 0.2)
      const length = Math.max(1e-4, curve.getLength())
      const head = Math.min(posNum(recipe.head, r * 5), length * 0.6)
      const headR = posNum(recipe.headR, r * 2.6)
      const tHead = curve.getUtoTmapping(Math.max(0, (length - head) / length), 0)
      const shaftPts: THREE.Vector3[] = []
      for (let i = 0; i <= 48; i++) shaftPts.push(curve.getPoint((tHead * i) / 48))
      const segments = clamp(Math.round((length / r) * 2), 16, 400)
      const shaft = new THREE.TubeGeometry(new THREE.CatmullRomCurve3(shaftPts, false, 'centripetal', 0.2), segments, r, 12, false)
      const base = curve.getPoint(tHead)
      const tip = curve.getPoint(1)
      const direction = tip.clone().sub(base)
      if (direction.lengthSq() < 1e-12) direction.set(1, 0, 0)
      const cone = new THREE.ConeGeometry(headR, head, 24)
      cone.translate(0, head / 2, 0)
      cone.applyQuaternion(new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), direction.normalize()))
      cone.translate(base.x, base.y, base.z)
      const start = new THREE.SphereGeometry(r, 12, 8)
      start.translate(pts[0].x, pts[0].y, pts[0].z)
      geo = mergeKernelGeometries([shaft, cone, start])
      break
    }
    case 'lathe': {
      const profile = (Array.isArray(recipe.profile) ? recipe.profile : [])
        .map(vec2)
        .filter((v): v is THREE.Vector2 => Boolean(v))
        .map((p) => new THREE.Vector2(Math.max(0, p.x), p.y))
      const pts =
        profile.length >= 2
          ? profile
          : [[0, 0], [1, 0], [1, 1], [0, 1]].map(([x, y]) => new THREE.Vector2(x, y))
      geo = turnTo(latheOf(pts.slice(0, 400)), recipe.axis, 'y')
      break
    }
    case 'sphere':
    case 'orb':
    case 'ball':
    case 'core':
    case 'dome':
    case 'bead':
    case 'node': {
      const r = posNum(recipe.r ?? recipe.radius, 0.5)
      const isDome = recipe.dome === true || kind === 'dome'
      const theta = isDome ? Math.PI / 2 : Math.PI
      const seg = clamp(Math.round(num(recipe.seg, 48)), 8, 128)
      geo = turnTo(new THREE.SphereGeometry(r, seg, clamp(Math.round((seg * 2) / 3), 6, 96), 0, Math.PI * 2, 0, theta), recipe.axis, 'y')
      break
    }
    case 'torus':
    case 'ring':
    case 'coil':
    case 'orbit_ring':
    case 'ring_arc':
    case 'arc':
    case 'loop':
    case 'halo':
    case 'winding': {
      const r = posNum(recipe.r ?? recipe.radius, 1)
      const tube = posNum(recipe.tube ?? recipe.wire, 0.2)
      const arc = (clamp(num(recipe.arc, 360), 1, 360) * Math.PI) / 180
      geo = turnTo(new THREE.TorusGeometry(r, tube, 24, 72, arc), recipe.axis || 'y', 'z')
      break
    }
    case 'wedge':
    case 'trapezoid':
    case 'prism': {
      const bw = posNum(recipe.w ?? recipe.width, 0.8)
      const bh = posNum(recipe.h ?? recipe.height, 0.8)
      const bd = posNum(recipe.d ?? recipe.depth, 0.8)
      const topW = Math.max(0.02, num(recipe.top_w ?? recipe.top, bw * 0.7))
      const topD = Math.max(0.02, num(recipe.top_d, bd * 0.8))
      const hx0 = bw / 2, hz0 = bd / 2, hx1 = topW / 2, hz1 = topD / 2, hy = bh / 2
      const base = new THREE.BufferGeometry()
      base.setAttribute(
        'position',
        new THREE.Float32BufferAttribute(
          [
            -hx0, -hy, hz0, hx0, -hy, hz0, hx0, -hy, -hz0, -hx0, -hy, -hz0,
            -hx1, hy, hz1, hx1, hy, hz1, hx1, hy, -hz1, -hx1, hy, -hz1,
          ],
          3,
        ),
      )
      base.setIndex([0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7, 4, 5, 6, 4, 6, 7, 3, 2, 1, 3, 1, 0])
      geo = turnTo(base.toNonIndexed(), recipe.axis, 'y')
      geo.computeVertexNormals()
      break
    }
    case 'visor':
    case 'plate':
    case 'shield': {
      const r = posNum(recipe.r ?? recipe.radius, 0.6)
      const vh = posNum(recipe.h ?? recipe.height, 0.4)
      const rawArc = num(recipe.arc, 110)
      const arcRad = clamp(rawArc > Math.PI * 2 ? (rawArc * Math.PI) / 180 : rawArc, 0.25, Math.PI * 1.9)
      const thick = Math.max(0.025, num(recipe.d ?? recipe.thickness, 0.06))
      const innerR = Math.max(0.04, r - thick / 2)
      const outerR = innerR + thick
      const startA = Math.PI / 2 - arcRad / 2
      const endA = Math.PI / 2 + arcRad / 2
      const shape = new THREE.Shape()
      shape.absarc(0, 0, outerR, startA, endA, false)
      shape.lineTo(innerR * Math.cos(endA), innerR * Math.sin(endA))
      shape.absarc(0, 0, innerR, endA, startA, true)
      shape.closePath()
      const eg = new THREE.ExtrudeGeometry(shape, { depth: vh, bevelEnabled: true, bevelThickness: 0.012, bevelSize: 0.01, bevelSegments: 2, curveSegments: 24 })
      eg.translate(0, 0, -vh / 2)
      eg.rotateX(Math.PI / 2)
      geo = turnTo(eg, recipe.axis, 'y')
      break
    }
    case 'torus_knot':
    case 'knot': {
      const r = posNum(recipe.r ?? recipe.radius, 0.65)
      const tube = posNum(recipe.tube, 0.12)
      const p = Math.max(1, Math.round(num(recipe.p, 2)))
      const q = Math.max(1, Math.round(num(recipe.q, 3)))
      geo = turnTo(new THREE.TorusKnotGeometry(r, tube, 128, 20, p, q), recipe.axis, 'y')
      break
    }
    case 'helix':
    case 'dna': {
      const r = posNum(recipe.r ?? recipe.radius, 0.35)
      const hh = posNum(recipe.h ?? recipe.height, 1.8)
      const coils = clamp(num(recipe.coils, 2.5), 0.5, 20)
      const wire = posNum(recipe.wire ?? recipe.tube, 0.04)
      const strands = clamp(Math.round(num(recipe.strands, 2)), 1, 2)
      const segs = clamp(Math.round(coils * 36), 48, 480)
      class HelixStrand extends THREE.Curve<THREE.Vector3> {
        private off: number
        constructor(off: number) {
          super()
          this.off = off
        }
        getPoint(t: number, target = new THREE.Vector3()): THREE.Vector3 {
          const a = t * coils * Math.PI * 2 + this.off
          return target.set(r * Math.cos(a), -hh / 2 + hh * t, r * Math.sin(a))
        }
      }
      const parts: THREE.BufferGeometry[] = [new THREE.TubeGeometry(new HelixStrand(0), segs, wire, 10, false)]
      if (strands === 2) {
        parts.push(new THREE.TubeGeometry(new HelixStrand(Math.PI), segs, wire, 10, false))
        const rungCount = clamp(Math.round(num(recipe.rungs, Math.round(coils * 4))), 0, 48)
        for (let ri = 0; ri < rungCount; ri++) {
          const t = (ri + 0.5) / Math.max(1, rungCount)
          const a = t * coils * Math.PI * 2
          const y = -hh / 2 + hh * t
          const rung = new THREE.CylinderGeometry(wire * 0.55, wire * 0.55, r * 2, 8)
          rung.rotateZ(Math.PI / 2)
          rung.rotateY(-a)
          rung.translate(0, y, 0)
          parts.push(rung)
        }
      }
      geo = turnTo(mergeKernelGeometries(parts), recipe.axis, 'y')
      break
    }
    case 'capsule': {
      geo = turnTo(new THREE.CapsuleGeometry(posNum(recipe.r, 0.3), Math.max(0, num(recipe.h, 1)), 8, 24), recipe.axis, 'y')
      break
    }
    case 'pipe': {
      const pts = (Array.isArray(recipe.points) ? recipe.points : []).map(vec3).filter((v): v is THREE.Vector3 => Boolean(v)).slice(0, 200)
      if (pts.length < 2) pts.splice(0, pts.length, new THREE.Vector3(0, 0, 0), new THREE.Vector3(0, 1, 0))
      const closed = recipe.closed === true && pts.length >= 3
      const curve = new THREE.CatmullRomCurve3(pts, closed, 'centripetal', 0.2)
      const segments = clamp(pts.length * 24, 24, 2400)
      geo = new THREE.TubeGeometry(curve, segments, posNum(recipe.r, 0.1), clamp(Math.round(num(recipe.seg, 16)), 4, 32), closed)
      break
    }
    case 'spring': {
      const r = posNum(recipe.r, 0.5)
      const h = posNum(recipe.h, 2)
      const coils = clamp(num(recipe.coils, 8), 0.25, 60)
      class Helix extends THREE.Curve<THREE.Vector3> {
        getPoint(t: number, target = new THREE.Vector3()): THREE.Vector3 {
          const a = t * coils * Math.PI * 2
          return target.set(r * Math.cos(a), -h / 2 + h * t, r * Math.sin(a))
        }
      }
      geo = turnTo(new THREE.TubeGeometry(new (Helix as unknown as new () => THREE.Curve<THREE.Vector3>)(), Math.round(clamp(coils * 40, 16, 2400)), posNum(recipe.wire, 0.06), 10, false), recipe.axis, 'y')
      break
    }
    case 'gear': {
      const teeth = clamp(Math.round(num(recipe.teeth, 16)), 6, 200)
      const r = posNum(recipe.r, 1)
      const depth = clamp(num(recipe.tooth, r * 0.14), r * 0.02, r * 0.5)
      const width = posNum(recipe.w ?? recipe.d, 0.3)
      const s = new THREE.Shape()
      for (let i = 0; i < teeth * 4; i++) {
        const a = (i / (teeth * 4)) * Math.PI * 2
        const rr = i % 4 < 2 ? r : r - depth
        const gx = rr * Math.cos(a)
        const gy = rr * Math.sin(a)
        if (i) s.lineTo(gx, gy)
        else s.moveTo(gx, gy)
      }
      const hole = num(recipe.hole, 0)
      if (hole > 0 && hole < r - depth) {
        const p = new THREE.Path()
        p.absarc(0, 0, hole, 0, Math.PI * 2, true)
        s.holes.push(p)
      }
      const bevel =
        typeof recipe.bevel === 'number'
          ? Math.min(Math.max(0, recipe.bevel), width * 0.45, depth * 0.45)
          : Math.min(0.02, width * 0.2)
      const eg = new THREE.ExtrudeGeometry(s, {
        depth: width,
        bevelEnabled: bevel > 0,
        bevelSize: bevel,
        bevelThickness: bevel,
        bevelSegments: 2,
        curveSegments: 4,
      })
      eg.translate(0, 0, -width / 2)
      geo = turnTo(eg, recipe.axis || 'z', 'z')
      break
    }
    case 'extrude': {
      const depth = posNum(recipe.depth ?? recipe.d, 0.3)
      const shapes = shapesFromRecipe(recipe)
      const bevel =
        recipe.bevel === false
          ? 0
          : typeof recipe.bevel === 'number'
            ? Math.min(Math.max(0, recipe.bevel), depth * 0.45)
            : Math.min(0.015, depth * 0.2)
      const eg = new THREE.ExtrudeGeometry(shapes, {
        depth,
        bevelEnabled: bevel > 0,
        bevelSize: bevel,
        bevelThickness: bevel,
        bevelSegments: typeof recipe.bevel === 'number' ? 3 : 2,
        curveSegments: 12,
      })
      eg.translate(0, 0, -depth / 2)
      geo = turnTo(eg, recipe.axis || 'z', 'z')
      break
    }
    case 'blob': {
      const hasSoft =
        (Array.isArray(recipe.balls) && recipe.balls.length > 0) ||
        (Array.isArray(recipe.sticks) && recipe.sticks.length > 0)
      const soft = hasSoft ? buildSoftMetaballGeometry(recipe) : null
      if (soft) {
        geo = soft
      } else {
        const base = new THREE.IcosahedronGeometry(1, clamp(Math.round(num(recipe.detail, 4)), 2, 6))
        base.deleteAttribute('normal')
        base.deleteAttribute('uv')
        const mergedGeo = mergeVertices(base)
        const position = mergedGeo.attributes.position
        const v = new THREE.Vector3()
        const seed = num(recipe.seed, 1)
        const lumps = clamp(num(recipe.lumps, 0.12), 0, 0.22)
        const rr = num(recipe.r, 1)
        const size = Array.isArray(recipe.size) ? recipe.size : [rr, rr * num(recipe.squash, 1), rr]
        const sx = posNum(size[0], 1), sy = posNum(size[1], 1), sz = posNum(size[2], 1)
        for (let i = 0; i < position.count; i++) {
          v.fromBufferAttribute(position, i)
          const n = Math.sin(v.x * 3.1 + seed) * Math.sin(v.y * 2.7 + seed * 1.7) * Math.sin(v.z * 3.3 + seed * 0.6)
          const kk = 1 + lumps * n
          position.setXYZ(i, v.x * sx * kk, v.y * sy * kk, v.z * sz * kk)
        }
        mergedGeo.computeVertexNormals()
        geo = mergedGeo
      }
      break
    }
    case 'poly':
    case 'crystal': {
      const r = posNum(recipe.r, 0.5)
      const detail = clamp(Math.round(num(recipe.detail, 0)), 0, 3)
      const faces = Math.round(num(recipe.faces, 20))
      const raw =
        faces === 4
          ? new THREE.TetrahedronGeometry(r, detail)
          : faces === 6
            ? new THREE.BoxGeometry(r * 1.15, r * 1.15, r * 1.15)
            : faces === 8
              ? new THREE.OctahedronGeometry(r, detail)
              : faces === 12
                ? new THREE.DodecahedronGeometry(r, detail)
                : new THREE.IcosahedronGeometry(r, detail)
      geo = turnTo(raw, recipe.axis, 'y')
      break
    }
    case 'surface': {
      const rawGrid = Array.isArray(recipe.grid) ? recipe.grid : []
      const rows = rawGrid
        .map((row) => (Array.isArray(row) ? row : []).map(vec3).filter((v): v is THREE.Vector3 => Boolean(v)))
        .filter((row) => row.length >= 2)
      const columns = rows.length ? Math.min(...rows.map((r) => r.length)) : 0
      if (rows.length < 2 || columns < 2) {
        geo = new THREE.PlaneGeometry(1, 1)
      } else {
        const positions: number[] = []
        const uvs: number[] = []
        const indices: number[] = []
        for (let j = 0; j < rows.length; j++) {
          for (let i = 0; i < columns; i++) {
            const p = rows[j][i]
            positions.push(p.x, p.y, p.z)
            uvs.push(i / (columns - 1), j / (rows.length - 1))
          }
        }
        for (let j = 0; j < rows.length - 1; j++) {
          for (let i = 0; i < columns - 1; i++) {
            const a = j * columns + i
            const b = a + columns
            indices.push(a, b, a + 1, b, b + 1, a + 1)
          }
        }
        const sg = new THREE.BufferGeometry()
        sg.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
        sg.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2))
        sg.setIndex(indices)
        orientSurfaceShell(sg, rows, columns)
        sg.computeVertexNormals()
        geo = sg
      }
      break
    }
    case 'ellipsoid':
    case 'egg': {
      const r = posNum(recipe.r, 0.5)
      const ew = posNum(recipe.w, r * 2)
      const eh = posNum(recipe.h, r * 2.2)
      const ed = posNum(recipe.d, r * 1.85)
      const sg = new THREE.SphereGeometry(0.5, 36, 26)
      const pAttr = sg.attributes.position
      for (let i = 0; i < pAttr.count; i++) {
        const vx = pAttr.getX(i), vy = pAttr.getY(i), vz = pAttr.getZ(i)
        const taper = kind === 'egg' ? Math.max(0.62, 1 - 0.16 * vy) : 1
        pAttr.setXYZ(i, vx * ew * taper, vy * eh, vz * ed * taper)
      }
      sg.computeVertexNormals()
      geo = turnTo(sg, recipe.axis, 'y')
      break
    }
    case 'fan':
    case 'turbine':
    case 'rotor':
    case 'propeller':
    case 'impeller': {
      const r = posNum(recipe.r, 0.8)
      const blades = clamp(Math.round(num(recipe.teeth ?? recipe.faces, kind === 'propeller' ? 4 : 14)), 3, 36)
      const hubR = Math.max(0.05, r * 0.24)
      const thick = Math.max(0.04, num(recipe.d ?? recipe.depth ?? recipe.h, r * 0.16))
      const bladeLen = Math.max(0.06, r - hubR * 0.7)
      const pieces: THREE.BufferGeometry[] = []
      const hub = new THREE.CylinderGeometry(hubR, hubR, thick * 1.15, 24)
      hub.rotateX(Math.PI / 2)
      pieces.push(hub)
      for (let bi = 0; bi < blades; bi++) {
        const a = (bi / blades) * Math.PI * 2
        const blade = new THREE.BoxGeometry(bladeLen, Math.max(0.02, thick * 0.24), Math.max(0.04, thick * 0.9))
        blade.rotateX(0.42)
        blade.translate(hubR * 0.7 + bladeLen * 0.5, 0, 0)
        blade.rotateZ(a)
        pieces.push(blade)
      }
      geo = turnTo(mergeKernelGeometries(pieces), recipe.axis || 'z', 'z')
      break
    }
    case 'mobius':
    case 'mobius_strip':
    case 'moebius':
    case 'twisted_ribbon':
    case 'ribbon':
    case 'strip': {
      const r = posNum(recipe.r ?? recipe.radius, 0.72)
      const w = posNum(recipe.w ?? recipe.width, 0.28)
      const thick = Math.max(0.015, num(recipe.d ?? recipe.depth ?? recipe.thickness, 0.045))
      const rawTwists = num(recipe.twists, 1)
      const twists = recipe.inverted ? -Math.abs(rawTwists || 1) : rawTwists
      const uSeg = 128
      const vSeg = 14
      const halfT = thick * 0.5
      const halfW = w * 0.5
      let k = Math.round(twists)
      if (twists !== 0 && k === 0) k = twists > 0 ? 1 : -1
      const evalMobius = (u: number, v: number) => {
        const phi = 0.5 * k * u
        const cu = Math.cos(u), su = Math.sin(u), cp = Math.cos(phi), sp = Math.sin(phi)
        const rad = r + v * cp
        const px = rad * cu, py = rad * su, pz = v * sp
        const dPhi = 0.5 * k, dRad = -v * sp * dPhi
        const dux = dRad * cu - rad * su, duy = dRad * su + rad * cu, duz = v * cp * dPhi
        const dvx = cp * cu, dvy = cp * su, dvz = sp
        let nx = duy * dvz - duz * dvy, ny = duz * dvx - dux * dvz, nz = dux * dvy - duy * dvx
        const nLen = Math.hypot(nx, ny, nz) || 1
        return { px, py, pz, nx: nx / nLen, ny: ny / nLen, nz: nz / nLen }
      }
      const posArr: number[] = []
      const idxArr: number[] = []
      const maxU = Math.abs(k) % 2 === 1 ? Math.PI * 4 : Math.PI * 2
      for (let iu = 0; iu <= uSeg; iu++) {
        const u = (iu / uSeg) * maxU
        for (let iv = 0; iv <= vSeg; iv++) {
          const v = -halfW + (iv / vSeg) * (2 * halfW)
          const s = evalMobius(u, v)
          posArr.push(s.px + halfT * s.nx, s.py + halfT * s.ny, s.pz + halfT * s.nz)
        }
      }
      const stride = vSeg + 1
      for (let iu = 0; iu < uSeg; iu++) {
        for (let iv = 0; iv < vSeg; iv++) {
          const a = iu * stride + iv
          const b = (iu + 1) * stride + iv
          const c = (iu + 1) * stride + (iv + 1)
          const d = iu * stride + (iv + 1)
          idxArr.push(a, b, d, b, c, d)
        }
      }
      const mg = new THREE.BufferGeometry()
      mg.setAttribute('position', new THREE.Float32BufferAttribute(posArr, 3))
      mg.setIndex(idxArr)
      const nonIdx = mg.toNonIndexed()
      nonIdx.computeVertexNormals()
      geo = turnTo(nonIdx, recipe.axis, 'y')
      skipSolidify = true
      break
    }
    case 'shell': {
      const sizeArr = Array.isArray(recipe.size) ? recipe.size : null
      if (recipe.r !== undefined || recipe.radius !== undefined) {
        const r = posNum(recipe.r ?? recipe.radius, 0.7)
        const thickVal = Math.max(0.02, num(recipe.thick ?? recipe.thickness, r * 0.08))
        const theta = recipe.dome ? Math.PI / 2 : Math.PI
        geo = solidifyGeometry(
          turnTo(new THREE.SphereGeometry(r, 40, 28, 0, Math.PI * 2, 0, theta), recipe.axis, 'y'),
          thickVal,
        )
        skipSolidify = true
      } else {
        const sw = posNum(recipe.w ?? recipe.width ?? sizeArr?.[0], 1.2)
        const sh = posNum(recipe.h ?? recipe.height ?? sizeArr?.[1], 1.0)
        const sd = posNum(recipe.d ?? recipe.depth ?? sizeArr?.[2], 1.0)
        const t = clamp(num(recipe.thick ?? recipe.thickness, 0.06), 0.015, Math.min(sw, sh, sd) * 0.35)
        const back = new THREE.BoxGeometry(sw, sh, t)
        back.translate(0, 0, -sd / 2 + t / 2)
        const left = new THREE.BoxGeometry(t, sh, sd)
        left.translate(-sw / 2 + t / 2, 0, 0)
        const right = new THREE.BoxGeometry(t, sh, sd)
        right.translate(sw / 2 - t / 2, 0, 0)
        const top = new THREE.BoxGeometry(sw, t, sd)
        top.translate(0, sh / 2 - t / 2, 0)
        const bot = new THREE.BoxGeometry(sw, t, sd)
        bot.translate(0, -sh / 2 + t / 2, 0)
        geo = turnTo(mergeKernelGeometries([back, left, right, top, bot]), recipe.axis, 'y')
        skipSolidify = true
      }
      break
    }
    default: {
      const sizeArr = Array.isArray(recipe.size) ? recipe.size : null
      const bw = posNum(recipe.w ?? recipe.width ?? sizeArr?.[0], 0.8)
      const bh = posNum(recipe.h ?? recipe.height ?? sizeArr?.[1], 0.8)
      const bd = posNum(recipe.d ?? recipe.depth ?? sizeArr?.[2], 0.8)
      geo = turnTo(new THREE.BoxGeometry(bw, bh, bd), recipe.axis, 'y')
      break
    }
  }

  const thick = num(recipe.thick, 0)
  const isOpenShell =
    recipe.open === true ||
    recipe.dome === true ||
    kind === 'dome' ||
    kind === 'lathe' ||
    kind === 'surface' ||
    (typeof recipe.arc === 'number' && recipe.arc < 360)
  if (thick > 0 && !skipSolidify && isOpenShell) {
    geo = solidifyGeometry(geo, Math.min(thick, 10))
  }

  const stretch = vec3(recipe.stretch)
  const mirrorReflect = vec3(recipe.mirrorReflect)
  const sx = (stretch ? stretch.x || 1 : 1) * (mirrorReflect ? Math.sign(mirrorReflect.x) || 1 : 1)
  const sy = (stretch ? stretch.y || 1 : 1) * (mirrorReflect ? Math.sign(mirrorReflect.y) || 1 : 1)
  const sz = (stretch ? stretch.z || 1 : 1) * (mirrorReflect ? Math.sign(mirrorReflect.z) || 1 : 1)
  if (sx !== 1 || sy !== 1 || sz !== 1) geo.scale(sx, sy, sz)
  if (sx * sy * sz < 0) rewindGeometry(geo)
  if (!geo.attributes.normal) geo.computeVertexNormals()
  if (geo.attributes.position.count > MAX_VERTICES) {
    throw new Error(`part too detailed (${geo.attributes.position.count} vertices)`)
  }
  const posAttr = geo.attributes.position
  let validPos = Boolean(posAttr && posAttr.count > 0)
  if (validPos) {
    const arr = posAttr.array
    for (let i = 0; i < arr.length; i++) {
      if (!Number.isFinite(arr[i])) {
        validPos = false
        break
      }
    }
  }
  if (!validPos) {
    geo = new THREE.BoxGeometry(0.4, 0.4, 0.4)
    geo.computeVertexNormals()
  }
  return geo
}

// ------------------------------------------------------------------ Sandboxed JS figure() compiler

export interface ProgramPlacement {
  pos: [number, number, number]
  rotDeg: [number, number, number]
  reflect: [number, number, number] | null
}

export interface ProgramMotionSpec {
  kind: 'spin' | 'bob' | 'orbit' | 'pulse' | 'path'
  axis: [number, number, number]
  center?: [number, number, number]
  amount?: number
  period: number
  points?: Array<[number, number, number]>
  closed?: boolean
  once?: boolean
  lineNum: number
}

export interface ProgramLiveState {
  pos?: [number, number, number]
  rotDeg?: [number, number, number]
  scale?: number | [number, number, number]
  show?: boolean
  glow?: number
  color?: string
}

export interface ProgramNode {
  id: string
  kind: string
  name: string | null
  parentId: string | null
  lineNum: number
  recipe: Record<string, unknown>
  placements: ProgramPlacement[]
  scale: number
  matSpec?: string
  color?: string
  tone?: string
  emissive?: string
  emissiveIntensity?: number
  opacity?: number
  metalness?: number
  roughness?: number
  glow?: boolean
  glass?: boolean
  inkOutline?: boolean
  cut?: { axis: [number, number, number]; at: number; cameraFacing: boolean } | null
  motions: ProgramMotionSpec[]
  live: ProgramLiveState
}

export interface ProgramLabelSpec {
  id: string
  text: string
  targetId: string | null
  point: [number, number, number] | null
  side: 'left' | 'right' | null
  lineNum: number
}

export interface ProgramTickSpec {
  id: string
  lineNum: number
  fn: (t: number, dt: number) => void
  disabled?: boolean
}

export interface ProgramMoveSpec {
  targetId: string
  to?: [number, number, number]
  rotDeg?: [number, number, number]
  secs: number
  lineNum: number
}

export interface ProgramViewSpec {
  turn?: number
  tilt?: number
  zoom?: number
  spin?: number
  lineNum: number
}

export interface ProgramReadoutState {
  values: Record<string, string>
  dirty: boolean
  hasEverBeenSet: boolean
}

export interface CompiledFigureProgram {
  nodes: ProgramNode[]
  labels: ProgramLabelSpec[]
  ticks: ProgramTickSpec[]
  moves: ProgramMoveSpec[]
  views: ProgramViewSpec[]
  readoutState: ProgramReadoutState
  warnings: string[]
  error?: string
}

const STANDS_ALONG: Record<string, [number, number, number]> = {
  gear: [0, 0, 1],
  extrude: [0, 0, 1],
  disc: [0, 0, 1],
  coin: [0, 0, 1],
  crank: [0, 0, 1],
  crankshaft: [0, 0, 1],
  fan: [0, 0, 1],
  turbine: [0, 0, 1],
  rotor: [0, 0, 1],
  propeller: [0, 0, 1],
}

const ROUND_KINDS = new Set([
  'cyl', 'cylinder', 'cone', 'tube', 'lathe', 'sphere', 'torus', 'capsule', 'spring', 'gear', 'poly', 'disc', 'coin', 'fan', 'turbine', 'rotor', 'propeller',
])

const PLACEMENT_KEYS = new Set([
  'at', 'pos', 'rot', 'rotate', 'scale', 'parent', 'name', 'label', 'mat', 'color', 'tone',
  'from', 'to', 'mirror', 'copies', 'around', 'cut', 'line', 'beat',
  'opacity', 'metalness', 'roughness', 'emissive', 'emissive_intensity', 'glow', 'glass', 'ink_outline',
  'motion', 'crank_center', 'crank_r', 'rod_len', 'crank_speed', 'piston_offset', 'stroke_amp', 'phase',
])

function turn3Degrees(degrees: [number, number, number], v: [number, number, number]): [number, number, number] {
  const [ax, ay, az] = degrees.map((d) => (d * Math.PI) / 180)
  let [x, y, z] = v
  ;[x, y] = [x * Math.cos(az) - y * Math.sin(az), x * Math.sin(az) + y * Math.cos(az)]
  ;[x, z] = [x * Math.cos(ay) + z * Math.sin(ay), -x * Math.sin(ay) + z * Math.cos(ay)]
  ;[y, z] = [y * Math.cos(ax) - z * Math.sin(ax), y * Math.sin(ax) + z * Math.cos(ax)]
  return [x, y, z]
}

function quatFromEulerDeg(degrees: [number, number, number]): [number, number, number, number] {
  const [x, y, z] = degrees.map((d) => (d * Math.PI) / 360)
  const c1 = Math.cos(x), c2 = Math.cos(y), c3 = Math.cos(z)
  const s1 = Math.sin(x), s2 = Math.sin(y), s3 = Math.sin(z)
  return [
    s1 * c2 * c3 + c1 * s2 * s3,
    c1 * s2 * c3 - s1 * c2 * s3,
    c1 * c2 * s3 + s1 * s2 * c3,
    c1 * c2 * c3 - s1 * s2 * s3,
  ]
}

function quatAxisAngle(axis: [number, number, number], degrees: number): [number, number, number, number] {
  const len = Math.hypot(axis[0], axis[1], axis[2]) || 1
  const half = (degrees * Math.PI) / 360
  const s = Math.sin(half)
  return [(axis[0] / len) * s, (axis[1] / len) * s, (axis[2] / len) * s, Math.cos(half)]
}

function quatMultiply(a: [number, number, number, number], b: [number, number, number, number]): [number, number, number, number] {
  return [
    a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
    a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
    a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
    a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
  ]
}

function eulerDegFromQuat([x, y, z, w]: [number, number, number, number]): [number, number, number] {
  const m11 = 1 - 2 * (y * y + z * z)
  const m12 = 2 * (x * y - w * z)
  const m13 = 2 * (x * z + w * y)
  const m22 = 1 - 2 * (x * x + z * z)
  const m23 = 2 * (y * z - w * x)
  const m32 = 2 * (y * z + w * x)
  const m33 = 1 - 2 * (x * x + y * y)
  const ry = Math.asin(Math.max(-1, Math.min(1, m13)))
  const [rx, rz] = Math.abs(m13) < 0.9999999 ? [Math.atan2(-m23, m33), Math.atan2(-m12, m11)] : [Math.atan2(m32, m22), 0]
  return [r3((rx * 180) / Math.PI), r3((ry * 180) / Math.PI), r3((rz * 180) / Math.PI)]
}

function rotateAboutQuat(q: [number, number, number, number], p: [number, number, number]): [number, number, number] {
  const [x, y, z, w] = q
  const [px, py, pz] = p
  const ix = w * px + y * pz - z * py
  const iy = w * py + z * px - x * pz
  const iz = w * pz + x * py - y * px
  const iw = -x * px - y * py - z * pz
  return [
    ix * w + iw * -x + iy * -z - iz * -y,
    iy * w + iw * -y + iz * -x - ix * -z,
    iz * w + iw * -z + ix * -y - iy * -x,
  ]
}

function applyMirrorToPlacements(placements: ProgramPlacement[], mirrorAxes: string[]): void {
  const reflections: Array<[number, number, number]> = []
  for (let mask = 1; mask < 1 << mirrorAxes.length; mask++) {
    const s: [number, number, number] = [1, 1, 1]
    mirrorAxes.forEach((a, k) => {
      if (mask & (1 << k)) s['xyz'.indexOf(a)] = -1
    })
    if (!reflections.some((r) => r[0] === s[0] && r[1] === s[1] && r[2] === s[2])) reflections.push(s)
  }
  const unmirrored = placements.slice()
  for (const s of reflections) {
    for (const b of unmirrored) {
      placements.push({
        pos: [r3(b.pos[0] * s[0]), r3(b.pos[1] * s[1]), r3(b.pos[2] * s[2])],
        rotDeg: [r3(b.rotDeg[0] * s[1] * s[2]), r3(b.rotDeg[1] * s[0] * s[2]), r3(b.rotDeg[2] * s[0] * s[1])],
        reflect: s,
      })
    }
  }
}

const CUT_NAMES: Record<string, [number, number, number]> = {
  front: [0, 0, 1],
  half: [0, 0, 1],
  back: [0, 0, -1],
  right: [1, 0, 0],
  left: [-1, 0, 0],
  top: [0, 1, 0],
  bottom: [0, -1, 0],
}

function parseProgramCut(cut: unknown): { axis: [number, number, number]; at: number; cameraFacing: boolean } | null {
  if (!cut) return null
  if (cut === true) return { axis: [0, 0, 1], at: 0, cameraFacing: true }
  const rawSpec = typeof cut === 'object' ? (cut as Record<string, unknown>).axis ?? 'z' : String(cut)
  const at = typeof cut === 'object' && typeof (cut as Record<string, unknown>).at === 'number' ? ((cut as Record<string, unknown>).at as number) : 0
  if (typeof rawSpec === 'string') {
    const mapped = CUT_NAMES[rawSpec.trim().toLowerCase()]
    if (mapped) return { axis: mapped, at, cameraFacing: false }
  }
  const v = parseKernelAxis(rawSpec)
  if (!v) return null
  return { axis: [v.x, v.y, v.z], at, cameraFacing: false }
}

function stripCommentsAndStrings(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/\/\/[^\n]*/g, ' ')
    .replace(/(["'`])(?:\\.|(?!\1).)*\1/g, '""')
}

function stripCodeFences(src: string): string {
  const s = src.trim()
  const m = /^```[a-zA-Z0-9_-]*\s*\r?\n([\s\S]*?)\r?\n?```\s*$/.exec(s)
  return m ? m[1].trim() : s
}

const BLOCKED_CODE_PATTERNS: RegExp[] = [
  /\b(globalThis|fetch|XMLHttpRequest|WebSocket|localStorage|sessionStorage|indexedDB|importScripts|require|eval|Function)\b/,
  /\bimport\s*\(/,
  /__proto__|prototype\s*\[|constructor\s*[.\[]/,
]

export function compileFigure3DProgram(code: string): CompiledFigureProgram {
  const readoutState: ProgramReadoutState = { values: {}, dirty: false, hasEverBeenSet: false }
  const result: CompiledFigureProgram = {
    nodes: [],
    labels: [],
    ticks: [],
    moves: [],
    views: [],
    readoutState,
    warnings: [],
  }
  const trimmed = stripCodeFences(code || '')
  if (!trimmed) return result
  if (trimmed.length > 32000) {
    result.error = 'figure3d code exceeds 32000 character limit'
    return result
  }
  const codeOnly = stripCommentsAndStrings(trimmed)
  for (const pat of BLOCKED_CODE_PATTERNS) {
    if (pat.test(codeOnly)) {
      result.error = 'figure3d code rejected by sandbox safety check'
      return result
    }
  }

  let currentLine = 0
  let currentParent: string | null = null
  let partCounter = 0
  let labelCounter = 0
  let tickCounter = 0
  let inTick = false
  let fProxy: Record<string, unknown> = {}

  const axis3 = (raw: unknown, def: [number, number, number]): [number, number, number] => {
    const v = parseKernelAxis(raw)
    return v ? [v.x, v.y, v.z] : def
  }

  const makeHandle = (node: ProgramNode) => {
    const h: Record<string, unknown> = {
      id: node.id,
      kind: 'part',
      name: node.name,
      spin(op?: Record<string, unknown>) {
        const o = op || {}
        node.motions.push({ kind: 'spin', axis: axis3(o.axis, [0, 1, 0]), period: num(o.period, 6), lineNum: currentLine })
        return this
      },
      bob(op?: Record<string, unknown>) {
        const o = op || {}
        node.motions.push({ kind: 'bob', axis: axis3(o.axis, [0, 1, 0]), amount: num(o.amount, 0.1), period: num(o.period, 3), lineNum: currentLine })
        return this
      },
      orbit(op?: Record<string, unknown>) {
        const o = op || {}
        node.motions.push({
          kind: 'orbit',
          axis: axis3(o.axis, [0, 1, 0]),
          center: arr3(o.center, [0, 0, 0])!,
          period: num(o.period, 8),
          lineNum: currentLine,
        })
        return this
      },
      pulse(op?: Record<string, unknown>) {
        const o = op || {}
        node.motions.push({ kind: 'pulse', axis: [0, 1, 0], amount: clamp(num(o.amount, 0.08), -0.5, 0.5), period: num(o.period, 1), lineNum: currentLine })
        return this
      },
      path(points: unknown[], op?: Record<string, unknown>) {
        const o = op || {}
        const pts = (Array.isArray(points) ? points : []).map((p) => arr3(p, null)).filter((p): p is [number, number, number] => Boolean(p))
        if (pts.length >= 2) {
          const once = o.once === true
          node.motions.push({
            kind: 'path',
            axis: [0, 1, 0],
            points: pts,
            closed: !once && o.closed !== false,
            once,
            period: num(o.period, 6),
            lineNum: currentLine,
          })
        }
        return this
      },
    }

    const makeLiveArrProxy = (readArr: () => [number, number, number], writeArr: (next: [number, number, number]) => void) => {
      const base = readArr().slice() as [number, number, number]
      return new Proxy(base, {
        get(t, prop) {
          if (prop === '0' || prop === '1' || prop === '2') {
            return readArr()[Number(prop)]
          }
          return Reflect.get(t, prop)
        },
        set(_t, prop, val) {
          if ((prop === '0' || prop === '1' || prop === '2') && typeof val === 'number' && Number.isFinite(val)) {
            const next = readArr().slice() as [number, number, number]
            next[Number(prop)] = val
            writeArr(next)
            return true
          }
          return Reflect.set(_t, prop, val)
        },
      })
    }

    const setPosValue = (p: [number, number, number]) => {
      if (inTick) node.live.pos = p
      else if (currentLine === node.lineNum && node.placements[0]) node.placements[0].pos = p
      else result.moves.push({ targetId: node.id, to: p, secs: 0.35, lineNum: currentLine })
    }
    const setRotValue = (r: [number, number, number]) => {
      if (inTick) node.live.rotDeg = r
      else if (currentLine === node.lineNum && node.placements[0]) node.placements[0].rotDeg = r
      else result.moves.push({ targetId: node.id, rotDeg: r, secs: 0.35, lineNum: currentLine })
    }

    Object.defineProperties(h, {
      pos: {
        enumerable: true,
        get: () => makeLiveArrProxy(() => node.live.pos ?? node.placements[0]?.pos ?? [0, 0, 0], setPosValue),
        set: (v: unknown) => {
          const p = arr3(v, null)
          if (p) setPosValue(p)
        },
      },
      rot: {
        enumerable: true,
        get: () => makeLiveArrProxy(() => node.live.rotDeg ?? node.placements[0]?.rotDeg ?? [0, 0, 0], setRotValue),
        set: (v: unknown) => {
          const r = arr3(v, null)
          if (r) setRotValue(r)
        },
      },
      scale: {
        enumerable: true,
        get: () => (node.live.scale !== undefined ? node.live.scale : node.scale),
        set: (v: unknown) => {
          if (typeof v === 'number' && Number.isFinite(v) && v >= 0) {
            node.live.scale = v
          } else {
            const sv = arr3(v, null)
            if (sv && sv.every((c) => c >= 0)) node.live.scale = sv
          }
        },
      },
      show: {
        enumerable: true,
        get: () => node.live.show !== false,
        set: (v: unknown) => {
          node.live.show = Boolean(v)
        },
      },
      glow: {
        enumerable: true,
        get: () => node.live.glow ?? 0,
        set: (v: unknown) => {
          if (typeof v === 'number' && Number.isFinite(v)) node.live.glow = clamp(v, 0, 1)
        },
      },
      color: {
        enumerable: true,
        get: () => node.live.color ?? node.color ?? null,
        set: (v: unknown) => {
          if (typeof v === 'string' && v.trim()) node.live.color = v.trim()
        },
      },
      mirror: {
        enumerable: true,
        get: () => undefined,
        set: (v: unknown) => {
          const axes = (Array.isArray(v) ? v : v ? [v] : [])
            .map((a) => (typeof a === 'string' ? a.trim().toLowerCase().replace(/^[+-]/, '') : ''))
            .filter((a) => a === 'x' || a === 'y' || a === 'z')
          if (axes.length > 0) applyMirrorToPlacements(node.placements, axes)
        },
      },
      position: {
        enumerable: true,
        get: () => makeLiveArrProxy(() => node.live.pos ?? node.placements[0]?.pos ?? [0, 0, 0], setPosValue),
        set: (v: unknown) => {
          const p = arr3(v, null)
          if (p) setPosValue(p)
        },
      },
      rotation: {
        enumerable: true,
        get: () => makeLiveArrProxy(() => node.live.rotDeg ?? node.placements[0]?.rotDeg ?? [0, 0, 0], setRotValue),
        set: (v: unknown) => {
          const r = arr3(v, null)
          if (r) setRotValue(r)
        },
      },
      visible: {
        enumerable: true,
        get: () => node.live.show !== false,
        set: (v: unknown) => {
          node.live.show = Boolean(v)
        },
      },
    })
    if (node.kind === 'group') {
      return new Proxy(h, {
        get(target, prop) {
          if (typeof prop === 'string' && !(prop in target)) {
            const fn = fProxy[prop]
            if (typeof fn === 'function') {
              return (...args: unknown[]) => {
                const saved = currentParent
                currentParent = node.id
                try {
                  return (fn as (...a: unknown[]) => unknown)(...args)
                } finally {
                  currentParent = saved
                }
              }
            }
          }
          return target[prop as string]
        },
      })
    }
    return h
  }

  const addPart = (kindRaw: string, params?: Record<string, unknown>) => {
    const kind = kindRaw === 'cylinder' ? 'cyl' : kindRaw
    const p = Object.assign({}, params || {})
    if (result.nodes.length >= MAX_PARTS) {
      result.warnings.push('part limit reached')
      return makeHandle({
        id: `ignored_${partCounter++}`,
        kind,
        name: null,
        parentId: currentParent,
        lineNum: currentLine,
        recipe: {},
        placements: [{ pos: [0, 0, 0], rotDeg: [0, 0, 0], reflect: null }],
        scale: 1,
        motions: [],
        live: {},
      })
    }

    const name =
      typeof p.name === 'string' && p.name.trim()
        ? p.name.trim().slice(0, 40)
        : typeof p.label === 'string' && p.label.trim()
          ? p.label.trim().slice(0, 40)
          : null

    let pos: [number, number, number] = arr3(p.at, null) || arr3(p.pos, [0, 0, 0])!
    let rotate3: [number, number, number] = arr3(p.rot, null) || arr3(p.rotate, [0, 0, 0])!
    const stretch = arr3(p.scale, null)

    const recipe: Record<string, unknown> = {}
    for (const k of Object.keys(p)) {
      if (!PLACEMENT_KEYS.has(k)) recipe[k] = p[k]
    }

    // `from` -> `to` auto-placement
    const from = arr3(p.from, null)
    const to = arr3(p.to, null)
    if (
      from &&
      to &&
      (kind === 'cyl' || kind === 'capsule' || kind === 'cone' || kind === 'tube' || kind === 'box' || kind === 'beam' || kind === 'rod' || kind === 'strut' || kind === 'bar')
    ) {
      const d: [number, number, number] = [to[0] - from[0], to[1] - from[1], to[2] - from[2]]
      const len = Math.hypot(d[0], d[1], d[2])
      if (len > 1e-6) {
        pos = [(from[0] + to[0]) / 2, (from[1] + to[1]) / 2, (from[2] + to[2]) / 2]
        recipe.h = len
        recipe.axis = d.map((c) => c / len)
      }
    } else if (from && to && (kind === 'arrow' || kind === 'pipe') && !Array.isArray(recipe.points)) {
      recipe.points = [from, to]
    }

    if (typeof p.motion === 'string' && p.motion.trim().toLowerCase() === 'crank_rod') {
      recipe.axis = 'y'
      recipe.h = Math.max(0.1, num(p.rod_len, 0.92))
      rotate3 = [0, 0, 0]
    }

    // Double-turn guard: if axis and rot turn a round or extrude part the same way, apply only once
    const along = recipe.axis != null && rotate3.some((d) => Math.abs(d) > 1e-6) ? parseKernelAxis(recipe.axis) : null
    if (along && (ROUND_KINDS.has(kind) || kind === 'extrude')) {
      const stands = STANDS_ALONG[kind] || [0, 1, 0]
      const byRot = turn3Degrees(rotate3, stands)
      const dot = (a: [number, number, number], b: [number, number, number]) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
      const unit: [number, number, number] = [along.x, along.y, along.z]
      if (Math.abs(dot(unit, stands)) < 0.999 && Math.abs(dot(byRot, unit)) > 0.999) {
        if (from && to) rotate3 = [0, 0, 0]
        else if (kind === 'extrude') delete recipe.axis
        else {
          recipe.axis = byRot.map(r3)
          rotate3 = [0, 0, 0]
        }
        result.warnings.push(`${name || kind}: double turn collapsed`)
      }
    }

    // Right-angle scale remap
    let stretchInPart = stretch
    if (stretch && rotate3.some((d) => Math.abs(d) > 1e-6) && rotate3.every((d) => Math.abs(d / 90 - Math.round(d / 90)) < 1e-6)) {
      stretchInPart = [0, 1, 2].map((i) => {
        const e: [number, number, number] = [0, 0, 0]
        e[i] = 1
        const turned = turn3Degrees(rotate3, e)
        const j = turned.findIndex((c) => Math.abs(c) > 0.5)
        return stretch[j < 0 ? i : j]
      }) as [number, number, number]
    }
    if (stretchInPart) recipe.stretch = stretchInPart

    // Auto-center arrow/pipe points when at/pos is omitted
    if ((kind === 'arrow' || kind === 'pipe') && !arr3(p.at, null) && !arr3(p.pos, null) && Array.isArray(recipe.points)) {
      const pts = recipe.points.map((q) => arr3(q, null)).filter((q): q is [number, number, number] => Boolean(q))
      if (pts.length >= 2) {
        const middle: [number, number, number] = [0, 1, 2].map((k) => r3(pts.reduce((sum, q) => sum + q[k], 0) / pts.length)) as [number, number, number]
        recipe.points = pts.map((q) => q.map((v, k) => r3(v - middle[k])))
        pos = middle
      }
    }

    const placements: ProgramPlacement[] = [{ pos, rotDeg: rotate3, reflect: null }]
    const copies = p.copies && typeof p.copies === 'object' ? (p.copies as Record<string, unknown>) : null
    if (copies) {
      const count = clamp(Math.round(num(copies.count, 1)), 1, 64)
      const step = arr3(copies.step, [0, 0, 0])!
      const turnBy = arr3(copies.turn, [0, 0, 0])!
      for (let i = 1; i < count; i++) {
        placements.push({
          pos: [r3(pos[0] + step[0] * i), r3(pos[1] + step[1] * i), r3(pos[2] + step[2] * i)],
          rotDeg: [r3(rotate3[0] + turnBy[0] * i), r3(rotate3[1] + turnBy[1] * i), r3(rotate3[2] + turnBy[2] * i)],
          reflect: null,
        })
      }
    }

    const around = p.around && typeof p.around === 'object' ? (p.around as Record<string, unknown>) : null
    if (around) {
      const count = clamp(Math.round(num(around.count, 1)), 1, 64)
      const ax = axis3(around.axis, [0, 1, 0])
      const center = arr3(around.center, [0, 0, 0])!
      const arc = clamp(num(around.arc, 360), -360, 360)
      const gap = Math.abs(arc) >= 360 ? arc / count : arc / Math.max(1, count - 1)
      const aroundR = num(around.radius ?? around.r, 0)
      if (aroundR > 0 && !(from && to)) {
        const axV = new THREE.Vector3(...ax)
        const refAxis = Math.abs(axV.x) < 0.9 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0)
        const perp = refAxis.clone().addScaledVector(axV, -refAxis.dot(axV)).normalize()
        for (const pl of placements) {
          const rel = new THREE.Vector3(pl.pos[0] - center[0], pl.pos[1] - center[1], pl.pos[2] - center[2])
          const radial = rel.clone().addScaledVector(axV, -rel.dot(axV))
          if (radial.length() < 0.05) {
            pl.pos = [r3(pl.pos[0] + perp.x * aroundR), r3(pl.pos[1] + perp.y * aroundR), r3(pl.pos[2] + perp.z * aroundR)]
          }
        }
      }
      const alignRaw = typeof around.align === 'string' ? around.align.trim().toLowerCase() : ''
      if ((alignRaw === 'tangent' || alignRaw === 'radial') && placements.length > 0 && !(from && to)) {
        const axV = new THREE.Vector3(...ax).normalize()
        const b0 = placements[0]
        const rel = new THREE.Vector3(b0.pos[0] - center[0], b0.pos[1] - center[1], b0.pos[2] - center[2])
        const radial = rel.clone().addScaledVector(axV, -rel.dot(axV))
        if (radial.lengthSq() > 1e-6) {
          const orbitR = radial.length()
          if (alignRaw === 'tangent' && (kind === 'torus' || kind === 'ring' || kind === 'coil') && orbitR > 0.15) {
            const loopR = posNum(recipe.r ?? recipe.radius, 1)
            if (loopR >= orbitR * 0.72) {
              recipe.r = r3(Math.min(0.22, Math.max(0.11, orbitR * 0.22)))
              if ('radius' in recipe) delete recipe.radius
              result.warnings.push(`${name || kind}: tangent wrap radius clamped`)
            }
          }
          radial.normalize()
          const tangent = new THREE.Vector3().crossVectors(axV, radial).normalize()
          const targetDir = alignRaw === 'radial' ? radial : tangent
          if (ROUND_KINDS.has(kind) || kind === 'extrude') {
            if (alignRaw === 'tangent' || recipe.axis === undefined) {
              recipe.axis = [r3(targetDir.x), r3(targetDir.y), r3(targetDir.z)]
            }
          } else {
            let localRef = alignRaw === 'radial' ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(1, 0, 0)
            if (alignRaw === 'radial') {
              const bw = num(recipe.w ?? recipe.width, 0.2)
              const bh = num(recipe.h ?? recipe.height, 0.2)
              const bd = num(recipe.d ?? recipe.depth, 0.2)
              if (bw >= bh && bw >= bd) localRef = new THREE.Vector3(1, 0, 0)
              else if (bd >= bw && bd >= bh) localRef = new THREE.Vector3(0, 0, 1)
            }
            const qAlign = new THREE.Quaternion().setFromUnitVectors(localRef, targetDir)
            for (const b of placements) {
              b.rotDeg = eulerDegFromQuat(quatMultiply([qAlign.x, qAlign.y, qAlign.z, qAlign.w], quatFromEulerDeg(b.rotDeg)))
            }
          }
        }
      }
      const row = placements.slice()
      for (let i = 1; i < count; i++) {
        const q = quatAxisAngle(ax, gap * i)
        for (const b of row) {
          const offset = rotateAboutQuat(q, [b.pos[0] - center[0], b.pos[1] - center[1], b.pos[2] - center[2]])
          placements.push({
            pos: [r3(offset[0] + center[0]), r3(offset[1] + center[1]), r3(offset[2] + center[2])],
            rotDeg: eulerDegFromQuat(quatMultiply(q, quatFromEulerDeg(b.rotDeg))),
            reflect: null,
          })
        }
      }
    }

    const mirrorAxes = (Array.isArray(p.mirror) ? p.mirror : p.mirror ? [p.mirror] : [])
      .map((a) => (typeof a === 'string' ? a.trim().toLowerCase().replace(/^[+-]/, '') : ''))
      .filter((a) => a === 'x' || a === 'y' || a === 'z')
    if (mirrorAxes.length > 0) {
      applyMirrorToPlacements(placements, mirrorAxes)
    }

    const parentObj = p.parent && typeof p.parent === 'object' ? (p.parent as { id?: string }) : null
    const nodeLine = typeof p.line === 'number' ? Math.max(0, Math.round(p.line)) : typeof p.beat === 'number' ? Math.max(0, Math.round(p.beat)) : currentLine
    let resolvedMatSpec: string | undefined = typeof p.mat === 'string' ? p.mat : undefined
    if (!resolvedMatSpec && p.mat && typeof p.mat === 'object' && !Array.isArray(p.mat)) {
      const mo = p.mat as Record<string, unknown>
      const cand = mo.mat ?? mo.backbone ?? mo.base ?? mo.color
      if (typeof cand === 'string' && cand.trim()) resolvedMatSpec = cand.trim()
    }
    const rawGlowStr = typeof p.glow === 'string' && p.glow.trim() ? p.glow.trim() : undefined
    const rawShow = p.show !== undefined ? p.show : p.visible
    const resolvedShow = rawShow === false ? false : undefined
    const resolvedOpacity =
      typeof p.opacity === 'number'
        ? p.opacity
        : typeof rawShow === 'number' && Number.isFinite(rawShow) && rawShow >= 0 && rawShow < 1
          ? rawShow
          : undefined
    const node: ProgramNode = {
      id: `fp_${++partCounter}`,
      kind,
      name,
      parentId: parentObj?.id || currentParent,
      lineNum: nodeLine,
      recipe,
      placements,
      scale: typeof p.scale === 'number' && Number.isFinite(p.scale) ? p.scale : 1,
      matSpec: resolvedMatSpec,
      color: typeof p.color === 'string' ? p.color : undefined,
      tone: typeof p.tone === 'string' ? p.tone : undefined,
      emissive: typeof p.emissive === 'string' ? p.emissive : rawGlowStr,
      emissiveIntensity: typeof p.emissive_intensity === 'number' ? p.emissive_intensity : undefined,
      opacity: resolvedOpacity,
      metalness: typeof p.metalness === 'number' ? p.metalness : undefined,
      roughness: typeof p.roughness === 'number' ? p.roughness : undefined,
      glow: typeof p.glow === 'boolean' ? p.glow : Boolean(rawGlowStr),
      glass: typeof p.glass === 'boolean' ? p.glass : undefined,
      inkOutline: typeof p.ink_outline === 'boolean' ? p.ink_outline : undefined,
      cut:
        kind === 'cutaway_block' || kind === 'cylinder_block' || kind === 'chamber' || kind === 'cutaway_cyl'
          ? null
          : parseProgramCut(p.cut),
      motions: [],
      live: resolvedShow === false ? { show: false } : {},
    }
    result.nodes.push(node)

    if (typeof p.motion === 'string' && p.motion.trim()) {
      const mKind = p.motion.trim().toLowerCase()
      const basePos = placements[0]?.pos || [0, 0, 0]
      const baseRot = placements[0]?.rotDeg || [0, 0, 0]
      const crankCenter = arr3(p.crank_center, [0, -0.75, 0])!
      const crankR = Math.max(0.04, num(p.crank_r, 0.28))
      const rodLen = Math.max(crankR + 0.08, num(p.rod_len, 0.92))
      const crankSpeed = num(p.crank_speed, 2.4)
      const pistonOffset = num(p.piston_offset, 0)
      const strokeAmp = num(p.stroke_amp, 0.22)
      const motionPhase = num(p.phase, 0)

      if (mKind === 'spin' || mKind === 'spin_z') {
        node.motions.push({ kind: 'spin', axis: [0, 0, 1], period: 4, lineNum: nodeLine })
      } else if (mKind === 'spin_y') {
        node.motions.push({ kind: 'spin', axis: [0, 1, 0], period: 4, lineNum: nodeLine })
      } else if (mKind === 'spin_x') {
        node.motions.push({ kind: 'spin', axis: [1, 0, 0], period: 4, lineNum: nodeLine })
      } else if (mKind === 'bob') {
        node.motions.push({ kind: 'bob', axis: [0, 1, 0], amount: 0.12, period: 3, lineNum: nodeLine })
      } else if (mKind === 'pulse') {
        node.motions.push({ kind: 'pulse', axis: [0, 1, 0], amount: 0.08, period: 1.8, lineNum: nodeLine })
      } else if (
        mKind === 'crank_shaft' ||
        mKind === 'crank' ||
        mKind === 'crank_piston' ||
        mKind === 'crank_rod' ||
        mKind === 'valve_intake' ||
        mKind === 'valve_exhaust' ||
        mKind === 'spark_flash' ||
        mKind === 'combustion' ||
        mKind === 'reciprocate' ||
        mKind === 'piston' ||
        mKind === 'rod_oscillate'
      ) {
        result.ticks.push({
          id: `ft_motion_${++tickCounter}`,
          lineNum: nodeLine,
          fn: (t: number) => {
            const theta = t * crankSpeed + motionPhase
            const cycle = ((theta % (Math.PI * 4)) + Math.PI * 4) % (Math.PI * 4)
            if (mKind === 'crank_shaft' || mKind === 'crank') {
              node.live.rotDeg = [baseRot[0], baseRot[1], baseRot[2] - (theta * 180) / Math.PI]
            } else if (mKind === 'crank_piston') {
              const dx = crankR * Math.sin(theta)
              const pinY = crankCenter[1] + crankR * Math.cos(theta)
              const wristY = pinY + Math.sqrt(Math.max(0.01, rodLen * rodLen - dx * dx))
              node.live.pos = [basePos[0], wristY + pistonOffset, basePos[2]]
            } else if (mKind === 'crank_rod') {
              const cx = crankCenter[0]
              const cy = crankCenter[1]
              const pinX = cx + crankR * Math.sin(theta)
              const pinY = cy + crankR * Math.cos(theta)
              const dx = pinX - cx
              const wristY = pinY + Math.sqrt(Math.max(0.01, rodLen * rodLen - dx * dx))
              node.live.pos = [(cx + pinX) * 0.5, (wristY + pinY) * 0.5, crankCenter[2]]
              node.live.rotDeg = [baseRot[0], baseRot[1], (Math.atan2(dx, wristY - pinY) * 180) / Math.PI]
            } else if (mKind === 'valve_intake') {
              const open = cycle < Math.PI ? Math.sin(cycle) : 0
              node.live.pos = [basePos[0], basePos[1] - open * 0.14, basePos[2]]
            } else if (mKind === 'valve_exhaust') {
              const open = cycle >= Math.PI * 3 ? Math.sin(cycle - Math.PI * 3) : 0
              node.live.pos = [basePos[0], basePos[1] - open * 0.14, basePos[2]]
            } else if (mKind === 'spark_flash' || mKind === 'combustion') {
              const firing = cycle >= Math.PI * 1.85 && cycle <= Math.PI * 2.45
              const flash = firing ? Math.sin(((cycle - Math.PI * 1.85) / (Math.PI * 0.6)) * Math.PI) : 0
              node.live.scale = (typeof p.scale === 'number' ? p.scale : 1) * (0.25 + flash * 0.95)
              node.live.glow = clamp(0.18 + flash * 0.82, 0, 1)
            } else if (mKind === 'reciprocate' || mKind === 'piston') {
              node.live.pos = [basePos[0], basePos[1] + Math.sin(t * 4.2 + motionPhase) * strokeAmp, basePos[2]]
            } else if (mKind === 'rod_oscillate') {
              node.live.pos = [basePos[0], basePos[1] + Math.sin(t * 4.2 + motionPhase) * strokeAmp, basePos[2]]
              node.live.rotDeg = [baseRot[0], baseRot[1], baseRot[2] + ((Math.cos(t * 4.2 + motionPhase) * 0.14) * 180) / Math.PI]
            }
          },
        })
      }
    }

    if (typeof p.label === 'string' && p.label.trim() && result.labels.length < MAX_LABELS) {
      const lblText = p.label.trim().slice(0, 60)
      const isDup = result.labels.some((l) => l.text.toLowerCase() === lblText.toLowerCase())
      if (!isDup) {
        result.labels.push({
          id: `fl_${++labelCounter}`,
          text: lblText,
          targetId: node.id,
          point: null,
          side: null,
          lineNum: nodeLine,
        })
      }
    }

    return makeHandle(node)
  }

  const fApi: Record<string, unknown> = {}
  const PART_NAMES = [
    'box', 'cube', 'block', 'beam', 'link', 'arm', 'slab', 'frame', 'panel', 'blade',
    'cyl', 'cylinder', 'rod', 'shaft', 'bar', 'strut', 'piston', 'pillar', 'post',
    'cone', 'pyramid', 'spike', 'nozzle', 'tube', 'lathe', 'sphere', 'orb', 'ball', 'core', 'dome',
    'torus', 'ring', 'coil', 'capsule', 'pipe', 'spring', 'gear', 'extrude', 'blob', 'poly', 'crystal',
    'cutaway_block', 'cylinder_block', 'chamber', 'cutaway_cyl', 'crank', 'crankshaft',
    'disc', 'coin', 'ellipsoid', 'egg', 'fan', 'turbine', 'rotor', 'propeller', 'impeller',
  ]
  for (const k of PART_NAMES) {
    fApi[k] = (op?: Record<string, unknown>) => addPart(k, op)
  }
  fApi.arrow = (a: unknown, b?: Record<string, unknown>) =>
    Array.isArray(a) ? addPart('arrow', Object.assign({}, b || {}, { points: a })) : addPart('arrow', (a as Record<string, unknown>) || {})
  fApi.surface = (fn: (u: number, v: number) => unknown, op?: Record<string, unknown>) => {
    const o = Object.assign({}, op || {})
    if (typeof fn !== 'function') return addPart('surface', o)
    const segments = clamp(Math.round(num(o.segments ?? o.steps, 48)), 4, 120)
    const rows = clamp(Math.round(num(o.rows ?? o.steps, 20)), 2, 80)
    const uRange = Array.isArray(o.u) && o.u.length >= 2 ? [num(o.u[0], 0), num(o.u[1], 1)] : [0, 1]
    const vRange = Array.isArray(o.v) && o.v.length >= 2 ? [num(o.v[0], 0), num(o.v[1], 1)] : [0, 1]
    const grid: Array<Array<[number, number, number]>> = []
    for (let j = 0; j <= rows; j++) {
      const row: Array<[number, number, number]> = []
      const vv = vRange[0] + ((vRange[1] - vRange[0]) * j) / rows
      for (let i = 0; i <= segments; i++) {
        const uu = uRange[0] + ((uRange[1] - uRange[0]) * i) / segments
        const pt = arr3(fn(uu, vv), [0, 0, 0])!
        row.push([r3(pt[0]), r3(pt[1]), r3(pt[2])])
      }
      grid.push(row)
    }
    delete o.segments
    delete o.rows
    delete o.u
    delete o.v
    return addPart('surface', Object.assign(o, { grid }))
  }
  fApi.group = (...args: unknown[]) => {
    let fn: ((f: unknown) => void) | null = null
    let op: Record<string, unknown> | undefined
    let grpName: string | undefined
    for (const arg of args) {
      if (typeof arg === 'function' && !fn) fn = arg as (f: unknown) => void
      else if (typeof arg === 'string' && !grpName) grpName = arg
      else if (arg && typeof arg === 'object' && !Array.isArray(arg) && !op) op = arg as Record<string, unknown>
    }
    const mergedOp = grpName && (!op || !op.name) ? Object.assign({}, op || {}, { name: grpName }) : op
    const gHandle = addPart('group', mergedOp)
    if (fn) {
      const saved = currentParent
      currentParent = gHandle.id as string
      try {
        fn(fProxy)
      } finally {
        currentParent = saved
      }
    }
    return gHandle
  }
  fApi.beat = (n: unknown) => {
    if (typeof n === 'number' && Number.isFinite(n)) currentLine = Math.max(0, Math.round(n))
    return fApi
  }
  fApi.line = fApi.beat
  fApi.label = (pointOrPart: unknown, text: unknown, op?: Record<string, unknown>) => {
    const t = String(text == null ? '' : text).trim()
    if (!t || result.labels.length >= MAX_LABELS) return null
    const clippedText = t.slice(0, 60)
    const o = op || {}
    let partTarget = pointOrPart && typeof pointOrPart === 'object' && !Array.isArray(pointOrPart) ? (pointOrPart as { id?: string }) : null
    if (!partTarget && typeof pointOrPart === 'string' && pointOrPart.trim()) {
      const q = pointOrPart.trim().toLowerCase()
      const matchedNode =
        result.nodes.find((nd) => nd.id.toLowerCase() === q) ||
        result.nodes.find((nd) => (nd.name || '').toLowerCase() === q) ||
        result.nodes.find((nd) => (nd.name || '').toLowerCase().includes(q) || nd.kind.toLowerCase() === q)
      if (matchedNode) partTarget = { id: matchedNode.id }
    }
    const isDup = result.labels.some(
      (l) => l.text.toLowerCase() === clippedText.toLowerCase() && (l.targetId === (partTarget?.id || null) || !partTarget),
    )
    if (isDup) return null
    const pt = !partTarget ? arr3(pointOrPart, [0, 0, 0]) : null
    const spec: ProgramLabelSpec = {
      id: `fl_${++labelCounter}`,
      text: clippedText,
      targetId: partTarget?.id || null,
      point: pt,
      side: o.side === 'left' || o.side === 'right' ? o.side : null,
      lineNum: typeof o.line === 'number' ? Math.max(0, Math.round(o.line)) : currentLine,
    }
    result.labels.push(spec)
    return spec
  }
  fApi.copies = (opts: unknown, fnOrPart?: unknown) => {
    const o = opts && typeof opts === 'object' ? (opts as Record<string, unknown>) : {}
    const fn = typeof fnOrPart === 'function' ? fnOrPart : typeof o.fn === 'function' ? o.fn : null
    if (fn) return (fApi.group as (...a: unknown[]) => unknown)(Object.assign({}, o, { copies: o }), fn)
    return null
  }
  fApi.around = (opts: unknown, fnOrPart?: unknown) => {
    const o = opts && typeof opts === 'object' ? (opts as Record<string, unknown>) : {}
    const fn = typeof fnOrPart === 'function' ? fnOrPart : typeof o.fn === 'function' ? o.fn : null
    if (fn) return (fApi.group as (...a: unknown[]) => unknown)(Object.assign({}, o, { around: o }), fn)
    return null
  }
  fApi.mirror = (axisOrOpts: unknown, fnOrPart?: unknown) => {
    const mirrorVal =
      typeof axisOrOpts === 'string' || Array.isArray(axisOrOpts)
        ? axisOrOpts
        : axisOrOpts && typeof axisOrOpts === 'object'
          ? (axisOrOpts as Record<string, unknown>).axis ?? 'x'
          : 'x'
    const fn = typeof fnOrPart === 'function' ? fnOrPart : null
    if (fn) return (fApi.group as (...a: unknown[]) => unknown)({ mirror: mirrorVal }, fn)
    if (fnOrPart && typeof fnOrPart === 'object') {
      ;(fnOrPart as Record<string, unknown>).mirror = mirrorVal
      return fnOrPart
    }
    return null
  }
  fApi.find = fApi.get = fApi.part = (nameOrId: unknown) => {
    if (typeof nameOrId !== 'string' || !nameOrId.trim()) return null
    const q = nameOrId.trim().toLowerCase()
    const nd =
      result.nodes.find((n) => n.id.toLowerCase() === q) ||
      result.nodes.find((n) => (n.name || '').toLowerCase() === q) ||
      result.nodes.find((n) => (n.name || '').toLowerCase().includes(q))
    return nd ? makeHandle(nd) : null
  }
  Object.defineProperty(fApi, 'last', {
    enumerable: true,
    get: () => (result.nodes.length > 0 ? makeHandle(result.nodes[result.nodes.length - 1]) : null),
  })
  fApi.tick = (fn: unknown) => {
    if (typeof fn !== 'function' || result.ticks.length >= MAX_TICKS) return null
    const rawFn = fn as (t: number, dt: number) => void
    const wrapped = (t: number, dt: number) => {
      inTick = true
      try {
        rawFn(t, dt)
      } finally {
        inTick = false
      }
    }
    const spec: ProgramTickSpec = { id: `ft_${++tickCounter}`, lineNum: currentLine, fn: wrapped }
    result.ticks.push(spec)
    return spec
  }
  fApi.move = (target: unknown, op?: Record<string, unknown>) => {
    const o = op || {}
    const targetObj = target && typeof target === 'object' ? (target as { id?: string }) : null
    if (!targetObj?.id) return null
    const to = arr3(o.to, null) || undefined
    const rotDeg = arr3(o.rot, null) || undefined
    if (!to && !rotDeg) return null
    result.moves.push({
      targetId: targetObj.id,
      to,
      rotDeg,
      secs: typeof o.secs === 'number' && Number.isFinite(o.secs) ? Math.max(0.05, o.secs) : 0.8,
      lineNum: currentLine,
    })
    return target
  }
  fApi.view = fApi.camera = (op?: Record<string, unknown>) => {
    const o = op || {}
    const normTurn = (v: number) => ((((v + 180) % 360) + 360) % 360) - 180
    const viewSpec = {
      turn: typeof o.turn === 'number' && Number.isFinite(o.turn) ? normTurn(o.turn) : undefined,
      tilt: typeof o.tilt === 'number' && Number.isFinite(o.tilt) ? clamp(o.tilt, -80, 80) : undefined,
      zoom: typeof o.zoom === 'number' && Number.isFinite(o.zoom) ? clamp(o.zoom, 0.5, 3) : undefined,
      spin: typeof o.spin === 'number' && Number.isFinite(o.spin) ? o.spin : undefined,
      lineNum: currentLine,
    }
    if (inTick) {
      if (result.views.length > 0) result.views[result.views.length - 1] = viewSpec
      else result.views.push(viewSpec)
    } else {
      result.views.push(viewSpec)
    }
    return fApi
  }
  fApi.readout = (values: unknown) => {
    if (!values || typeof values !== 'object' || Array.isArray(values)) return fApi
    const obj = values as Record<string, unknown>
    for (const k of Object.keys(obj).slice(0, 6)) {
      const key = String(k).slice(0, 24)
      const val = obj[k]
      if (val == null) delete readoutState.values[key]
      else readoutState.values[key] = String(val).slice(0, 32)
    }
    readoutState.dirty = true
    readoutState.hasEverBeenSet = true
    return fApi
  }

  const NON_GEOMETRY_PROXY_PROPS = new Set([
    'then', 'toJSON', 'valueOf', 'toString', 'constructor', 'prototype',
    'filter', 'map', 'forEach', 'reduce', 'slice', 'splice', 'push', 'pop', 'length',
  ])
  fProxy = new Proxy(fApi, {
    get(target, prop) {
      if (typeof prop === 'string' && !(prop in target)) {
        if (NON_GEOMETRY_PROXY_PROPS.has(prop)) return undefined
        return (op?: Record<string, unknown>) => addPart(prop, op)
      }
      return target[prop as string]
    },
  })

  try {
    runSandboxedJS(trimmed, {
      f: fProxy,
      figure: () => fProxy,
      say: () => {
        currentLine += 1
      },
      deg: (r: number) => (r * 180) / Math.PI,
      rad: (d: number) => (d * Math.PI) / 180,
      v3: (x = 0, y = 0, z = 0): [number, number, number] => [x, y, z],
      Math,
      Array,
      Object,
      Number,
      String,
      Boolean,
      JSON,
      Set,
      Map,
      isFinite,
      isNaN,
      parseInt,
      parseFloat,
      Infinity,
      NaN,
      undefined,
      PI: Math.PI,
      TAU: Math.PI * 2,
      sin: Math.sin,
      cos: Math.cos,
      tan: Math.tan,
      atan2: Math.atan2,
      sqrt: Math.sqrt,
      abs: Math.abs,
      min: Math.min,
      max: Math.max,
      floor: Math.floor,
      ceil: Math.ceil,
      round: Math.round,
      pow: Math.pow,
      hypot: Math.hypot,
      clamp,
      lerp: (a: number, b: number, t: number) => a + (b - a) * t,
      console: { log: () => {}, warn: () => {}, error: () => {}, info: () => {} },
      window: undefined,
      document: undefined,
      globalThis: undefined,
      fetch: undefined,
      XMLHttpRequest: undefined,
      WebSocket: undefined,
      localStorage: undefined,
      sessionStorage: undefined,
      Function: undefined,
    })
  } catch (err) {
    result.error = err instanceof Error ? err.message : String(err)
  }

  return result
}
