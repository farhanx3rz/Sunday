/**
 * HoloCoreScene — imperative three.js renderer for Sunday's intelligence core.
 *
 * Layers (inside → out):
 *   nucleus        hot core billboard, fast nested energy rings, orbiting motes
 *   inner machine  gimbal rings, toothed ring, icosahedral cage, radial spokes
 *   circuit shells nested PCB shells: orthogonal traces, buses, chips, pads
 *   outer shell    broken orbital arcs with technical ticks, floating nodes
 *   fragments      translucent holographic plates and protruding fins
 *   atmosphere     haze, drifting dust, defocused motes, light streaks
 *   platform       procedural projection disc and rising light column
 *
 * The component never invents activity: visual intensity, pulse traffic and
 * colour grading are driven purely by the CoreState handed in by the app.
 */
import * as THREE from 'three'
import * as S from './shaders'
import * as G from './geometry'
import {
  HoloCoreController,
  IDLE_TARGETS,
  breathAt,
  type CoreAvailability,
  type HoloActivityEvent,
  type HoloOperationalState,
  type IntelligenceMode,
} from './HoloCoreController'

export type HoloState = HoloOperationalState
export type { CoreAvailability, HoloActivityEvent, IntelligenceMode }

export interface HoloOptions {
  variant: 'hero' | 'ambient' | 'compact'
  anchorCount: number
  reducedMotion: boolean
  onContextLost?: () => void
}

/** Fixed sectors on the core that represent real Sunday subsystems. */
const ANCHOR_DIRS: G.V3[] = [
  [0.5, 0.52, 0.69],
  [-0.62, 0.36, 0.7],
  [0.84, -0.12, 0.53],
  [-0.78, -0.28, 0.56],
  [0.22, -0.66, 0.72],
  [-0.16, 0.82, 0.55],
  [0.0, 0.1, 1.0],
  [0.6, 0.1, -0.8],
]

const DEFAULT_YAW = 0.28
const DEFAULT_PITCH = 0.1
const CORE_Y = 0.1
const PLATFORM_Y = -1.36

interface RingSpec {
  r: number
  n: G.V3
  spin: number
  arcs: Array<[number, number]>
  tube: number
  I: number
  tone: number
  layer?: 'nucleus' | 'inner' | 'shell' | 'outer'
  tail?: number
  flow?: number
  soft?: number
  backDim?: number
  ticks?: { count: number; len: number; major: number; b: number; from?: number; span?: number }
  endNodes?: boolean
}

class ArcCurve extends THREE.Curve<THREE.Vector3> {
  constructor(private r: number, private a0: number, private span: number) {
    super()
  }
  getPoint(t: number, target = new THREE.Vector3()) {
    const a = this.a0 + this.span * t
    return target.set(Math.cos(a) * this.r, Math.sin(a) * this.r, 0)
  }
}

type Uniform<T = unknown> = { value: T }

export class HoloCoreScene {
  private renderer: THREE.WebGLRenderer
  private scene = new THREE.Scene()
  private camera = new THREE.PerspectiveCamera(30, 1, 0.1, 60)
  private world = new THREE.Group()
  private core = new THREE.Group()
  private anchorsObj: THREE.Points | null = null
  private anchorLocal: THREE.Vector3[] = []

  private U = {
    uTime: { value: 0 } as Uniform<number>,
    uFlow: { value: 0 } as Uniform<number>,
    uEnergy: { value: 1 } as Uniform<number>,
    uWarmth: { value: 1 } as Uniform<number>,
    uDanger: { value: 0 } as Uniform<number>,
    uTheme: { value: 0 } as Uniform<number>,
    uAutoMix: { value: 0 } as Uniform<number>,
    uAbliterated: { value: 0 } as Uniform<number>,
    uScanY: { value: 10 } as Uniform<number>,
    uScanAmt: { value: 0 } as Uniform<number>,
    uWaveR: { value: 0 } as Uniform<number>,
    uWaveAmt: { value: 0 } as Uniform<number>,
    uPx: { value: 1 } as Uniform<number>,
    uWake: { value: 0 } as Uniform<number>,
    uBreath: { value: 0 } as Uniform<number>,
    uHeartbeat: { value: 0 } as Uniform<number>,
    uCircR: { value: 0 } as Uniform<number>,
    uCircAmt: { value: 0 } as Uniform<number>,
    uAwareness: { value: 0 } as Uniform<number>,
    uFocus: { value: 0 } as Uniform<number>,
    uSearchAmt: { value: 0 } as Uniform<number>,
    uSearchAng: { value: 0.6 } as Uniform<number>,
    uVoice: { value: 0 } as Uniform<number>,
    uRelease: { value: 0 } as Uniform<number>,
    uGaze: { value: new THREE.Vector3(0, 100, 0) } as Uniform<THREE.Vector3>,
    uGazeAmt: { value: 0 } as Uniform<number>,
    uSparkClock: { value: 0 } as Uniform<number>,
    uSpark: { value: 0.3 } as Uniform<number>,
  }
  private uCore: Uniform<number> = { value: IDLE_TARGETS.core }
  private uActive: Uniform<number> = { value: IDLE_TARGETS.outerPulses }
  private uOuterPulses: Uniform<number> = { value: IDLE_TARGETS.outerPulses }
  private uInnerPulses: Uniform<number> = { value: IDLE_TARGETS.innerPulses }
  private uSpokePulses: Uniform<number> = { value: IDLE_TARGETS.spokePulses }
  private uRingPulses: Uniform<number> = { value: IDLE_TARGETS.ringPulses }
  private uSpokeFlow: Uniform<number> = { value: 0 }
  private uHi: Uniform<number> = { value: -1 }
  private manualHi = -1

  private spinners: Array<{
    obj: THREE.Object3D
    pivot?: THREE.Object3D
    baseQ?: THREE.Quaternion
    wobbleAxis?: THREE.Vector3
    axis: 'x' | 'y' | 'z'
    speed: number
    layer: 'nucleus' | 'inner' | 'shell' | 'outer'
    seed: number
  }> = []
  private breathGroups: Array<{
    obj: THREE.Object3D
    lag: number
    amp: number
    focusScale: number
    springScale: number
  }> = []
  private materials: THREE.Material[] = []
  private geometries: THREE.BufferGeometry[] = []
  private platformMat: THREE.ShaderMaterial | null = null
  private beamMats: Array<{ mat: THREE.ShaderMaterial; base: number }> = []

