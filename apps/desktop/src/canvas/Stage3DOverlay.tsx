import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Pin } from 'lucide-react'
import * as THREE from 'three'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js'
import { mergeVertices } from 'three/examples/jsm/utils/BufferGeometryUtils.js'
import { resolveTone, type Point2D } from './drawEngine2D'
import { CLICKY_HAND_FONT, ClickyWhiteboardCard } from './ClickyWhiteboardCard'
import { foleyAudio } from './foleyAudio'
import { apiClient } from '../services/apiClient'
import {
  buildKernelGeometry,
  compileFigure3DProgram,
  type CompiledFigureProgram,
  type ProgramNode,
} from './figure3dKernel'

export interface FigurePartSpec {
  kind?: string
  shape?: string
  type?: string
  primitive?: string
  pos?: [number, number, number]
  from?: [number, number, number]
  to?: [number, number, number]
  axis?: string | [number, number, number]
  rot?: [number, number, number]
  scale?: [number, number, number]
  size?: [number, number, number]
  color?: string
  tone?: string
  mat?: string
  r?: number
  top?: number
  top_w?: number
  top_d?: number
  h?: number
  w?: number
  d?: number
  width?: number
  height?: number
  depth?: number
  radius?: number
  length?: number
  thickness?: number
  diameter?: number
  bevel?: number
  inner?: number
  tube?: number
  arc?: number
  teeth?: number
  coils?: number
  wire?: number
  faces?: number
  twists?: number
  inverted?: boolean
  strands?: number
  rungs?: number
  p?: number
  q?: number
  points?: Array<[number, number, number]>
  closed?: boolean
  dome?: boolean
  glass?: boolean
  opacity?: number
  metalness?: number
  roughness?: number
  emissive?: string
  emissive_intensity?: number
  glow?: boolean
  ink_outline?: boolean
  cut?: boolean | string | { axis?: string; at?: number }
  mirror?: string | string[]
  around?: { count?: number; axis?: string | [number, number, number]; center?: [number, number, number]; arc?: number; radius?: number; r?: number }
  copies?: { count?: number; step?: [number, number, number]; turn?: [number, number, number] }
  radial_count?: number
  radial_radius?: number
  radial_axis?: 'x' | 'y' | 'z'
  orbit_radius?: number
  orbit_speed?: number
  orbit_tilt?: number
  orbit_phase?: number
  orbit_center?: [number, number, number]
  build_delay_ms?: number
  line?: number
  group?: string
  explode_offset?: [number, number, number]
  stroke_amp?: number
  phase?: number
  crank_center?: [number, number, number]
  crank_r?: number
  rod_len?: number
  crank_speed?: number
  piston_offset?: number
  motion?:
    | 'spin'
    | 'spin_x'
    | 'spin_y'
    | 'spin_z'
    | 'bob'
    | 'pulse'
    | 'orbit'
    | 'reciprocate'
    | 'piston'
    | 'rod_oscillate'
    | 'crank_shaft'
    | 'crank'
    | 'crank_piston'
    | 'crank_rod'
    | 'valve_intake'
    | 'valve_exhaust'
    | 'spark_flash'
    | 'combustion'
  label?: string
  name?: string
}

export interface Stage3DStageSpec {
  line?: number
  title: string
  caption?: string
  mode?: 'solo' | 'exploded' | 'assembled'
}

function resolvePartKind(p: FigurePartSpec): string {
  return String(p.kind || p.shape || p.type || p.primitive || 'box').trim().toLowerCase()
}

function resolvePartLabel(p: FigurePartSpec): string {
  return String(p.label || p.name || '').trim()
}

export interface Stage3DCallout {
  from: Point2D
  to: Point2D
  label: string
  tone?: string
  line?: number
}

export interface Stage3DProps {
  id: string
  x: number
  y: number
  width: number
  height: number
  zIndex?: number
  framed?: boolean
  erasing?: boolean
  releasedMaxLine?: number
  app?: string
  headline?: string
  title?: string
  code?: string
  parts?: FigurePartSpec[]
  callouts?: Stage3DCallout[]
  stageMode?: string
  stages?: Stage3DStageSpec[]
  assembleLine?: number
  isFullscreen?: boolean
  onClose?: (id: string) => void
  onPin?: (id: string) => void
  onToggleFullscreen?: (id: string) => void
  onDownload?: (id: string, dataUrl?: string) => void
  onAskPart?: (partName: string) => void
  onMoveOffset?: (id: string, dx: number, dy: number) => void
  onFocus?: (id: string) => void
}

const REAL_3D_TONES: Record<string, string> = {
  ink: '#22262E',
  charcoal: '#262A32',
  black: '#1A1D23',
  slate: '#5D6570',
  gunmetal: '#363C46',
  titanium: '#7B8490',
  silver: '#C9D1D9',
  white: '#EDEBE6',
  ivory: '#F3F0EA',
  grey: '#8B8E93',
  butter: '#E0C477',
  gold: '#DFB13B',
  brass: '#C8A24A',
  amber: '#C98A2C',
  sun: '#E5AE32',
  orange: '#C9692E',
  peach: '#D8A287',
  skin: '#E0AC8B',
  coral: '#C1604F',
  red: '#B82520',
  crimson: '#A81C1C',
  scarlet: '#C92A2A',
  maroon: '#781B1B',
  pink: '#C7848F',
  lilac: '#9E92C0',
  violet: '#5D4D90',
  purple: '#5D4D90',
  sky: '#5E98D4',
  cyan: '#38BDF8',
  cobalt: '#2F5689',
  navy: '#1E3A5F',
  blue: '#2F5689',
  mint: '#88B999',
  green: '#53794A',
  leaf: '#53794A',
  brown: '#6D4A2F',
  tan: '#B9946F',
  cream: '#E4D9C2',
  bronze: '#A97142',
  concrete: '#8D939B',
  stone: '#7C828B',
  limestone: '#C9C4B8',
  bakelite: '#281F1D',
  ruby: '#B91C1C',
  emerald: '#10B981',
  sapphire: '#2563EB',
  yellow: '#EAB308',
  teal: '#14B8A6',
}

function resolveRealTone(tone?: string, fallback = '#6E7782'): string {
  if (!tone) return fallback
  const low = tone.toLowerCase().trim()
  if (REAL_3D_TONES[low]) return REAL_3D_TONES[low]
  const resolved = resolveTone(tone, fallback)
  if (resolved.startsWith('#') || resolved.startsWith('rgb')) return resolved
  return fallback
}

function easeOutBack(t: number, c1 = 1.18): number {
  const c3 = c1 + 1
  const x = Math.max(0, Math.min(1, t))
  return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2)
}

function parseAxisVector(axis?: string | [number, number, number]): THREE.Vector3 | null {
  if (!axis) return null
  if (Array.isArray(axis) && axis.length >= 3) {
    const v = new THREE.Vector3(axis[0], axis[1], axis[2])
    return v.lengthSq() > 1e-10 ? v.normalize() : null
  }
  if (typeof axis === 'string') {
    const m = /^\s*([+-]?)\s*([xyz])\s*$/i.exec(axis)
    if (!m) return null
    const s = m[1] === '-' ? -1 : 1
    const k = m[2].toLowerCase()
    return new THREE.Vector3(k === 'x' ? s : 0, k === 'y' ? s : 0, k === 'z' ? s : 0)
  }
  return null
}

function orientGeometryAxis(
  geo: THREE.BufferGeometry,
  axis?: string | [number, number, number],
  natural: 'x' | 'y' | 'z' = 'y',
): THREE.BufferGeometry {
  const to = parseAxisVector(axis)
  if (!to) return geo
  const from = new THREE.Vector3(natural === 'x' ? 1 : 0, natural === 'y' ? 1 : 0, natural === 'z' ? 1 : 0)
  if (to.distanceToSquared(from) < 1e-10) return geo
  geo.applyQuaternion(new THREE.Quaternion().setFromUnitVectors(from, to))
  return geo
}

function roundLatheProfile(
  outline: Array<[number, number]>,
  roundedIndices: number[],
  b: number,
  steps = 4,
): THREE.Vector2[] {
  const pts: Array<[number, number]> = []
  for (let i = 0; i < outline.length; i++) {
    if (roundedIndices.includes(i) && i > 0 && i < outline.length - 1) {
      const prev = outline[i - 1]
      const corner = outline[i]
      const next = outline[i + 1]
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
      for (let s = 0; s <= steps; s++) {
        const t = s / steps
        const u = 1 - t
        pts.push([
          u * u * sx + 2 * u * t * corner[0] + t * t * ex,
          u * u * sy + 2 * u * t * corner[1] + t * t * ey,
        ])
      }
    } else {
      pts.push(outline[i])
    }
  }
  return pts.map(([px, py]) => new THREE.Vector2(Math.max(0, px), py))
}

function mergeGeometries(geos: THREE.BufferGeometry[]): THREE.BufferGeometry {
  const positions: number[] = []
  const normals: number[] = []
  const indices: number[] = []
  for (const g of geos) {
    if (!g.attributes.normal) g.computeVertexNormals()
    const base = positions.length / 3
    const p = g.attributes.position
    const n = g.attributes.normal
    for (let i = 0; i < p.count; i++) {
      positions.push(p.getX(i), p.getY(i), p.getZ(i))
      normals.push(n.getX(i), n.getY(i), n.getZ(i))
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
  out.setIndex(indices)
  return out
}

function createGlowTexture(hexColor: string): THREE.Texture | null {
  if (typeof document === 'undefined') return null
  const canvas = document.createElement('canvas')
  canvas.width = 64
  canvas.height = 64
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  const c = new THREE.Color(hexColor)
  const r = Math.round(c.r * 255)
  const g = Math.round(c.g * 255)
  const b = Math.round(c.b * 255)
  const grad = ctx.createRadialGradient(32, 32, 2, 32, 32, 32)
  grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, 0.92)`)
  grad.addColorStop(0.35, `rgba(${r}, ${g}, ${b}, 0.42)`)
  grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0.0)`)
  ctx.fillStyle = grad
  ctx.fillRect(0, 0, 64, 64)
  const tex = new THREE.CanvasTexture(canvas)
  tex.needsUpdate = true
  return tex
}

function createInflatedGlowGeometry(geo: THREE.BufferGeometry, inflateDist: number): THREE.BufferGeometry {
  let g = geo.clone()
  try {
    g.deleteAttribute('uv')
    g.deleteAttribute('normal')
    g = mergeVertices(g, 1e-4)
  } catch {
    // keep cloned geo if welding fails
  }
  g.computeVertexNormals()
  const pos = g.attributes.position
  const norm = g.attributes.normal
  if (pos && norm) {
    for (let i = 0; i < pos.count; i++) {
      pos.setXYZ(
        i,
        pos.getX(i) + norm.getX(i) * inflateDist,
        pos.getY(i) + norm.getY(i) * inflateDist,
        pos.getZ(i) + norm.getZ(i) * inflateDist,
      )
    }
    pos.needsUpdate = true
  }
  return g
}

function attachEmissiveGlowHalo(
  mesh: THREE.Mesh,
  geo: THREE.BufferGeometry,
  glowHex: string,
  kind: string,
  cutClip?: CutPlaneResult | null,
  allowPointLight = false,
  parentOpacity = 1.0,
): boolean {
  if (!geo.boundingSphere) geo.computeBoundingSphere()
  const radius = geo.boundingSphere?.radius ?? 0.3
  const opScale = Math.max(0.08, Math.min(1.0, parentOpacity))
  // Skip solid additive halo fill when a large shell is translucent (prevents whiteout occlusion of internals)
  if (parentOpacity < 0.85 && radius > 0.55) {
    return false
  }
  const isSmallCompactSphere = (kind === 'sphere' || kind === 'orb' || kind === 'ball' || kind === 'core') && radius < 0.25
  if (isSmallCompactSphere) {
    const tex = createGlowTexture(glowHex)
    if (tex) {
      const spriteMat = new THREE.SpriteMaterial({
        map: tex,
        blending: THREE.AdditiveBlending,
        transparent: true,
        opacity: 0.45 * opScale,
        depthWrite: false,
      })
      const sprite = new THREE.Sprite(spriteMat)
      const gRadius = Math.min(1.15, Math.max(0.1, radius * 2.1))
      sprite.scale.set(gRadius, gRadius, 1)
      mesh.add(sprite)
    }
  } else if (radius <= 0.95) {
    const innerInflate = Math.min(0.045, Math.max(0.012, radius * 0.045))
    const outerInflate = innerInflate * 2.0
    const clipPlanes = cutClip ? [cutClip.plane] : []
    const innerHalo = new THREE.Mesh(
      createInflatedGlowGeometry(geo, innerInflate),
      new THREE.MeshBasicMaterial({
        color: new THREE.Color(glowHex),
        transparent: true,
        opacity: 0.24 * opScale,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        toneMapped: true,
        clippingPlanes: clipPlanes,
      }),
    )
    const outerAura = new THREE.Mesh(
      createInflatedGlowGeometry(geo, outerInflate),
      new THREE.MeshBasicMaterial({
        color: new THREE.Color(glowHex),
        transparent: true,
        opacity: 0.1 * opScale,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        toneMapped: true,
        clippingPlanes: clipPlanes,
      }),
    )
    mesh.add(innerHalo)
    mesh.add(outerAura)
  }
  if (allowPointLight) {
    const ptLight = new THREE.PointLight(glowHex, 0.85 * opScale, 3.2, 1.5)
    mesh.add(ptLight)
    return true
  }
  return false
}

let _cachedGrainTex: THREE.DataTexture | null = null

function getStudioMicroGrainTexture(): THREE.DataTexture | null {
  if (_cachedGrainTex) return _cachedGrainTex
  try {
    const size = 32
    const data = new Uint8Array(size * size * 4)
    let seed = 1337
    for (let i = 0; i < size * size; i++) {
      seed = (Math.imul(1664525, seed) + 1013904223) >>> 0
      const v = 120 + (seed % 17)
      data[i * 4] = v
      data[i * 4 + 1] = v
      data[i * 4 + 2] = v
      data[i * 4 + 3] = 255
    }
    const tex = new THREE.DataTexture(data, size, size, THREE.RGBAFormat)
    tex.wrapS = THREE.RepeatWrapping
    tex.wrapT = THREE.RepeatWrapping
    tex.repeat.set(3, 3)
    tex.needsUpdate = true
    _cachedGrainTex = tex
    return tex
  } catch {
    return null
  }
}

let _cachedHatchTex: THREE.CanvasTexture | null = null

function getCutHatchTexture(): THREE.CanvasTexture | null {
  if (_cachedHatchTex) return _cachedHatchTex
  if (typeof document === 'undefined') return null
  try {
    const canvas = document.createElement('canvas')
    canvas.width = 64
    canvas.height = 64
    const ctx = canvas.getContext('2d')
    if (!ctx) return null
    ctx.fillStyle = '#E2E8F0'
    ctx.fillRect(0, 0, 64, 64)
    ctx.strokeStyle = 'rgba(15, 23, 42, 0.34)'
    ctx.lineWidth = 3
    for (let i = -64; i < 128; i += 12) {
      ctx.beginPath()
      ctx.moveTo(i, 0)
      ctx.lineTo(i + 64, 64)
      ctx.stroke()
    }
    const tex = new THREE.CanvasTexture(canvas)
    tex.wrapS = THREE.RepeatWrapping
    tex.wrapT = THREE.RepeatWrapping
    tex.repeat.set(6, 6)
    tex.needsUpdate = true
    _cachedHatchTex = tex
    return tex
  } catch {
    return null
  }
}

function applyCutHatchedInterior(
  mesh: THREE.Mesh,
  geo: THREE.BufferGeometry,
  baseHex: string,
  cutClip: CutPlaneResult,
): void {
  if (mesh.material instanceof THREE.MeshPhysicalMaterial) {
    mesh.material.side = THREE.FrontSide
    mesh.material.clippingPlanes = [cutClip.plane]
    mesh.material.needsUpdate = true
  }
  mesh.customDepthMaterial = new THREE.MeshDepthMaterial({
    depthPacking: THREE.RGBADepthPacking,
    clippingPlanes: [cutClip.plane],
    side: THREE.DoubleSide,
  })
  const existingBack = mesh.children.find((ch) => ch.userData?.isCutBackface)
  if (existingBack) return
  const interiorColor = new THREE.Color(baseHex).multiplyScalar(0.54)
  const backMat = new THREE.MeshStandardMaterial({
    color: interiorColor,
    roughness: 0.78,
    metalness: 0.08,
    side: THREE.BackSide,
    clippingPlanes: [cutClip.plane],
    polygonOffset: true,
    polygonOffsetFactor: 2,
    polygonOffsetUnits: 2,
  })
  const backMesh = new THREE.Mesh(geo, backMat)
  backMesh.userData.isCutBackface = true
  mesh.add(backMesh)
}

