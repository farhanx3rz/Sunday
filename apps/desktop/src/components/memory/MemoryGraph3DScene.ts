/**
 * MemoryGraph3DScene — Three.js renderer built on the Figma Make 3D prototype,
 * upgraded with flowy spring-damped branch emergence, OrbitControls, 3D sphere
 * raycasting, live flowing QuadraticBezierCurve3 filaments, and zero React state
 * re-renders per animation frame.
 */
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { breathAt } from '../holocore/HoloCoreController'
import {
  projectLayoutToScreen,
  type LayoutEdge3D,
  type LayoutNode3D,
} from './memoryGraphLayout'

export type DimensionMode = '3d' | '2d'

export interface MemoryGraph3DOptions {
  reducedMotion?: boolean
  onContextLost?: () => void
  onNodeSelect?: (id: string) => void
  onNodeExpand?: (id: string) => void
  onZoomChange?: (zoomPct: number) => void
}

interface NodeRenderSlot {
  layout: LayoutNode3D
  mesh: THREE.Mesh<THREE.SphereGeometry, THREE.MeshStandardMaterial>
  halo: THREE.Sprite | null
  baseColor: THREE.Color
  currentPos: THREE.Vector3
  targetPos: THREE.Vector3
  livePos: THREE.Vector3
  appearProgress: number
  hoverAmt: number
}

interface EdgeRenderSlot {
  layout: LayoutEdge3D
  line: THREE.Line<THREE.BufferGeometry, THREE.LineBasicMaterial>
  curve: THREE.QuadraticBezierCurve3
  ptsBuffer: Float32Array
  fadeProgress: number
}

interface SynapticPulseSlot {
  obj: THREE.Sprite | THREE.Mesh
  mat: THREE.SpriteMaterial | THREE.MeshBasicMaterial
  speed: number
  offset: number
  edgeOffset: number
}

function createGlowTexture(): THREE.CanvasTexture | null {
  if (typeof document === 'undefined') return null
  try {
    const canvas = document.createElement('canvas')
    canvas.width = 128
    canvas.height = 128
    const ctx = canvas.getContext('2d')
    if (!ctx) return null
    const grad = ctx.createRadialGradient(64, 64, 0, 64, 64, 64)
    grad.addColorStop(0, 'rgba(255, 255, 255, 1)')
    grad.addColorStop(0.28, 'rgba(255, 255, 255, 0.55)')
    grad.addColorStop(0.65, 'rgba(255, 255, 255, 0.12)')
    grad.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = grad
    ctx.fillRect(0, 0, 128, 128)
    const tex = new THREE.CanvasTexture(canvas)
    tex.needsUpdate = true
    return tex
  } catch {
    return null
  }
}

const HUB_HEX_COLORS: Record<string, number> = {
  Interests: 0x38bdf8,
  Projects: 0x4cc38a,
  'Tech & Tools': 0x818cf8,
  Personal: 0xf472b6,
  Academics: 0x2dd4bf,
  Preferences: 0xfbbf24,
}

function canUseWebGL(): boolean {
  if (typeof document === 'undefined') return false
  try {
    const probe = document.createElement('canvas')
    const gl =
      probe.getContext('webgl2', { alpha: true, antialias: true }) ||
      probe.getContext('webgl', { alpha: true, antialias: true })
    return Boolean(gl && typeof (gl as WebGLRenderingContext).getExtension === 'function')
  } catch {
    return false
  }
}

const DEFAULT_DISTANCE = 15.8

export class MemoryGraph3DScene {
  private renderer: THREE.WebGLRenderer | null = null
  private scene = new THREE.Scene()
  private camera = new THREE.PerspectiveCamera(43, 1, 0.1, 100)
  private controls: OrbitControls | null = null
  private world = new THREE.Group()
  private edgesGroup = new THREE.Group()
  private nodesGroup = new THREE.Group()

  private sharedSphereGeo = new THREE.SphereGeometry(1, 22, 16)
  private sharedPulseGeo = new THREE.SphereGeometry(0.036, 10, 10)
  private glowTexture: THREE.CanvasTexture | null = null
  private nodeSlots = new Map<string, NodeRenderSlot>()
  private edgeSlots: EdgeRenderSlot[] = []
  private livePosMap = new Map<string, THREE.Vector3>()

  // Direct DOM elements (updated smoothly without triggering React re-renders)
  private domNodeElements = new Map<string, HTMLElement>()
  private domEdgeElements = new Map<string, SVGPathElement>()

  // Continuous pool of 10 glowing synaptic pulse beads flowing along edges
  private pulsePool: SynapticPulseSlot[] = []
  private activityEnergy = 0.3