  // post
  private rtScene!: THREE.WebGLRenderTarget
  private rtDown: THREE.WebGLRenderTarget[] = []
  private rtTmp: THREE.WebGLRenderTarget[] = []
  private fsScene = new THREE.Scene()
  private fsCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1)
  private fsQuad: THREE.Mesh
  private downMat: THREE.ShaderMaterial
  private blurMat: THREE.ShaderMaterial
  private compMat: THREE.ShaderMaterial

  // state
  private controller = new HoloCoreController()
  private paused = false
  private reduced: boolean
  private scanPhase = 0.6
  private raf = 0
  private last = 0
  private running = false
  private width = 1
  private height = 1
  private centerX = 0.5

  // camera
  private yaw = DEFAULT_YAW
  private pitch = DEFAULT_PITCH
  private yawVel = 0
  private pitchVel = 0
  private targetYaw = DEFAULT_YAW
  private targetPitch = DEFAULT_PITCH
  private transition = false
  private dragging = false
  private lastInteract = -1e9
  private px = 0
  private py = 0
  private tpx = 0
  private tpy = 0
  private zoomProp = 1
  private zoomUser = 1
  private zoomCur = 1
  private distBase = 6.4
  private dirty = true

  private tmpV = new THREE.Vector3()
  private tmpC = new THREE.Vector3()
  private tmpQ = new THREE.Quaternion()
  private spinSeedCounter = 0
  // cursor gaze
  private pointerInside = false
  private gazeRay = new THREE.Raycaster()
  private gazeNdc = new THREE.Vector2()
  private gazeSphere = new THREE.Sphere(new THREE.Vector3(), 1)
  private gazeHit = new THREE.Vector3()
  private gazeTarget = new THREE.Vector3(0, 100, 0)
  private gazeWant = 0
  anchorScreen: Array<{ x: number; y: number; front: boolean }> = []

  constructor(private canvas: HTMLCanvasElement, private opts: HoloOptions) {
    this.reduced = opts.reducedMotion
    this.renderer = new THREE.WebGLRenderer({
      canvas,
      alpha: true,
      antialias: false,
      premultipliedAlpha: true,
      powerPreference: 'high-performance',
    })
    this.renderer.autoClear = false
    this.renderer.setClearColor(0x000000, 0)
    canvas.addEventListener('webglcontextlost', this.onLost, false)

    this.scene.add(this.world)
    this.world.add(this.core)
    this.core.position.y = CORE_Y

    const fsGeo = new THREE.PlaneGeometry(2, 2)
    this.geometries.push(fsGeo)
    this.downMat = this.fsMat(S.DOWN_FRAG, { tSrc: { value: null }, uTexel: { value: new THREE.Vector2() }, uThreshold: { value: 0 } })
    this.blurMat = this.fsMat(S.BLUR_FRAG, { tSrc: { value: null }, uDir: { value: new THREE.Vector2() } })
    this.compMat = this.fsMat(S.COMPOSITE_FRAG, {
      tScene: { value: null },
      tB1: { value: null },
      tB2: { value: null },
      tB3: { value: null },
      uBloom: { value: 0.72 },
      uExposure: { value: 0.92 },
    })
    this.fsQuad = new THREE.Mesh(fsGeo, this.compMat)
    this.fsQuad.frustumCulled = false
    this.fsScene.add(this.fsQuad)

    const isGL2 = this.renderer.capabilities.isWebGL2
    const hasFloat =
      (isGL2 && Boolean(this.renderer.extensions.get('EXT_color_buffer_float'))) ||
      (!isGL2 && Boolean(this.renderer.extensions.get('EXT_color_buffer_half_float')))
    const rtOpts = {
      type: hasFloat ? THREE.HalfFloatType : THREE.UnsignedByteType,
      depthBuffer: false,
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
    }
    this.rtScene = new THREE.WebGLRenderTarget(1, 1, { ...rtOpts, samples: 0 })
    for (let i = 0; i < 3; i++) {
      this.rtDown.push(new THREE.WebGLRenderTarget(1, 1, rtOpts))
      this.rtTmp.push(new THREE.WebGLRenderTarget(1, 1, rtOpts))
    }

    this.build()
  }

  // -------------------------------------------------------------------------
  // Construction
  // -------------------------------------------------------------------------
  private mat(vert: string, frag: string, extra: Record<string, Uniform> = {}) {
    const m = new THREE.ShaderMaterial({
      vertexShader: vert,
      fragmentShader: frag,
      uniforms: { ...this.U, ...extra },
      transparent: true,
      depthWrite: false,
      depthTest: false,
      blending: THREE.AdditiveBlending,
      side: THREE.DoubleSide,
    })
    this.materials.push(m)
    return m
  }

  private fsMat(frag: string, uniforms: Record<string, Uniform>) {
    const m = new THREE.ShaderMaterial({
      vertexShader: S.FS_VERT,
      fragmentShader: frag,
      uniforms,
      depthTest: false,
      depthWrite: false,
      blending: THREE.NoBlending,
    })
    this.materials.push(m)
    return m
  }

  private geo(attrs: Record<string, [number[] | Float32Array, number]>) {
    const g = new THREE.BufferGeometry()
    for (const [name, [arr, size]] of Object.entries(attrs)) {
      g.setAttribute(name, new THREE.BufferAttribute(arr instanceof Float32Array ? arr : new Float32Array(arr), size))
    }
    this.geometries.push(g)
    return g
  }

  private addLines(parent: THREE.Object3D, b: G.LineBuf, o: { I: number; limb?: number; limbPow?: number; backDim?: number; tone?: number }) {
    if (!b.pos.length) return null
    const g = this.geo({ position: [b.pos, 3], aBright: [b.bright, 1], aSeed: [b.seed, 1] })
    const m = this.mat(S.LINE_VERT, S.LINE_FRAG, {
      uIntensity: { value: o.I },
      uLimb: { value: o.limb ?? 1 },
      uLimbPow: { value: o.limbPow ?? 1.6 },
      uBackDim: { value: o.backDim ?? 0.32 },
      uTone: { value: o.tone ?? 0.3 },
    })
    const l = new THREE.LineSegments(g, m)
    l.frustumCulled = false
    parent.add(l)
    return l
  }

  private addNodes(parent: THREE.Object3D, b: G.NodeBuf, o: { I: number; limb?: number; tone?: number }) {
    if (!b.pos.length) return null
    const g = this.geo({ position: [b.pos, 3], aSize: [b.size, 1], aBright: [b.bright, 1], aSeed: [b.seed, 1] })
    const m = this.mat(S.NODE_VERT, S.POINT_FRAG, {
      uIntensity: { value: o.I },
      uLimb: { value: o.limb ?? 1 },
      uTone: { value: o.tone ?? 0.45 },
    })
    const p = new THREE.Points(g, m)
    p.frustumCulled = false
    parent.add(p)
    return p
  }

  private addPulses(
    parent: THREE.Object3D,
    b: G.PulseBuf,
    o: { I: number; size: number; active?: Uniform<number>; flow?: Uniform<number> },
    rand: () => number,
  ) {
    const n = b.params.length / 4
    if (!n) return null
    const idx = new Float32Array(n)
    for (let i = 0; i < n; i++) idx[i] = rand()
    const g = this.geo({ position: [b.p0, 3], aP0: [b.p0, 3], aAxis: [b.axis, 3], aParams: [b.params, 4], aIdx: [idx, 1] })
    const m = this.mat(S.PULSE_VERT, S.POINT_FRAG, {
      uIntensity: { value: o.I },
      uSize: { value: o.size },
      uActive: o.active ?? this.uActive,
      uDir: { value: 1 },
      ...(o.flow ? { uFlow: o.flow } : {}),
    })
    const p = new THREE.Points(g, m)
    p.frustumCulled = false
    parent.add(p)
    return p
  }

  private addBlocks(parent: THREE.Object3D, specs: G.BlockSpec[], I: number) {
    if (!specs.length) return
    const plane = new THREE.PlaneGeometry(1, 1)
    this.geometries.push(plane)
    const m = this.mat(S.BLOCK_VERT, S.BLOCK_FRAG, { uIntensity: { value: I } })
    const mesh = new THREE.InstancedMesh(plane, m, specs.length)
    const data = new Float32Array(specs.length * 4)
    const mx = new THREE.Matrix4()
    const vx = new THREE.Vector3()
    const vy = new THREE.Vector3()
    const vz = new THREE.Vector3()
    specs.forEach((s, i) => {
      mx.makeBasis(vx.fromArray(s.x), vy.fromArray(s.y), vz.fromArray(s.z))
      mx.setPosition(s.pos[0], s.pos[1], s.pos[2])
      mesh.setMatrixAt(i, mx)
      data.set(s.data, i * 4)
    })
    mesh.instanceMatrix.needsUpdate = true
    plane.setAttribute('aBlock', new THREE.InstancedBufferAttribute(data, 4))
    mesh.frustumCulled = false
    parent.add(mesh)
  }

  private addGlass(parent: THREE.Object3D, specs: G.GlassSpec[], I: number) {
    if (!specs.length) return
    const plane = new THREE.PlaneGeometry(1, 1)
    this.geometries.push(plane)
    const m = this.mat(S.GLASS_VERT, S.GLASS_FRAG, { uIntensity: { value: I } })
    const mesh = new THREE.InstancedMesh(plane, m, specs.length)
    const data = new Float32Array(specs.length * 4)
    const mx = new THREE.Matrix4()
    const vx = new THREE.Vector3()
    const vy = new THREE.Vector3()
    const vz = new THREE.Vector3()
    specs.forEach((s, i) => {
      vx.fromArray(s.x)
      vy.fromArray(s.y)
      vz.crossVectors(vx, vy).normalize()
      mx.makeBasis(vx, vy, vz)
      mx.setPosition(s.pos[0], s.pos[1], s.pos[2])
      mesh.setMatrixAt(i, mx)
      data.set(s.data, i * 4)
    })
    mesh.instanceMatrix.needsUpdate = true
    plane.setAttribute('aGlass', new THREE.InstancedBufferAttribute(data, 4))
    mesh.frustumCulled = false
    parent.add(mesh)
  }

  private pivot(parent: THREE.Object3D, n: G.V3, spin: number, layer: 'nucleus' | 'inner' | 'shell' | 'outer' = 'outer') {
    const p = new THREE.Group()
    const nVec = new THREE.Vector3(...n).normalize()
    p.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), nVec)
    const inner = new THREE.Group()
    p.add(inner)
    parent.add(p)
    if (spin) {
      this.spinSeedCounter += 1
      const seed = ((this.spinSeedCounter * 0.6180339887) % 1)
      const perp = new THREE.Vector3(-nVec.y, nVec.x, nVec.z * 0.35)
      if (perp.lengthSq() < 1e-4) perp.set(1, 0, 0)
      perp.normalize()
      this.spinners.push({
        obj: inner,
        pivot: p,
        baseQ: p.quaternion.clone(),
        wobbleAxis: perp,
        axis: 'z',
        speed: spin,
        layer,
        seed,
      })
    }
    return inner
  }

  private addRing(parent: THREE.Object3D, spec: RingSpec) {
    const holder = this.pivot(parent, spec.n, spec.spin, spec.layer ?? 'outer')
    const m = this.mat(S.ARC_VERT, S.ARC_FRAG, {
      uIntensity: { value: spec.I },
      uTone: { value: spec.tone },
      uTail: { value: spec.tail ?? 0 },
      uFlowAmt: { value: spec.flow ?? 0 },
      uFlowRate: { value: 1 },
      uBackDim: { value: spec.backDim ?? 0.4 },
      uSoft: { value: spec.soft ?? 0 },
    })
    const ends = G.newNodes()
    for (const [a0, span] of spec.arcs) {
      const segs = Math.max(24, Math.ceil(span * spec.r * 90))
      const tube = new THREE.TubeGeometry(new ArcCurve(spec.r, a0, span), segs, spec.tube, 5, false)
      this.geometries.push(tube)
      const mesh = new THREE.Mesh(tube, m)
      mesh.frustumCulled = false
      holder.add(mesh)
      if (spec.endNodes) {
        for (const a of [a0, a0 + span]) {
          ends.pos.push(Math.cos(a) * spec.r, Math.sin(a) * spec.r, 0)
          ends.size.push(3.2)
          ends.bright.push(1.1)
          ends.seed.push(Math.random())
        }
      }
    }
    if (spec.ticks) {
      const t = spec.ticks
      this.addLines(holder, G.buildTicks(spec.r + spec.tube * 2, t.count, t.len, t.major, t.b, t.from, t.span), { I: 1, limb: 0, tone: spec.tone - 0.05 })
    }
    if (ends.pos.length) this.addNodes(holder, ends, { I: 1, limb: 0, tone: 0.7 })
    return holder
  }

  private addBillboard(parent: THREE.Object3D, frag: string, scale: number, extra: Record<string, Uniform>) {
    const g = new THREE.PlaneGeometry(2, 2)
    this.geometries.push(g)
    const m = this.mat(S.BILLBOARD_VERT, frag, { uScale: { value: scale }, ...extra })
    const mesh = new THREE.Mesh(g, m)
    mesh.frustumCulled = false
    parent.add(mesh)
    return mesh
  }

  private build() {
    const rand = G.mulberry32(0x5d0a7)
    const density = G.makeDensityField(rand)
    const v = this.opts.variant
    const scale = v === 'hero' ? 1 : v === 'ambient' ? 0.72 : 0.5

    // --- circuit shells ------------------------------------------------------
    const outerShell = new THREE.Group()
    const innerShell = new THREE.Group()
    this.core.add(outerShell, innerShell)
    this.spinners.push({ obj: outerShell, axis: 'y', speed: 0.022, layer: 'shell', seed: 0.11 })
    this.spinners.push({ obj: innerShell, axis: 'y', speed: -0.04, layer: 'shell', seed: 0.37 })
    this.breathGroups.push({ obj: outerShell, lag: 0.72, amp: 0.015, focusScale: -0.018, springScale: 0.032 })
    this.breathGroups.push({ obj: innerShell, lag: 0.48, amp: 0.017, focusScale: -0.024, springScale: 0.038 })

    const outer = G.buildCircuits(rand, density, [
      { r: 0.84, traces: 300, blocks: 380, bright: 0.75 },
      { r: 0.94, traces: 420, blocks: 560, bright: 1 },
      { r: 1.0, traces: 110, blocks: 150, bright: 0.85 },
    ], scale)
    this.addLines(outerShell, outer.lines, { I: 0.82, limbPow: 1.5, backDim: 0.18, tone: 0.28 })
    this.addBlocks(outerShell, outer.blocks, 0.78)
    this.addNodes(outerShell, outer.pads, { I: 0.82 })
    this.addPulses(outerShell, outer.pulses, { I: 2.2, size: 4.0, active: this.uOuterPulses }, rand)
    this.addNodes(outerShell, G.buildShellNodes(rand, density, [0.84, 0.94, 1.0], Math.round(1500 * scale)), { I: 0.68 })
    const vias = G.buildInner(rand, density, [0.84, 0.94, 1.0], scale * 0.6)
    this.addLines(outerShell, vias.lines, { I: 0.55, limb: 0.6, tone: 0.32 })
    this.addNodes(outerShell, vias.nodes, { I: 0.55 })

    const inner = G.buildCircuits(rand, density, [
      { r: 0.58, traces: 130, blocks: 140, bright: 0.6 },
      { r: 0.71, traces: 220, blocks: 240, bright: 0.7 },
    ], scale)
    this.addLines(innerShell, inner.lines, { I: 0.55, limbPow: 1.3, backDim: 0.24, tone: 0.22 })
    this.addBlocks(innerShell, inner.blocks, 0.58)
    this.addNodes(innerShell, inner.pads, { I: 0.75 })
    this.addPulses(innerShell, inner.pulses, { I: 1.9, size: 3.6, active: this.uInnerPulses }, rand)

    // nested latitude/meridian cage at r 0.64
    const cage = G.newLines()
    const meridians = 10
    for (let i = 0; i < meridians; i++) {
      const a = (i / meridians) * Math.PI
      const axis: G.V3 = [Math.cos(a), 0, Math.sin(a)]
      const start: G.V3 = [0, 0.64, 0]
      const n = 120
      for (let j = 0; j < n; j++) {
        if (j % 9 > 6) continue
        const p0 = G.v3.rotate(start, axis, (j / n) * Math.PI * 2)
        const p1 = G.v3.rotate(start, axis, ((j + 1) / n) * Math.PI * 2)
        cage.pos.push(...p0, ...p1)
        cage.bright.push(0.16, 0.16)
        cage.seed.push(i / meridians, i / meridians)
      }
    }
    for (const lat of [-0.9, -0.5, -0.15, 0.25, 0.62, 0.95]) {
      const y = Math.sin(lat) * 0.64
      const rr = Math.cos(lat) * 0.64
      const n = 140
      for (let j = 0; j < n; j++) {
        if (j % 11 > 7) continue
        const a0 = (j / n) * Math.PI * 2
        const a1 = ((j + 1) / n) * Math.PI * 2
        cage.pos.push(Math.cos(a0) * rr, y, Math.sin(a0) * rr, Math.cos(a1) * rr, y, Math.sin(a1) * rr)
        cage.bright.push(0.2, 0.2)
        cage.seed.push(0.5, 0.5)
      }
    }
    const cageHolder = new THREE.Group()
    this.core.add(cageHolder)
    this.spinners.push({ obj: cageHolder, axis: 'y', speed: 0.06, layer: 'inner', seed: 0.53 })
    this.breathGroups.push({ obj: cageHolder, lag: 0.36, amp: 0.016, focusScale: -0.02, springScale: 0.034 })
    this.addLines(cageHolder, cage, { I: 0.8, limbPow: 1.2, backDim: 0.5, tone: 0.3 })

    // --- inner machine -------------------------------------------------------
    const machine = new THREE.Group()
    this.core.add(machine)
    this.spinners.push({ obj: machine, axis: 'y', speed: 0.05, layer: 'inner', seed: 0.69 })
    this.breathGroups.push({ obj: machine, lag: 0.28, amp: 0.018, focusScale: -0.022, springScale: 0.04 })
    const spokesOnly = G.buildInner(rand, density, [0.58, 0.71], scale)
    this.addLines(machine, spokesOnly.lines, { I: 0.75, limb: 0.4, tone: 0.32 })
    this.addNodes(machine, spokesOnly.nodes, { I: 0.75, limb: 0.5 })
    this.addPulses(machine, spokesOnly.pulses, { I: 2.0, size: 3.6, active: this.uSpokePulses, flow: this.uSpokeFlow }, rand)

    const icoEdges = new THREE.EdgesGeometry(new THREE.IcosahedronGeometry(0.36, 1))
    const icoPos = icoEdges.getAttribute('position').array as Float32Array
    const icoN = icoPos.length / 3
    const icoB: number[] = []
    const icoS: number[] = []
    for (let i = 0; i < icoN; i++) {
      icoB.push(0.22)
      icoS.push((i >> 1) / icoN)
    }
    icoEdges.dispose()
    const icoHolder = new THREE.Group()
    this.core.add(icoHolder)
    this.spinners.push({ obj: icoHolder, axis: 'x', speed: 0.07, layer: 'inner', seed: 0.84 })
    this.breathGroups.push({ obj: icoHolder, lag: 0.18, amp: 0.02, focusScale: -0.015, springScale: 0.044 })
    this.addLines(icoHolder, { pos: Array.from(icoPos), bright: icoB, seed: icoS }, { I: 0.9, limbPow: 1.0, backDim: 0.5, tone: 0.35 })

    const gimbals: RingSpec[] = [
      { r: 0.26, n: [0.3, 0.9, 0.2], spin: 0.35, arcs: [[0, Math.PI * 2]], tube: 0.0032, I: 0.85, tone: 0.58, layer: 'inner' },
      { r: 0.33, n: [-0.7, 0.2, 0.68], spin: -0.22, arcs: [[0.3, 2.4], [3.2, 2.5]], tube: 0.003, I: 0.75, tone: 0.55, layer: 'inner' },
      { r: 0.41, n: [0.5, -0.4, 0.77], spin: 0.15, arcs: [[0, 1.7], [2.1, 1.6], [4.1, 1.7]], tube: 0.0026, I: 0.65, tone: 0.5, layer: 'inner', ticks: { count: 90, len: 0.012, major: 9, b: 0.45 } },
    ]
    gimbals.forEach((g) => this.addRing(this.core, g))
    const gearHolder = this.pivot(this.core, [0.1, 0.98, -0.15], -0.08, 'inner')
    this.addLines(gearHolder, G.buildGear(0.5, 110, 0.02, 0.32), { I: 1, limb: 0.5, tone: 0.32 })

    // --- nucleus -------------------------------------------------------------
    const nucleus = new THREE.Group()
    this.core.add(nucleus)
    this.breathGroups.push({ obj: nucleus, lag: 0.0, amp: 0.032, focusScale: 0.025, springScale: 0.055 })
    const nucRings: RingSpec[] = [
      { r: 0.065, n: [0.2, 0.3, 0.93], spin: 1.2, arcs: [[0, Math.PI * 2]], tube: 0.0044, I: 2.1, tone: 0.82, backDim: 0.75, layer: 'nucleus' },
      { r: 0.095, n: [0.7, 0.1, 0.7], spin: -0.9, arcs: [[0, 4.4]], tube: 0.0038, I: 1.85, tone: 0.76, backDim: 0.72, layer: 'nucleus' },
      { r: 0.128, n: [-0.3, 0.8, 0.5], spin: 0.7, arcs: [[0, 1.4], [2.1, 1.4], [4.2, 1.4]], tube: 0.0032, I: 1.55, tone: 0.7, backDim: 0.65, layer: 'nucleus' },
      { r: 0.165, n: [0.05, 0.1, 1], spin: -0.5, arcs: [[0, Math.PI * 2]], tube: 0.0026, I: 1.2, tone: 0.64, backDim: 0.55, layer: 'nucleus' },
      { r: 0.21, n: [-0.5, -0.2, 0.84], spin: 0.3, arcs: [[0.9, 3.8]], tube: 0.0022, I: 0.95, tone: 0.58, backDim: 0.5, layer: 'nucleus' },
    ]
    nucRings.forEach((g) => this.addRing(nucleus, g))
    this.addBillboard(nucleus, S.NUCLEUS_FRAG, 0.85, { uCore: this.uCore })
    // orbiting motes around the nucleus
    const motes = G.newPulses()
    for (let i = 0; i < Math.round(260 * scale); i++) {
      const axis = G.randomUnit(rand)
      const perp = G.v3.norm(G.v3.cross(axis, G.randomUnit(rand)))
      const r = 0.06 + Math.pow(rand(), 1.4) * 0.24
      motes.p0.push(...G.v3.scale(perp, r))
      motes.axis.push(...axis)
      motes.params.push(Math.PI * 2 * (rand() < 0.5 ? 1 : -1), 0, 0.08 + rand() * 0.25, rand())
    }
    this.addPulses(nucleus, motes, { I: 1.1, size: 2.4, active: this.uInnerPulses }, rand)

    // --- diagonal plasma ribbon ----------------------------------------------
    const ribbonN: G.V3 = [-0.46, 0.8, 0.4]
    this.addRing(this.core, { r: 0.62, n: ribbonN, spin: 0.14, arcs: [[0, 4.4]], tube: 0.0085, I: 2.1, tone: 0.6, tail: 1, flow: 0.7, backDim: 0.5, layer: 'inner' })
    this.addRing(this.core, { r: 0.62, n: ribbonN, spin: 0.14, arcs: [[0, 4.4]], tube: 0.032, I: 0.22, tone: 0.5, tail: 1, soft: 1, backDim: 0.5, layer: 'inner' })
    this.addRing(this.core, { r: 0.665, n: ribbonN, spin: 0.14, arcs: [[0.6, 2.9]], tube: 0.0026, I: 0.9, tone: 0.55, tail: 1, flow: 0.4, backDim: 0.5, layer: 'inner' })

    // --- outer orbital shell -------------------------------------------------
    const outerRings: RingSpec[] = [
      { r: 1.1, n: [0.04, 0.08, 1], spin: 0.03, arcs: [[0.15, 2.1], [2.5, 1.35], [4.1, 1.75]], tube: 0.0042, I: 0.95, tone: 0.55, ticks: { count: 120, len: 0.012, major: 10, b: 0.5, from: 0.15, span: 2.1 } },
      { r: 1.23, n: [-0.07, 0.03, 1], spin: -0.018, arcs: [[0.9, 1.8], [3.3, 2.3]], tube: 0.0026, I: 0.6, tone: 0.48 },
      { r: 1.37, n: [0.1, -0.06, 1], spin: 0.012, arcs: [[5.1, 1.25], [0.55, 0.85], [2.15, 0.55]], tube: 0.002, I: 0.45, tone: 0.45, endNodes: true },
      { r: 1.15, n: [0.02, 1, 0.12], spin: 0.05, arcs: [[0, 1.5], [2.2, 2.1], [4.6, 1.1]], tube: 0.0028, I: 0.5, tone: 0.5, ticks: { count: 180, len: 0.01, major: 15, b: 0.32 } },
      { r: 1.04, n: [0.62, 0.72, 0.25], spin: -0.04, arcs: [[0.4, 3.0]], tube: 0.0024, I: 0.5, tone: 0.5 },
      { r: 1.3, n: [-0.48, 0.32, 0.82], spin: 0.025, arcs: [[3.8, 1.7], [0.2, 0.5]], tube: 0.0019, I: 0.4, tone: 0.45 },
    ]
    outerRings.forEach((g) => this.addRing(this.core, g))
    const ringPulses = G.newPulses()
    for (const spec of outerRings.slice(0, 4)) {
      const nrm = new THREE.Vector3(...spec.n).normalize()
      const q = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), nrm)
      for (const [a0, span] of spec.arcs) {
        if (rand() < 0.4) continue
        const p = new THREE.Vector3(Math.cos(a0) * spec.r, Math.sin(a0) * spec.r, 0).applyQuaternion(q)
        ringPulses.p0.push(p.x, p.y, p.z)
        ringPulses.axis.push(nrm.x, nrm.y, nrm.z)
        ringPulses.params.push(span, 0, 0.06 + rand() * 0.06, rand())
      }
    }
    // ring pulses ride in core space (rings rotate slowly so drift is subtle)
    this.addPulses(this.core, ringPulses, { I: 1.6, size: 3.4, active: this.uRingPulses }, rand)

    const outerNodesHolder = new THREE.Group()
    this.core.add(outerNodesHolder)
    this.spinners.push({ obj: outerNodesHolder, axis: 'z', speed: 0.01, layer: 'outer', seed: 0.92 })
    this.breathGroups.push({ obj: outerNodesHolder, lag: 0.95, amp: 0.014, focusScale: -0.012, springScale: 0.026 })
    this.addNodes(outerNodesHolder, G.buildOuterNodes(rand, Math.round(180 * scale)), { I: 0.8, limb: 0 })

    // --- fragments & streaks -------------------------------------------------
    this.addGlass(outerShell, G.buildGlass(rand, density, scale), 0.75)
    const streaks = G.buildStreaks(rand, Math.round(90 * scale))
    this.addLines(outerShell, streaks.lines, { I: 0.9, limb: 0, tone: 0.42 })
    this.addNodes(outerShell, streaks.nodes, { I: 1.0, limb: 0, tone: 0.6 })

    // --- synaptic activity (sparks + signal arcs) ----------------------------
    // Separate PRNG so the established layout above stays byte-identical.
    this.buildSynapses(G.mulberry32(0x5a9e5), outerShell, innerShell, scale)

    // --- atmosphere ----------------------------------------------------------
    this.addBillboard(this.core, S.HAZE_FRAG, 2.5, { uAmount: { value: 0.1 } })
    const box: G.V3 = [4.6, 2.6, 3.4]
    const dust = G.buildDust(rand, Math.round(1300 * (v === 'hero' ? 1 : 0.6)), box)
    const dg = this.geo({ position: [dust.pos, 3], aSeed: [dust.seed, 1], aSize: [dust.size, 1] })
    const dm = this.mat(S.DUST_VERT, S.DUST_FRAG, { uIntensity: { value: 0.75 }, uBox: { value: new THREE.Vector3(...box) } })
    const dustPts = new THREE.Points(dg, dm)
    dustPts.frustumCulled = false
    this.world.add(dustPts)

    // --- platform ------------------------------------------------------------
    const platform = new THREE.Group()
    platform.position.y = PLATFORM_Y
    this.world.add(platform)
    const disc = new THREE.PlaneGeometry(4, 4, 1, 1)
    this.geometries.push(disc)
    this.platformMat = this.mat(S.PLATFORM_VERT, S.PLATFORM_FRAG, { uIntensity: { value: 1 } })
    const discMesh = new THREE.Mesh(disc, this.platformMat)
    discMesh.rotation.x = -Math.PI / 2
    discMesh.frustumCulled = false
    platform.add(discMesh)
    const beamH = 0.95
    for (const [rt, rb, I] of [[0.15, 0.19, 0.34], [0.045, 0.065, 0.68]] as const) {
      const cyl = new THREE.CylinderGeometry(rt, rb, beamH, 48, 1, true)
      this.geometries.push(cyl)
      const bm = this.mat(S.BEAM_VERT, S.BEAM_FRAG, { uIntensity: { value: I } })
      this.beamMats.push({ mat: bm, base: I })
      const beam = new THREE.Mesh(cyl, bm)
      beam.position.y = beamH / 2
      beam.frustumCulled = false
      platform.add(beam)
    }

    // --- anchors -------------------------------------------------------------
    const count = Math.min(this.opts.anchorCount, ANCHOR_DIRS.length)
    if (count > 0) {
      const pos: number[] = []
      const idx: number[] = []
      for (let i = 0; i < count; i++) {
        const d = new THREE.Vector3(...ANCHOR_DIRS[i]).normalize().multiplyScalar(0.97)
        this.anchorLocal.push(d)
        pos.push(d.x, d.y, d.z)
        idx.push(i)
      }
      const ag = this.geo({ position: [pos, 3], aIdx: [idx, 1] })
      const am = this.mat(S.ANCHOR_VERT, S.ANCHOR_FRAG, { uHi: this.uHi, uIntensity: { value: 1.1 } })
      this.anchorsObj = new THREE.Points(ag, am)
      this.anchorsObj.frustumCulled = false
      this.core.add(this.anchorsObj)
      this.anchorScreen = this.anchorLocal.map(() => ({ x: -1e4, y: -1e4, front: false }))
    }
  }

  private buildSynapses(rand: () => number, outerShell: THREE.Object3D, innerShell: THREE.Object3D, scale: number) {
    const radii = [0.58, 0.71, 0.84, 0.94, 1.0]
    const split = (r: number) => (r >= 0.8 ? 0 : 1)

    // Sparks: wandering firing sites on every shell.
    const sp = [
      { pos: [] as number[], seed: [] as number[], rate: [] as number[] },
      { pos: [] as number[], seed: [] as number[], rate: [] as number[] },
    ]
    const sparkCount = Math.round(380 * scale)
    for (let i = 0; i < sparkCount; i++) {
      const r = radii[Math.floor(rand() * radii.length)]
      const b = sp[split(r)]
      b.pos.push(...G.v3.scale(G.randomUnit(rand), r))
      b.seed.push(rand())
      b.rate.push(rand())
    }
    sp.forEach((b, k) => {
      if (!b.pos.length) return
      const g = this.geo({ position: [b.pos, 3], aSeed: [b.seed, 1], aRate: [b.rate, 1] })
      const m = this.mat(S.SPARK_VERT, S.SPARK_FRAG, { uIntensity: { value: k === 0 ? 1.7 : 1.35 } })
      const pts = new THREE.Points(g, m)
      pts.frustumCulled = false
      ;(k === 0 ? outerShell : innerShell).add(pts)
    })

    // Signal arcs: jagged great-circle discharges between circuit districts.
    const ar = [
      { pos: [] as number[], t: [] as number[], seed: [] as number[], rate: [] as number[] },
      { pos: [] as number[], t: [] as number[], seed: [] as number[], rate: [] as number[] },
    ]
    const arcCount = Math.round(130 * scale)
    const SEG = 18
    for (let i = 0; i < arcCount; i++) {
      const r = radii[Math.floor(rand() * radii.length)]
      const b = ar[split(r)]
      const u = G.randomUnit(rand)
      const axis = G.v3.norm(G.v3.cross(u, G.randomUnit(rand)))
      const span = 0.2 + rand() * 0.55
      const seed = rand()
      const rate = rand()
      const jag = 0.012 + rand() * 0.02
      const pts: G.V3[] = []
      for (let k = 0; k <= SEG; k++) {
        const t = k / SEG
        const d = G.v3.rotate(u, axis, span * t)
        const edge = k === 0 || k === SEG ? 0 : 1
        const side = G.v3.norm(G.v3.cross(d, axis))
        const off = (rand() - 0.5) * 2 * jag * edge
        const lift = 1 + (rand() - 0.5) * 0.02 * edge
        pts.push(G.v3.add(G.v3.scale(d, r * lift), G.v3.scale(side, off)))
      }
      for (let k = 0; k < SEG; k++) {
        b.pos.push(...pts[k], ...pts[k + 1])
        b.t.push(k / SEG, (k + 1) / SEG)
        b.seed.push(seed, seed)
        b.rate.push(rate, rate)
      }
    }
    ar.forEach((b, k) => {
      if (!b.pos.length) return
      const g = this.geo({ position: [b.pos, 3], aT: [b.t, 1], aSeed: [b.seed, 1], aRate: [b.rate, 1] })
      const m = this.mat(S.SYNAPSE_VERT, S.LINE_FRAG, { uIntensity: { value: k === 0 ? 2.4 : 1.9 } })
      const l = new THREE.LineSegments(g, m)
      l.frustumCulled = false
      ;(k === 0 ? outerShell : innerShell).add(l)
    })
  }

  // -------------------------------------------------------------------------
  // Public API
  // -------------------------------------------------------------------------
  setState(s: HoloState) {
    this.controller.setBaseState(s)
    this.dirty = true
  }

  setIntelligenceMode(mode: IntelligenceMode) {
    this.controller.setIntelligenceMode(mode)
    this.dirty = true
  }

  setAvailability(avail: CoreAvailability) {
    this.controller.setAvailability(avail)
    this.dirty = true
  }

  setAbliterated(abliterated: boolean) {
    this.controller.setAbliterated(abliterated)
    this.dirty = true
  }

  dispatchEvent(ev: HoloActivityEvent) {
    this.controller.dispatch(ev)
    this.dirty = true
  }

  setPaused(p: boolean) {
    this.paused = p
    this.dirty = true
  }

  setHighlight(i: number) {
    if (i >= 0 && i !== this.manualHi) {
      this.controller.notice(0.55)
    }
    this.manualHi = i
    this.uHi.value = i >= 0 ? i : this.controller.activeSector
    this.dirty = true
  }

  setZoom(z: number) {
    this.zoomProp = z
  }

  setCenterX(c: number) {
    this.centerX = c
    this.applyCamera()
  }

  pointer(nx: number, ny: number) {
    this.tpx = nx
    this.tpy = ny
    this.pointerInside = nx !== 0 || ny !== 0
    const dist = Math.hypot(nx, ny)
    if (dist < 0.92 && (nx !== 0 || ny !== 0)) {
      this.controller.notice(Math.max(0.28, (1 - dist * 0.65) * 0.62))
    }
  }

  dragStart() {
    this.dragging = true
    this.transition = false
    this.yawVel = 0
    this.pitchVel = 0
    this.lastInteract = performance.now()
  }

  drag(dx: number, dy: number, dtMs: number) {
    const dyaw = dx * 0.0065
    const dpitch = dy * 0.0045
    this.yaw += dyaw
    this.pitch = Math.max(-0.35, Math.min(0.62, this.pitch + dpitch))
    const dt = Math.max(8, dtMs) / 1000
    this.yawVel = this.yawVel * 0.4 + (dyaw / dt) * 0.6
    this.pitchVel = this.pitchVel * 0.4 + (dpitch / dt) * 0.6
    this.lastInteract = performance.now()
    this.dirty = true
  }

  dragEnd() {
    this.dragging = false
    this.lastInteract = performance.now()
  }

  zoomBy(factor: number) {
    this.zoomUser = Math.max(0.8, Math.min(1.7, this.zoomUser * factor))
    this.lastInteract = performance.now()
  }

  reset() {
    this.zoomUser = 1
    this.targetYaw = this.nearestYaw(DEFAULT_YAW)
    this.targetPitch = DEFAULT_PITCH
    this.transition = true
    this.yawVel = 0
    this.pitchVel = 0
    this.lastInteract = performance.now()
  }

  /** Smoothly turn the core so the given subsystem sector faces the viewer. */
  focusAnchor(i: number) {
    const d = this.anchorLocal[i]
    if (!d) return
    this.targetYaw = this.nearestYaw(Math.atan2(-d.x, d.z))
    this.targetPitch = Math.max(-0.3, Math.min(0.5, Math.asin(d.y / d.length()) * 0.85))
    this.transition = true
    this.yawVel = 0
    this.pitchVel = 0
    this.lastInteract = performance.now()
  }

  pickAnchor(x: number, y: number): number {
    let best = -1
    let bd = 22
    this.anchorScreen.forEach((a, i) => {
      if (!a.front) return
      const d = Math.hypot(a.x - x, a.y - y)
      if (d < bd) {
        bd = d
        best = i
      }
    })
    return best
  }

  resize(w: number, h: number) {
    this.width = Math.max(1, Math.floor(w))
    this.height = Math.max(1, Math.floor(h))
    const pr = Math.min(window.devicePixelRatio || 1, 1.75)
    this.renderer.setPixelRatio(pr)
    this.renderer.setSize(this.width, this.height, false)
    this.U.uPx.value = pr
    const bw = Math.floor(this.width * pr)
    const bh = Math.floor(this.height * pr)
    this.rtScene.setSize(bw, bh)
    let dw = bw
    let dh = bh
    for (let i = 0; i < 3; i++) {
      dw = Math.max(1, Math.floor(dw / 2))
      dh = Math.max(1, Math.floor(dh / 2))
      this.rtDown[i].setSize(dw, dh)
      this.rtTmp[i].setSize(dw, dh)
    }
    const aspect = this.width / this.height
    const tanHalf = Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2))
    const needH = 3.45
    const needW = 3.25
    this.distBase = Math.max(needH / (2 * tanHalf), needW / (2 * tanHalf * aspect))
    this.applyCamera()
    this.dirty = true
    if (!this.running) this.renderFrame()
  }

  start() {
    if (this.running) return
    this.running = true
    this.last = performance.now()
    this.raf = requestAnimationFrame(this.frame)
  }

  stop() {
    this.running = false
    cancelAnimationFrame(this.raf)
  }

  dispose() {
    this.stop()
    this.canvas.removeEventListener('webglcontextlost', this.onLost, false)
    for (const g of this.geometries) g.dispose()
    for (const m of this.materials) m.dispose()
    this.rtScene.dispose()
    for (const rt of [...this.rtDown, ...this.rtTmp]) rt.dispose()
    this.renderer.dispose()
  }

  // -------------------------------------------------------------------------
  // Frame
  // -------------------------------------------------------------------------
  private onLost = (e: Event) => {
    e.preventDefault()
    this.stop()
    this.opts.onContextLost?.()
  }

  private nearestYaw(a: number) {
    const TAU = Math.PI * 2
    return a + Math.round((this.yaw - a) / TAU) * TAU
  }

  private applyCamera() {
    const dist = this.distBase / this.zoomCur
    this.camera.aspect = this.width / this.height
    this.camera.position.set(this.px * 0.12, -0.12 + this.py * -0.08, dist)
    this.camera.lookAt(0, -0.12, 0)
    const shift = (this.centerX - 0.5) * this.width
    this.camera.setViewOffset(this.width, this.height, -shift, 0, this.width, this.height)
    this.camera.updateProjectionMatrix()
  }

  private frame = (now: number) => {
    if (!this.running) return
    this.raf = requestAnimationFrame(this.frame)
    const dt = Math.min(0.05, Math.max(0, (now - this.last) / 1000))
    this.last = now
    const moving = this.update(dt, now)
    if (this.paused && !moving && !this.dirty) return
    this.renderFrame()
    this.dirty = false
  }

  /** Advances simulation; returns true while the camera is still settling. */
  private update(dt: number, now: number) {
    const c = this.controller.step(dt, now / 1000, this.paused, this.reduced)
    const L = this.controller.life

    const motion = this.paused ? 0 : this.reduced ? 0.25 : 1
    const tdt = dt * motion
    this.U.uTime.value += tdt
    const circFlowBoost = 1 + L.surge * 0.28 + L.voice * 0.14
    this.U.uFlow.value += tdt * c.flowSpeed * circFlowBoost
    this.uSpokeFlow.value += tdt * c.flowSpeed * c.spokeDir * circFlowBoost
    this.U.uEnergy.value = c.energy
    this.U.uWarmth.value = c.warmth
    this.U.uDanger.value = c.danger
    this.U.uTheme.value = this.controller.theme
    this.U.uAutoMix.value = this.controller.autoMix
    this.U.uAbliterated.value = this.controller.abliterated
    this.U.uWaveR.value = this.controller.waveRadius
    this.U.uWaveAmt.value = this.controller.waveIntensity
    this.U.uWake.value = L.wake
    this.U.uBreath.value = L.breath * L.breathDepth
    this.U.uHeartbeat.value = L.heartbeat
    // Circulatory pulse travels from the nucleus (r=0.05) out to the outer shell (r=1.36) on every heartbeat
    const circProgress = Math.min(1, L.beatAge / 1.05)
    const circEase = 1 - Math.pow(1 - circProgress, 2.4)
    this.U.uCircR.value = 0.05 + circEase * 1.32
    this.U.uCircAmt.value = L.surge * (1 - circProgress * 0.65) * (this.reduced ? 0.45 : 0.72)
    this.U.uAwareness.value = L.awareness
    this.U.uFocus.value = L.focus
    this.U.uSearchAmt.value = L.search
    this.U.uSearchAng.value = L.searchAngle
    this.U.uVoice.value = L.voice
    this.U.uRelease.value = L.release

    this.uCore.value = c.core * (1 + L.heartbeat * 0.14 + L.awareness * 0.06)
    this.uActive.value = c.outerPulses
    this.uOuterPulses.value = Math.min(1, c.outerPulses + L.surge * 0.12 + L.release * 0.18)
    this.uInnerPulses.value = Math.min(1, c.innerPulses + L.surge * 0.16 + L.focus * 0.12)
    this.uSpokePulses.value = Math.min(1, c.spokePulses + L.surge * 0.18 + L.voice * 0.12)
    this.uRingPulses.value = Math.min(1, c.ringPulses + L.surge * 0.10 + L.release * 0.15)
    if (this.platformMat) {
      ;(this.platformMat.uniforms.uIntensity as Uniform<number>).value = c.platform * (1 + L.heartbeat * 0.08)
    }
    for (const bm of this.beamMats) {
      ;(bm.mat.uniforms.uIntensity as Uniform<number>).value = bm.base * c.platform * (1 + L.heartbeat * 0.12)
    }
    this.uHi.value = this.manualHi >= 0 ? this.manualHi : this.controller.activeSector

    // Layered breathing, concentration contraction, and spring displacement across nested shells
    for (const bg of this.breathGroups) {
      const bVal = breathAt(L.breathPhase - bg.lag) * L.breathDepth
      const sc = Math.max(
        0.88,
        Math.min(1.14, 1 + bVal * bg.amp + L.focus * bg.focusScale + L.spring * bg.springScale + L.release * 0.018),
      )
      bg.obj.scale.setScalar(sc)
    }

    // Physical weight & buoyant hover of the whole core + restrained error tremor
    const timeSec = this.U.uTime.value
    const hoverBob = (Math.sin(L.breathPhase - 0.25) * 0.014 * L.breathDepth + L.spring * 0.018 - L.dormancy * 0.025) * (this.reduced ? 0.35 : 1)
    const tremorX = L.tremor > 1e-3 ? Math.sin(timeSec * 37.0) * Math.cos(timeSec * 23.0) * 0.008 * L.tremor : 0
    const tremorY = L.tremor > 1e-3 ? Math.cos(timeSec * 41.0) * 0.006 * L.tremor : 0
    this.core.position.set(tremorX, CORE_Y + hoverBob + tremorY, 0)

    for (const s of this.spinners) {
      const mult =
        s.layer === 'nucleus'
          ? c.nucSpin
          : s.layer === 'inner'
          ? c.innerSpin
          : s.layer === 'shell'
          ? c.shellSpin
          : c.outerSpin
      // Non-uniform organic rhythm modulation per structure (prevents robotic synchronized rotation)
      const organicPace =
        1 +
        0.16 * Math.sin(timeSec * (0.38 + s.seed * 0.55) + s.seed * 19.0) +
        0.08 * Math.cos(timeSec * (0.95 + s.seed * 0.4) + s.seed * 7.0) +
        L.surge * (s.layer === 'nucleus' ? 0.28 : s.layer === 'inner' ? 0.18 : 0.08) -
        L.disrupt * 0.45 * Math.sin(timeSec * 14.0 + s.seed * 31.0)
      s.obj.rotation[s.axis] += tdt * s.speed * (0.55 + 0.45 * mult) * organicPace

      // Subtle independent gimbal precession so internal rings tilt organically over time
      if (s.pivot && s.baseQ && s.wobbleAxis && !this.paused) {
        const wobAmp = (s.layer === 'nucleus' ? 0.045 : s.layer === 'inner' ? 0.035 : 0.018) * (this.reduced ? 0.3 : 1) * (1 + L.drive * 0.5)
        const wobAng = Math.sin(timeSec * (0.32 + s.seed * 0.48) + s.seed * 12.5) * wobAmp
        this.tmpQ.setFromAxisAngle(s.wobbleAxis, wobAng)
        s.pivot.quaternion.copy(s.baseQ).multiply(this.tmpQ)
      }
    }

    // Scanning wave sweeps top → bottom, then rests.
    this.scanPhase += tdt * (0.09 + 0.08 * c.scan)
    const f = this.scanPhase % 1
    const sweep = 0.42
    if (f < sweep) {
      const u = f / sweep
      this.U.uScanY.value = CORE_Y + 1.15 - u * 2.3
      this.U.uScanAmt.value = c.scan * Math.sin(Math.PI * u) * 0.75
    } else {
      this.U.uScanAmt.value = 0
    }

    // Camera: inertia, smooth transitions, organic multi-axis idle drift, parallax and zoom.
    const idleFor = now - this.lastInteract
    if (!this.dragging) {
      if (this.transition) {
        const kt = 1 - Math.exp(-dt * 3.2)
        this.yaw += (this.targetYaw - this.yaw) * kt
        this.pitch += (this.targetPitch - this.pitch) * kt
        if (Math.abs(this.targetYaw - this.yaw) < 0.002 && Math.abs(this.targetPitch - this.pitch) < 0.002) this.transition = false
      } else {
        this.yaw += this.yawVel * dt
        this.pitch = Math.max(-0.35, Math.min(0.62, this.pitch + this.pitchVel * dt))
        const damp = Math.exp(-dt * 3.4)
        this.yawVel *= damp
        this.pitchVel *= damp
        if (idleFor > 4000) {
          // Non-uniform drift with gentle pauses & pitch breathing instead of constant turntable spin
          const driftMod = 0.65 + 0.45 * Math.sin(timeSec * 0.23) + 0.25 * Math.cos(timeSec * 0.41 + 1.2)
          this.yaw += tdt * 0.026 * driftMod
          const targetIdlePitch = DEFAULT_PITCH + Math.sin(timeSec * 0.19) * 0.028
          this.pitch += (targetIdlePitch - this.pitch) * tdt * 0.35
        }
      }
    }
    const kp = 1 - Math.exp(-dt * (2.6 + L.awareness * 1.4))
    const lim = this.reduced ? 0.3 : 1
    this.px += (this.tpx * lim - this.px) * kp
    this.py += (this.tpy * lim - this.py) * kp
    const zt = this.zoomProp * this.zoomUser
    const zoomMoving = Math.abs(zt - this.zoomCur) > 0.0005
    this.zoomCur += (zt - this.zoomCur) * (1 - Math.exp(-dt * 5))
    const attnTilt = 1 + L.awareness * 0.35
    this.world.rotation.set(this.pitch + this.py * 0.05 * attnTilt, this.yaw + this.px * 0.07 * attnTilt, 0)
    this.applyCamera()

    // Cursor gaze: find where the pointer touches the core sphere so the
    // circuitry can glow and ripple under it.
    this.gazeWant = 0
    if (this.pointerInside) {
      this.world.updateMatrixWorld()
      this.camera.updateMatrixWorld()
      this.core.getWorldPosition(this.gazeSphere.center)
      this.gazeNdc.set(this.tpx, -this.tpy)
      this.gazeRay.setFromCamera(this.gazeNdc, this.camera)
      if (this.gazeRay.ray.intersectSphere(this.gazeSphere, this.gazeHit)) {
        this.gazeTarget.copy(this.gazeHit)
        this.gazeWant = this.reduced ? 0.5 : 1
      }
    }
    const gazeAmt = this.U.uGazeAmt.value
    if (gazeAmt < 0.01 && this.gazeWant > 0) this.U.uGaze.value.copy(this.gazeTarget)
    else this.U.uGaze.value.lerp(this.gazeTarget, 1 - Math.exp(-dt * 9))
    this.U.uGazeAmt.value += (this.gazeWant - gazeAmt) * (1 - Math.exp(-dt * (this.gazeWant > gazeAmt ? 5 : 2.5)))

    // Spontaneous synaptic firing tracks real activity; nearly silent when dormant.
    const activity = Math.max(0, (c.innerPulses + c.spokePulses) * 0.5 - 0.3)
    const sparkTarget =
      Math.min(1, 0.2 + activity * 1.1 + L.surge * 0.35 + L.focus * 0.25 + L.drive * 0.3 + L.voice * 0.2 + L.release * 0.4) *
      (1 - L.dormancy * 0.85)
    this.U.uSpark.value += (sparkTarget - this.U.uSpark.value) * (1 - Math.exp(-dt * 2))
    this.U.uSparkClock.value += tdt * (0.8 + this.U.uSpark.value * 1.6)

    // Bloom swells with each heartbeat so the whole frame breathes light.
    this.compMat.uniforms.uBloom.value = 0.72 * (1 + L.heartbeat * 0.12 + L.surge * 0.1 + this.U.uGazeAmt.value * 0.04)
    this.compMat.uniforms.uExposure.value = 0.92 * (1 + L.heartbeat * 0.035)

    const targetMode = this.controller.getIntelligenceMode()
    const targetTheme = targetMode === 'online' ? 1 : targetMode === 'auto' ? 0.5 : 0
    const targetAutoMix = targetMode === 'auto' ? 1 : 0
    return (
      this.dragging ||
      this.transition ||
      zoomMoving ||
      Math.abs(this.yawVel) > 0.001 ||
      Math.abs(this.pitchVel) > 0.001 ||
      Math.abs(this.tpx - this.px) > 0.002 ||
      Math.abs(this.tpy - this.py) > 0.002 ||
      Math.abs(targetTheme - this.U.uTheme.value) > 0.002 ||
      Math.abs(targetAutoMix - this.U.uAutoMix.value) > 0.002 ||
      Math.abs((this.controller.getAbliterated() ? 1 : 0) - this.U.uAbliterated.value) > 0.002 ||
      Math.abs(this.gazeWant - this.U.uGazeAmt.value) > 0.002
    )
  }

  private updateAnchorScreen() {
    if (!this.anchorsObj) return
    this.scene.updateMatrixWorld()
    this.tmpC.set(0, 0, 0).applyMatrix4(this.core.matrixWorld)
    this.anchorLocal.forEach((d, i) => {
      const p = this.tmpV.copy(d).applyMatrix4(this.core.matrixWorld)
      const nx = p.x - this.tmpC.x
      const ny = p.y - this.tmpC.y
      const nz = p.z - this.tmpC.z
      const vx = this.camera.position.x - p.x
      const vy = this.camera.position.y - p.y
      const vz = this.camera.position.z - p.z
      const front = nx * vx + ny * vy + nz * vz > 0.05
      p.project(this.camera)
      this.anchorScreen[i] = { x: (p.x * 0.5 + 0.5) * this.width, y: (-p.y * 0.5 + 0.5) * this.height, front }
    })
  }

  private pass(mat: THREE.ShaderMaterial, target: THREE.WebGLRenderTarget | null) {
    this.fsQuad.material = mat
    this.renderer.setRenderTarget(target)
    this.renderer.render(this.fsScene, this.fsCam)
  }

  private renderFrame() {
    const r = this.renderer
    this.updateAnchorScreen()
    r.setRenderTarget(this.rtScene)
    r.clear(true, false, false)
    r.render(this.scene, this.camera)

    // Bloom: three progressively blurred mips.
    let src: THREE.Texture = this.rtScene.texture
    let sw = this.rtScene.width
    let sh = this.rtScene.height
    for (let i = 0; i < 3; i++) {
      const d = this.rtDown[i]
      const tmp = this.rtTmp[i]
      this.downMat.uniforms.tSrc.value = src
      ;(this.downMat.uniforms.uTexel.value as THREE.Vector2).set(1 / sw, 1 / sh)
      this.downMat.uniforms.uThreshold.value = i === 0 ? 0.44 : 0
      this.pass(this.downMat, d)
      this.blurMat.uniforms.tSrc.value = d.texture
      ;(this.blurMat.uniforms.uDir.value as THREE.Vector2).set(1 / d.width, 0)
      this.pass(this.blurMat, tmp)
      this.blurMat.uniforms.tSrc.value = tmp.texture
      ;(this.blurMat.uniforms.uDir.value as THREE.Vector2).set(0, 1 / d.height)
      this.pass(this.blurMat, d)
      src = d.texture
      sw = d.width
      sh = d.height
    }
    this.compMat.uniforms.tScene.value = this.rtScene.texture
    this.compMat.uniforms.tB1.value = this.rtDown[0].texture
    this.compMat.uniforms.tB2.value = this.rtDown[1].texture
    this.compMat.uniforms.tB3.value = this.rtDown[2].texture
    this.pass(this.compMat, null)
  }
}

export default HoloCoreScene