export function resolvePartMaterialParams(part: FigurePartSpec, isFramed: boolean): {
  color: string
  metalness: number
  roughness: number
  clearcoat: number
  clearcoatRoughness: number
  transparent: boolean
  opacity: number
  emissive: string
  emissiveIntensity: number
  isGlow: boolean
  isGlass: boolean
} {
  const matRaw = (part.mat || '').trim().toLowerCase()
  const [presetRaw, tintRaw] = matRaw ? matRaw.split(':').map((s) => s.trim()) : ['', '']
  const tintSpec = tintRaw || part.color || part.tone
  let isGlass = Boolean(part.glass) || presetRaw === 'glass' || presetRaw === 'water'
  let isGlow = Boolean(part.glow) || presetRaw === 'glow' || Number(part.emissive_intensity ?? 0) > 0.3
  let metalness = Number(part.metalness ?? 0.12)
  let roughness = Number(part.roughness ?? (isFramed ? 0.65 : 0.46))
  let clearcoat = isFramed ? 0 : 0.12
  let clearcoatRoughness = 0.28
  let color = isGlow ? resolveRealTone(tintSpec, '#38BDF8') : resolveRealTone(tintSpec, isGlass ? '#E6F3FF' : '#6E7782')
  let emissive = part.emissive ? resolveRealTone(part.emissive, color) : isGlow ? color : '#000000'
  let opacity = Number(part.opacity ?? (isGlass ? 0.24 : 1.0))
  let emissiveIntensity = Number(part.emissive_intensity ?? (isGlow ? (opacity < 0.99 ? 0.62 : 1.05) : part.emissive ? 0.5 : 0))

  if (presetRaw === 'steel' || presetRaw === 'stainless' || presetRaw === 'titanium' || presetRaw === 'iron') {
    color = tintSpec ? resolveRealTone(tintSpec) : presetRaw === 'iron' ? '#464C54' : presetRaw === 'titanium' ? '#707A88' : '#C2CCD8'
    metalness = part.metalness ?? (presetRaw === 'iron' ? 0.64 : presetRaw === 'titanium' ? 0.78 : 0.76)
    roughness = part.roughness ?? (presetRaw === 'iron' ? 0.44 : presetRaw === 'titanium' ? 0.28 : 0.22)
    clearcoat = presetRaw === 'iron' ? 0.08 : 0.16
  } else if (presetRaw === 'gunmetal') {
    color = tintSpec ? resolveRealTone(tintSpec, '#2A303A') : '#2A303A'
    metalness = part.metalness ?? 0.76
    roughness = part.roughness ?? 0.30
    clearcoat = 0.18
  } else if (presetRaw === 'charcoal' || presetRaw === 'graphite' || presetRaw === 'carbon') {
    color = tintSpec ? resolveRealTone(tintSpec, '#20242C') : '#20242C'
    metalness = part.metalness ?? 0.44
    roughness = part.roughness ?? 0.44
    clearcoat = 0.14
  } else if (presetRaw === 'obsidian' || presetRaw === 'darkmetal') {
    color = tintSpec ? resolveRealTone(tintSpec, '#181C24') : '#181C24'
    metalness = part.metalness ?? 0.82
    roughness = part.roughness ?? 0.22
    clearcoat = 0.28
  } else if (presetRaw === 'chrome' || presetRaw === 'alu' || presetRaw === 'aluminum' || presetRaw === 'aluminium' || presetRaw === 'silver') {
    color = tintSpec ? resolveRealTone(tintSpec) : presetRaw === 'chrome' ? '#EEF2F6' : presetRaw === 'silver' ? '#D4DCE4' : '#CFD6DE'
    metalness = part.metalness ?? (presetRaw === 'chrome' ? 0.94 : presetRaw === 'silver' ? 0.88 : 0.68)
    roughness = part.roughness ?? (presetRaw === 'chrome' ? 0.12 : presetRaw === 'silver' ? 0.18 : 0.30)
    clearcoat = presetRaw === 'chrome' ? 0.3 : presetRaw === 'silver' ? 0.24 : 0.14
  } else if (presetRaw === 'copper' || presetRaw === 'brass' || presetRaw === 'gold' || presetRaw === 'bronze') {
    const defHex = presetRaw === 'copper' ? '#D47B4A' : presetRaw === 'bronze' ? '#A97142' : presetRaw === 'brass' ? '#D6A848' : '#F2C14E'
    color = tintSpec ? resolveRealTone(tintSpec, defHex) : defHex
    metalness = part.metalness ?? (presetRaw === 'gold' ? 0.86 : presetRaw === 'brass' ? 0.84 : 0.82)
    roughness = part.roughness ?? (presetRaw === 'gold' ? 0.20 : presetRaw === 'brass' ? 0.22 : presetRaw === 'bronze' ? 0.26 : 0.24)
    clearcoat = presetRaw === 'gold' ? 0.25 : presetRaw === 'bronze' ? 0.18 : 0.22
  } else if (presetRaw === 'glass' || presetRaw === 'water') {
    isGlass = true
    color = tintSpec ? resolveRealTone(tintSpec, '#DCEEFF') : presetRaw === 'water' ? '#3B82A6' : '#DCEEFF'
    metalness = 0.06
    roughness = 0.05
    clearcoat = 1.0
    clearcoatRoughness = 0.04
    opacity = part.opacity ?? (presetRaw === 'water' ? 0.38 : 0.24)
  } else if (presetRaw === 'gloss' || presetRaw === 'paint' || presetRaw === 'ceramic' || presetRaw === 'plastic' || presetRaw === 'bakelite') {
    const defHex = presetRaw === 'ceramic' ? '#F5F0E6' : presetRaw === 'bakelite' ? '#2B201E' : '#6E7782'
    color = tintSpec ? resolveRealTone(tintSpec, defHex) : defHex
    metalness = part.metalness ?? (presetRaw === 'ceramic' ? 0.04 : 0.08)
    roughness = part.roughness ?? (presetRaw === 'bakelite' ? 0.28 : 0.34)
    clearcoat = presetRaw === 'bakelite' ? 0.55 : 0.35
    clearcoatRoughness = 0.22
  } else if (presetRaw === 'matte' || presetRaw === 'rubber' || presetRaw === 'wood' || presetRaw === 'paper' || presetRaw === 'soft' || presetRaw === 'concrete' || presetRaw === 'stone' || presetRaw === 'limestone') {
    const defHex =
      presetRaw === 'rubber'
        ? '#2E3238'
        : presetRaw === 'wood'
          ? '#C99A68'
          : presetRaw === 'concrete'
            ? '#8D939B'
            : presetRaw === 'stone'
              ? '#7A8089'
              : presetRaw === 'limestone'
                ? '#C9C4B8'
                : '#FAF7F0'
    color = tintSpec ? resolveRealTone(tintSpec, defHex) : defHex
    metalness = 0.02
    roughness = part.roughness ?? 0.86
    clearcoat = 0
  } else if (presetRaw === 'metal') {
    color = tintSpec ? resolveRealTone(tintSpec, '#C9D1DC') : '#C9D1DC'
    metalness = part.metalness ?? 0.6
    roughness = part.roughness ?? 0.35
    clearcoat = 0.12
  } else if (presetRaw === 'black') {
    color = tintSpec ? resolveRealTone(tintSpec, '#232730') : '#232730'
    metalness = part.metalness ?? 0.15
    roughness = part.roughness ?? 0.45
    clearcoat = 0.1
  } else if (presetRaw === 'glow') {
    isGlow = true
    emissive = resolveRealTone(tintSpec, '#38BDF8')
    color = opacity < 0.99 ? emissive : `#${new THREE.Color(emissive).lerp(new THREE.Color('#FFFFFF'), 0.22).getHexString()}`
    emissiveIntensity = Number(part.emissive_intensity ?? (opacity < 0.99 ? 0.65 : 1.25))
    metalness = 0.0
    roughness = 0.18
    clearcoat = 0
  } else if (!tintSpec && presetRaw && REAL_3D_TONES[presetRaw]) {
    color = REAL_3D_TONES[presetRaw]
  }

  return {
    color,
    metalness,
    roughness,
    clearcoat,
    clearcoatRoughness,
    transparent: isGlass || opacity < 0.99,
    opacity,
    emissive,
    emissiveIntensity,
    isGlow,
    isGlass,
  }
}

interface CutPlaneResult {
  plane: THREE.Plane
  localNormal: THREE.Vector3
  localPoint: THREE.Vector3
  cameraFacing?: boolean
}

const CUT_AXIS_ALIASES: Record<string, string> = {
  front: 'z',
  half: 'z',
  back: '-z',
  right: 'x',
  left: '-x',
  top: 'y',
  bottom: '-y',
}

function buildCutPlane(cut: FigurePartSpec['cut']): CutPlaneResult | null {
  if (!cut) return null
  const cameraFacing = cut === true
  const rawSpec = cut === true ? 'z' : typeof cut === 'object' ? cut.axis || 'z' : String(cut)
  const mapped = CUT_AXIS_ALIASES[rawSpec.trim().toLowerCase()] || rawSpec
  const axisVec = parseAxisVector(mapped)
  if (!axisVec) return null
  const at = typeof cut === 'object' && typeof cut.at === 'number' ? cut.at : 0
  const localNormal = axisVec.clone().negate()
  const localPoint = axisVec.clone().multiplyScalar(at)
  return {
    plane: new THREE.Plane().setFromNormalAndCoplanarPoint(localNormal, localPoint),
    localNormal,
    localPoint,
    cameraFacing,
  }
}

function buildMobiusGeometry(radius: number, stripWidth: number, thickness: number, halfTwists: number): THREE.BufferGeometry {
  const R = Math.max(0.22, radius)
  const W = Math.max(0.06, stripWidth) * 0.5
  const halfT = Math.max(0.012, thickness) * 0.5
  let k = Math.round(halfTwists)
  if (halfTwists !== 0 && k === 0) k = halfTwists > 0 ? 1 : -1

  const evalSurface = (u: number, v: number): { px: number; py: number; pz: number; nx: number; ny: number; nz: number } => {
    const phi = 0.5 * k * u
    const cosU = Math.cos(u)
    const sinU = Math.sin(u)
    const cosP = Math.cos(phi)
    const sinP = Math.sin(phi)
    const rad = R + v * cosP
    const px = rad * cosU
    const py = rad * sinU
    const pz = v * sinP

    const dPhiDu = 0.5 * k
    const dRadDu = -v * sinP * dPhiDu
    const dux = dRadDu * cosU - rad * sinU
    const duy = dRadDu * sinU + rad * cosU
    const duz = v * cosP * dPhiDu

    const dvx = cosP * cosU
    const dvy = cosP * sinU
    const dvz = sinP

    let nx = duy * dvz - duz * dvy
    let ny = duz * dvx - dux * dvz
    let nz = dux * dvy - duy * dvx
    const nLen = Math.hypot(nx, ny, nz) || 1
    nx /= nLen
    ny /= nLen
    nz /= nLen
    return { px, py, pz, nx, ny, nz }
  }

  const positions: number[] = []
  const indices: number[] = []

  if (Math.abs(k) % 2 === 1) {
    // Non-orientable Mobius strip: sweeping u in [0, 4*pi] covers both sides seamlessly
    const uSeg = 128
    const vSeg = 14
    for (let iu = 0; iu <= uSeg; iu++) {
      const u = (iu / uSeg) * Math.PI * 4
      for (let iv = 0; iv <= vSeg; iv++) {
        const v = -W + (iv / vSeg) * (2 * W)
        const s = evalSurface(u, v)
        positions.push(s.px + halfT * s.nx, s.py + halfT * s.ny, s.pz + halfT * s.nz)
      }
    }
    const stride = vSeg + 1
    for (let iu = 0; iu < uSeg; iu++) {
      for (let iv = 0; iv < vSeg; iv++) {
        const a = iu * stride + iv
        const b = (iu + 1) * stride + iv
        const c = (iu + 1) * stride + (iv + 1)
        const d = iu * stride + (iv + 1)
        indices.push(a, b, d, b, c, d)
      }
    }
    // Single continuous boundary rim connecting (u, +W) to (u + 2*pi, -W)
    const rimStart = positions.length / 3
    for (let iu = 0; iu <= uSeg; iu++) {
      const u = (iu / uSeg) * Math.PI * 4
      const sTop = evalSurface(u, W)
      const sBot = evalSurface(u + Math.PI * 2, -W)
      positions.push(
        sTop.px + halfT * sTop.nx,
        sTop.py + halfT * sTop.ny,
        sTop.pz + halfT * sTop.nz,
        sBot.px + halfT * sBot.nx,
        sBot.py + halfT * sBot.ny,
        sBot.pz + halfT * sBot.nz,
      )
    }
    for (let iu = 0; iu < uSeg; iu++) {
      const a = rimStart + iu * 2
      const b = a + 1
      const c = a + 2
      const d = a + 3
      indices.push(a, c, b, c, d, b)
    }
  } else {
    // Orientable band (even half-twists): explicit front (+halfT*N), back (-halfT*N), and 2 side rims
    const uSeg = 80
    const vSeg = 12
    const stride = vSeg + 1
    for (const sign of [1, -1]) {
      const baseOff = positions.length / 3
      for (let iu = 0; iu <= uSeg; iu++) {
        const u = (iu / uSeg) * Math.PI * 2
        for (let iv = 0; iv <= vSeg; iv++) {
          const v = -W + (iv / vSeg) * (2 * W)
          const s = evalSurface(u, v)
          positions.push(s.px + sign * halfT * s.nx, s.py + sign * halfT * s.ny, s.pz + sign * halfT * s.nz)
        }
      }
      for (let iu = 0; iu < uSeg; iu++) {
        for (let iv = 0; iv < vSeg; iv++) {
          const a = baseOff + iu * stride + iv
          const b = baseOff + (iu + 1) * stride + iv
          const c = baseOff + (iu + 1) * stride + (iv + 1)
          const d = baseOff + iu * stride + (iv + 1)
          if (sign > 0) indices.push(a, b, d, b, c, d)
          else indices.push(a, d, b, b, d, c)
        }
      }
    }
    for (const edgeV of [-W, W]) {
      const rimOff = positions.length / 3
      for (let iu = 0; iu <= uSeg; iu++) {
        const u = (iu / uSeg) * Math.PI * 2
        const s = evalSurface(u, edgeV)
        positions.push(
          s.px + halfT * s.nx,
          s.py + halfT * s.ny,
          s.pz + halfT * s.nz,
          s.px - halfT * s.nx,
          s.py - halfT * s.ny,
          s.pz - halfT * s.nz,
        )
      }
      for (let iu = 0; iu < uSeg; iu++) {
        const a = rimOff + iu * 2
        const b = a + 1
        const c = a + 2
        const d = a + 3
        if (edgeV > 0) indices.push(a, c, b, c, d, b)
        else indices.push(a, b, c, c, b, d)
      }
    }
  }

  const geo = new THREE.BufferGeometry()
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
  geo.setIndex(indices)
  geo.computeVertexNormals()
  return geo
}