  // State & camera animation
  private layoutNodes: LayoutNode3D[] = []
  private layoutEdges: LayoutEdge3D[] = []
  private activeIds = new Set<string>(['root:user'])
  private selectedId: string | null = null
  private hoveredId: string | null = null
  private boundingRadius = 4.6
  private dimensionMode: DimensionMode = '3d'
  private zFlattenCur = 1
  private paused = false
  private reducedMotion: boolean

  private focusTarget = new THREE.Vector3(0, 0, 0)
  private mathTarget = new THREE.Vector3(0, 0, 0)
  private desiredDistance = DEFAULT_DISTANCE
  private transitioning = false
  private lastZoomReported = 100

  private width = 760
  private height = 560
  private timeSec = 0
  private raf = 0
  private lastNow = 0
  private running = false
  private webglEnabled = false

  // 3D raycaster for smooth clicking/hovering directly on WebGL spheres
  private raycaster = new THREE.Raycaster()
  private pointerNdc = new THREE.Vector2()
  private pointerDownPos = { x: 0, y: 0 }
  private _pickMeshes: THREE.Object3D[] = []
  private _tmpV1 = new THREE.Vector3()
  private _tmpV2 = new THREE.Vector3()
  private _tmpMid = new THREE.Vector3()
  private _tmpOffset = new THREE.Vector3()
  private _tmpColor = new THREE.Color()

  // Living Graphite luminous palette
  private colorRoot = new THREE.Color(0xf5a623)
  private colorActiveFallback = new THREE.Color(0x7dd3fc)
  private colorInactive = new THREE.Color(0x8a9bb0)
  private colorSelected = new THREE.Color(0xfef3d6)
  private colorEdgeActive = new THREE.Color(0x5294b8)
  private colorEdgeNormal = new THREE.Color(0x4b5563)
  private colorEdgePulse = new THREE.Color(0x93c5fd)

  constructor(
    private canvas: HTMLCanvasElement | null,
    private opts: MemoryGraph3DOptions = {},
  ) {
    this.reducedMotion = Boolean(opts.reducedMotion)
    this.camera.position.set(0, 0, DEFAULT_DISTANCE)
    this.world.add(this.edgesGroup)
    this.world.add(this.nodesGroup)
    this.scene.add(this.world)

    // Satin-luminous lighting (Machined Graphite: no additive glow halos)
    this.scene.add(new THREE.AmbientLight(0xffffff, 1.95))
    const keyLight = new THREE.DirectionalLight(0xeef5fc, 3.2)
    keyLight.position.set(-3, 7, 8)
    this.scene.add(keyLight)

    this.glowTexture = null

    // Initialize 10 synaptic pulse beads along connecting lines
    for (let i = 0; i < 10; i++) {
      if (this.glowTexture) {
        const mat = new THREE.SpriteMaterial({
          map: this.glowTexture,
          color: i % 3 === 0 ? 0xf5a623 : 0x7dd3fc,
          transparent: true,
          opacity: 0.85,
          blending: THREE.AdditiveBlending,
          depthWrite: false,
        })
        const sprite = new THREE.Sprite(mat)
        sprite.scale.setScalar(0.28)
        sprite.visible = false
        this.world.add(sprite)
        this.pulsePool.push({
          obj: sprite,
          mat,
          speed: 0.28 + (i % 4) * 0.08,
          offset: (i * 0.37) % 1,
          edgeOffset: i,
        })
      } else {
        const mat = new THREE.MeshBasicMaterial({
          color: i % 3 === 0 ? 0xf5a623 : 0x7dd3fc,
          transparent: true,
          opacity: 0.82,
        })
        const mesh = new THREE.Mesh(this.sharedPulseGeo, mat)
        mesh.visible = false
        this.world.add(mesh)
        this.pulsePool.push({
          obj: mesh,
          mat,
          speed: 0.28 + (i % 4) * 0.08,
          offset: (i * 0.37) % 1,
          edgeOffset: i,
        })
      }
    }

    if (canvas && canUseWebGL()) {
      try {
        this.renderer = new THREE.WebGLRenderer({
          canvas,
          alpha: true,
          antialias: true,
          powerPreference: 'high-performance',
        })
        this.renderer.setClearColor(0x111314, 0)
        canvas.addEventListener('webglcontextlost', this.handleContextLost, false)

        const controls = new OrbitControls(this.camera, canvas)
        controls.enableDamping = true
        controls.dampingFactor = 0.055
        controls.minDistance = 4.5
        controls.maxDistance = 30
        controls.enablePan = true
        controls.rotateSpeed = 0.45
        controls.addEventListener('start', this.onControlStart)
        this.controls = controls

        canvas.addEventListener('pointerdown', this.onCanvasPointerDown)
        canvas.addEventListener('pointermove', this.onCanvasPointerMove)
        canvas.addEventListener('click', this.onCanvasClick)
        canvas.addEventListener('dblclick', this.onCanvasDblClick)
        this.webglEnabled = true
      } catch {
        this.renderer = null
        this.controls = null
        this.webglEnabled = false
      }
    }

    this.applyMathCamera()
  }

