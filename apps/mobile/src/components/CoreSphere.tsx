import React, { useEffect, useRef, useState } from 'react'
import type { Mode, OfflineLock } from '../api/types'
import type { CoreAvailability, HoloActivityEvent, IntelligenceMode } from './holocore/HoloCoreController'
import { HoloCoreScene, type HoloState } from './holocore/HoloCoreScene'

export type { CoreAvailability }

export type CoreVisualState =
  | 'idle'
  | 'listening'
  | 'thinking'
  | 'planning'
  | 'executing'
  | 'speaking'
  | 'waiting_approval'
  | 'completed'
  | 'error'
  | 'offline'

interface CoreSphereProps {
  mode: Mode
  state: CoreVisualState
  offlineLock?: OfflineLock
  availability?: CoreAvailability
  abliterated?: boolean
  visible?: boolean
  eventSignal?: HoloActivityEvent | null
}

const STATE_LABELS: Record<CoreVisualState, string> = {
  idle: 'Idle',
  listening: 'Listening',
  thinking: 'Thinking',
  planning: 'Planning',
  executing: 'Executing',
  speaking: 'Speaking',
  waiting_approval: 'Approval needed',
  completed: 'Completed',
  error: 'Error',
  offline: 'Offline',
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

function mapToHoloState(state: CoreVisualState, offlineLock: OfflineLock, mode: Mode): HoloState {
  if (state === 'offline' || (offlineLock === 'locked' && mode === 'online')) return 'offline'
  if (state === 'planning') return 'thinking'
  if (state === 'waiting_approval') return 'retrieving'
  if (state === 'listening') return 'activating'
  if (state === 'speaking') return 'responding'
  return state
}

let _persistedCore: { canvas: HTMLCanvasElement; scene: HoloCoreScene } | null = null

export const CoreSphere: React.FC<CoreSphereProps> = ({
  mode,
  state,
  offlineLock = 'unlocked',
  availability = 'full',
  abliterated = false,
  visible = true,
  eventSignal = null,
}) => {
  const [fallback, setFallback] = useState<boolean>(() => !canUseWebGL())
  const wrapRef = useRef<HTMLDivElement>(null)
  const sceneRef = useRef<HoloCoreScene | null>(null)
  const dragRef = useRef({ active: false, lastX: 0, lastY: 0, lastT: 0 })

  const isDormant = state === 'offline' || availability === 'dead' || (offlineLock === 'locked' && mode === 'online')
  const isPartial = availability === 'partial'
  const isLocal = mode === 'local'
  const isAuto = mode === 'auto'
  const intelligenceMode: IntelligenceMode = mode === 'online' ? 'online' : isAuto ? 'auto' : 'local'
  const holoState = mapToHoloState(state, offlineLock, mode)

  useEffect(() => {
    if (fallback) return
    const wrap = wrapRef.current
    if (!wrap) return

    const reducedMotion =
      typeof window !== 'undefined' && window.matchMedia
        ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
        : false

    let entry = _persistedCore
    if (!entry) {
      const canvas = document.createElement('canvas')
      canvas.className = 'w-full h-full block'
      let scene: HoloCoreScene
      try {
        scene = new HoloCoreScene(canvas, {
          variant: 'hero',
          anchorCount: 0,
          reducedMotion,
          onContextLost: () => {
            _persistedCore = null
            setFallback(true)
          },
        })
      } catch {
        setFallback(true)
        return
      }
      scene.setZoom(1.06)
      scene.setCenterX(0.5)
      scene.start()
      entry = { canvas, scene }
      _persistedCore = entry
    }

    const { canvas, scene } = entry
    canvas.setAttribute('aria-label', `Sunday 3D Core visualization: ${STATE_LABELS[state]}`)
    if (canvas.parentNode !== wrap) {
      wrap.appendChild(canvas)
    }

    sceneRef.current = scene
    scene.setState(holoState)
    scene.setIntelligenceMode(intelligenceMode)
    scene.setAvailability(availability)
    scene.setAbliterated(abliterated)
    scene.setPaused(!visible)

    const applySize = () => {
      const rect = wrap.getBoundingClientRect()
      const w = Math.max(260, rect.width > 10 ? rect.width : wrap.clientWidth || 340)
      const h = Math.max(240, rect.height > 10 ? rect.height : wrap.clientHeight || 280)
      scene.resize(w, h)
    }

    applySize()

    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(applySize) : null
    ro?.observe(wrap)
    window.addEventListener('resize', applySize)

    return () => {
      ro?.disconnect()
      window.removeEventListener('resize', applySize)
      scene.setPaused(true)
      if (canvas.parentNode === wrap) {
        wrap.removeChild(canvas)
      }
      sceneRef.current = null
    }
  }, [fallback]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const scene = sceneRef.current
    if (!scene) return
    scene.setPaused(!visible)
    if (visible && wrapRef.current) {
      const rect = wrapRef.current.getBoundingClientRect()
      const w = Math.max(260, rect.width > 10 ? rect.width : wrapRef.current.clientWidth || 340)
      const h = Math.max(240, rect.height > 10 ? rect.height : wrapRef.current.clientHeight || 280)
      scene.resize(w, h)
    }
  }, [visible])

  useEffect(() => {
    sceneRef.current?.setState(holoState)
    _persistedCore?.canvas.setAttribute('aria-label', `Sunday 3D Core visualization: ${STATE_LABELS[state]}`)
  }, [holoState, state])

  useEffect(() => {
    sceneRef.current?.setIntelligenceMode(intelligenceMode)
  }, [intelligenceMode])

  useEffect(() => {
    sceneRef.current?.setAvailability(availability)
  }, [availability])

  useEffect(() => {
    sceneRef.current?.setAbliterated(abliterated)
  }, [abliterated])

  useEffect(() => {
    if (eventSignal) {
      sceneRef.current?.dispatchEvent(eventSignal)
    }
  }, [eventSignal])

  const isAbliteratedActive = abliterated && !isDormant
  const primaryColor = isDormant ? '#525866' : isAbliteratedActive ? '#EF4444' : isAuto ? '#38BDF8' : isLocal ? '#FF941F' : '#38BDF8'
  const ringColor = isDormant ? '#525866' : isAbliteratedActive ? '#EF4444' : isAuto ? '#FF941F' : primaryColor

  return (
    <div
      className="relative w-full select-none"
      data-testid="core-sphere"
      data-state={state}
      data-mode={mode}
      data-availability={availability}
      data-abliterated={abliterated ? 'true' : 'false'}
    >
      {!fallback ? (
        <div
          ref={wrapRef}
          className="relative w-full h-[290px] touch-none"
          onPointerDown={(e) => {
            dragRef.current = { active: true, lastX: e.clientX, lastY: e.clientY, lastT: performance.now() }
            sceneRef.current?.dragStart()
          }}
          onPointerMove={(e) => {
            if (!dragRef.current.active || !sceneRef.current) return
            const now = performance.now()
            const dx = e.clientX - dragRef.current.lastX
            const dy = e.clientY - dragRef.current.lastY
            const dtMs = Math.max(1, now - dragRef.current.lastT)
            dragRef.current.lastX = e.clientX
            dragRef.current.lastY = e.clientY
            dragRef.current.lastT = now
            sceneRef.current.drag(dx, dy, dtMs)
          }}
          onPointerUp={() => {
            if (dragRef.current.active) {
              dragRef.current.active = false
              sceneRef.current?.dragEnd()
            }
          }}
          onPointerCancel={() => {
            if (dragRef.current.active) {
              dragRef.current.active = false
              sceneRef.current?.dragEnd()
            }
          }}
        />
      ) : (
        <div className="relative h-[240px] flex items-center justify-center">
          <svg
            width="160"
            height="160"
            viewBox="0 0 200 200"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            aria-label={`Sunday Core visualization: ${STATE_LABELS[state]}`}
          >
            <defs>
              <radialGradient id="core-nucleus" cx="50%" cy="50%" r="50%">
                <stop offset="0%" stopColor="#FFFFFF" stopOpacity={isDormant ? 0.2 : isPartial ? 0.65 : 0.98} />
                {isAbliteratedActive && mode === 'online' ? (
                  <>
                    <stop offset="30%" stopColor="#EF4444" stopOpacity={isPartial ? 0.6 : 0.9} />
                    <stop offset="62%" stopColor="#DC2626" stopOpacity={isPartial ? 0.45 : 0.72} />
                    <stop offset="84%" stopColor="#38BDF8" stopOpacity={isPartial ? 0.35 : 0.65} />
                    <stop offset="100%" stopColor="#38BDF8" stopOpacity="0" />
                  </>
                ) : isAbliteratedActive && isAuto ? (
                  <>
                    <stop offset="30%" stopColor="#EF4444" stopOpacity={isPartial ? 0.6 : 0.9} />
                    <stop offset="58%" stopColor="#DC2626" stopOpacity={isPartial ? 0.42 : 0.7} />
                    <stop offset="76%" stopColor="#38BDF8" stopOpacity={isPartial ? 0.35 : 0.62} />
                    <stop offset="90%" stopColor="#FF941F" stopOpacity={isPartial ? 0.22 : 0.48} />
                    <stop offset="100%" stopColor="#38BDF8" stopOpacity="0" />
                  </>
                ) : isAbliteratedActive ? (
                  <>
                    <stop offset="32%" stopColor="#EF4444" stopOpacity={isPartial ? 0.6 : 0.88} />
                    <stop offset="72%" stopColor="#FF941F" stopOpacity={isPartial ? 0.25 : 0.55} />
                    <stop offset="100%" stopColor="#EF4444" stopOpacity="0" />
                  </>
                ) : isAuto && !isDormant ? (
                  <>
                    <stop offset="32%" stopColor="#38BDF8" stopOpacity={isPartial ? 0.55 : 0.85} />
                    <stop offset="68%" stopColor="#FF941F" stopOpacity={isPartial ? 0.22 : 0.65} />
                    <stop offset="100%" stopColor="#38BDF8" stopOpacity="0" />
                  </>
                ) : (
                  <>
                    <stop offset="35%" stopColor={primaryColor} stopOpacity={isDormant ? 0.15 : isPartial ? 0.5 : 0.85} />
                    <stop offset="100%" stopColor={primaryColor} stopOpacity="0" />
                  </>
                )}
              </radialGradient>
            </defs>
            <circle cx="100" cy="100" r="56" stroke={ringColor} strokeOpacity={0.55} strokeWidth="1.2" />
            <circle cx="100" cy="100" r="28" fill="url(#core-nucleus)" />
          </svg>
        </div>
      )}
    </div>
  )
}