function buildPartGeometry(part: FigurePartSpec, isFramed: boolean): { geo: THREE.BufferGeometry; centerPos?: [number, number, number]; resolvedAxis?: string | [number, number, number]; resolvedH?: number } {
  const kind = resolvePartKind(part)
  const sz = Array.isArray(part.size) && part.size.length >= 3 ? part.size : undefined
  const explicitR = part.r ?? part.radius ?? (part.diameter !== undefined ? Number(part.diameter) * 0.5 : undefined)
  const r = Math.max(0.03, Number(explicitR ?? (sz ? Math.min(sz[0], sz[2]) * 0.5 : 0.35)))
  const bw = Math.max(0.03, Number(part.w ?? part.width ?? sz?.[0] ?? (explicitR !== undefined ? explicitR * 2 : 0.28)))
  const bd = Math.max(0.03, Number(part.d ?? part.depth ?? part.thickness ?? sz?.[2] ?? (explicitR !== undefined ? explicitR * 2 : 0.28)))
  let h = Math.max(0.03, Number(part.h ?? part.height ?? part.length ?? sz?.[1] ?? (explicitR !== undefined ? explicitR * 2 : 0.28)))
  let centerPos: [number, number, number] | undefined
  let axis = part.axis

  // `from` -> `to` auto-placement & axis orientation for cylinders, cones, tubes, capsules, and box/beam links
  if (
    part.from &&
    part.to &&
    (kind === 'cyl' || kind === 'cylinder' || kind === 'rod' || kind === 'shaft' || kind === 'bar' || kind === 'strut' || kind === 'piston' || kind === 'pillar' || kind === 'post' || kind === 'cone' || kind === 'pyramid' || kind === 'spike' || kind === 'nozzle' || kind === 'tube' || kind === 'capsule' || kind === 'disc' || kind === 'coin' || kind === 'box' || kind === 'cube' || kind === 'block' || kind === 'beam' || kind === 'link' || kind === 'arm' || kind === 'slab' || kind === 'frame' || kind === 'panel' || kind === 'blade')
  ) {
    const dx = part.to[0] - part.from[0]
    const dy = part.to[1] - part.from[1]
    const dz = part.to[2] - part.from[2]
    const len = Math.hypot(dx, dy, dz)
    if (len > 1e-5) {
      h = len
      centerPos = [(part.from[0] + part.to[0]) / 2, (part.from[1] + part.to[1]) / 2, (part.from[2] + part.to[2]) / 2]
      axis = [dx / len, dy / len, dz / len]
    }
  }

  switch (kind) {
    case 'cyl':
    case 'cylinder':
    case 'rod':
    case 'shaft':
    case 'bar':
    case 'strut':
    case 'piston':
    case 'pillar':
    case 'post': {
      const topR = part.top !== undefined ? Math.max(0, Number(part.top)) : r
      const b = Math.min(Math.max(0, Number(part.bevel ?? (isFramed ? 0 : Math.min(r, topR || r, h) * 0.025))), Math.min(r, h) * 0.14)
      if (b > 0.002) {
        const outline: Array<[number, number]> = [[0, -h / 2], [r, -h / 2], [topR, h / 2], [0, h / 2]]
        const pts = roundLatheProfile(outline, topR > 0 ? [1, 2] : [1], b)
        return { geo: orientGeometryAxis(new THREE.LatheGeometry(pts, 48), axis, 'y'), centerPos, resolvedAxis: axis, resolvedH: h }
      }
      return { geo: orientGeometryAxis(new THREE.CylinderGeometry(topR, r, h, 40), axis, 'y'), centerPos, resolvedAxis: axis, resolvedH: h }
    }
    case 'cutaway_block':
    case 'cylinder_block':
    case 'chamber':
    case 'cutaway_cyl': {
      const blockW = Math.max(0.24, Number(part.w ?? part.width ?? sz?.[0] ?? r * 2.4))
      const blockD = Math.max(0.24, Number(part.d ?? part.depth ?? part.thickness ?? sz?.[2] ?? r * 2.2))
      const blockH = Math.max(0.2, Number(part.h ?? part.height ?? part.length ?? sz?.[1] ?? 1.25))
      const hx = blockW / 2
      const hz = blockD / 2
      const boreR = Math.min(hx * 0.82, hz * 0.82, Math.max(0.08, Number(part.inner ?? r * 0.78)))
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
      const geo = new THREE.ExtrudeGeometry(shape, {
        depth: blockH,
        bevelEnabled: true,
        bevelThickness: 0.015,
        bevelSize: 0.012,
        bevelSegments: 2,
        curveSegments: 32,
      })
      geo.translate(0, 0, -blockH / 2)
      geo.rotateX(-Math.PI / 2)
      geo.computeVertexNormals()
      return { geo: orientGeometryAxis(geo, axis, 'y') }
    }
    case 'crank':
    case 'crankshaft': {
      const mainR = Math.max(0.04, r * 0.24)
      const crankThrow = Math.max(0.08, Number(part.crank_r ?? r * 0.72))
      const pinR = Math.max(0.035, r * 0.20)
      const shaftLen = Math.max(0.25, Number(part.d ?? part.depth ?? part.h ?? 0.52))
      const mainShaft = new THREE.CylinderGeometry(mainR, mainR, shaftLen, 24)
      mainShaft.rotateX(Math.PI / 2)
      const web = new RoundedBoxGeometry(mainR * 2.1, crankThrow + mainR * 1.4, shaftLen * 0.24, 2, 0.015)
      web.translate(0, crankThrow * 0.5, 0)
      const counterweight = new RoundedBoxGeometry(mainR * 2.5, crankThrow * 0.55, shaftLen * 0.26, 2, 0.015)
      counterweight.translate(0, -crankThrow * 0.35, 0)
      const crankpin = new THREE.CylinderGeometry(pinR, pinR, shaftLen * 0.55, 24)
      crankpin.rotateX(Math.PI / 2)
      crankpin.translate(0, crankThrow, 0)
      return { geo: orientGeometryAxis(mergeGeometries([mainShaft, web, counterweight, crankpin]), axis, 'z') }
    }
    case 'disc':
    case 'coin': {
      const thick = Math.max(0.02, Number(part.d ?? part.depth ?? part.thickness ?? part.h ?? part.height ?? sz?.[2] ?? 0.06))
      const topR = part.top !== undefined ? Math.max(0, Number(part.top)) : r
      const b = Math.min(Math.max(0, Number(part.bevel ?? Math.min(r, thick) * 0.22)), Math.min(r, thick) * 0.42)
      const discAxis = axis || 'z'
      if (b > 0.002) {
        const pts = roundLatheProfile([[0, -thick / 2], [r, -thick / 2], [topR, thick / 2], [0, thick / 2]], topR > 0 ? [1, 2] : [1], b)
        return { geo: orientGeometryAxis(new THREE.LatheGeometry(pts, 44), discAxis, 'y'), centerPos }
      }
      return { geo: orientGeometryAxis(new THREE.CylinderGeometry(topR, r, thick, 40), discAxis, 'y'), centerPos }
    }
    case 'cone':
    case 'pyramid':
    case 'spike':
    case 'nozzle': {
      const b = Math.min(Math.max(0, Number(part.bevel ?? 0)), Math.min(r, h) * 0.4)
      if (b > 0.002) {
        const pts = roundLatheProfile([[0, -h / 2], [r, -h / 2], [0, h / 2]], [1], b)
        return { geo: orientGeometryAxis(new THREE.LatheGeometry(pts, 44), axis, 'y'), centerPos, resolvedAxis: axis, resolvedH: h }
      }
      return { geo: orientGeometryAxis(new THREE.ConeGeometry(r, h, 40), axis, 'y'), centerPos, resolvedAxis: axis, resolvedH: h }
    }
    case 'ellipsoid':
    case 'egg': {
      const ew = part.w !== undefined || sz ? bw : r * 2
      const eh = part.h !== undefined || sz ? h : r * 2.2
      const ed = part.d !== undefined || sz ? bd : r * 1.85
      const geo = new THREE.SphereGeometry(0.5, 36, 26)
      const posAttr = geo.attributes.position
      for (let i = 0; i < posAttr.count; i++) {
        const vx = posAttr.getX(i)
        const vy = posAttr.getY(i)
        const vz = posAttr.getZ(i)
        const taper = kind === 'egg' ? Math.max(0.62, 1 - 0.16 * vy) : 1
        posAttr.setXYZ(i, vx * ew * taper, vy * eh, vz * ed * taper)
      }
      geo.computeVertexNormals()
      return { geo: orientGeometryAxis(geo, axis, 'y') }
    }
    case 'wedge':
    case 'trapezoid':
    case 'prism': {
      const topW = Math.max(0.02, Number(part.top_w ?? part.top ?? bw * 0.72))
      const topD = Math.max(0.02, Number(part.top_d ?? bd * 0.82))
      const hx0 = bw / 2
      const hz0 = bd / 2
      const hx1 = topW / 2
      const hz1 = topD / 2
      const hy = h / 2
      const baseGeo = new THREE.BufferGeometry()
      const verts = new Float32Array([
        -hx0, -hy,  hz0,   hx0, -hy,  hz0,   hx0, -hy, -hz0,  -hx0, -hy, -hz0,
        -hx1,  hy,  hz1,   hx1,  hy,  hz1,   hx1,  hy, -hz1,  -hx1,  hy, -hz1,
      ])
      const uvs = new Float32Array([
        0, 0,  1, 0,  1, 0.5,  0, 0.5,
        0.15, 1,  0.85, 1,  0.85, 0.5,  0.15, 0.5,
      ])
      const idx = [
        0, 1, 5,  0, 5, 4, // front (+z)
        1, 2, 6,  1, 6, 5, // right (+x)
        2, 3, 7,  2, 7, 6, // back (-z)
        3, 0, 4,  3, 4, 7, // left (-x)
        4, 5, 6,  4, 6, 7, // top (+y)
        3, 2, 1,  3, 1, 0, // bottom (-y)
      ]
      baseGeo.setAttribute('position', new THREE.BufferAttribute(verts, 3))
      baseGeo.setAttribute('uv', new THREE.BufferAttribute(uvs, 2))
      baseGeo.setIndex(idx)
      const geo = baseGeo.toNonIndexed()
      geo.computeVertexNormals()
      return { geo: orientGeometryAxis(geo, axis, 'y') }
    }
    case 'visor':
    case 'plate':
    case 'shield': {
      const rawArc = Number(part.arc ?? 110)
      const arcRad = Math.min(Math.PI * 1.9, Math.max(0.25, rawArc > Math.PI * 2 ? (rawArc * Math.PI) / 180 : rawArc))
      const thick = Math.max(0.025, Number(part.d ?? sz?.[2] ?? 0.06))
      const innerR = Math.max(0.04, r - thick / 2)
      const outerR = innerR + thick
      const startA = Math.PI / 2 - arcRad / 2
      const endA = Math.PI / 2 + arcRad / 2
      const shape = new THREE.Shape()
      shape.absarc(0, 0, outerR, startA, endA, false)
      shape.lineTo(innerR * Math.cos(endA), innerR * Math.sin(endA))
      shape.absarc(0, 0, innerR, endA, startA, true)
      shape.closePath()
      const geo = new THREE.ExtrudeGeometry(shape, {
        depth: h,
        bevelEnabled: true,
        bevelThickness: Math.min(0.015, thick * 0.2),
        bevelSize: Math.min(0.012, thick * 0.2),
        bevelSegments: 2,
        curveSegments: 24,
      })
      geo.translate(0, 0, -h / 2)
      geo.rotateX(Math.PI / 2)
      geo.computeVertexNormals()
      return { geo: orientGeometryAxis(geo, axis, 'y') }
    }
    case 'sphere':
    case 'dome':
    case 'orb':
    case 'ball':
    case 'core':
    case 'bead':
    case 'node':
      return {
        geo: orientGeometryAxis(
          new THREE.SphereGeometry(r, 36, 26, 0, Math.PI * 2, 0, part.dome ? Math.PI / 2 : Math.PI),
          axis,
          'y',
        ),
      }
    case 'orbit_ring':
      return { geo: orientGeometryAxis(new THREE.TorusGeometry(r, Math.max(0.008, Number(part.tube ?? 0.014)), 14, 96), axis || 'y', 'z') }
    case 'ring_arc':
    case 'arc': {
      const rawArc = Number(part.arc ?? Math.PI * 1.4)
      const arcRad = rawArc > Math.PI * 2 ? (rawArc * Math.PI) / 180 : rawArc
      return {
        geo: orientGeometryAxis(
          new THREE.TorusGeometry(r, Math.max(0.02, Number(part.tube ?? r * 0.14)), 18, 56, arcRad),
          axis,
          'z',
        ),
      }
    }
    case 'torus':
    case 'coil':
    case 'winding':
    case 'ring':
    case 'loop':
    case 'halo':
      return { geo: orientGeometryAxis(new THREE.TorusGeometry(r, Math.max(0.02, Number(part.tube ?? r * 0.13)), 24, 64), axis, 'z') }
    case 'capsule':
      return { geo: orientGeometryAxis(new THREE.CapsuleGeometry(r, h, 10, 28), axis, 'y'), centerPos }
    case 'tube': {
      const outer = r
      const inner = Math.min(outer * 0.92, Math.max(0.02, Number(part.inner ?? outer * 0.72)))
      const b = Math.min(Math.max(0, Number(part.bevel ?? 0)), (outer - inner) * 0.42, h * 0.4)
      const pts =
        b > 0.002
          ? roundLatheProfile(
              [
                [inner, -h / 2 + b * 1.8],
                [inner, -h / 2],
                [outer, -h / 2],
                [outer, h / 2],
                [inner, h / 2],
                [inner, -h / 2 + b * 1.8],
              ],
              [1, 2, 3, 4],
              b,
            )
          : [
              new THREE.Vector2(inner, -h / 2),
              new THREE.Vector2(outer, -h / 2),
              new THREE.Vector2(outer, h / 2),
              new THREE.Vector2(inner, h / 2),
              new THREE.Vector2(inner, -h / 2),
            ]
      return { geo: orientGeometryAxis(new THREE.LatheGeometry(pts, 48), axis, 'y'), centerPos }
    }
    case 'pipe': {
      const rawPts = (part.points || []).map((q) => new THREE.Vector3(q[0], q[1], q[2]))
      if (rawPts.length < 2) rawPts.splice(0, rawPts.length, new THREE.Vector3(0, -0.5, 0), new THREE.Vector3(0, 0.5, 0))
      const closed = Boolean(part.closed) && rawPts.length >= 3
      const curve = new THREE.CatmullRomCurve3(rawPts, closed, 'centripetal', 0.2)
      return { geo: new THREE.TubeGeometry(curve, Math.max(24, rawPts.length * 24), Math.max(0.02, Number(part.r ?? 0.08)), 14, closed) }
    }
    case 'arrow': {
      const rawPts = (part.points || []).map((q) => new THREE.Vector3(q[0], q[1], q[2]))
      if (rawPts.length < 2 && part.from && part.to) {
        rawPts.splice(
          0,
          rawPts.length,
          new THREE.Vector3(part.from[0], part.from[1], part.from[2]),
          new THREE.Vector3(part.to[0], part.to[1], part.to[2]),
        )
      }
      if (rawPts.length < 2) rawPts.splice(0, rawPts.length, new THREE.Vector3(-0.6, 0, 0), new THREE.Vector3(0.6, 0, 0))
      const curve = new THREE.CatmullRomCurve3(rawPts, false, 'centripetal', 0.2)
      const totalLen = Math.max(0.1, curve.getLength())
      const shaftR = Math.max(0.015, Number(part.r ?? 0.04))
      const headLen = Math.min(shaftR * 4.8, totalLen * 0.55)
      const headR = shaftR * 2.4
      const tHead = Math.max(0.05, (totalLen - headLen) / totalLen)
      const shaftPts: THREE.Vector3[] = []
      for (let i = 0; i <= 32; i++) shaftPts.push(curve.getPoint((tHead * i) / 32))
      const shaft = new THREE.TubeGeometry(new THREE.CatmullRomCurve3(shaftPts, false, 'centripetal', 0.2), 32, shaftR, 12, false)
      const basePt = curve.getPoint(tHead)
      const tipPt = curve.getPoint(1)
      const dir = tipPt.clone().sub(basePt)
      if (dir.lengthSq() < 1e-8) dir.set(1, 0, 0)
      const cone = new THREE.ConeGeometry(headR, headLen, 20)
      cone.translate(0, headLen / 2, 0)
      cone.applyQuaternion(new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.normalize()))
      cone.translate(basePt.x, basePt.y, basePt.z)
      return { geo: mergeGeometries([shaft, cone]) }
    }
    case 'mobius':
    case 'mobius_strip':
    case 'moebius':
    case 'twisted_ribbon':
    case 'ribbon':
    case 'strip': {
      const stripR = Math.max(0.45, Number(explicitR ?? 0.95))
      const stripW = Math.max(0.16, Number(part.w ?? part.width ?? stripR * 0.42))
      const stripT = Math.max(0.02, Number(part.d ?? part.depth ?? part.thickness ?? 0.045))
      const twists = part.inverted ? -1 : Number(part.twists ?? 1)
      return { geo: orientGeometryAxis(buildMobiusGeometry(stripR, stripW, stripT, twists), axis, 'z') }
    }
    case 'torus_knot':
    case 'knot': {
      const tubeR = Math.max(0.03, Number(part.tube ?? r * 0.18))
      const pVal = Math.max(1, Math.round(Number(part.p ?? 2)))
      const qVal = Math.max(1, Math.round(Number(part.q ?? 3)))
      return { geo: orientGeometryAxis(new THREE.TorusKnotGeometry(r, tubeR, 112, 20, pVal, qVal), axis, 'z') }
    }
    case 'helix':
    case 'dna': {
      const coils = Math.min(16, Math.max(1, Number(part.coils ?? 2.5)))
      const helixR = Math.max(0.18, Number(explicitR ?? 0.45))
      const helixH = Math.max(0.8, Number(part.h ?? part.height ?? part.length ?? 2.2))
      const wire = Math.max(0.025, Number(part.wire ?? part.tube ?? 0.055))
      const strands = kind === 'dna' ? 2 : Math.max(1, Math.min(2, Math.round(Number(part.strands ?? 1))))
      const rungs = kind === 'dna' ? Math.max(0, Math.min(24, Math.round(Number(part.rungs ?? 10)))) : Math.max(0, Math.min(24, Math.round(Number(part.rungs ?? 0))))
      const pieces: THREE.BufferGeometry[] = []
      for (let sIdx = 0; sIdx < strands; sIdx++) {
        const phase = sIdx * Math.PI
        class StrandCurve extends THREE.Curve<THREE.Vector3> {
          getPoint(t: number, target = new THREE.Vector3()): THREE.Vector3 {
            const a = phase + t * coils * Math.PI * 2
            return target.set(helixR * Math.cos(a), -helixH / 2 + helixH * t, helixR * Math.sin(a))
          }
        }
        pieces.push(new THREE.TubeGeometry(new (StrandCurve as unknown as new () => THREE.Curve<THREE.Vector3>)(), Math.max(36, Math.round(coils * 28)), wire, 12, false))
      }
      if (rungs > 0) {
        const yVec = new THREE.Vector3(0, 1, 0)
        for (let ri = 0; ri < rungs; ri++) {
          const t = (ri + 0.5) / rungs
          const a = t * coils * Math.PI * 2
          const yPos = -helixH / 2 + helixH * t
          const p1 = new THREE.Vector3(helixR * Math.cos(a), yPos, helixR * Math.sin(a))
          const p2 = new THREE.Vector3(-p1.x, yPos, -p1.z)
          const dir = p2.clone().sub(p1)
          const len = dir.length()
          if (len > 0.02) {
            const rungGeo = new THREE.CylinderGeometry(wire * 0.55, wire * 0.55, len, 10)
            rungGeo.applyQuaternion(new THREE.Quaternion().setFromUnitVectors(yVec, dir.normalize()))
            rungGeo.translate(0, yPos, 0)
            pieces.push(rungGeo)
          }
        }
      }
      return { geo: orientGeometryAxis(mergeGeometries(pieces), axis, 'y') }
    }
    case 'spring': {
      const coils = Math.min(24, Math.max(1, Number(part.coils ?? 6)))
      const wire = Math.max(0.02, Number(part.wire ?? 0.06))
      class HelixCurve extends THREE.Curve<THREE.Vector3> {
        getPoint(t: number, target = new THREE.Vector3()): THREE.Vector3 {
          const a = t * coils * Math.PI * 2
          return target.set(r * Math.cos(a), -h / 2 + h * t, r * Math.sin(a))
        }
      }
      return { geo: orientGeometryAxis(new THREE.TubeGeometry(new (HelixCurve as unknown as new () => THREE.Curve<THREE.Vector3>)(), Math.round(coils * 28), wire, 12, false), axis, 'y') }
    }
    case 'gear': {
      const teeth = Math.max(6, Math.min(64, Math.round(Number(part.teeth ?? 14))))
      const toothDepth = r * 0.16
      const rawGearThick = part.d ?? part.depth ?? part.thickness ?? part.h
      const thickness = Math.max(
        0.08,
        rawGearThick !== undefined
          ? Number(rawGearThick)
          : part.w !== undefined
            ? Math.min(Number(part.w), r * 0.45)
            : 0.28,
      )
      const shape = new THREE.Shape()
      for (let i = 0; i < teeth * 4; i++) {
        const a = (i / (teeth * 4)) * Math.PI * 2
        const rr = i % 4 < 2 ? r : r - toothDepth
        const gx = rr * Math.cos(a)
        const gy = rr * Math.sin(a)
        if (i === 0) shape.moveTo(gx, gy)
        else shape.lineTo(gx, gy)
      }
      shape.closePath()
      const holeR = r * 0.28
      const hole = new THREE.Path()
      hole.absarc(0, 0, holeR, 0, Math.PI * 2, true)
      shape.holes.push(hole)
      const geo = new THREE.ExtrudeGeometry(shape, {
        depth: thickness,
        bevelEnabled: true,
        bevelThickness: 0.025,
        bevelSize: 0.02,
        bevelSegments: 2,
      })
      geo.center()
      return { geo: orientGeometryAxis(geo, axis, 'z') }
    }
    case 'fan':
    case 'turbine':
    case 'rotor':
    case 'propeller':
    case 'impeller': {
      const blades = Math.max(3, Math.min(36, Math.round(Number(part.teeth ?? part.faces ?? (kind === 'propeller' ? 4 : 14)))))
      const hubR = Math.max(0.05, r * 0.24)
      const thick = Math.max(0.04, Number(part.d ?? part.depth ?? part.thickness ?? part.h ?? r * 0.16))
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
      return { geo: orientGeometryAxis(mergeGeometries(pieces), axis, 'z') }
    }
    case 'poly':
    case 'crystal': {
      const faces = Math.max(3, Math.round(Number(part.faces ?? 6)))
      return { geo: orientGeometryAxis(new THREE.CylinderGeometry(r * 0.72, r, h, faces), axis, 'y') }
    }
    case 'blob': {
      const geo = new THREE.IcosahedronGeometry(r, 3)
      const posAttr = geo.attributes.position
      for (let i = 0; i < posAttr.count; i++) {
        const vx = posAttr.getX(i)
        const vy = posAttr.getY(i)
        const vz = posAttr.getZ(i)
        const k = 1 + 0.14 * Math.sin(vx * 3.1) * Math.sin(vy * 2.7) * Math.sin(vz * 3.3)
        posAttr.setXYZ(i, vx * k, vy * k, vz * k)
      }
      geo.computeVertexNormals()
      return { geo }
    }
    case 'lathe':
    case 'extrude': {
      const pts = [
        new THREE.Vector2(0.01, -h / 2),
        new THREE.Vector2(r * 0.85, -h / 3),
        new THREE.Vector2(r, 0),
        new THREE.Vector2(r * 0.6, h / 2),
        new THREE.Vector2(0.01, h / 2),
      ]
      return { geo: orientGeometryAxis(new THREE.LatheGeometry(pts, 36), axis, 'y') }
    }
    case 'box':
    case 'cube':
    case 'block':
    case 'panel':
    case 'slab':
    case 'fin':
    case 'blade':
    default: {
      const boxW = bw
      const boxH = h
      const boxD = bd
      const bevel = Math.min(Math.max(0, Number(part.bevel ?? (isFramed ? 0 : Math.min(boxW, boxH, boxD) * 0.045))), Math.min(boxW, boxH, boxD) * 0.42)
      return { geo: orientGeometryAxis(bevel > 0.002 ? new RoundedBoxGeometry(boxW, boxH, boxD, 3, bevel) : new THREE.BoxGeometry(boxW, boxH, boxD), axis, 'y'), centerPos, resolvedAxis: axis, resolvedH: h }
    }
  }
}