  private onControlStart = () => {
    this.transitioning = false
  }

  private handleContextLost = (e: Event) => {
    e.preventDefault()
    this.webglEnabled = false
    this.opts.onContextLost?.()
  }

  private pickNodeAtClient(clientX: number, clientY: number): string | null {
    if (!this.canvas || !this.webglEnabled) return null
    const rect = this.canvas.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return null
    this.pointerNdc.set(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1,
    )
    this.raycaster.setFromCamera(this.pointerNdc, this.camera)
    this._pickMeshes.length = 0
    for (const slot of this.nodeSlots.values()) {
      this._pickMeshes.push(slot.mesh)
    }
    const hits = this.raycaster.intersectObjects(this._pickMeshes, false)
    if (hits.length > 0) {
      const hitMesh = hits[0].object
      const id = hitMesh.userData?.nodeId
      if (typeof id === 'string') return id
    }
    return null
  }

  private onCanvasPointerDown = (e: PointerEvent) => {
    this.pointerDownPos = { x: e.clientX, y: e.clientY }
  }

  private onCanvasPointerMove = (e: PointerEvent) => {
    if (e.buttons !== 0) return
    const hitId = this.pickNodeAtClient(e.clientX, e.clientY)
    if (this.canvas) {
      this.canvas.style.cursor = hitId ? 'pointer' : 'grab'
    }
    if (hitId !== this.hoveredId) {
      this.hoveredId = hitId
      if (hitId) this.triggerActivityPulse(0.55)
    }
  }

  private onCanvasClick = (e: MouseEvent) => {
    if (Math.hypot(e.clientX - this.pointerDownPos.x, e.clientY - this.pointerDownPos.y) > 8) return
    const hitId = this.pickNodeAtClient(e.clientX, e.clientY)
    if (hitId) {
      this.opts.onNodeSelect?.(hitId)
    }
  }

  private onCanvasDblClick = (e: MouseEvent) => {
    const hitId = this.pickNodeAtClient(e.clientX, e.clientY)
    if (hitId) {
      this.opts.onNodeExpand?.(hitId)
    }
  }

  isWebGLEnabled(): boolean {
    return this.webglEnabled
  }

  registerNodeElement(id: string, el: HTMLElement | null) {
    if (el) this.domNodeElements.set(id, el)
    else this.domNodeElements.delete(id)
  }

  registerFallbackEdgeElement(id: string, el: SVGPathElement | null) {
    if (el) this.domEdgeElements.set(id, el)
    else this.domEdgeElements.delete(id)
  }

  resize(width: number, height: number) {
    this.width = Math.max(120, Math.floor(width))
    this.height = Math.max(120, Math.floor(height))
    this.camera.aspect = this.width / this.height
    this.camera.updateProjectionMatrix()
    if (this.renderer && this.webglEnabled) {
      const pr = Math.min(window.devicePixelRatio || 1, 2)
      this.renderer.setPixelRatio(pr)
      this.renderer.setSize(this.width, this.height, false)
    }
    this.applyMathCamera()
    this.syncDOMOverlay()
    this.renderFrame()
  }

  start() {
    if (this.running || !this.webglEnabled) return
    this.running = true
    this.lastNow = performance.now()
    if (typeof requestAnimationFrame !== 'undefined') {
      this.raf = requestAnimationFrame(this.frame)
    }
  }

  stop() {
    this.running = false
    if (typeof cancelAnimationFrame !== 'undefined') {
      cancelAnimationFrame(this.raf)
    }
  }

