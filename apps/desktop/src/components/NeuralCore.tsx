/**
 * NeuralCore — Sunday's interactive Three.js holographic intelligence core.
 *
 * Mounts the procedural WebGL2/WebGL HoloCoreScene (GLSL shaders, GPU-driven
 * traveling pulses, instanced circuit blocks & glass shards, HDR bloom post-pass)
 * and automatically falls back to NeuralCoreFallback if WebGL is unavailable or
 * the GPU context is lost.
 */
import { useEffect, useRef, useState } from 'react'
import { HoloCoreScene, type HoloActivityEvent, type HoloState, type IntelligenceMode } from './holocore/HoloCoreScene'
import { NeuralCoreFallback } from './NeuralCoreFallback'

export type CoreState = HoloState

export interface CoreAnchor {
  key: string
  label: string
}

export interface NeuralCoreHandle {
  zoom: number
}

export interface NeuralCoreProps {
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

function canUseWebGL(): boolean {
  if (typeof document === 'undefined') return false
  try {
    const probe = document.createElement('canvas')
    const gl =
      probe.getContext('webgl2', { alpha: true, antialias: false }) ||
      probe.getContext('webgl', { alpha: true, antialias: false })
    return Boolean(gl && typeof (gl as WebGLRenderingContext).getExtension === 'function')
  } catch {
    return false
  }
}

export function NeuralCore(props: NeuralCoreProps) {
  const {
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
  } = props

  const [fallback, setFallback] = useState<boolean>(() => !canUseWebGL())
  const [hovered, setHovered] = useState<string | null>(null)
  const [hoverPos, setHoverPos] = useState<{ x: number; y: number } | null>(null)

  const wrapRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const sceneRef = useRef<HoloCoreScene | null>(null)
  const didMountResetRef = useRef(false)

  const dragRef = useRef({
    active: false,
    lastX: 0,
    lastY: 0,
    lastT: 0,
    moved: 0,
  })

  const anchorsCount = anchors?.length ?? 0
  const interactive = variant === 'hero'

  useEffect(() => {
    if (fallback) return
    const wrap = wrapRef.current
    const canvas = canvasRef.current
    if (!wrap || !canvas) return

    const reducedMotion =
      typeof window !== 'undefined' && window.matchMedia
        ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
        : false

    let scene: HoloCoreScene
    try {
      scene = new HoloCoreScene(canvas, {
        variant,
        anchorCount: anchorsCount,
        reducedMotion,
        onContextLost: () => setFallback(true),
      })
    } catch (err) {
      console.warn('WebGL HoloCoreScene initialization failed; falling back to 2D renderer:', err)
      setFallback(true)
      return
    }

    sceneRef.current = scene
    scene.setState(state)
    scene.setIntelligenceMode(intelligenceMode)
    scene.setAbliterated(abliterated)
    scene.setPaused(paused)
    scene.setZoom(zoom)
    const initialHi = highlight && anchors ? anchors.findIndex((a) => a.key === highlight) : -1
    scene.setHighlight(initialHi)

    let sizedOnce = false
    const applySize = () => {
      const rect = wrap.getBoundingClientRect()
      if (sizedOnce && (rect.width < 10 || rect.height < 10)) return
      sizedOnce = true
      const w = Math.max(240, rect.width > 10 ? rect.width : wrap.clientWidth || 680)
      const h = Math.max(200, rect.height > 10 ? rect.height : wrap.clientHeight || 460)
      scene.setCenterX(variant === 'hero' && w >= 640 ? 0.56 : 0.5)
      scene.resize(w, h)
    }

    applySize()
    scene.start()

    let ro: ResizeObserver | null = null
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(applySize)
      ro.observe(wrap)
    } else if (typeof window !== 'undefined') {
      window.addEventListener('resize', applySize)
    }

    let io: IntersectionObserver | null = null
    if (typeof IntersectionObserver !== 'undefined') {
      io = new IntersectionObserver(
        (entries) => {
          const entry = entries[0]
          if (!entry) return
          if (entry.isIntersecting) scene.start()
          else scene.stop()
        },
        { threshold: 0.05 },
      )
      io.observe(wrap)
    }

    const onWheel = (e: WheelEvent) => {
      if (!interactive || e.deltaY === 0) return
      e.preventDefault()
      scene.zoomBy(e.deltaY < 0 ? 1.07 : 0.93)
    }
    if (interactive) {
      canvas.addEventListener('wheel', onWheel, { passive: false })
    }

    return () => {
      if (interactive) {
        canvas.removeEventListener('wheel', onWheel)
      }
      if (ro) ro.disconnect()
      else if (typeof window !== 'undefined') window.removeEventListener('resize', applySize)
      if (io) io.disconnect()
      scene.dispose()
      sceneRef.current = null
    }
    // Only recreate the WebGL context when core topology inputs change; runtime props sync below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fallback, variant, anchorsCount])

  useEffect(() => {
    sceneRef.current?.setState(state)
  }, [state])

  useEffect(() => {
    sceneRef.current?.setIntelligenceMode(intelligenceMode)
  }, [intelligenceMode])

  useEffect(() => {
    sceneRef.current?.setAbliterated(abliterated)
  }, [abliterated])

  useEffect(() => {
    if (eventSignal) sceneRef.current?.dispatchEvent(eventSignal)
  }, [eventSignal])

  useEffect(() => {
    sceneRef.current?.setPaused(paused)
  }, [paused])

  useEffect(() => {
    sceneRef.current?.setZoom(zoom)
  }, [zoom])

  useEffect(() => {
    const idx = highlight && anchors ? anchors.findIndex((a) => a.key === highlight) : -1
    sceneRef.current?.setHighlight(idx)
  }, [highlight, anchors])

  useEffect(() => {
    if (!didMountResetRef.current) {
      didMountResetRef.current = true
      return
    }
    sceneRef.current?.reset()
  }, [resetSignal])

  if (fallback) {
    return <NeuralCoreFallback {...props} />
  }

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const d = dragRef.current
    d.active = true
    d.moved = 0
    d.lastX = e.clientX
    d.lastY = e.clientY
    d.lastT = performance.now()
    sceneRef.current?.dragStart()
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId)
    } catch {
      /* ignore */
    }
  }

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const x = e.clientX - rect.left
    const y = e.clientY - rect.top
    const d = dragRef.current

    if (d.active) {
      const now = performance.now()
      const dx = e.clientX - d.lastX
      const dy = e.clientY - d.lastY
      const dt = now - d.lastT
      d.moved += Math.abs(dx) + Math.abs(dy)
      d.lastX = e.clientX
      d.lastY = e.clientY
      d.lastT = now
      sceneRef.current?.drag(dx, dy, dt)
      return
    }

    const nx = (x / Math.max(1, rect.width) - 0.5) * 2
    const ny = (y / Math.max(1, rect.height) - 0.5) * 2
    sceneRef.current?.pointer(nx, ny)

    if (anchors?.length && sceneRef.current) {
      const idx = sceneRef.current.pickAnchor(x, y)
      const hitKey = idx >= 0 && idx < anchors.length ? anchors[idx].key : null
      if (hitKey !== hovered) {
        setHovered(hitKey)
        sceneRef.current.setHighlight(idx)
        onAnchorHover?.(hitKey)
      }
      setHoverPos(hitKey ? { x, y } : null)
    }
  }

  const endDrag = () => {
    if (!dragRef.current.active) return
    dragRef.current.active = false
    sceneRef.current?.dragEnd()
  }

  const onPointerLeave = () => {
    endDrag()
    sceneRef.current?.pointer(0, 0)
    if (hovered) {
      setHovered(null)
      onAnchorHover?.(null)
      const fallbackIdx = highlight && anchors ? anchors.findIndex((a) => a.key === highlight) : -1
      sceneRef.current?.setHighlight(fallbackIdx)
    }
    setHoverPos(null)
  }

  const onClick = () => {
    if (dragRef.current.moved > 6) return
    if (hovered && anchors?.length) {
      const idx = anchors.findIndex((a) => a.key === hovered)
      if (idx >= 0) sceneRef.current?.focusAnchor(idx)
      onAnchorClick?.(hovered)
    }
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
        onPointerLeave={interactive ? onPointerLeave : undefined}
        onClick={interactive ? onClick : undefined}
      />
      {interactive && hoveredLabel && hoverPos && (
        <div
          className="sunday-glass pointer-events-none absolute z-10 flex -translate-x-1/2 -translate-y-[calc(100%+14px)] items-center gap-2 whitespace-nowrap rounded-lg px-2.5 py-1.5 text-[12px] font-medium text-white/90 animate-fade-in"
          style={{ left: hoverPos.x, top: hoverPos.y }}
        >
          <span
            className={`h-1.5 w-1.5 rounded-full ${
              abliterated
                ? 'bg-red-400 shadow-[0_0_8px_rgba(248,113,113,0.9)]'
                : 'bg-gold-300 shadow-[0_0_8px_rgba(255,200,90,0.9)]'
            }`}
          />
          {hoveredLabel}
          <span className="text-[10.5px] font-normal text-white/40">Click to open</span>
        </div>
      )}
    </div>
  )
}

export default NeuralCore