export const Stage3DOverlay: React.FC<Stage3DProps> = ({
  id,
  x,
  y,
  width,
  height,
  zIndex,
  framed,
  erasing = false,
  releasedMaxLine = 0,
  app,
  headline,
  title,
  code,
  parts = [],
  callouts,
  stageMode,
  stages,
  assembleLine,
  isFullscreen = false,
  onClose,
  onPin,
  onToggleFullscreen,
  onDownload,
  onAskPart,
  onMoveOffset,
  onFocus,
}) => {
  const mountRef = useRef<HTMLDivElement | null>(null)
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null)
  const readoutRef = useRef<HTMLDivElement | null>(null)
  const labelGroupRefs = useRef<Array<SVGGElement | null>>([])
  const maxLineRef = useRef<number>(releasedMaxLine)
  const releasedAtMapRef = useRef<Map<number, number>>(new Map([[0, 0]]))
  const [webglUnavailable, setWebglUnavailable] = useState(false)
  const [hovered, setHovered] = useState(false)
  const [pickedPartName, setPickedPartName] = useState<string | null>(null)
  const [refinedCode, setRefinedCode] = useState<string | null>(null)
  const [refiningVisual, setRefiningVisual] = useState(false)
  const critiqueAttemptedCodeRef = useRef<string | null>(null)
  const critiqueAbortRef = useRef<AbortController | null>(null)
  const isMountedRef = useRef(true)

  const isGuided = Boolean(stageMode === 'spotlight_assemble' || (stages && stages.length >= 2))
  void assembleLine
  void isGuided

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
      critiqueAbortRef.current?.abort()
      critiqueAbortRef.current = null
    }
  }, [])

  useEffect(() => {
    critiqueAbortRef.current?.abort()
    critiqueAbortRef.current = null
    setRefinedCode(null)
    setRefiningVisual(false)
    critiqueAttemptedCodeRef.current = null
  }, [code])

  useEffect(() => {
    maxLineRef.current = Math.max(maxLineRef.current, releasedMaxLine)
  }, [releasedMaxLine])

  const isFramed = useMemo(() => {
    if (typeof framed === 'boolean') return framed
    return Boolean(app || headline || (callouts && callouts.length > 0))
  }, [framed, app, headline, callouts])

  const isOrbitalScene = useMemo(() => {
    const safe = parts || []
    const ringKinds = new Set(['orbit_ring', 'torus', 'ring', 'loop', 'halo'])
    const concentricRings = safe.filter((p) => {
      const k = resolvePartKind(p)
      const px = p.pos?.[0] ?? 0
      const py = p.pos?.[1] ?? 0
      const pz = p.pos?.[2] ?? 0
      return ringKinds.has(k) && Math.hypot(px, py, pz) < 0.05 && Number(p.r ?? p.radius ?? 0) > 0.35
    }).length
    const sphereCount = safe.filter((p) => {
      const k = resolvePartKind(p)
      return ['sphere', 'dome', 'orb', 'ball', 'core'].includes(k)
    }).length
    return (
      safe.some((p) => resolvePartKind(p) === 'orbit_ring' || typeof p.orbit_radius === 'number') ||
      (concentricRings >= 3 && sphereCount >= 3)
    )
  }, [parts])

  const effectiveCode = refinedCode ?? code

  const compiledProgram = useMemo<CompiledFigureProgram | null>(() => {
    if (!effectiveCode || !effectiveCode.trim()) return null
    const prog = compileFigure3DProgram(effectiveCode)
    if (prog.error) {
      console.warn('[Stage3DOverlay] figure3d program error:', prog.error)
    }
    return prog
  }, [effectiveCode])
  const hasProgram = Boolean(compiledProgram && compiledProgram.nodes.length > 0)

  const labeledParts = useMemo(
    () =>
      (parts || [])
        .filter((p) => {
          const k = resolvePartKind(p)
          return k !== 'orbit_ring' && resolvePartLabel(p).length > 0
        })
        .slice(0, isOrbitalScene ? 12 : 6),
    [parts, isOrbitalScene],
  )

  const activeLabels = useMemo<Array<{ text: string; key: string }>>(() => {
    if (hasProgram && compiledProgram) {
      return compiledProgram.labels.map((l) => ({ text: l.text, key: l.id }))
    }
    return labeledParts.map((lp, i) => ({ text: resolvePartLabel(lp), key: `lp_${i}` }))
  }, [hasProgram, compiledProgram, labeledParts])

  const stageH = isFramed ? Math.max(180, height - (headline || title ? 86 : 34)) : height
  const partsSignature = useMemo(() => (hasProgram ? '' : JSON.stringify(parts || [])), [hasProgram, parts])
  const partsRef = useRef(parts)
  partsRef.current = parts
  const compiledProgramRef = useRef(compiledProgram)
  compiledProgramRef.current = compiledProgram
  const activeLabelsRef = useRef(activeLabels)
  activeLabelsRef.current = activeLabels

  useEffect(() => {
    const container = mountRef.current
    const safeParts = partsRef.current && partsRef.current.length ? partsRef.current : []
    const activeCompiled = compiledProgramRef.current
    if (!container || (!hasProgram && safeParts.length === 0)) return

    releasedAtMapRef.current = new Map([[0, 0]])
    maxLineRef.current = refinedCode ? Math.max(maxLineRef.current, 99) : releasedMaxLine

    let renderer: THREE.WebGLRenderer | null = null
    try {
      renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true, preserveDrawingBuffer: true })
      rendererRef.current = renderer
    } catch {
      setWebglUnavailable(true)
      return
    }
    renderer.setSize(width, stageH)
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    renderer.setClearColor(0x000000, 0)
    renderer.toneMapping = THREE.ACESFilmicToneMapping
    renderer.toneMappingExposure = 1.06
    renderer.outputColorSpace = THREE.SRGBColorSpace
    renderer.shadowMap.enabled = true
    renderer.shadowMap.type = THREE.PCFSoftShadowMap
    renderer.localClippingEnabled = true
    container.innerHTML = ''
    container.appendChild(renderer.domElement)

    const scene = new THREE.Scene()
    let envRT: THREE.WebGLRenderTarget | null = null
    try {
      const pmrem = new THREE.PMREMGenerator(renderer)
      envRT = pmrem.fromScene(new RoomEnvironment(), 0.04)
      scene.environment = envRT.texture
      pmrem.dispose()
    } catch {
      // Headless or software WebGL may skip IBL gently
    }

    const containerRect = container.getBoundingClientRect()
    const physAspect =
      containerRect.width > 10 && containerRect.height > 10
        ? containerRect.width / containerRect.height
        : width / Math.max(1, stageH)
    const camera = new THREE.PerspectiveCamera(36, physAspect, 0.1, 150)

    const hemi = new THREE.HemisphereLight(0xf8fafc, 0x1e293b, 0.48)
    scene.add(hemi)
    const keyLight = new THREE.DirectionalLight(0xfffaf0, 1.85)
    keyLight.position.set(5.5, 8.0, 6.2)
    keyLight.castShadow = true
    keyLight.shadow.mapSize.set(1024, 1024)
    keyLight.shadow.bias = -0.0004
    keyLight.shadow.normalBias = 0.02
    scene.add(keyLight)
    const fillLight = new THREE.DirectionalLight(0x93c5fd, 0.55)
    fillLight.position.set(-6, 3, 4)
    scene.add(fillLight)
    const rimLight = new THREE.DirectionalLight(0xe2e8f0, 0.95)
    rimLight.position.set(-4, 5, -6)
    scene.add(rimLight)

    const grainTex = getStudioMicroGrainTexture()
    const ringKindsSet = new Set(['orbit_ring', 'torus', 'ring', 'loop', 'halo'])

    const rootGroup = new THREE.Group()
    scene.add(rootGroup)
    const boundsBox = new THREE.Box3()
    let hasOrbiters = false

    interface AnimatedEntry {
      obj: THREE.Object3D
      mat: THREE.Material
      basePos: THREE.Vector3
      basePosY: number
      baseRotZ: number
      explodeVec: THREE.Vector3
      baseScale: THREE.Vector3
      baseEmissive: number
      motion?: string
      strokeAmp: number
      motionPhase: number
      crankCenter: THREE.Vector3
      crankR: number
      rodLen: number
      crankSpeed: number
      pistonOffset: number
      delayMs: number
      lineNum: number
      cutClip?: CutPlaneResult | null
      orbitRadius?: number
      orbitSpeed?: number
      orbitPhase?: number
      orbitPivot?: THREE.Group
      labelSlot?: number
      localRadius: number
      kind?: string
      currentBuildP?: number
    }
    const entries: AnimatedEntry[] = []
    let glowLightCount = 0
    const entryMeta: Array<{ entry: AnimatedEntry; kind: string; box: THREE.Box3; volume: number; isGlass: boolean; isGlow: boolean; isOrbit: boolean; hasThick?: boolean }> = []
    const orbitalGroupMap = new Map<string, { radius: number; speed: number; phase: number }>()
    let collinearGroupIdx = 0

    interface ProgramNodeBinding {
      node: ProgramNode
      obj: THREE.Object3D
      meshes: THREE.Mesh[]
      mats: THREE.MeshPhysicalMaterial[]
      basePos: [number, number, number]
      baseRotDeg: [number, number, number]
      baseScale: number
      baseEmissive: number
      baseColorHex: string
      delayMs: number
      currentBuildP: number
      pathCurves?: Array<THREE.CatmullRomCurve3>
    }
    const programBindings: ProgramNodeBinding[] = []
    const programObjMap = new Map<string, THREE.Object3D>()
    const programStaticLabels: Array<{ slot: number; point: THREE.Vector3; lineNum: number; side: 'left' | 'right' | null }> = []
    const programGroupLabels: Array<{ slot: number; obj: THREE.Object3D; lineNum: number; side: 'left' | 'right' | null }> = []
    const appliedViewIndices = new Set<number>()
    const activeTweens: Array<{
      target: ProgramNodeBinding
      startPos: [number, number, number]
      endPos?: [number, number, number]
      startRot: [number, number, number]
      endRot?: [number, number, number]
      startMs: number
      durMs: number
    }> = []
    const triggeredMoves = new Set<number>()
    let programSpinRate: number | null = null

    foleyAudio.play('build_3d')

    if (hasProgram && activeCompiled) {
      const smoothCurveKinds = new Set(['torus', 'ring', 'coil', 'pipe', 'spring', 'blob', 'sphere', 'orb', 'ball', 'core', 'dome'])
      const beatLocalCounts = new Map<number, number>()
      activeCompiled.nodes.forEach((node) => {
        const beatIdx = beatLocalCounts.get(node.lineNum) ?? 0
        beatLocalCounts.set(node.lineNum, beatIdx + 1)
        const nodeDelayMs = Math.min(480, beatIdx * 22)
        const parentObj = node.parentId ? programObjMap.get(node.parentId) || rootGroup : rootGroup
        if (node.kind === 'group') {
          const grp = new THREE.Group()
          const p0 = node.placements[0]?.pos || [0, 0, 0]
          const r0 = node.placements[0]?.rotDeg || [0, 0, 0]
          grp.position.set(p0[0], p0[1], p0[2])
          grp.rotation.set((r0[0] * Math.PI) / 180, (r0[1] * Math.PI) / 180, (r0[2] * Math.PI) / 180)
          grp.scale.setScalar(node.scale || 1)
          if (node.lineNum > 0) grp.visible = false
          parentObj.add(grp)
          programObjMap.set(node.id, grp)
          programBindings.push({
            node,
            obj: grp,
            meshes: [],
            mats: [],
            basePos: [...p0],
            baseRotDeg: [...r0],
            baseScale: node.scale || 1,
            baseEmissive: 0,
            baseColorHex: '#FFFFFF',
            delayMs: nodeDelayMs,
            currentBuildP: 0,
          })
          return
        }

        const mp = resolvePartMaterialParams(
          {
            mat: node.matSpec,
            color: node.color,
            tone: node.tone,
            emissive: node.emissive,
            emissive_intensity: node.emissiveIntensity,
            opacity: node.opacity,
            metalness: node.metalness,
            roughness: node.roughness,
            glow: node.glow,
            glass: node.glass,
          },
          isFramed,
        )
        const cutClip: CutPlaneResult | null = node.cut
          ? {
              plane: new THREE.Plane().setFromNormalAndCoplanarPoint(
                new THREE.Vector3(...node.cut.axis).negate(),
                new THREE.Vector3(...node.cut.axis).multiplyScalar(node.cut.at),
              ),
              localNormal: new THREE.Vector3(...node.cut.axis).negate(),
              localPoint: new THREE.Vector3(...node.cut.axis).multiplyScalar(node.cut.at),
              cameraFacing: node.cut.cameraFacing,
            }
          : null

        const multiPlacement = node.placements.length > 1
        const holder = multiPlacement ? new THREE.Group() : null
        if (holder) {
          if (node.lineNum > 0) holder.visible = false
          parentObj.add(holder)
          programObjMap.set(node.id, holder)
        }

        const meshes: THREE.Mesh[] = []
        const mats: THREE.MeshPhysicalMaterial[] = []
        const wantInk =
          node.inkOutline !== undefined
            ? Boolean(node.inkOutline)
            : !mp.isGlow && !mp.isGlass && mp.opacity >= 0.85 && mp.emissiveIntensity === 0 && !smoothCurveKinds.has(node.kind)
        const hasThick = typeof node.recipe.thick === 'number' && Number(node.recipe.thick) > 0
        const isOpenUnthickened =
          !hasThick &&
          (node.kind === 'surface' ||
            node.recipe.open === true ||
            node.recipe.dome === true ||
            node.kind === 'dome' ||
            (typeof node.recipe.arc === 'number' && node.recipe.arc < 360))
        const isHollowWall =
          node.kind === 'tube' ||
          node.kind === 'cutaway_block' ||
          node.kind === 'cylinder_block' ||
          node.kind === 'chamber' ||
          node.kind === 'cutaway_cyl' ||
          (hasThick &&
            (node.kind === 'cyl' ||
              node.kind === 'cylinder' ||
              node.recipe.open === true ||
              node.recipe.dome === true ||
              node.kind === 'dome' ||
              node.kind === 'lathe' ||
              node.kind === 'surface'))

        node.placements.forEach((pl, plIdx) => {
          let geo: THREE.BufferGeometry
          try {
            const recipeWithMirror = pl.reflect ? { ...node.recipe, mirrorReflect: pl.reflect } : node.recipe
            geo = buildKernelGeometry(node.kind, recipeWithMirror)
          } catch {
            geo = new THREE.BoxGeometry(0.4, 0.4, 0.4)
          }
          const posAttr = geo.attributes.position
          let validGeo = Boolean(posAttr && posAttr.count > 0)
          if (validGeo) {
            for (let i = 0; i < posAttr.array.length; i++) {
              if (!Number.isFinite(posAttr.array[i])) {
                validGeo = false
                break
              }
            }
          }
          if (!validGeo) {
            geo = new THREE.BoxGeometry(0.4, 0.4, 0.4)
            geo.computeVertexNormals()
          }
          const mat = new THREE.MeshPhysicalMaterial({
            color: new THREE.Color(mp.color),
            metalness: mp.metalness,
            roughness: mp.roughness,
            clearcoat: mp.clearcoat,
            clearcoatRoughness: mp.clearcoatRoughness,
            transparent: mp.transparent,
            opacity: mp.opacity,
            depthWrite: !mp.isGlass && mp.opacity >= 0.99,
            emissive: new THREE.Color(mp.emissive),
            emissiveIntensity: mp.emissiveIntensity,
            side: cutClip || isOpenUnthickened ? THREE.DoubleSide : THREE.FrontSide,
            clippingPlanes: cutClip ? [cutClip.plane] : [],
            envMapIntensity: mp.metalness > 0.35 ? 1.15 : mp.isGlass ? 1.35 : 0.65,
            bumpMap: !mp.isGlass && !mp.isGlow && mp.opacity >= 0.95 ? grainTex : null,
            bumpScale: !mp.isGlass && !mp.isGlow && mp.opacity >= 0.95 ? 0.004 : 0,
          })
          const mesh = new THREE.Mesh(geo, mat)
          mesh.userData.partName = node.name || node.kind
          mesh.position.set(pl.pos[0], pl.pos[1], pl.pos[2])
          mesh.rotation.set((pl.rotDeg[0] * Math.PI) / 180, (pl.rotDeg[1] * Math.PI) / 180, (pl.rotDeg[2] * Math.PI) / 180)
          mesh.scale.setScalar(node.scale || 1)
          mesh.castShadow = !mp.isGlass && !mp.isGlow && mp.opacity >= 0.85
          mesh.receiveShadow = !mp.isGlass
          if (mp.transparent) mesh.renderOrder = 2
          if (cutClip && !mp.isGlass && !isHollowWall) {
            try {
              applyCutHatchedInterior(mesh, geo, mp.color, cutClip)
            } catch {
              // keep unhatched mesh on cut fallback
            }
          }
          if (holder) {
            holder.add(mesh)
          } else {
            parentObj.add(mesh)
            programObjMap.set(node.id, mesh)
          }
          mesh.updateMatrixWorld(true)

          const fullBox = new THREE.Box3().setFromObject(mesh)
          const fullSize = fullBox.getSize(new THREE.Vector3())
          const rawVol = fullSize.x * fullSize.y * fullSize.z
          const fullVol = Number.isFinite(rawVol) ? rawVol : 0.064
          if (
            !fullBox.isEmpty() &&
            Number.isFinite(fullBox.min.x) &&
            Number.isFinite(fullBox.min.y) &&
            Number.isFinite(fullBox.min.z) &&
            Number.isFinite(fullBox.max.x) &&
            Number.isFinite(fullBox.max.y) &&
            Number.isFinite(fullBox.max.z)
          ) {
            boundsBox.expandByObject(mesh)
          }

          if (wantInk) {
            try {
              const edges = new THREE.EdgesGeometry(geo, 32)
              const edgeMat = new THREE.LineBasicMaterial({
                color: mp.isGlass ? 0x475569 : 0x1b1f27,
                transparent: true,
                opacity: mp.isGlass ? 0.55 : isFramed ? 0.65 : 0.28,
                clippingPlanes: cutClip ? [cutClip.plane] : [],
              })
              mesh.add(new THREE.LineSegments(edges, edgeMat))
            } catch {
              // skip edges on degenerate geometry
            }
          }

          if (mp.isGlow) {
            const glowHex = mp.emissive !== '#000000' ? mp.emissive : mp.color
            const addedLight = attachEmissiveGlowHalo(mesh, geo, glowHex, node.kind, cutClip, !multiPlacement && glowLightCount < 2, mp.opacity)
            if (addedLight) glowLightCount += 1
          }

          if (!holder) {
            mesh.scale.setScalar(0.001)
            if (node.lineNum > 0) mesh.visible = false
          }

          if (!geo.boundingSphere) geo.computeBoundingSphere()
          const localRadius = (geo.boundingSphere?.radius ?? 0.35) * (node.scale || 1)
          const labelIdx = plIdx === 0 ? activeCompiled.labels.findIndex((l) => l.targetId === node.id) : -1
          const entry: AnimatedEntry = {
            obj: mesh,
            mat,
            basePos: new THREE.Vector3(pl.pos[0], pl.pos[1], pl.pos[2]),
            basePosY: pl.pos[1],
            baseRotZ: (pl.rotDeg[2] * Math.PI) / 180,
            explodeVec: new THREE.Vector3(0, 0.35, 0),
            baseScale: new THREE.Vector3(node.scale || 1, node.scale || 1, node.scale || 1),
            baseEmissive: mp.emissiveIntensity,
            strokeAmp: 0.22,
            motionPhase: 0,
            crankCenter: new THREE.Vector3(0, -0.75, 0),
            crankR: 0.28,
            rodLen: 0.92,
            crankSpeed: 2.4,
            pistonOffset: 0,
            delayMs: nodeDelayMs + Math.min(160, plIdx * 10),
            lineNum: node.lineNum,
            cutClip,
            labelSlot: labelIdx >= 0 ? labelIdx : undefined,
            localRadius,
            kind: node.kind,
          }
          entries.push(entry)
          entryMeta.push({
            entry,
            kind: node.kind,
            box: fullBox,
            volume: fullVol,
            isGlass: mp.isGlass,
            isGlow: mp.isGlow,
            isOrbit: false,
            hasThick,
          })
          meshes.push(mesh)
          mats.push(mat)
        })

        const pathCurves: THREE.CatmullRomCurve3[] = []
        for (const m of node.motions) {
          if (m.kind === 'path' && m.points && m.points.length >= 2) {
            try {
              pathCurves.push(
                new THREE.CatmullRomCurve3(
                  m.points.map((pt) => new THREE.Vector3(...pt)),
                  m.closed !== false,
                  'centripetal',
                  0.2,
                ),
              )
            } catch {
              // skip invalid path curve
            }
          }
        }

        const p0 = node.placements[0]?.pos || [0, 0, 0]
        const r0 = node.placements[0]?.rotDeg || [0, 0, 0]
        if (holder) holder.scale.setScalar(0.001)
        programBindings.push({
          node,
          obj: holder || meshes[0],
          meshes,
          mats,
          basePos: multiPlacement ? [0, 0, 0] : [...p0],
          baseRotDeg: multiPlacement ? [0, 0, 0] : [...r0],
          baseScale: node.scale || 1,
          baseEmissive: mp.emissiveIntensity,
          baseColorHex: mp.color,
          delayMs: nodeDelayMs,
          currentBuildP: 0,
          pathCurves: pathCurves.length ? pathCurves : undefined,
        })
      })

      for (const b of programBindings) {
        if (b.node.kind !== 'group' || b.node.placements.length <= 1) continue
        const origGrp = b.obj
        const parent = origGrp.parent || rootGroup
        const multiHolder = new THREE.Group()
        if (b.node.lineNum > 0) multiHolder.visible = false
        parent.remove(origGrp)
        parent.add(multiHolder)
        multiHolder.add(origGrp)
        origGrp.visible = true

        for (const pl of b.node.placements.slice(1)) {
          const clone = origGrp.clone(true)
          clone.traverse((ch) => {
            if (ch instanceof THREE.Mesh) {
              ch.visible = true
              if (ch.scale.x < 0.01 && ch.scale.y < 0.01 && ch.scale.z < 0.01) {
                ch.scale.setScalar(1)
              }
              if (pl.reflect && pl.reflect[0] * pl.reflect[1] * pl.reflect[2] < 0 && ch.material instanceof THREE.Material) {
                ch.material = ch.material.clone()
                ch.material.side = THREE.DoubleSide
              }
            }
          })
          clone.position.set(pl.pos[0], pl.pos[1], pl.pos[2])
          clone.rotation.set((pl.rotDeg[0] * Math.PI) / 180, (pl.rotDeg[1] * Math.PI) / 180, (pl.rotDeg[2] * Math.PI) / 180)
          if (pl.reflect) {
            clone.scale.set(clone.scale.x * pl.reflect[0], clone.scale.y * pl.reflect[1], clone.scale.z * pl.reflect[2])
          }
          multiHolder.add(clone)
          clone.updateMatrixWorld(true)
          boundsBox.expandByObject(clone)
        }
        multiHolder.scale.setScalar(0.001)
        b.obj = multiHolder
        b.basePos = [0, 0, 0]
        b.baseRotDeg = [0, 0, 0]
        programObjMap.set(b.node.id, multiHolder)
      }

      const assignedLabelSlots = new Set<number>()
      for (const en of entries) {
        if (en.labelSlot !== undefined) assignedLabelSlots.add(en.labelSlot)
      }
      activeCompiled.labels.forEach((lbl, lIdx) => {
        if (!lbl.targetId && lbl.point) {
          programStaticLabels.push({
            slot: lIdx,
            point: new THREE.Vector3(...lbl.point),
            lineNum: lbl.lineNum,
            side: lbl.side,
          })
        } else if (lbl.targetId && !assignedLabelSlots.has(lIdx)) {
          const targetObj = programObjMap.get(lbl.targetId)
          if (targetObj) {
            programGroupLabels.push({
              slot: lIdx,
              obj: targetObj,
              lineNum: lbl.lineNum,
              side: lbl.side,
            })
          }
        }
      })

      // Propagate descendant mesh materials onto group bindings so group.glow / group.color animate children
      const childrenByParent = new Map<string, ProgramNodeBinding[]>()
      for (const b of programBindings) {
        if (b.node.parentId) {
          const list = childrenByParent.get(b.node.parentId) || []
          list.push(b)
          childrenByParent.set(b.node.parentId, list)
        }
      }
      const collectGroupMats = (gid: string, out: THREE.MeshPhysicalMaterial[]) => {
        for (const ch of childrenByParent.get(gid) || []) {
          out.push(...ch.mats)
          if (ch.node.kind === 'group') collectGroupMats(ch.node.id, out)
        }
      }
      for (const b of programBindings) {
        if (b.node.kind === 'group') {
          collectGroupMats(b.node.id, b.mats)
        }
      }
    }

    const yVals: number[] = []
    for (const sp of safeParts) {
      if (sp.from && sp.to) yVals.push((sp.from[1] + sp.to[1]) * 0.5)
      else if (sp.pos) yVals.push(sp.pos[1])
    }
    const distinctYTiers = new Set(yVals.map((yv) => Math.round(yv * 4))).size
    const hasVerticalStack =
      yVals.length >= 2 &&
      distinctYTiers >= 2 &&
      Math.max(...yVals) - Math.min(...yVals) > 0.7

    const FLAT_RING_KINDS = new Set(['torus', 'ring', 'ring_arc', 'disc', 'coin', 'gear', 'fan', 'turbine'])
    const hasZCoaxialRings =
      !hasProgram &&
      !isOrbitalScene &&
      !hasVerticalStack &&
      safeParts.some((sp) => {
        const sk = resolvePartKind(sp)
        const spPos = sp.pos || [0, 0, 0]
        const spCentered = Math.hypot(spPos[0] ?? 0, spPos[1] ?? 0) < 0.08
        const spR = Number(sp.r ?? sp.radius ?? 0.35)
        const spH = Number(sp.h ?? sp.height ?? sp.length ?? spR * 2)
        const axRaw = sp.around?.axis ?? sp.radial_axis
        const hasAroundZ =
          typeof axRaw === 'string'
            ? axRaw.toLowerCase().includes('z')
            : Array.isArray(axRaw) && Math.abs(Number(axRaw[2] ?? 0)) > 0.7
        const hasCenteredZRing =
          spCentered &&
          !sp.axis &&
          (FLAT_RING_KINDS.has(sk) || (sk === 'tube' && spH <= spR * 1.2))
        return hasAroundZ || hasCenteredZRing
      })

    if (!hasProgram) safeParts.forEach((p, idx) => {
      const kindLow = resolvePartKind(p)
      const mp = resolvePartMaterialParams(p, isFramed)
      const cutClip = buildCutPlane(p.cut)
      const rawPPos = p.pos ? p.pos : [0, 0, 0]
      const isThinOrbitRing =
        isOrbitalScene &&
        (kindLow === 'orbit_ring' ||
          (ringKindsSet.has(kindLow) && Math.hypot(rawPPos[0], rawPPos[1], rawPPos[2]) < 0.05 && Number(p.r ?? p.radius ?? 0) > 0.35 && !mp.isGlow))
      const isPlanetaryRing =
        isOrbitalScene &&
        !isThinOrbitRing &&
        ringKindsSet.has(kindLow) &&
        (typeof p.orbit_radius === 'number' || Math.hypot(rawPPos[0], rawPPos[2]) > 0.35)

      const partR = Number(p.r ?? p.radius ?? 0.35)
      const partH = Number(p.h ?? p.height ?? p.length ?? partR * 2)
      const isFlatCoaxialBezel =
        hasZCoaxialRings &&
        !p.axis &&
        !p.rot &&
        !p.from &&
        !p.to &&
        ['tube', 'cyl', 'cylinder'].includes(kindLow) &&
        partH <= partR * 1.15 &&
        Math.abs(rawPPos[1]) < 0.15

      const aroundCount = Number(p.around?.count ?? p.radial_count ?? 0)
      const aroundExplicitR = Number(p.around?.radius ?? p.around?.r ?? p.radial_radius ?? 0)
      const effAroundR = aroundExplicitR > 0 ? aroundExplicitR : Math.hypot(rawPPos[0], rawPPos[1], rawPPos[2])
      const isToroidalAroundCoil =
        !isOrbitalScene &&
        ['torus', 'coil', 'winding', 'ring', 'ring_arc'].includes(kindLow) &&
        aroundCount >= 4 &&
        effAroundR > 0.1

      const isCenteredCoaxialRing =
        !isOrbitalScene &&
        hasZCoaxialRings &&
        Math.hypot(rawPPos[0], rawPPos[1]) < 0.08 &&
        !p.from &&
        !p.to &&
        !isToroidalAroundCoil &&
        (FLAT_RING_KINDS.has(kindLow) ||
          (['tube', 'cyl', 'cylinder'].includes(kindLow) && partH <= partR * 1.2))

      const aroundAxRaw = p.around?.axis ?? p.radial_axis
      const aroundIsZ =
        typeof aroundAxRaw === 'string'
          ? aroundAxRaw.toLowerCase().includes('z')
          : Array.isArray(aroundAxRaw) && Math.abs(Number(aroundAxRaw[2] ?? 0)) > 0.7

      const isRadialStrut =
        !isOrbitalScene &&
        aroundIsZ &&
        effAroundR > 0.1 &&
        partH > partR * 2.5 &&
        !p.axis &&
        !p.rot &&
        !p.from &&
        !p.to &&
        ['cyl', 'cylinder', 'rod', 'shaft', 'bar', 'strut', 'pillar', 'post', 'capsule'].includes(kindLow)

      const isCutawayBlock = ['cutaway_block', 'cylinder_block', 'chamber', 'cutaway_cyl'].includes(kindLow)

      let partForGeo: FigurePartSpec = p
      if (isPlanetaryRing && !p.axis) {
        partForGeo = { ...partForGeo, axis: 'y' }
      } else if (isCutawayBlock && !p.axis) {
        partForGeo = { ...partForGeo, axis: 'y' }
      } else if (isCenteredCoaxialRing || isFlatCoaxialBezel) {
        partForGeo = { ...partForGeo, axis: 'z' }
      } else if (isRadialStrut) {
        partForGeo = { ...partForGeo, axis: 'x' }
      }
      if (isToroidalAroundCoil) {
        const cappedR = Math.min(partR, Math.max(0.16, effAroundR * 0.34))
        const cappedTube = Math.min(Number(p.tube ?? cappedR * 0.28), Math.max(0.03, cappedR * 0.38))
        partForGeo = { ...partForGeo, r: cappedR, radius: cappedR, tube: cappedTube }
      }

      const built = isThinOrbitRing
        ? {
            geo: orientGeometryAxis(
              new THREE.TorusGeometry(
                Math.max(0.35, Number(p.r ?? p.radius ?? 1.0)),
                Math.min(0.02, Math.max(0.012, Number(p.tube ?? 0.015))),
                14,
                96,
              ),
              p.axis || 'y',
              'z',
            ),
          }
        : buildPartGeometry(partForGeo, isFramed)
      const geo = built.geo

      interface Placement {
        pos: [number, number, number]
        rot: [number, number, number]
        scale: [number, number, number]
      }
      const hasQuarterTurnTilt = Boolean(
        p.rot &&
          (Math.abs(Math.abs(p.rot[0]) - Math.PI / 2) < 0.25 ||
            Math.abs(Math.abs(p.rot[1]) - Math.PI / 2) < 0.25),
      )
      const basePos: [number, number, number] = built.centerPos || (p.pos ? [...p.pos] : [0, 0, 0])
      const baseRot: [number, number, number] = p.rot
        ? (isCenteredCoaxialRing || (isCutawayBlock && !p.axis)) && hasQuarterTurnTilt
          ? [0, 0, p.rot[2] || 0]
          : [...p.rot]
        : isPlanetaryRing
          ? [0.34, 0, 0.14]
          : !p.axis && isToroidalAroundCoil && aroundIsZ
            ? [Math.PI / 2, 0, 0]
            : [0, 0, 0]
      const baseScaleArr: [number, number, number] = p.scale ? [...p.scale] : [1, 1, 1]

      const placements: Placement[] = [{ pos: basePos, rot: baseRot, scale: baseScaleArr }]

      if (p.copies && typeof p.copies === 'object') {
        const count = Math.max(1, Math.min(64, Math.round(Number(p.copies.count ?? 1))))
        const step = p.copies.step || [0, 0, 0]
        const turn = p.copies.turn || [0, 0, 0]
        for (let ci = 1; ci < count; ci++) {
          placements.push({
            pos: [basePos[0] + step[0] * ci, basePos[1] + step[1] * ci, basePos[2] + step[2] * ci],
            rot: [baseRot[0] + turn[0] * ci, baseRot[1] + turn[1] * ci, baseRot[2] + turn[2] * ci],
            scale: [...baseScaleArr],
          })
        }
      }

      if (p.around && typeof p.around === 'object') {
        const count = Math.max(1, Math.min(64, Math.round(Number(p.around.count ?? 1))))
        const center = p.around.center || [0, 0, 0]
        const arcDeg = Number(p.around.arc ?? 360)
        const arcRad = (Math.abs(arcDeg) >= 360 ? 360 : arcDeg) * (Math.PI / 180)
        const stepRad = Math.abs(arcDeg) >= 360 ? arcRad / count : arcRad / Math.max(1, count - 1)
        const axVec = parseAxisVector(p.around.axis) || new THREE.Vector3(0, 1, 0)
        const aroundR = Number(p.around.radius ?? p.around.r ?? 0)
        if (aroundR > 0 && !(p.from && p.to)) {
          const refAxis = Math.abs(axVec.x) < 0.9 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0)
          const perp = refAxis.clone().addScaledVector(axVec, -refAxis.dot(axVec)).normalize()
          for (const pl of placements) {
            const rel = new THREE.Vector3(pl.pos[0] - center[0], pl.pos[1] - center[1], pl.pos[2] - center[2])
            const radial = rel.clone().addScaledVector(axVec, -rel.dot(axVec))
            if (radial.length() < 0.05) {
              pl.pos = [
                pl.pos[0] + perp.x * aroundR,
                pl.pos[1] + perp.y * aroundR,
                pl.pos[2] + perp.z * aroundR,
              ]
            }
          }
        }
        const snapshot = placements.slice()
        for (let ai = 1; ai < count; ai++) {
          const q = new THREE.Quaternion().setFromAxisAngle(axVec, stepRad * ai)
          for (const pl of snapshot) {
            const off = new THREE.Vector3(pl.pos[0] - center[0], pl.pos[1] - center[1], pl.pos[2] - center[2]).applyQuaternion(q)
            const curE = new THREE.Euler(pl.rot[0], pl.rot[1], pl.rot[2], 'XYZ')
            const nextQ = q.clone().multiply(new THREE.Quaternion().setFromEuler(curE))
            const nextE = new THREE.Euler().setFromQuaternion(nextQ, 'XYZ')
            placements.push({
              pos: [off.x + center[0], off.y + center[1], off.z + center[2]],
              rot: [nextE.x, nextE.y, nextE.z],
              scale: [...pl.scale],
            })
          }
        }
      } else if (Number(p.radial_count ?? 1) > 1) {
        const count = Math.max(1, Math.min(48, Math.round(Number(p.radial_count ?? 1))))
        const radR = Number(p.radial_radius ?? 0.85)
        const rAxis = p.radial_axis || 'z'
        placements.length = 0
        for (let ci = 0; ci < count; ci++) {
          const a = (ci / count) * Math.PI * 2
          if (rAxis === 'y') {
            placements.push({
              pos: [basePos[0] + radR * Math.cos(a), basePos[1], basePos[2] + radR * Math.sin(a)],
              rot: [baseRot[0], baseRot[1] - a, baseRot[2]],
              scale: [...baseScaleArr],
            })
          } else if (rAxis === 'x') {
            placements.push({
              pos: [basePos[0], basePos[1] + radR * Math.cos(a), basePos[2] + radR * Math.sin(a)],
              rot: [baseRot[0] + a, baseRot[1], baseRot[2]],
              scale: [...baseScaleArr],
            })
          } else {
            placements.push({
              pos: [basePos[0] + radR * Math.cos(a), basePos[1] + radR * Math.sin(a), basePos[2]],
              rot: [baseRot[0], baseRot[1], baseRot[2] + a],
              scale: [...baseScaleArr],
            })
          }
        }
      }

      const mirrorList = (Array.isArray(p.mirror) ? p.mirror : p.mirror ? [p.mirror] : [])
        .map((m) => String(m).trim().toLowerCase().replace(/^[+-]/, ''))
        .filter((m) => m === 'x' || m === 'y' || m === 'z')
      if (mirrorList.length > 0) {
        const snap = placements.slice()
        for (const axisChar of mirrorList) {
          for (const pl of snap) {
            const np: [number, number, number] = [...pl.pos]
            const nr: [number, number, number] = [...pl.rot]
            if (axisChar === 'x') { np[0] = -np[0]; nr[1] = -nr[1]; nr[2] = -nr[2] }
            if (axisChar === 'y') { np[1] = -np[1]; nr[0] = -nr[0]; nr[2] = -nr[2] }
            if (axisChar === 'z') { np[2] = -np[2]; nr[0] = -nr[0]; nr[1] = -nr[1] }
            placements.push({ pos: np, rot: nr, scale: [...pl.scale] })
          }
        }
      }

      const labelSlot =
        !isThinOrbitRing && resolvePartLabel(p).length > 0
          ? labeledParts.findIndex((lp) => lp === p)
          : -1
      const partLine = typeof p.line === 'number' && p.line > 0 ? Math.round(p.line) : 0

      // Resolve explicit or auto-upgraded Keplerian orbit parameters for orbital scenes
      const radialDist = Math.hypot(basePos[0], basePos[2])
      const autoOrbitalCandidate =
        !isThinOrbitRing &&
        isOrbitalScene &&
        typeof p.orbit_radius !== 'number' &&
        radialDist > 0.35 &&
        Math.abs(basePos[1]) < 0.35

      let resolvedOrbitRadius: number | undefined =
        typeof p.orbit_radius === 'number' && p.orbit_radius > 0 ? p.orbit_radius : undefined
      let resolvedOrbitSpeed = Number(p.orbit_speed ?? 0.65)
      let resolvedOrbitPhase = Number(p.orbit_phase ?? idx * 1.4)

      if (autoOrbitalCandidate) {
        const gKey = `${Math.round(basePos[0] * 20)}:${Math.round(basePos[2] * 20)}`
        let grp = orbitalGroupMap.get(gKey)
        if (!grp) {
          const collinearX = Math.abs(basePos[2]) < 0.05 && p.orbit_phase === undefined
          const phase = collinearX
            ? ((collinearGroupIdx++ * 2.15) % (Math.PI * 2))
            : Number(p.orbit_phase ?? Math.atan2(basePos[2], basePos[0]))
          const spd = Number(p.orbit_speed ?? 1.45 / Math.pow(Math.max(0.4, radialDist), 1.18))
          grp = { radius: radialDist, speed: spd, phase }
          orbitalGroupMap.set(gKey, grp)
        }
        resolvedOrbitRadius = grp.radius
        resolvedOrbitSpeed = grp.speed
        resolvedOrbitPhase = grp.phase
      }

      placements.forEach((pl, cloneIdx) => {
        const mat: THREE.Material = isThinOrbitRing
          ? new THREE.MeshBasicMaterial({
              color: 0x60a5fa,
              transparent: true,
              opacity: 0.74,
            })
          : new THREE.MeshPhysicalMaterial({
              color: new THREE.Color(mp.color),
              metalness: mp.metalness,
              roughness: mp.roughness,
              clearcoat: mp.clearcoat,
              clearcoatRoughness: mp.clearcoatRoughness,
              transparent: mp.transparent,
              opacity: mp.opacity,
              depthWrite: !mp.isGlass,
              emissive: new THREE.Color(mp.emissive),
              emissiveIntensity: mp.emissiveIntensity,
              side: cutClip ? THREE.DoubleSide : THREE.FrontSide,
              clippingPlanes: cutClip ? [cutClip.plane] : [],
              envMapIntensity: mp.metalness > 0.35 ? 1.05 : 0.62,
              bumpMap: !mp.isGlass && !mp.isGlow ? grainTex : null,
              bumpScale: !mp.isGlass && !mp.isGlow ? 0.004 : 0,
            })
        const mesh = new THREE.Mesh(geo, mat)
        mesh.userData.partName = resolvePartLabel(p) || kindLow
        if (resolvedOrbitRadius !== undefined) {
          mesh.position.set(0, pl.pos[1], 0)
        } else {
          mesh.position.set(pl.pos[0], pl.pos[1], pl.pos[2])
        }
        mesh.rotation.set(pl.rot[0], pl.rot[1], pl.rot[2])
        mesh.castShadow = !isThinOrbitRing && !mp.isGlass && !mp.isGlow
        mesh.receiveShadow = !isThinOrbitRing && !mp.isGlass
        if (cutClip && !mp.isGlass && !isThinOrbitRing) {
          applyCutHatchedInterior(mesh, geo, mp.color, cutClip)
        }

        const targetScale = new THREE.Vector3(pl.scale[0], pl.scale[1], pl.scale[2])
        mesh.scale.copy(targetScale)
        mesh.updateMatrixWorld(true)
        const fullBox = new THREE.Box3().setFromObject(mesh)
        const fullSize = fullBox.getSize(new THREE.Vector3())
        const fullVol = fullSize.x * fullSize.y * fullSize.z
        if (resolvedOrbitRadius !== undefined && resolvedOrbitRadius > 0) {
          hasOrbiters = true
          const orbR = resolvedOrbitRadius + Number(p.r ?? p.radius ?? 0.25)
          boundsBox.expandByPoint(new THREE.Vector3(orbR, Number(p.r ?? p.radius ?? 0.25), orbR))
          boundsBox.expandByPoint(new THREE.Vector3(-orbR, -Number(p.r ?? p.radius ?? 0.25), -orbR))
        } else {
          boundsBox.expandByObject(mesh)
        }

        const smoothCurveKinds = new Set([
          'orbit_ring',
          'mobius',
          'mobius_strip',
          'moebius',
          'twisted_ribbon',
          'ribbon',
          'strip',
          'torus_knot',
          'knot',
          'helix',
          'dna',
          'torus',
          'ring',
          'coil',
        ])
        const wantInk =
          isThinOrbitRing
            ? false
            : p.ink_outline !== undefined
              ? Boolean(p.ink_outline)
              : !mp.isGlow && mp.emissiveIntensity === 0 && !smoothCurveKinds.has(kindLow)
        if (wantInk) {
          const edges = new THREE.EdgesGeometry(geo, 32)
          const edgeMat = new THREE.LineBasicMaterial({
            color: mp.isGlass ? 0x475569 : 0x1b1f27,
            transparent: true,
            opacity: mp.isGlass ? 0.55 : isFramed ? 0.65 : 0.28,
            clippingPlanes: cutClip ? [cutClip.plane] : [],
          })
          mesh.add(new THREE.LineSegments(edges, edgeMat))
        }

        if (mp.isGlow && !isThinOrbitRing) {
          const glowHex = mp.emissive !== '#000000' ? mp.emissive : mp.color
          const addedLight = attachEmissiveGlowHalo(mesh, geo, glowHex, kindLow, cutClip, glowLightCount < 2)
          if (addedLight) glowLightCount += 1
        }

        // Start tiny for smooth sequential build-in synced to speech lines
        mesh.scale.set(0.001, 0.001, 0.001)
        if (partLine > 0) mesh.visible = false
        const baseDelay = Number(p.build_delay_ms ?? (partLine > 0 ? cloneIdx * 45 : idx * 95 + cloneIdx * 32))
        if (!geo.boundingSphere) geo.computeBoundingSphere()
        const localRadius = (geo.boundingSphere?.radius ?? 0.35) * Math.max(targetScale.x, targetScale.y, targetScale.z)

        const basePosVec = mesh.position.clone()
        const expVec = p.explode_offset
          ? new THREE.Vector3(p.explode_offset[0], p.explode_offset[1], p.explode_offset[2])
          : basePosVec.lengthSq() > 0.02
            ? basePosVec.clone().normalize().multiplyScalar(0.55)
            : new THREE.Vector3(0, 0.35, 0)
        const strokeAmp = Number(p.stroke_amp ?? 0.22)
        const motionPhase = Number(p.phase ?? 0)
        const cc = p.crank_center || [0, -0.75, 0]
        const crankCenterVec = new THREE.Vector3(cc[0], cc[1], cc[2])
        const crankR = Math.max(0.05, Number(p.crank_r ?? 0.28))
        const rodLen = Math.max(0.15, Number(p.rod_len ?? 0.92))
        const crankSpeed = Number(p.crank_speed ?? 2.4)
        const pistonOffset = Number(p.piston_offset ?? 0)

        if (resolvedOrbitRadius !== undefined && resolvedOrbitRadius > 0) {
          const pivot = new THREE.Group()
          if (p.orbit_center) pivot.position.set(p.orbit_center[0], p.orbit_center[1], p.orbit_center[2])
          if (typeof p.orbit_tilt === 'number') pivot.rotation.z = p.orbit_tilt
          pivot.add(mesh)
          rootGroup.add(pivot)
          const entry: AnimatedEntry = {
            obj: mesh,
            mat,
            basePos: basePosVec,
            basePosY: mesh.position.y,
            baseRotZ: mesh.rotation.z,
            explodeVec: expVec,
            baseScale: targetScale,
            baseEmissive: mp.emissiveIntensity,
            motion: p.motion || 'orbit',
            strokeAmp,
            motionPhase,
            crankCenter: crankCenterVec,
            crankR,
            rodLen,
            crankSpeed,
            pistonOffset,
            delayMs: baseDelay,
            lineNum: partLine,
            cutClip,
            orbitRadius: resolvedOrbitRadius,
            orbitSpeed: resolvedOrbitSpeed,
            orbitPhase: resolvedOrbitPhase,
            orbitPivot: pivot,
            labelSlot: cloneIdx === 0 && labelSlot >= 0 ? labelSlot : undefined,
            localRadius,
          }
          entries.push(entry)
          entryMeta.push({
            entry,
            kind: kindLow,
            box: fullBox,
            volume: fullVol,
            isGlass: mp.isGlass,
            isGlow: mp.isGlow,
            isOrbit: resolvedOrbitRadius !== undefined || isThinOrbitRing,
          })
        } else {
          rootGroup.add(mesh)
          const entry: AnimatedEntry = {
            obj: mesh,
            mat,
            basePos: basePosVec,
            basePosY: mesh.position.y,
            baseRotZ: mesh.rotation.z,
            explodeVec: expVec,
            baseScale: targetScale,
            baseEmissive: mp.emissiveIntensity,
            motion: p.motion,
            strokeAmp,
            motionPhase,
            crankCenter: crankCenterVec,
            crankR,
            rodLen,
            crankSpeed,
            pistonOffset,
            delayMs: baseDelay,
            lineNum: partLine,
            cutClip,
            labelSlot: cloneIdx === 0 && labelSlot >= 0 ? labelSlot : undefined,
            localRadius,
            kind: kindLow,
          }
          entries.push(entry)
          entryMeta.push({
            entry,
            kind: kindLow,
            box: fullBox,
            volume: fullVol,
            isGlass: mp.isGlass,
            isGlow: mp.isGlow,
            isOrbit: resolvedOrbitRadius !== undefined || isThinOrbitRing,
          })
        }
      })
    })

    // Universal Auto-Cutaway: if an opaque non-glass, non-glow outer housing strictly encloses
    // at least one smaller inner part, auto-apply a front cutaway so internals stay visible.
    if (!hasProgram && !isOrbitalScene && !hasOrbiters) {
      const ENCLOSABLE_HOUSING_KINDS = new Set([
        'box',
        'cube',
        'block',
        'cyl',
        'cylinder',
        'tube',
        'sphere',
        'dome',
        'cone',
        'ellipsoid',
        'egg',
        'wedge',
        'trapezoid',
        'prism',
        'capsule',
      ])
      for (const outer of entryMeta) {
        if (
          outer.entry.cutClip ||
          outer.isGlass ||
          outer.isGlow ||
          outer.isOrbit ||
          outer.hasThick ||
          !ENCLOSABLE_HOUSING_KINDS.has(outer.kind) ||
          outer.volume < 0.05
        ) {
          continue
        }
        const outerSize = outer.box.getSize(new THREE.Vector3())
        const pad = outerSize.clone().multiplyScalar(0.05)
        const shrunkMin = outer.box.min.clone().add(pad)
        const shrunkMax = outer.box.max.clone().sub(pad)
        const innerCenter = new THREE.Vector3()
        const enclosesInner = entryMeta.some((inner) => {
          if (inner === outer || inner.isOrbit || inner.volume <= 0 || outer.volume < inner.volume * 2.2) {
            return false
          }
          inner.box.getCenter(innerCenter)
          return (
            innerCenter.x >= shrunkMin.x &&
            innerCenter.x <= shrunkMax.x &&
            innerCenter.y >= shrunkMin.y &&
            innerCenter.y <= shrunkMax.y &&
            innerCenter.z >= shrunkMin.z &&
            innerCenter.z <= shrunkMax.z
          )
        })
        if (enclosesInner) {
          const autoCut = buildCutPlane('front')
          if (autoCut) {
            outer.entry.cutClip = autoCut
            if (outer.entry.obj instanceof THREE.Mesh) {
              const baseHex =
                outer.entry.mat instanceof THREE.MeshPhysicalMaterial
                  ? `#${outer.entry.mat.color.getHexString()}`
                  : '#C2C8CF'
              applyCutHatchedInterior(outer.entry.obj, outer.entry.obj.geometry, baseHex, autoCut)
            } else if (outer.entry.mat instanceof THREE.MeshPhysicalMaterial) {
              outer.entry.mat.side = THREE.DoubleSide
              outer.entry.mat.clippingPlanes = [autoCut.plane]
              outer.entry.mat.needsUpdate = true
            }
          }
        }
      }
    }

    // Auto-frame camera using Box3 sphere bounds so any object scale fits without clipping
    let modelRadiusWorld = 1.2
    let boundsCorners: THREE.Vector3[] = []
    const fullSphere = new THREE.Sphere()
    const viewDir =
      isOrbitalScene || hasOrbiters
        ? new THREE.Vector3(0.0, 0.64, 0.77).normalize()
        : new THREE.Vector3(0.28, 0.22, 0.93).normalize()
    const fovRad = (camera.fov * Math.PI) / 180

    if (!boundsBox.isEmpty()) {
      boundsBox.getBoundingSphere(fullSphere)
      modelRadiusWorld = Math.max(0.4, fullSphere.radius)
      const bMin = boundsBox.min
      const bMax = boundsBox.max
      boundsCorners = [
        new THREE.Vector3(bMin.x, bMin.y, bMin.z),
        new THREE.Vector3(bMin.x, bMin.y, bMax.z),
        new THREE.Vector3(bMin.x, bMax.y, bMin.z),
        new THREE.Vector3(bMin.x, bMax.y, bMax.z),
        new THREE.Vector3(bMax.x, bMin.y, bMin.z),
        new THREE.Vector3(bMax.x, bMin.y, bMax.z),
        new THREE.Vector3(bMax.x, bMax.y, bMin.z),
        new THREE.Vector3(bMax.x, bMax.y, bMax.z),
      ]
      const safeRadius = Number.isFinite(fullSphere.radius) && fullSphere.radius > 0 ? fullSphere.radius : 1.2
      const vHalf = Math.sin(fovRad / 2)
      const hHalf = Math.sin(Math.atan(Math.tan(fovRad / 2) * camera.aspect))
      const labelScale = activeLabelsRef.current.length > 0 ? 1.32 : 1.18
      const dist = Math.max(2.6, (safeRadius / Math.min(vHalf, hHalf)) * labelScale)
      if (Number.isFinite(dist) && Number.isFinite(fullSphere.center.x)) {
        camera.near = Math.max(0.05, dist * 0.005)
        camera.far = Math.max(200, dist + safeRadius * 4)
        camera.updateProjectionMatrix()
        camera.position.copy(fullSphere.center).addScaledVector(viewDir, dist)
        camera.lookAt(fullSphere.center)

        const shadowHalf = Math.max(2.2, safeRadius * 1.6)
        keyLight.shadow.camera.left = -shadowHalf
        keyLight.shadow.camera.right = shadowHalf
        keyLight.shadow.camera.top = shadowHalf
        keyLight.shadow.camera.bottom = -shadowHalf
        keyLight.shadow.camera.near = 0.5
        keyLight.shadow.camera.far = Math.max(25, safeRadius * 12)
        keyLight.target.position.copy(fullSphere.center)
        scene.add(keyLight.target)
        keyLight.shadow.camera.updateProjectionMatrix()
      } else {
        camera.position.set(2.5, 1.65, 3.85)
        camera.lookAt(0, 0, 0)
      }

      if (!isOrbitalScene && !hasOrbiters && !isFramed) {
        const shadowCanvas = document.createElement('canvas')
        shadowCanvas.width = 128
        shadowCanvas.height = 128
        const sCtx = shadowCanvas.getContext('2d')
        if (sCtx) {
          const grad = sCtx.createRadialGradient(64, 64, 4, 64, 64, 62)
          grad.addColorStop(0, 'rgba(15, 23, 42, 0.34)')
          grad.addColorStop(0.55, 'rgba(15, 23, 42, 0.14)')
          grad.addColorStop(1, 'rgba(15, 23, 42, 0.0)')
          sCtx.fillStyle = grad
          sCtx.fillRect(0, 0, 128, 128)
          const shadowTex = new THREE.CanvasTexture(shadowCanvas)
          const rGround = Math.max(0.8, fullSphere.radius * 1.35)
          const groundDisc = new THREE.Mesh(
            new THREE.PlaneGeometry(rGround * 2, rGround * 2),
            new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, opacity: 0.36, depthWrite: false }),
          )
          groundDisc.rotation.x = -Math.PI / 2
          groundDisc.position.set(fullSphere.center.x, boundsBox.min.y - 0.04, fullSphere.center.z)
          rootGroup.add(groundDisc)
        }
      }
    } else {
      camera.position.set(2.5, 1.65, 3.85)
      camera.lookAt(0, 0, 0)
    }

    const baseCameraDist = camera.position.distanceTo(fullSphere.center) || 4.0
    const applyCameraView = (v: { turn?: number; tilt?: number; zoom?: number; spin?: number }) => {
      const turnRad = ((v.turn ?? 16) * Math.PI) / 180
      const tiltRad = ((v.tilt ?? 14) * Math.PI) / 180
      const zoom = v.zoom ?? 1
      const dist = baseCameraDist / Math.max(0.5, Math.min(3, zoom))
      const cosT = Math.cos(tiltRad)
      const dir = new THREE.Vector3(Math.sin(turnRad) * cosT, Math.sin(tiltRad), Math.cos(turnRad) * cosT).normalize()
      camera.position.copy(fullSphere.center).addScaledVector(dir, dist)
      camera.lookAt(fullSphere.center)
      if (typeof v.spin === 'number') programSpinRate = v.spin
    }
    const hasProgramView = Boolean(hasProgram && activeCompiled && activeCompiled.views.length > 0)
    if (hasProgram && activeCompiled) {
      activeCompiled.views.forEach((v, vIdx) => {
        if (v.lineNum === 0) {
          appliedViewIndices.add(vIdx)
          applyCameraView(v)
        }
      })
    }

    let dragging = false
    let hasInteracted = false
    let prevX = 0
    let prevY = 0
    let downX = 0
    let downY = 0
    let dragDistance = 0
    let velX = 0
    let velY = 0
    const raycaster = new THREE.Raycaster()
    const pointerNdc = new THREE.Vector2()

    const onDown = (e: PointerEvent) => {
      e.stopPropagation()
      dragging = true
      hasInteracted = true
      prevX = e.clientX
      prevY = e.clientY
      downX = e.clientX
      downY = e.clientY
      dragDistance = 0
      velX = 0
      velY = 0
    }
    const onMove = (e: PointerEvent) => {
      if (!dragging) return
      const dx = e.clientX - prevX
      const dy = e.clientY - prevY
      dragDistance += Math.hypot(dx, dy)
      prevX = e.clientX
      prevY = e.clientY
      velY = dx * 0.012
      velX = dy * 0.012
      rootGroup.rotation.y += velY
      rootGroup.rotation.x += velX
    }
    const onUp = (e: PointerEvent) => {
      const wasDragging = dragging
      dragging = false
      if (!wasDragging || dragDistance >= 5 || Math.hypot(e.clientX - downX, e.clientY - downY) >= 5) return
      const rect = dom.getBoundingClientRect()
      if (rect.width <= 0 || rect.height <= 0) return
      pointerNdc.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1)
      raycaster.setFromCamera(pointerNdc, camera)
      const pickables = entries
        .map((en) => en.obj)
        .filter((obj): obj is THREE.Mesh => obj instanceof THREE.Mesh && obj.visible && !obj.userData?.isCutBackface)
      const hits = raycaster.intersectObjects(pickables, false)
      if (hits.length > 0) {
        const hitMesh = hits[0].object as THREE.Mesh
        const name = String(hitMesh.userData?.partName || '').trim()
        if (name) {
          foleyAudio.play('gel_pop')
          setPickedPartName(name)
          if (hitMesh.material instanceof THREE.MeshPhysicalMaterial) {
            const mat = hitMesh.material
            const origEmissive = mat.emissive.getHex()
            const origIntensity = mat.emissiveIntensity
            if (origEmissive === 0) mat.emissive.set('#60A5FA')
            mat.emissiveIntensity = Math.max(0.85, origIntensity + 0.65)
            window.setTimeout(() => {
              mat.emissive.setHex(origEmissive)
              mat.emissiveIntensity = origIntensity
            }, 320)
          }
        }
      } else {
        setPickedPartName(null)
      }
    }

    const dom = renderer.domElement
    dom.addEventListener('pointerdown', onDown)
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)

    const projVec = new THREE.Vector3()
    const cornerVec = new THREE.Vector3()
    const cxView = width / 2
    const cyView = stageH / 2
    let rafId = 0
    const startMs = performance.now()
    let lastNow = startMs
    let lastReadoutSyncMs = 0
    const isLineReleased = (lineNum: number, elapsedMs: number): number | null => {
      if (lineNum <= 0) return elapsedMs
      let relAt = releasedAtMapRef.current.get(lineNum)
      if (relAt === undefined && (maxLineRef.current >= lineNum || elapsedMs >= lineNum * 5200)) {
        relAt = elapsedMs
        releasedAtMapRef.current.set(lineNum, relAt)
      }
      return relAt !== undefined ? elapsedMs - relAt : null
    }

    const isJsdomDebugEnv = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)
    const maxProgramLine =
      hasProgram && activeCompiled ? activeCompiled.nodes.reduce((m, n) => Math.max(m, n.lineNum), 0) : 0
    const maxBeat0Delay = hasProgram
      ? programBindings.reduce((m, b) => (b.node.lineNum <= 0 ? Math.max(m, b.delayMs) : m), 0)
      : entries.reduce((m, en) => (en.lineNum <= 0 ? Math.max(m, en.delayMs) : m), 0)
    const maxFinalBeatDelay = hasProgram
      ? programBindings.reduce((m, b) => (b.node.lineNum === maxProgramLine ? Math.max(m, b.delayMs) : m), 0)
      : entries.reduce((m, en) => (en.lineNum === maxProgramLine ? Math.max(m, en.delayMs) : m), 0)
    const beat0SnapAtMs = Math.min(1650, maxBeat0Delay + 760)
    const finalSnapWaitMs = Math.min(1350, maxFinalBeatDelay + 760)
    let capturedBeat0 = false
    let capturedFinal = false

    const triggerVisualCritique = (dataUri: string | null) => {
      if (
        !dataUri ||
        isJsdomDebugEnv ||
        !hasProgram ||
        refinedCode !== null ||
        !code ||
        critiqueAttemptedCodeRef.current === code
      ) {
        return
      }
      critiqueAttemptedCodeRef.current = code
      critiqueAbortRef.current?.abort()
      const ctrl = new AbortController()
      critiqueAbortRef.current = ctrl
      const timeoutId = window.setTimeout(() => ctrl.abort(), 20000)
      setRefiningVisual(true)
      void apiClient
        .request('/companion/refine-figure3d', {
          method: 'POST',
          signal: ctrl.signal,
          skipUnauthorizedHandler: true,
          body: JSON.stringify({
            id,
            title: title || headline || id,
            code: effectiveCode || '',
            data_uri: dataUri,
            node_count: activeCompiled?.nodes.length || 0,
          }),
        })
        .then((res) => (res.ok ? res.json() : null))
        .then((data: { refined?: boolean; code?: string } | null) => {
          if (ctrl.signal.aborted || !isMountedRef.current) return
          if (data?.refined === true && typeof data.code === 'string' && data.code.trim()) {
            const check = compileFigure3DProgram(data.code)
            if (!check.error && check.nodes.length >= 4) {
              setRefinedCode(data.code)
            }
          }
        })
        .catch(() => {})
        .finally(() => {
          window.clearTimeout(timeoutId)
          if (critiqueAbortRef.current === ctrl) {
            critiqueAbortRef.current = null
          }
          if (isMountedRef.current) {
            setRefiningVisual(false)
          }
        })
    }

    const captureDebugSnapshot = (tagSuffix: string): string | null => {
      if (isJsdomDebugEnv || !renderer) return null
      try {
        const snap = document.createElement('canvas')
        snap.width = Math.max(1, Math.round(width))
        snap.height = Math.max(1, Math.round(stageH))
        const ctx = snap.getContext('2d')
        if (!ctx) return null
        ctx.fillStyle = '#121620'
        ctx.fillRect(0, 0, snap.width, snap.height)
        ctx.drawImage(renderer.domElement, 0, 0, snap.width, snap.height)

        // Composite visible projected labels onto the debug snapshot
        if (activeLabelsRef.current.length > 0) {
          ctx.font = `600 ${width < 620 ? 12.5 : 15}px ${CLICKY_HAND_FONT}`
          ctx.textBaseline = 'middle'
          labelGroupRefs.current.forEach((g) => {
            if (!g || g.getAttribute('opacity') === '0') return
            const poly = g.querySelector('polyline[data-role="fg"]')
            const txtEl = g.querySelector('text')
            if (!poly || !txtEl) return
            const ptsStr = (poly.getAttribute('points') || '').trim().split(/\s+/)
            const coords = ptsStr.map((pair) => pair.split(',').map(Number)).filter((p) => p.length === 2 && Number.isFinite(p[0]) && Number.isFinite(p[1]))
            if (coords.length >= 2) {
              ctx.strokeStyle = 'rgba(255,255,255,0.85)'
              ctx.lineWidth = 1.6
              ctx.beginPath()
              ctx.moveTo(coords[0][0], coords[0][1])
              for (let k = 1; k < coords.length; k++) ctx.lineTo(coords[k][0], coords[k][1])
              ctx.stroke()
              ctx.fillStyle = '#FFFFFF'
              ctx.beginPath()
              ctx.arc(coords[0][0], coords[0][1], 3, 0, Math.PI * 2)
              ctx.fill()
            }
            const tx = Number(txtEl.getAttribute('x') || 0)
            const ty = Number(txtEl.getAttribute('y') || 0)
            const anchor = txtEl.getAttribute('text-anchor')
            ctx.textAlign = anchor === 'end' ? 'right' : 'left'
            const labelText = txtEl.textContent || ''
            if (labelText) {
              ctx.strokeStyle = 'rgba(15,23,42,0.9)'
              ctx.lineWidth = 3.5
              ctx.strokeText(labelText, tx, ty)
              ctx.fillStyle = '#FFFFFF'
              ctx.fillText(labelText, tx, ty)
            }
          })
        }

        // Composite live f.readout HUD bar if active
        if (hasProgram && activeCompiled?.readoutState.hasEverBeenSet) {
          const pairs = Object.entries(activeCompiled.readoutState.values)
          if (pairs.length > 0) {
            const textStr = pairs.map(([k, v]) => `${k}: ${v}`).join('   •   ')
            ctx.font = '600 12px sans-serif'
            const tw = Math.min(snap.width - 36, ctx.measureText(textStr).width + 24)
            const bx = 12
            const by = snap.height - 38
            ctx.fillStyle = 'rgba(15, 23, 42, 0.82)'
            ctx.fillRect(bx, by, tw, 26)
            ctx.strokeStyle = 'rgba(255, 255, 255, 0.18)'
            ctx.lineWidth = 1
            ctx.strokeRect(bx, by, tw, 26)
            ctx.fillStyle = '#F8FAFC'
            ctx.textAlign = 'left'
            ctx.textBaseline = 'middle'
            ctx.fillText(textStr, bx + 12, by + 13)
          }
        }

        const dataUri = snap.toDataURL('image/png')
        if (import.meta.env.DEV) {
          void apiClient
            .request('/companion/debug-render', {
              method: 'POST',
              skipUnauthorizedHandler: true,
              body: JSON.stringify({
                id: `${id}_${tagSuffix}`,
                title: title || headline || id,
                kind: hasProgram ? 'figure3d_program' : 'figure3d_parts',
                data_uri: dataUri,
                code: effectiveCode || '',
                node_count: hasProgram ? activeCompiled?.nodes.length || 0 : safeParts.length,
                error: activeCompiled?.error || null,
                warnings: activeCompiled?.warnings || [],
                width: snap.width,
                height: snap.height,
              }),
            })
            .catch(() => {})
        }
        return dataUri
      } catch {
        // debug snapshot capture must never break rendering
        return null
      }
    }

    const tick = (now: number) => {
      const elapsedMs = now - startMs
      const dt = Math.min(0.05, Math.max(0.001, (now - lastNow) * 0.001))
      lastNow = now
      const t = elapsedMs * 0.001

      if (!dragging) {
        if (hasInteracted) {
          rootGroup.rotation.y += velY
          rootGroup.rotation.x += velX
          velX *= 0.92
          velY *= 0.92
          if (Math.abs(velX) < 0.0001 && Math.abs(velY) < 0.0001 && !isOrbitalScene) {
            rootGroup.rotation.y += Math.cos(t * 0.55) * 0.0014
          }
        } else if (programSpinRate !== null) {
          rootGroup.rotation.y += programSpinRate * dt
        } else if (!isOrbitalScene) {
          rootGroup.rotation.y = Math.sin(t * 0.55) * (hasProgramView ? 0.09 : isFramed ? 0.16 : 0.28)
        }
      }

      if (hasProgram && activeCompiled) {
        activeCompiled.views.forEach((v, vIdx) => {
          if (!appliedViewIndices.has(vIdx) && isLineReleased(v.lineNum, elapsedMs) !== null) {
            appliedViewIndices.add(vIdx)
            applyCameraView(v)
          }
        })

        activeCompiled.moves.forEach((mv, mIdx) => {
          if (!triggeredMoves.has(mIdx) && isLineReleased(mv.lineNum, elapsedMs) !== null) {
            triggeredMoves.add(mIdx)
            const target = programBindings.find((b) => b.node.id === mv.targetId)
            if (target) {
              const curPos = target.node.live.pos ?? target.basePos
              const curRot = target.node.live.rotDeg ?? target.baseRotDeg
              activeTweens.push({
                target,
                startPos: [...curPos],
                endPos: mv.to,
                startRot: [...curRot],
                endRot: mv.rotDeg,
                startMs: elapsedMs,
                durMs: mv.secs * 1000,
              })
            }
          }
        })

        for (let ti = activeTweens.length - 1; ti >= 0; ti--) {
          const tw = activeTweens[ti]
          const p = Math.min(1, (elapsedMs - tw.startMs) / Math.max(16, tw.durMs))
          const ease = 1 - Math.pow(1 - p, 3)
          if (tw.endPos) {
            tw.target.node.live.pos = [
              tw.startPos[0] + (tw.endPos[0] - tw.startPos[0]) * ease,
              tw.startPos[1] + (tw.endPos[1] - tw.startPos[1]) * ease,
              tw.startPos[2] + (tw.endPos[2] - tw.startPos[2]) * ease,
            ]
          }
          if (tw.endRot) {
            tw.target.node.live.rotDeg = [
              tw.startRot[0] + (tw.endRot[0] - tw.startRot[0]) * ease,
              tw.startRot[1] + (tw.endRot[1] - tw.startRot[1]) * ease,
              tw.startRot[2] + (tw.endRot[2] - tw.startRot[2]) * ease,
            ]
          }
          if (p >= 1) activeTweens.splice(ti, 1)
        }

        for (const tk of activeCompiled.ticks) {
          if (tk.disabled) continue
          const rel = isLineReleased(tk.lineNum, elapsedMs)
          if (rel === null) continue
          try {
            tk.fn(rel * 0.001, dt)
          } catch {
            tk.disabled = true
          }
        }

        for (const b of programBindings) {
          const rel = isLineReleased(b.node.lineNum, elapsedMs)
          if (rel === null) {
            b.obj.visible = false
            b.currentBuildP = 0
            continue
          }
          const buildP = rel <= b.delayMs ? 0 : Math.min(1, (rel - b.delayMs) / 680)
          b.currentBuildP = buildP
          const live = b.node.live
          const showFlag = live.show !== false && buildP > 0
          b.obj.visible = showFlag
          const sFactor = buildP <= 0 ? 0.001 : easeOutBack(buildP)
          const targetScale = typeof live.scale === 'number' ? live.scale : b.baseScale
          let pulseMul = 1
          let posArr: [number, number, number] = live.pos ? [...live.pos] : [...b.basePos]
          let rotArr: [number, number, number] = live.rotDeg ? [...live.rotDeg] : [...b.baseRotDeg]

          for (const mot of b.node.motions) {
            const mRel = isLineReleased(mot.lineNum, elapsedMs)
            if (mRel === null) continue
            const mt = mRel * 0.001
            const period = Math.max(0.1, mot.period)
            if (mot.kind === 'spin') {
              const ang = (mt / period) * 360
              rotArr = [rotArr[0] + mot.axis[0] * ang, rotArr[1] + mot.axis[1] * ang, rotArr[2] + mot.axis[2] * ang]
            } else if (mot.kind === 'bob') {
              const amp = mot.amount ?? 0.1
              const off = Math.sin((mt / period) * Math.PI * 2) * amp
              posArr = [posArr[0] + mot.axis[0] * off, posArr[1] + mot.axis[1] * off, posArr[2] + mot.axis[2] * off]
            } else if (mot.kind === 'orbit' && mot.center) {
              const axV = new THREE.Vector3(...mot.axis).normalize()
              const q = new THREE.Quaternion().setFromAxisAngle(axV, (mt / period) * Math.PI * 2)
              const relV = new THREE.Vector3(posArr[0] - mot.center[0], posArr[1] - mot.center[1], posArr[2] - mot.center[2]).applyQuaternion(q)
              posArr = [relV.x + mot.center[0], relV.y + mot.center[1], relV.z + mot.center[2]]
            } else if (mot.kind === 'pulse') {
              const amp = mot.amount ?? 0.08
              pulseMul = 1 + amp * Math.sin((mt / period) * Math.PI * 2)
            } else if (mot.kind === 'path' && b.pathCurves && b.pathCurves.length > 0) {
              const curve = b.pathCurves[0]
              const u = mot.once ? Math.min(1, mt / period) : (mt / period) % 1
              const pt = curve.getPointAt(u)
              posArr = [pt.x, pt.y, pt.z]
            }
          }

          b.obj.position.set(posArr[0], posArr[1], posArr[2])
          b.obj.rotation.set((rotArr[0] * Math.PI) / 180, (rotArr[1] * Math.PI) / 180, (rotArr[2] * Math.PI) / 180)
          if (Array.isArray(live.scale)) {
            b.obj.scale.set(
              live.scale[0] * sFactor * pulseMul,
              live.scale[1] * sFactor * pulseMul,
              live.scale[2] * sFactor * pulseMul,
            )
          } else {
            b.obj.scale.setScalar(targetScale * sFactor * pulseMul)
          }

          for (const mat of b.mats) {
            if (typeof live.glow === 'number') {
              mat.emissiveIntensity = live.glow * 1.8
              if (mat.emissive.getHex() === 0 && live.glow > 0) {
                mat.emissive.copy(mat.color)
              }
            }
            if (live.color) {
              mat.color.set(resolveRealTone(live.color, b.baseColorHex))
            }
          }
        }

        for (const item of entries) {
          const rel = isLineReleased(item.lineNum, elapsedMs)
          item.currentBuildP = rel === null ? 0 : Math.min(1, Math.max(0, (rel - item.delayMs) / 680))
        }

        if (readoutRef.current && activeCompiled.readoutState.hasEverBeenSet && (activeCompiled.readoutState.dirty || now - lastReadoutSyncMs > 120)) {
          lastReadoutSyncMs = now
          activeCompiled.readoutState.dirty = false
          const pairs = Object.entries(activeCompiled.readoutState.values)
          if (pairs.length > 0) {
            readoutRef.current.style.display = 'flex'
            const nodes = pairs.map(([k, v]) => {
              const row = document.createElement('div')
              row.style.display = 'flex'
              row.style.gap = '6px'
              row.style.alignItems = 'baseline'
              const keyEl = document.createElement('span')
              keyEl.style.opacity = '0.68'
              keyEl.style.fontSize = '11px'
              keyEl.textContent = k
              const valEl = document.createElement('span')
              valEl.style.fontWeight = '700'
              valEl.style.fontSize = '12.5px'
              valEl.textContent = v
              row.appendChild(keyEl)
              row.appendChild(valEl)
              return row
            })
            readoutRef.current.replaceChildren(...nodes)
          } else {
            readoutRef.current.style.display = 'none'
          }
        }
      } else for (const item of entries) {
        let releaseElapsed = 0
        if (item.lineNum > 0) {
          let relAt = releasedAtMapRef.current.get(item.lineNum)
          if (relAt === undefined && (maxLineRef.current >= item.lineNum || elapsedMs >= item.lineNum * 5200)) {
            relAt = elapsedMs
            releasedAtMapRef.current.set(item.lineNum, relAt)
          }
          if (relAt === undefined) {
            item.obj.visible = false
            item.currentBuildP = 0
            continue
          }
          releaseElapsed = elapsedMs - relAt
        } else {
          releaseElapsed = elapsedMs
        }

        const buildP = releaseElapsed <= item.delayMs ? 0 : Math.min(1, (releaseElapsed - item.delayMs) / 680)
        item.currentBuildP = buildP
        item.obj.visible = buildP > 0
        const sFactor = buildP <= 0 ? 0.001 : easeOutBack(buildP)
        let pulseMul = 1
        if (item.motion === 'pulse' && buildP >= 1) {
          pulseMul = 1 + 0.07 * Math.sin(t * 3.2)
          if ('emissiveIntensity' in item.mat && typeof item.mat.emissiveIntensity === 'number') {
            item.mat.emissiveIntensity = item.baseEmissive * (0.85 + 0.28 * Math.sin(t * 3.2))
          }
        }
        item.obj.scale.set(
          item.baseScale.x * sFactor * pulseMul,
          item.baseScale.y * sFactor * pulseMul,
          item.baseScale.z * sFactor * pulseMul,
        )

        const posX = item.basePos.x
        const posY = item.basePosY
        const posZ = item.basePos.z

        if (item.orbitPivot && typeof item.orbitRadius === 'number') {
          const a = (item.orbitPhase ?? 0) + t * (item.orbitSpeed ?? 0.65)
          item.obj.position.x = item.orbitRadius * Math.cos(a)
          item.obj.position.z = item.orbitRadius * Math.sin(a)
        } else {
          item.obj.position.set(posX, posY, posZ)
        }

        const theta = t * item.crankSpeed + item.motionPhase
        const cycle = ((theta % (Math.PI * 4)) + Math.PI * 4) % (Math.PI * 4)

        if (item.motion === 'crank_shaft' || item.motion === 'crank') {
          item.obj.rotation.z = -theta
        } else if (item.motion === 'crank_piston') {
          const dx = item.crankR * Math.sin(theta)
          const pinY = item.crankCenter.y + item.crankR * Math.cos(theta)
          const wristY = pinY + Math.sqrt(Math.max(0.01, item.rodLen * item.rodLen - dx * dx))
          item.obj.position.y = wristY + item.pistonOffset
        } else if (item.motion === 'crank_rod') {
          const cx = item.crankCenter.x
          const cy = item.crankCenter.y
          const pinX = cx + item.crankR * Math.sin(theta)
          const pinY = cy + item.crankR * Math.cos(theta)
          const dx = pinX - cx
          const wristY = pinY + Math.sqrt(Math.max(0.01, item.rodLen * item.rodLen - dx * dx))
          item.obj.position.set((cx + pinX) * 0.5, (wristY + pinY) * 0.5, item.crankCenter.z)
          item.obj.rotation.z = Math.atan2(dx, wristY - pinY)
        } else if (item.motion === 'valve_intake') {
          const open = cycle < Math.PI ? Math.sin(cycle) : 0
          item.obj.position.y = posY - open * 0.14
        } else if (item.motion === 'valve_exhaust') {
          const open = cycle >= Math.PI * 3 ? Math.sin(cycle - Math.PI * 3) : 0
          item.obj.position.y = posY - open * 0.14
        } else if (item.motion === 'spark_flash' || item.motion === 'combustion') {
          const firing = cycle >= Math.PI * 1.85 && cycle <= Math.PI * 2.45
          const flash = firing ? Math.sin(((cycle - Math.PI * 1.85) / (Math.PI * 0.6)) * Math.PI) : 0
          const fScale = 0.25 + flash * 0.95
          item.obj.scale.set(
            item.baseScale.x * sFactor * fScale,
            item.baseScale.y * sFactor * fScale,
            item.baseScale.z * sFactor * fScale,
          )
          if ('emissiveIntensity' in item.mat && typeof item.mat.emissiveIntensity === 'number') {
            item.mat.emissiveIntensity = Math.max(0.18, item.baseEmissive * (0.18 + flash * 1.6))
          }
        } else if (item.motion === 'spin' || item.motion === 'spin_z') item.obj.rotation.z += 0.03
        else if (item.motion === 'spin_y') item.obj.rotation.y += 0.03
        else if (item.motion === 'spin_x') item.obj.rotation.x += 0.03
        else if (item.motion === 'bob') item.obj.position.y = posY + Math.sin(t * 2.0) * 0.12
        else if (item.motion === 'reciprocate' || item.motion === 'piston') {
          item.obj.position.y = posY + Math.sin(t * 4.2 + item.motionPhase) * item.strokeAmp
        } else if (item.motion === 'rod_oscillate') {
          item.obj.position.y = posY + Math.sin(t * 4.2 + item.motionPhase) * item.strokeAmp
          item.obj.rotation.z = item.baseRotZ + Math.cos(t * 4.2 + item.motionPhase) * 0.14
        }
      }

      scene.updateMatrixWorld(true)
      const camWorldBox = new THREE.Box3()
      const camCenter = new THREE.Vector3()
      for (const item of entries) {
        if (item.cutClip && item.obj.visible) {
          if (item.cutClip.cameraFacing) {
            camWorldBox.setFromObject(item.obj)
            if (!camWorldBox.isEmpty()) camWorldBox.getCenter(camCenter)
            else item.obj.getWorldPosition(camCenter)
            const toCam = camera.position.clone().sub(camCenter).normalize()
            item.cutClip.plane.setFromNormalAndCoplanarPoint(toCam.negate(), camCenter)
          } else {
            const worldNormal = item.cutClip.localNormal
              .clone()
              .transformDirection(item.obj.matrixWorld)
              .normalize()
            const worldPoint = item.cutClip.localPoint.clone().applyMatrix4(item.obj.matrixWorld)
            item.cutClip.plane.setFromNormalAndCoplanarPoint(worldNormal, worldPoint)
          }
        }
      }

      if (activeLabelsRef.current.length > 0) {
        camera.updateMatrixWorld()
        let minModelX = cxView - width * 0.22
        let maxModelX = cxView + width * 0.22
        if (boundsCorners.length === 8) {
          minModelX = width
          maxModelX = 0
          for (const c of boundsCorners) {
            cornerVec.copy(c).applyMatrix4(rootGroup.matrixWorld).project(camera)
            const px = (cornerVec.x * 0.5 + 0.5) * width
            if (px < minModelX) minModelX = px
            if (px > maxModelX) maxModelX = px
          }
        }
        const pxPerWorld = Math.max(20, (maxModelX - minModelX) / Math.max(0.4, modelRadiusWorld * 2))

        const labelFontSize = width < 620 ? 12.5 : 15
        const calcLabelTextW = (slotIdx?: number) => {
          const lblText = slotIdx !== undefined ? activeLabelsRef.current[slotIdx]?.text || '' : ''
          return Math.min(width * 0.34, Math.max(54, lblText.length * (labelFontSize * 0.56) + 14))
        }
        const calcMarginPx = (textW: number) => Math.max(82, Math.min(width * 0.38, textW + 10))

        interface RawLabelItem {
          g: SVGGElement
          sx: number
          sy: number
          localRadius: number
          textW: number
          kind?: string
        }
        interface ProjectedLabel {
          g: SVGGElement
          sx: number
          sy: number
          lx: number
          ly: number
          textW: number
          sideRight: boolean
        }
        const rawLabels: RawLabelItem[] = []
        for (const item of entries) {
          if (item.labelSlot === undefined) continue
          const g = labelGroupRefs.current[item.labelSlot]
          if (!g) continue
          if (!item.obj.visible || (item.currentBuildP ?? 0) < 0.55) {
            g.setAttribute('opacity', '0')
            continue
          }
          const eBox = new THREE.Box3().setFromObject(item.obj)
          if (!eBox.isEmpty()) eBox.getCenter(projVec)
          else item.obj.getWorldPosition(projVec)
          projVec.project(camera)
          rawLabels.push({
            g,
            sx: (projVec.x * 0.5 + 0.5) * width,
            sy: (-projVec.y * 0.5 + 0.5) * stageH,
            localRadius: item.localRadius,
            textW: calcLabelTextW(item.labelSlot),
            kind: item.kind,
          })
        }
        for (const sl of programStaticLabels) {
          const g = labelGroupRefs.current[sl.slot]
          if (!g) continue
          if (isLineReleased(sl.lineNum, elapsedMs) === null) {
            g.setAttribute('opacity', '0')
            continue
          }
          projVec.copy(sl.point).applyMatrix4(rootGroup.matrixWorld).project(camera)
          rawLabels.push({
            g,
            sx: (projVec.x * 0.5 + 0.5) * width,
            sy: (-projVec.y * 0.5 + 0.5) * stageH,
            localRadius: 0.35,
            textW: calcLabelTextW(sl.slot),
          })
        }
        for (const gl of programGroupLabels) {
          const g = labelGroupRefs.current[gl.slot]
          if (!g) continue
          if (!gl.obj.visible || isLineReleased(gl.lineNum, elapsedMs) === null) {
            g.setAttribute('opacity', '0')
            continue
          }
          let anchorObj: THREE.Object3D = gl.obj
          gl.obj.traverse((ch) => {
            if (anchorObj === gl.obj && ch instanceof THREE.Mesh && ch.visible && !ch.userData?.isCutBackface) {
              anchorObj = ch
            }
          })
          const gBox = new THREE.Box3().setFromObject(anchorObj)
          if (!gBox.isEmpty()) gBox.getCenter(projVec)
          else anchorObj.getWorldPosition(projVec)
          projVec.project(camera)
          rawLabels.push({
            g,
            sx: (projVec.x * 0.5 + 0.5) * width,
            sy: (-projVec.y * 0.5 + 0.5) * stageH,
            localRadius: 0.45,
            textW: calcLabelTextW(gl.slot),
          })
        }

        const clusters: RawLabelItem[][] = []
        for (const rl of rawLabels) {
          let matched: RawLabelItem[] | undefined
          for (const cl of clusters) {
            if (Math.hypot(rl.sx - cl[0].sx, rl.sy - cl[0].sy) < 14) {
              matched = cl
              break
            }
          }
          if (matched) matched.push(rl)
          else clusters.push([rl])
        }

        const leftLabels: ProjectedLabel[] = []
        const rightLabels: ProjectedLabel[] = []
        for (const cl of clusters) {
          if (cl.length >= 2) {
            cl.sort((a, b) => a.localRadius - b.localRadius)
            const centerSx = cl.reduce((acc, it) => acc + it.sx, 0) / cl.length
            const centerSy = cl.reduce((acc, it) => acc + it.sy, 0) / cl.length
            const rightGroup: RawLabelItem[] = []
            const leftGroup: RawLabelItem[] = []
            cl.forEach((it, idx) => {
              if (idx % 2 === 0) rightGroup.push(it)
              else leftGroup.push(it)
            })
            const HOLLOW_RING_KINDS = new Set(['tube', 'torus', 'ring', 'coil', 'gear', 'orbit_ring'])
            const pushSide = (sideItems: RawLabelItem[], sideRight: boolean) => {
              const sideCount = sideItems.length
              sideItems.forEach((it, sideIdx) => {
                const angle = sideCount <= 1 ? 0 : -0.9 + (1.8 * sideIdx) / (sideCount - 1)
                const rimMul = it.kind && HOLLOW_RING_KINDS.has(it.kind) ? 0.90 : 0.72
                const radPx = Math.min((maxModelX - minModelX) * 0.48, Math.max(12, it.localRadius * pxPerWorld * rimMul))
                const sx = centerSx + (sideRight ? 1 : -1) * Math.cos(angle) * radPx
                const sy = centerSy + Math.sin(angle) * radPx
                const marginPx = calcMarginPx(it.textW)
                const rawLx = sideRight ? Math.max(sx + 18, maxModelX + 14) : Math.min(sx - 18, minModelX - 14)
                const lx = sideRight
                  ? Math.max(sx + 12, Math.min(width - marginPx, rawLx))
                  : Math.min(sx - 12, Math.max(marginPx, rawLx))
                const ly = Math.max(20, Math.min(stageH - 16, sy))
                const rec: ProjectedLabel = { g: it.g, sx, sy, lx, ly, textW: it.textW, sideRight }
                if (sideRight) rightLabels.push(rec)
                else leftLabels.push(rec)
              })
            }
            pushSide(rightGroup, true)
            pushSide(leftGroup, false)
          } else {
            const it = cl[0]
            const sideRight = it.sx >= cxView
            const marginPx = calcMarginPx(it.textW)
            const rawLx = sideRight ? Math.max(it.sx + 18, maxModelX + 14) : Math.min(it.sx - 18, minModelX - 14)
            const lx = sideRight
              ? Math.max(it.sx + 12, Math.min(width - marginPx, rawLx))
              : Math.min(it.sx - 12, Math.max(marginPx, rawLx))
            const ly = Math.max(20, Math.min(stageH - 16, it.sy + (it.sy >= cyView ? 16 : -16)))
            const rec: ProjectedLabel = { g: it.g, sx: it.sx, sy: it.sy, lx, ly, textW: it.textW, sideRight }
            if (sideRight) rightLabels.push(rec)
            else leftLabels.push(rec)
          }
        }

        const hasReadoutHud = Boolean(hasProgram && activeCompiled?.readoutState.hasEverBeenSet)
        const bottomSafePad = hasReadoutHud ? 52 : 22
        const separateColumn = (col: ProjectedLabel[]) => {
          if (col.length === 0) return
          col.sort((a, b) => a.sy - b.sy)
          const maxY = Math.max(36, stageH - bottomSafePad)
          const minGap = col.length > 1 ? Math.min(30, Math.max(18, Math.floor((maxY - 24) / Math.max(1, col.length - 1)))) : 30
          for (let i = 1; i < col.length; i++) {
            if (col[i].ly - col[i - 1].ly < minGap) {
              col[i].ly = col[i - 1].ly + minGap
            }
          }
          if (col[col.length - 1].ly > maxY) {
            col[col.length - 1].ly = maxY
            for (let i = col.length - 2; i >= 0; i--) {
              if (col[i + 1].ly - col[i].ly < minGap) {
                col[i].ly = Math.max(24, col[i + 1].ly - minGap)
              }
            }
          }
        }
        separateColumn(leftLabels)
        separateColumn(rightLabels)

        for (const rec of [...leftLabels, ...rightLabels]) {
          rec.g.setAttribute('opacity', '1')
          const dots = rec.g.querySelectorAll('circle')
          const polys = rec.g.querySelectorAll('polyline')
          const txt = rec.g.querySelector('text')
          const elbowX = rec.sideRight
            ? Math.max(rec.sx, Math.min(rec.lx - 6, rec.sx + 20))
            : Math.min(rec.sx, Math.max(rec.lx + 6, rec.sx - 20))
          dots.forEach((dot) => {
            dot.setAttribute('cx', rec.sx.toFixed(1))
            dot.setAttribute('cy', rec.sy.toFixed(1))
          })
          const polyPts = `${rec.sx.toFixed(1)},${rec.sy.toFixed(1)} ${elbowX.toFixed(1)},${rec.ly.toFixed(1)} ${rec.lx.toFixed(1)},${rec.ly.toFixed(1)}`
          polys.forEach((poly) => {
            poly.setAttribute('points', polyPts)
          })
          if (txt) {
            txt.setAttribute('x', (rec.sideRight ? rec.lx + 7 : rec.lx - 7).toFixed(1))
            txt.setAttribute('y', (rec.ly + 5).toFixed(1))
            txt.setAttribute('text-anchor', rec.sideRight ? 'start' : 'end')
          }
        }
      }

      renderer?.render(scene, camera)

      if (!isJsdomDebugEnv && renderer) {
        if (!capturedBeat0 && elapsedMs >= beat0SnapAtMs) {
          capturedBeat0 = true
          const snapUri = captureDebugSnapshot(refinedCode ? 'refined_beat0' : 'beat0')
          if (maxProgramLine === 0 && !refinedCode) {
            triggerVisualCritique(snapUri)
          }
        }
        if (maxProgramLine > 0 && !capturedFinal) {
          const finalRelAt = releasedAtMapRef.current.get(maxProgramLine)
          if (finalRelAt !== undefined && elapsedMs - finalRelAt >= finalSnapWaitMs) {
            capturedFinal = true
            const snapUri = captureDebugSnapshot(refinedCode ? 'refined_final' : 'final')
            if (!refinedCode) {
              triggerVisualCritique(snapUri)
            }
          }
        }
      }

      rafId = requestAnimationFrame(tick)
    }
    rafId = requestAnimationFrame(tick)

    return () => {
      cancelAnimationFrame(rafId)
      dom.removeEventListener('pointerdown', onDown)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      rootGroup.traverse((obj) => {
        if (obj instanceof THREE.Mesh || obj instanceof THREE.LineSegments) {
          obj.geometry?.dispose()
          if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose())
          else obj.material?.dispose()
        }
      })
      envRT?.dispose()
      if (rendererRef.current === renderer) rendererRef.current = null
      renderer?.dispose()
    }
  }, [width, stageH, effectiveCode, partsSignature, hasProgram, isFramed, isOrbitalScene])

  const stickerFilterId = `sunday-3d-sticker-${id.replace(/[^a-zA-Z0-9_-]/g, '_')}`

  const innerStage = (
    <div data-testid={`stage3d-${id}`} className="relative w-full" style={{ height: stageH }}>
      <svg width="0" height="0" className="absolute pointer-events-none" aria-hidden="true">
        <defs>
          <filter id={stickerFilterId} x="-12%" y="-12%" width="124%" height="124%">
            <feMorphology in="SourceAlpha" operator="dilate" radius="0.8" result="inkDilate" />
            <feFlood floodColor="#1A1E26" floodOpacity="0.88" result="inkColor" />
            <feComposite in="inkColor" in2="inkDilate" operator="in" result="inkOutline" />
            <feMorphology in="SourceAlpha" operator="dilate" radius="1.9" result="stickerDilate" />
            <feFlood floodColor="#FFFFFF" floodOpacity="0.96" result="stickerColor" />
            <feComposite in="stickerColor" in2="stickerDilate" operator="in" result="stickerOutline" />
            <feMerge>
              <feMergeNode in="stickerOutline" />
              <feMergeNode in="inkOutline" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
        </defs>
      </svg>
      <div
        ref={mountRef}
        data-testid={`stage3d-canvas-wrap-${id}`}
        style={{ filter: !isFramed && !webglUnavailable && !isOrbitalScene ? 'drop-shadow(0 12px 24px rgba(10, 14, 24, 0.24))' : undefined }}
        className="w-full h-full cursor-grab active:cursor-grabbing flex items-center justify-center bg-transparent"
      >
        {webglUnavailable && (
          <div
            className={`text-sm px-4 text-center ${
              isFramed ? 'text-muted-foreground' : 'text-foreground bg-card border border-border rounded-full py-1.5'
            }`}
            style={{ fontFamily: CLICKY_HAND_FONT }}
          >
            {title || headline || '3D View'} ({hasProgram ? `${compiledProgram?.nodes.length || 0} parts` : parts?.map((p) => resolvePartKind(p)).slice(0, 4).join(', ') || 'model'})
          </div>
        )}
      </div>

      {/* Live readout telemetry HUD updated by f.readout({...}) */}
      <div
        ref={readoutRef}
        data-testid={`stage3d-readout-${id}`}
        style={{ display: 'none' }}
        className="absolute bottom-3 left-3 z-20 pointer-events-none flex-wrap gap-3 px-3 py-1.5 rounded-lg bg-card border border-border text-foreground shadow-md"
      />

      {refiningVisual && !pickedPartName && (
        <div
          data-testid={`stage3d-refining-${id}`}
          className="absolute bottom-3 right-3 z-20 pointer-events-none px-2.5 py-1 rounded-full bg-card border border-border text-muted-foreground text-[11px] font-medium shadow"
        >
          Refining 3D detail…
        </div>
      )}

      {/* Click-to-Ask 3D Part Pill */}
      {pickedPartName && (
        <button
          type="button"
          data-testid={`stage3d-part-ask-${id}`}
          onClick={() => {
            onAskPart?.(pickedPartName)
            setPickedPartName(null)
          }}
          className="absolute bottom-3 right-3 z-20 pointer-events-auto px-3 py-1.5 rounded-full bg-card hover:bg-secondary border border-border text-foreground text-[12px] font-medium shadow-lg transition-colors duration-150"
        >
          Ask about {pickedPartName} ↗
        </button>
      )}

      {/* Live projected 3D part leader callouts with dual-halo WordsGlow */}
      {activeLabels.length > 0 && (
        <svg viewBox={`0 0 ${width} ${stageH}`} className="absolute inset-0 w-full h-full pointer-events-none">
          {activeLabels.map((lbl, idx) => (
            <g
              key={lbl.key}
              ref={(el) => {
                labelGroupRefs.current[idx] = el
              }}
              opacity={0}
              style={{ transition: 'opacity 220ms ease-out' }}
            >
              <circle data-role="halo" cx={0} cy={0} r={4.2} fill="rgba(21,23,28,0.82)" />
              <circle data-role="fg" cx={0} cy={0} r={2.8} fill="#FFFFFF" />
              <polyline
                data-role="halo"
                points="0,0 0,0 0,0"
                fill="none"
                stroke="rgba(21,23,28,0.82)"
                strokeWidth={3.8}
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <polyline
                data-role="fg"
                points="0,0 0,0 0,0"
                fill="none"
                stroke="#FFFFFF"
                strokeWidth={1.7}
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <text
                x={0}
                y={0}
                fill="#FFFFFF"
                fontSize={width < 620 ? 12.5 : 15}
                fontWeight={700}
                stroke="rgba(21,23,28,0.88)"
                strokeWidth={3.4}
                paintOrder="stroke"
                style={{
                  fontFamily: CLICKY_HAND_FONT,
                  filter: 'drop-shadow(0 2px 4px rgba(0,0,0,0.45))',
                }}
              >
                {lbl.text}
              </text>
            </g>
          ))}
        </svg>
      )}

      {/* Dot-leader callouts over the 3D figure */}
      {callouts && callouts.length > 0 && (
        <svg viewBox={`0 0 ${width} ${stageH}`} className="absolute inset-0 w-full h-full pointer-events-none">
          {callouts.map((co, idx) => {
            const col = co.tone ? resolveTone(co.tone, isFramed ? '#2F3540' : '#ECEEED') : isFramed ? '#2F3540' : '#ECEEED'
            const lines = String(co.label || '').split('\n')
            return (
              <g key={idx}>
                <circle cx={co.from[0]} cy={co.from[1]} r={4.5} fill={col} />
                <line x1={co.from[0]} y1={co.from[1]} x2={co.to[0]} y2={co.to[1]} stroke={col} strokeWidth={2.4} strokeLinecap="round" />
                <text
                  x={co.to[0] + 8}
                  y={co.to[1] + 5}
                  fill={isFramed ? '#262A32' : '#ECEEED'}
                  fontSize={17}
                  fontWeight={600}
                  style={{ fontFamily: CLICKY_HAND_FONT }}
                >
                  {lines.map((ln, lIdx) => (
                    <tspan key={lIdx} x={co.to[0] + 8} dy={lIdx === 0 ? 0 : 20}>
                      {ln}
                    </tspan>
                  ))}
                </text>
              </g>
            )
          })}
        </svg>
      )}
    </div>
  )

  const compileError = !hasProgram && (!parts || parts.length === 0) && code && code.trim() ? compiledProgram?.error || null : null
  useEffect(() => {
    if (!compileError || !import.meta.env.DEV) return
    if (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)) return
    void apiClient
      .request('/companion/debug-render', {
        method: 'POST',
        skipUnauthorizedHandler: true,
        body: JSON.stringify({
          id: `${id}_error`,
          title: title || headline || id,
          kind: 'figure3d_error',
          data_uri: '',
          code: code || '',
          node_count: 0,
          error: compileError,
          warnings: compiledProgram?.warnings || [],
          width,
          height: stageH,
        }),
      })
      .catch(() => {})
  }, [compileError, id, title, headline, code, compiledProgram, width, stageH])

  if (!hasProgram && (!parts || parts.length === 0)) {
    if (code && code.trim() && compiledProgram?.error) {
      console.error('[Stage3DOverlay] figure3d compile failed:', compiledProgram.error)
      return (
        <div
          data-testid={`stage3d-error-${id}`}
          style={{ left: x, top: y, maxWidth: Math.max(280, width), zIndex: zIndex ?? 30 }}
          className="absolute pointer-events-auto flex items-center gap-2 px-3 py-2 rounded-xl bg-card border border-destructive/40 text-foreground text-xs shadow-lg"
        >
          <span className="truncate">3D error: {compiledProgram.error}</span>
          {onClose && (
            <button
              type="button"
              data-testid={`stage3d-error-close-${id}`}
              aria-label="Dismiss 3D error"
              onClick={() => onClose(id)}
              className="ml-1 w-5 h-5 rounded-full hover:bg-white/15 flex items-center justify-center text-white/80"
            >
              ×
            </button>
          )}
        </div>
      )
    }
    return null
  }

  if (!isFramed) {
    return (
      <div
        data-testid={`stage3d-floating-${id}`}
        data-erasing={erasing ? 'true' : undefined}
        style={{
          left: x,
          top: y,
          width,
          height,
          zIndex,
          opacity: erasing ? 0 : 1,
          pointerEvents: erasing ? 'none' : undefined,
          transform: erasing ? 'translateY(-10px) scale(0.94)' : 'scale(1)',
          animation: erasing ? undefined : 'sundayStage3DIn 380ms cubic-bezier(0.16, 1, 0.3, 1) forwards',
          transition: 'opacity 420ms cubic-bezier(0.22, 1, 0.36, 1), transform 420ms cubic-bezier(0.22, 1, 0.36, 1)',
        }}
        onPointerDownCapture={() => onFocus?.(id)}
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
        className="absolute pointer-events-auto bg-transparent select-none overflow-visible"
      >
        <style>{`
          @keyframes sundayStage3DIn {
            from { opacity: 0; transform: scale(0.92) translateY(8px); }
            to { opacity: 1; transform: scale(1) translateY(0); }
          }
        `}</style>
        <div
          data-testid={`stage3d-handles-${id}`}
          style={{ opacity: hovered || isFullscreen ? 1 : 0 }}
          className="absolute top-2 right-2 z-20 flex items-center gap-1 px-1.5 py-1 rounded-full bg-card border border-border shadow-md transition-opacity duration-150"
        >
          {onPin && (
            <button
              type="button"
              data-testid={`stage3d-pin-${id}`}
              aria-label="Pin 3D figure"
              title="Pin to edge"
              onClick={() => onPin(id)}
              className="w-6 h-6 rounded-full hover:bg-secondary text-foreground text-[11px] flex items-center justify-center"
            >
              <Pin size={12} strokeWidth={1.5} />
            </button>
          )}
          {onToggleFullscreen && (
            <button
              type="button"
              data-testid={`stage3d-zoom-${id}`}
              aria-label={isFullscreen ? 'Exit fullscreen' : 'Fullscreen 3D figure'}
              title={isFullscreen ? 'Restore size' : 'Fullscreen'}
              onClick={() => onToggleFullscreen(id)}
              className="w-6 h-6 rounded-full hover:bg-white/15 text-white/90 text-[12px] flex items-center justify-center"
            >
              {isFullscreen ? '⤡' : '⤢'}
            </button>
          )}
          {onDownload && (
            <button
              type="button"
              data-testid={`stage3d-download-${id}`}
              aria-label="Download 3D PNG"
              title="Save PNG"
              onClick={() => {
                let dataUrl: string | undefined
                try {
                  dataUrl = rendererRef.current?.domElement.toDataURL('image/png')
                } catch {
                  dataUrl = undefined
                }
                onDownload(id, dataUrl)
              }}
              className="w-6 h-6 rounded-full hover:bg-white/15 text-white/90 text-[12px] flex items-center justify-center"
            >
              ↓
            </button>
          )}
          {onClose && (
            <button
              type="button"
              data-testid={`stage3d-close-${id}`}
              aria-label="Close 3D figure"
              title="Close"
              onClick={() => onClose(id)}
              className="w-6 h-6 rounded-full hover:bg-white/15 text-white/90 text-[13px] flex items-center justify-center"
            >
              ×
            </button>
          )}
        </div>
        {innerStage}
      </div>
    )
  }

  return (
    <ClickyWhiteboardCard
      id={id}
      x={x}
      y={y}
      width={width}
      height={height}
      zIndex={zIndex}
      isFullscreen={isFullscreen}
      erasing={erasing}
      app={app || 'sunday 3d'}
      headline={headline || title}
      onClose={onClose}
      onPin={onPin}
      onToggleFullscreen={onToggleFullscreen}
      onDownload={(cid) => {
        let dataUrl: string | undefined
        try {
          dataUrl = rendererRef.current?.domElement.toDataURL('image/png')
        } catch {
          dataUrl = undefined
        }
        onDownload?.(cid, dataUrl)
      }}
      onMoveOffset={onMoveOffset}
      onFocus={onFocus}
    >
      {innerStage}
    </ClickyWhiteboardCard>
  )
}