  dispose() {
    this.stop()
    if (this.canvas) {
      this.canvas.removeEventListener('webglcontextlost', this.handleContextLost, false)
      this.canvas.removeEventListener('pointerdown', this.onCanvasPointerDown)
      this.canvas.removeEventListener('pointermove', this.onCanvasPointerMove)
      this.canvas.removeEventListener('click', this.onCanvasClick)
      this.canvas.removeEventListener('dblclick', this.onCanvasDblClick)
    }
    this.controls?.removeEventListener('start', this.onControlStart)
    this.controls?.dispose()
    this.domNodeElements.clear()
    this.domEdgeElements.clear()
    this.sharedSphereGeo.dispose()
    this.sharedPulseGeo.dispose()
    this.glowTexture?.dispose()
    this.glowTexture = null
    for (const slot of this.nodeSlots.values()) {
      slot.mesh.material.dispose()
      if (slot.halo) {
        (slot.halo.material as THREE.SpriteMaterial).dispose()
      }
    }
    this.nodeSlots.clear()
    for (const es of this.edgeSlots) {
      es.line.geometry.dispose()
      es.line.material.dispose()
    }
    this.edgeSlots = []
    for (const p of this.pulsePool) {
      this.world.remove(p.obj)
      p.mat.dispose()
    }
    this.pulsePool = []
    this.renderer?.dispose()
    this.renderer = null
  }

  setPaused(paused: boolean) {
    this.paused = paused
  }

  setDimensionMode(mode: DimensionMode) {
    if (this.dimensionMode === mode) return
    this.dimensionMode = mode
    if (this.controls) {
      this.controls.enableRotate = mode === '3d'
    }
    this.triggerActivityPulse(0.5)
    if (!this.webglEnabled) {
      this.applyMathCamera()
      this.syncDOMOverlay()
    }
  }

  setInteractionState(activeIds: Set<string>, selectedId: string | null, hoveredId: string | null) {
    this.activeIds = activeIds
    this.selectedId = selectedId
    this.hoveredId = hoveredId
    if (hoveredId) this.triggerActivityPulse(0.45)
    if (!this.webglEnabled) {
      this.syncDOMOverlay()
    }
  }

  zoomBy(direction: number) {
    const curDist = this.controls
      ? this.camera.position.distanceTo(this.controls.target)
      : this.desiredDistance
    this.desiredDistance = THREE.MathUtils.clamp(
      curDist * (direction > 0 ? 0.83 : 1.2),
      4.5,
      30,
    )
    this.transitioning = true
    if (!this.webglEnabled) {
      this.applyMathCamera()
      this.reportZoom()
      this.syncDOMOverlay()
    }
  }

  setFocusTarget(x: number, y: number, z: number, distance = 10.5) {
    this.focusTarget.set(x * 0.5, y * 0.5, this.dimensionMode === '2d' ? 0 : z * 0.45)
    this.desiredDistance = distance
    this.transitioning = true
    this.triggerActivityPulse(0.75)
    if (!this.webglEnabled) {
      this.mathTarget.copy(this.focusTarget)
      this.applyMathCamera()
      this.syncDOMOverlay()
    }
  }

  resetCamera() {
    this.focusTarget.set(0, 0, 0)
    const fitDist = Math.max(DEFAULT_DISTANCE, this.boundingRadius * 2.15)
    this.desiredDistance = fitDist
    this.camera.position.set(0.1, 0.15, fitDist)
    if (this.controls) {
      this.transitioning = true
    } else {
      this.mathTarget.set(0, 0, 0)
      this.applyMathCamera()
      this.reportZoom()
      this.syncDOMOverlay()
    }
  }

  fitToGraph() {
    const fitDist = Math.max(DEFAULT_DISTANCE, this.boundingRadius * 2.25)
    this.desiredDistance = fitDist
    this.transitioning = true
  }

  triggerActivityPulse(intensity = 0.7) {
    this.activityEnergy = Math.min(1.4, Math.max(this.activityEnergy, intensity))
  }

  setGraphLayout(nodes: LayoutNode3D[], edges: LayoutEdge3D[], boundingRadius: number) {
    const prevCount = this.layoutNodes.length
    this.layoutNodes = nodes
    this.layoutEdges = edges
    this.boundingRadius = Math.max(4.6, boundingRadius)
    this.syncSceneObjects()
    if (nodes.length > prevCount + 4 && this.webglEnabled) {
      this.fitToGraph()
    }
    this.applyMathCamera()
    this.updateLiveEdges()
    this.syncDOMOverlay()
    this.renderFrame()
  }

  private reportZoom() {
    const dist = this.controls
      ? this.camera.position.distanceTo(this.controls.target)
      : this.desiredDistance
    const pct = Math.round((DEFAULT_DISTANCE / Math.max(1, dist)) * 100)
    if (pct !== this.lastZoomReported) {
      this.lastZoomReported = pct
      this.opts.onZoomChange?.(pct)
    }
  }

  private applyMathCamera() {
    if (this.controls) return
    const cx = this.mathTarget.x
    const cy = this.mathTarget.y
    this.camera.position.set(cx, cy, this.desiredDistance)
    this.camera.lookAt(cx, cy, 0)
    this.camera.updateMatrixWorld()
    this.camera.updateProjectionMatrix()
    this.world.updateMatrixWorld(true)
  }

  private colorForNode(n: LayoutNode3D): THREE.Color {
    if (n.kind === 'root') return this.colorRoot
    const hubHex = HUB_HEX_COLORS[n.hubKey]
    if (hubHex !== undefined) return new THREE.Color(hubHex)
    return this.activeIds.has(n.id) ? this.colorActiveFallback : this.colorInactive
  }

  private syncSceneObjects() {
    const incomingIds = new Set(this.layoutNodes.map((n) => n.id))
    for (const [id, slot] of this.nodeSlots.entries()) {
      if (!incomingIds.has(id)) {
        this.nodesGroup.remove(slot.mesh)
        slot.mesh.material.dispose()
        if (slot.halo) {
          this.nodesGroup.remove(slot.halo)
          ;(slot.halo.material as THREE.SpriteMaterial).dispose()
        }
        this.nodeSlots.delete(id)
        this.livePosMap.delete(id)
      }
    }

    const zScale = this.dimensionMode === '2d' ? 0 : this.zFlattenCur
    for (const n of this.layoutNodes) {
      const existing = this.nodeSlots.get(n.id)
      if (existing) {
        existing.layout = n
        existing.baseColor.copy(this.colorForNode(n))
        existing.targetPos.set(n.x, n.y, n.z * zScale)
        if (!this.webglEnabled) {
          existing.currentPos.copy(existing.targetPos)
          existing.livePos.copy(existing.targetPos)
        }
      } else {
        // Flowy emergence from parent sphere's live 3D position!
        const parentSlot = n.parentId ? this.nodeSlots.get(n.parentId) : undefined
        const spawnOrigin =
          this.webglEnabled && parentSlot
            ? parentSlot.currentPos.clone()
            : new THREE.Vector3(n.x, n.y, n.z * zScale)

        const baseColor = this.colorForNode(n)
        const isActive = n.kind === 'root' || n.kind === 'hub' || this.activeIds.has(n.id)
        const mat = new THREE.MeshStandardMaterial({
          color: baseColor.clone(),
          emissive: baseColor.clone(),
          emissiveIntensity: n.kind === 'root' ? 0.55 : isActive ? 0.34 : 0.16,
          roughness: 0.3,
          metalness: 0.25,
          transparent: true,
          opacity: 1,
        })
        const mesh = new THREE.Mesh(this.sharedSphereGeo, mat)
        mesh.userData.nodeId = n.id
        mesh.position.copy(spawnOrigin)
        const initialAppear = this.webglEnabled && parentSlot ? 0.05 : 1.0
        mesh.scale.setScalar(n.radius3D * initialAppear)
        this.nodesGroup.add(mesh)

        let halo: THREE.Sprite | null = null
        if (this.glowTexture) {
          const haloMat = new THREE.SpriteMaterial({
            map: this.glowTexture,
            color: baseColor.clone(),
            transparent: true,
            opacity: n.kind === 'root' ? 0.65 : isActive ? 0.42 : 0.18,
            blending: THREE.AdditiveBlending,
            depthWrite: false,
          })
          halo = new THREE.Sprite(haloMat)
          halo.position.copy(spawnOrigin)
          halo.scale.setScalar(n.radius3D * 4.8 * initialAppear)
          this.nodesGroup.add(halo)
        }

        const livePos = spawnOrigin.clone()
        this.livePosMap.set(n.id, livePos)
        this.nodeSlots.set(n.id, {
          layout: n,
          mesh,
          halo,
          baseColor,
          currentPos: spawnOrigin,
          targetPos: new THREE.Vector3(n.x, n.y, n.z * zScale),
          livePos,
          appearProgress: initialAppear,
          hoverAmt: 0,
        })
      }
    }

    // Reconcile edges incrementally so existing filaments stay buttery-smooth
    const existingEdgeMap = new Map<string, EdgeRenderSlot>()
    for (const es of this.edgeSlots) existingEdgeMap.set(es.layout.id, es)
    const incomingEdgeIds = new Set(this.layoutEdges.map((e) => e.id))
    for (const [id, es] of existingEdgeMap.entries()) {
      if (!incomingEdgeIds.has(id)) {
        this.edgesGroup.remove(es.line)
        es.line.geometry.dispose()
        es.line.material.dispose()
      }
    }

    const nextEdgeSlots: EdgeRenderSlot[] = []
    for (const e of this.layoutEdges) {
      const found = existingEdgeMap.get(e.id)
      if (found) {
        found.layout = e
        nextEdgeSlots.push(found)
      } else {
        const ptsBuffer = new Float32Array(25 * 3)
        const geo = new THREE.BufferGeometry()
        geo.setAttribute('position', new THREE.BufferAttribute(ptsBuffer, 3))
        const mat = new THREE.LineBasicMaterial({
          color: e.kind === 'relation' ? 0x555b60 : 0x45494c,
          transparent: true,
          opacity: e.kind === 'relation' ? 0.14 : 0.35,
          depthWrite: false,
        })
        const line = new THREE.Line(geo, mat)
        const curve = new THREE.QuadraticBezierCurve3(
          new THREE.Vector3(),
          new THREE.Vector3(),
          new THREE.Vector3(),
        )
        this.edgesGroup.add(line)
        nextEdgeSlots.push({
          layout: e,
          line,
          curve,
          ptsBuffer,
          fadeProgress: this.webglEnabled ? 0.05 : 1,
        })
      }
    }
    this.edgeSlots = nextEdgeSlots
  }

  private updateLiveEdges() {
    for (const es of this.edgeSlots) {
      const e = es.layout
      const src = this.nodeSlots.get(e.sourceId)?.livePos
      const tgt = this.nodeSlots.get(e.targetId)?.livePos
      if (src) {
        this._tmpV1.copy(src)
      } else {
        this._tmpV1.set(e.x1, e.y1, e.z1 * this.zFlattenCur)
      }
      if (tgt) {
        this._tmpV2.copy(tgt)
      } else {
        this._tmpV2.set(e.x2, e.y2, e.z2 * this.zFlattenCur)
      }

      es.curve.v0.copy(this._tmpV1)
      es.curve.v2.copy(this._tmpV2)
      if (e.kind === 'relation') {
        es.curve.v1.set(0, 0, -1.8 * this.zFlattenCur)
      } else {
        this._tmpMid.copy(this._tmpV1).lerp(this._tmpV2, 0.5)
        this._tmpMid.z += (0.14 + e.seed * 0.28) * this.zFlattenCur
        es.curve.v1.copy(this._tmpMid)
      }

      for (let i = 0; i <= 24; i++) {
        es.curve.getPoint(i / 24, this._tmpMid)
        es.ptsBuffer[i * 3] = this._tmpMid.x
        es.ptsBuffer[i * 3 + 1] = this._tmpMid.y
        es.ptsBuffer[i * 3 + 2] = this._tmpMid.z
      }
      ;(es.line.geometry.attributes.position as THREE.BufferAttribute).needsUpdate = true
    }
  }

  /**
   * Projects every layout node to pixel coordinates and updates DOM label buttons + fallback SVG paths
   * synchronously without causing any React component re-renders.
   */
  syncDOMOverlay() {
    const projected = projectLayoutToScreen(
      this.layoutNodes,
      this.camera,
      this.world.matrixWorld,
      this.width,
      this.height,
      this.dimensionMode === '2d' || this.zFlattenCur < 0.05,
      this.livePosMap,
      this.activeIds,
      this.selectedId,
      this.hoveredId,
    )

    const projById = new Map<string, (typeof projected)[number]>()
    for (const p of projected) {
      projById.set(p.id, p)
      const el = this.domNodeElements.get(p.id)
      if (!el) continue

      el.dataset.x = String(Math.round(p.x))
      el.dataset.y = String(Math.round(p.y))

      if (!p.visible) {
        el.style.display = 'none'
        continue
      }
      el.style.display = ''
      el.style.left = `${p.x.toFixed(1)}px`
      el.style.top = `${p.y.toFixed(1)}px`
      el.style.opacity = p.labelVisible ? (p.active || p.kind === 'root' || p.kind === 'hub' ? '1' : '0.68') : '0'
      el.style.pointerEvents = p.labelVisible ? 'auto' : 'none'
      el.classList.toggle('is-selected', p.selected)
      el.classList.toggle('is-active', p.active)
    }

    if (!this.webglEnabled && this.domEdgeElements.size > 0) {
      for (const e of this.layoutEdges) {
        const pathEl = this.domEdgeElements.get(e.id)
        if (!pathEl) continue
        const sp = projById.get(e.sourceId)
        const tp = projById.get(e.targetId)
        if (!sp || !tp || !sp.visible || !tp.visible) {
          pathEl.setAttribute('d', '')
          continue
        }
        const mx = (sp.x + tp.x) / 2
        const my = (sp.y + tp.y) / 2 - (e.kind === 'relation' ? 22 : 6)
        pathEl.setAttribute(
          'd',
          `M ${sp.x.toFixed(1)} ${sp.y.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${tp.x.toFixed(1)} ${tp.y.toFixed(1)}`,
        )
      }
    }
  }

  private frame = (now: number) => {
    if (!this.running) return
    this.raf = requestAnimationFrame(this.frame)
    const dt = Math.min(0.05, Math.max(0.001, (now - this.lastNow) / 1000))
    this.lastNow = now
    this.stepSimulation(dt)
    this.renderFrame()
    this.syncDOMOverlay()
  }

  private stepSimulation(dt: number) {
    const motion = this.paused || this.reducedMotion ? 0 : 1
    this.timeSec += dt * motion
    this.activityEnergy = Math.max(0.22, this.activityEnergy * Math.exp(-dt * 0.6))

    const zTarget = this.dimensionMode === '2d' ? 0 : 1
    this.zFlattenCur += (zTarget - this.zFlattenCur) * (1 - Math.exp(-dt * 5.2))

    if (this.controls) {
      if (this.transitioning) {
        const k = 1 - Math.exp(-dt * 4.5)
        this.controls.target.lerp(this.focusTarget, k)
        this._tmpOffset.copy(this.camera.position).sub(this.controls.target)
        const dist = this._tmpOffset.length()
        if (dist > 0.001) {
          this.camera.position
            .copy(this.controls.target)
            .add(this._tmpOffset.normalize().multiplyScalar(THREE.MathUtils.lerp(dist, this.desiredDistance, k)))
        }
        if (
          Math.abs(dist - this.desiredDistance) < 0.025 &&
          this.controls.target.distanceTo(this.focusTarget) < 0.025
        ) {
          this.transitioning = false
        }
      }
      if (this.dimensionMode === '2d') {
        const k2d = 1 - Math.exp(-dt * 5.0)
        this.camera.position.x = THREE.MathUtils.lerp(this.camera.position.x, this.controls.target.x, k2d)
        this.camera.position.y = THREE.MathUtils.lerp(this.camera.position.y, this.controls.target.y, k2d)
      }
      this.controls.update()
      this.reportZoom()
    } else {
      this.applyMathCamera()
    }

    // Flowy spring-damped motion for node positions, scale breathing, and colors
    const posLerp = 1 - Math.exp(-dt * 6.8)
    const appearLerp = 1 - Math.exp(-dt * 7.2)
    const hoverLerp = 1 - Math.exp(-dt * 12.0)

    for (const slot of this.nodeSlots.values()) {
      const n = slot.layout
      slot.targetPos.set(n.x, n.y, n.z * this.zFlattenCur)
      slot.currentPos.lerp(slot.targetPos, posLerp)
      slot.appearProgress += (1 - slot.appearProgress) * appearLerp

      const wantHover = this.hoveredId === n.id ? 1 : 0
      slot.hoverAmt += (wantHover - slot.hoverAmt) * hoverLerp

      const floatAmp = n.kind === 'root' || n.kind === 'hub' ? 0.025 : 0.045
      const floatY = breathAt(this.timeSec * 0.45 + n.index * 0.74) * floatAmp * motion
      const floatX = Math.sin(this.timeSec * 0.31 + n.index * 0.51) * (floatAmp * 0.45) * motion

      slot.livePos.set(slot.currentPos.x + floatX, slot.currentPos.y + floatY, slot.currentPos.z)
      slot.mesh.position.copy(slot.livePos)

      const isAct = this.activeIds.has(n.id)
      const isSel = this.selectedId === n.id
      const breathPhase = this.timeSec * 1.35 + n.index * 0.85
      const pulse = 1 + Math.sin(breathPhase) * (isSel ? 0.11 : isAct ? 0.06 : 0.035) * motion
      const hoverScale = 1 + slot.hoverAmt * 0.24
      slot.mesh.scale.setScalar(n.radius3D * slot.appearProgress * pulse * hoverScale)

      const mat = slot.mesh.material
      const dimTone = this._tmpColor.copy(slot.baseColor).multiplyScalar(0.55)
      const targetColor = isSel
        ? this.colorSelected
        : isAct || n.kind === 'root' || n.kind === 'hub'
        ? slot.baseColor
        : dimTone
      mat.color.lerp(targetColor, 0.14)
      mat.emissive.lerp(isSel ? this.colorSelected : slot.baseColor, 0.14)
      const glowBreath = 0.5 + 0.5 * Math.sin(breathPhase)
      const baseEmissive = n.kind === 'root' ? 0.55 : isSel ? 0.65 : isAct ? 0.34 : 0.14
      mat.emissiveIntensity = baseEmissive + glowBreath * (isAct || isSel ? 0.28 : 0.1) * motion
      const targetOp = (isAct || n.kind === 'root' || n.kind === 'hub' ? 1.0 : 0.68) * slot.appearProgress
      mat.opacity += (targetOp - mat.opacity) * 0.16

      if (slot.halo) {
        slot.halo.position.copy(slot.livePos)
        const haloMat = slot.halo.material as THREE.SpriteMaterial
        haloMat.color.lerp(isSel ? this.colorSelected : slot.baseColor, 0.14)
        const baseHaloOp = n.kind === 'root' ? 0.68 : isSel ? 0.72 : isAct ? 0.44 : 0.18
        const haloOp = (baseHaloOp + glowBreath * 0.22 * motion + slot.hoverAmt * 0.25) * slot.appearProgress
        haloMat.opacity += (haloOp - haloMat.opacity) * 0.16
        const haloScale =
          n.radius3D *
          (n.kind === 'root' ? 5.6 : isSel ? 5.8 : isAct ? 4.8 : 3.6) *
          slot.appearProgress *
          (1 + glowBreath * 0.18 * motion + slot.hoverAmt * 0.3)
        slot.halo.scale.setScalar(haloScale)
      }
    }

    this.updateLiveEdges()
    for (let idx = 0; idx < this.edgeSlots.length; idx++) {
      const es = this.edgeSlots[idx]
      const isAct =
        this.activeIds.has(es.layout.sourceId) &&
        this.activeIds.has(es.layout.targetId) &&
        es.layout.kind !== 'relation'
      const isSelectedEdge =
        Boolean(this.selectedId) &&
        (es.layout.sourceId === this.selectedId || es.layout.targetId === this.selectedId)
      es.fadeProgress += (1 - es.fadeProgress) * appearLerp

      const wave = 0.5 + 0.5 * Math.sin(this.timeSec * 2.4 - idx * 0.6)
      const pulseAmp = isSelectedEdge ? 0.38 : isAct ? 0.28 : es.layout.kind === 'relation' ? 0.1 : 0.16
      const wantOp =
        es.layout.kind === 'relation'
          ? 0.14
          : isSelectedEdge
          ? 0.64
          : isAct
          ? 0.52
          : es.layout.kind === 'leaf_tendril'
          ? 0.24
          : 0.36
      const targetOp = Math.min(0.95, (wantOp + wave * pulseAmp * motion) * es.fadeProgress)

      const targetCol = isSelectedEdge
        ? this.colorSelected
        : isAct
        ? this.colorEdgeActive
        : this.colorEdgeNormal
      this._tmpColor
        .copy(targetCol)
        .lerp(this.colorEdgePulse, wave * (isAct || isSelectedEdge ? 0.45 : 0.2) * motion)
      es.line.material.color.lerp(this._tmpColor, 0.14)
      es.line.material.opacity += (targetOp - es.line.material.opacity) * 0.18
    }

    // Continuous synaptic pulse beads flowing along active & hub connecting edges
    const activeEdges = this.edgeSlots.filter(
      (es) =>
        (this.activeIds.has(es.layout.sourceId) &&
          this.activeIds.has(es.layout.targetId) &&
          es.layout.kind !== 'relation') ||
        es.layout.kind === 'hub_spoke',
    )
    const candidateEdges = activeEdges.length > 0 ? activeEdges : this.edgeSlots
    for (let i = 0; i < this.pulsePool.length; i++) {
      const slot = this.pulsePool[i]
      if (candidateEdges.length === 0 || motion === 0) {
        slot.obj.visible = false
        continue
      }
      const edge = candidateEdges[(slot.edgeOffset + i) % candidateEdges.length]
      const t = (this.timeSec * slot.speed * (0.85 + this.activityEnergy * 0.35) + slot.offset) % 1
      edge.curve.getPoint(t, slot.obj.position)
      slot.obj.visible = true
      const fadeEnvelope = Math.sin(t * Math.PI)
      if (slot.mat instanceof THREE.SpriteMaterial) {
        slot.mat.opacity = 0.25 + 0.7 * fadeEnvelope
        slot.obj.scale.setScalar(0.22 + 0.14 * fadeEnvelope)
      } else {
        slot.mat.opacity = 0.35 + 0.6 * fadeEnvelope
      }
    }
  }

  private renderFrame() {
    if (!this.renderer || !this.webglEnabled) return
    this.renderer.render(this.scene, this.camera)
  }
}

export default MemoryGraph3DScene
