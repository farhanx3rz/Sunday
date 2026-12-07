import './index.css'
import React, { useCallback, useEffect, useRef, useState } from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { ArcDockApp } from './dock/ArcDockApp'
import { CanvasOverlayApp } from './canvas/CanvasOverlayApp'
import { NotchApp } from './notch/NotchApp'
import { WakeWordOrb } from './components/WakeWordOrb'
import { getStoredToken, isTauriEnvironment } from './credentialService'
import { emit, listen } from '@tauri-apps/api/event'
import { safeTimeline } from './lib/animeMotion'
import { apiClient, setApiBaseUrl } from './services/apiClient'
import { spring } from 'animejs'

const modeParam =
  typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('mode') : null
const isOrbOverlay = modeParam === 'orb'
const isRingOverlay = modeParam === 'ring'
const isNotchOverlay = modeParam === 'notch'
const isCanvasOverlay = modeParam === 'canvas'
const isDockOverlay = modeParam === 'dock'

if (isOrbOverlay || isRingOverlay || isNotchOverlay || isCanvasOverlay || isDockOverlay) {
  document.documentElement.classList.add('sunday-orb-window')
}

function PointRingOverlay() {
  const outerRef = useRef<HTMLSpanElement | null>(null)
  const innerRef = useRef<HTMLSpanElement | null>(null)
  const reticleRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    const runLockOn = () => {
      const tl = safeTimeline({ defaults: { ease: 'outExpo' } })
      if (!tl) return
      if (innerRef.current) {
        tl.add(innerRef.current, {
          scale: [0.45, 1],
          rotate: [-45, 0],
          opacity: [0, 1],
          duration: 380,
          ease: spring({ bounce: 0.35, duration: 380 }),
        })
      }
      if (reticleRef.current) {
        tl.add(
          reticleRef.current.querySelectorAll('[data-reticle-tick]'),
          {
            scale: [1.5, 1],
            opacity: [0, 1],
            duration: 300,
          },
          '<<',
        )
      }
      if (outerRef.current) {
        tl.add(
          outerRef.current,
          {
            scale: [0.65, 1.85],
            opacity: [0.9, 0],
            duration: 950,
            loop: true,
          },
          '<<',
        )
      }
    }
    runLockOn()
    window.addEventListener('sunday:point-ring', runLockOn)
    return () => window.removeEventListener('sunday:point-ring', runLockOn)
  }, [])

  return (
    <div className="w-screen h-screen flex items-center justify-center bg-transparent pointer-events-none">
      <div className="relative w-20 h-20 flex items-center justify-center" ref={reticleRef}>
        <span
          ref={outerRef}
          className="absolute inset-0 rounded-full border-4 border-sky-400/90 shadow-[0_0_24px_rgba(56,189,248,0.85)]"
        />
        <span
          ref={innerRef}
          className="relative w-12 h-12 rounded-full border-2 border-white/90 bg-sky-400/15 shadow-[0_0_16px_rgba(56,189,248,0.45)]"
        />
        <span data-reticle-tick className="absolute top-1 left-1/2 -translate-x-1/2 w-0.5 h-2 rounded-full bg-sky-300" />
        <span data-reticle-tick className="absolute bottom-1 left-1/2 -translate-x-1/2 w-0.5 h-2 rounded-full bg-sky-300" />
        <span data-reticle-tick className="absolute left-1 top-1/2 -translate-y-1/2 h-0.5 w-2 rounded-full bg-sky-300" />
        <span data-reticle-tick className="absolute right-1 top-1/2 -translate-y-1/2 h-0.5 w-2 rounded-full bg-sky-300" />
      </div>
    </div>
  )
}

function OrbOverlayApp() {
  // Orb always uses the local PC backend for host mic wake monitor, Win32 fast_actor, and Kokoro TTS.
  const backendUrl = 'http://127.0.0.1:8000'
  const [authenticated, setAuthenticated] = useState(false)
  const [localToken, setLocalToken] = useState<string | null>(null)
  const localTokenRef = useRef<string | null>(null)
  const appAuthenticatedRef = useRef(false)
  const validatedCandidateRef = useRef<{ token: string; valid: boolean } | null>(null)

  const checkAuth = useCallback(async () => {
    if (localTokenRef.current || appAuthenticatedRef.current) {
      setAuthenticated(true)
      return true
    }
    const tok = await getStoredToken()
    const clean = tok?.trim() || ''
    if (!clean) {
      setLocalToken(null)
      setAuthenticated(false)
      return false
    }
    if (validatedCandidateRef.current?.token === clean) {
      const ok = validatedCandidateRef.current.valid
      if (ok) {
        localTokenRef.current = clean
        setLocalToken(clean)
      }
      setAuthenticated(ok)
      return ok
    }
    try {
      const res = await apiClient.request('/auth/validate', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: clean }),
        skipAuth: true,
        skipUnauthorizedHandler: true,
      })
      const ok = res.ok
      validatedCandidateRef.current = { token: clean, valid: ok }
      if (ok) {
        localTokenRef.current = clean
        setLocalToken(clean)
      } else {
        // Cloud token is not valid on the local backend; never send it as Bearer to 127.0.0.1:8000.
        localTokenRef.current = null
        setLocalToken(null)
      }
      setAuthenticated(ok)
      return ok
    } catch {
      return false
    }
  }, [backendUrl])

  useEffect(() => {
    setApiBaseUrl(backendUrl)
    void checkAuth()
    if (!isTauriEnvironment()) return
    let unlisten: (() => void) | undefined
    let retryTimer1: number | undefined
    let retryTimer2: number | undefined
    void listen<{ token?: string | null; authenticated?: boolean }>('sunday:local-token', (event) => {
      const tok = typeof event.payload?.token === 'string' && event.payload.token.trim()
        ? event.payload.token.trim()
        : null
      const appAuthed = Boolean(event.payload?.authenticated || tok)
      localTokenRef.current = tok
      appAuthenticatedRef.current = appAuthed
      setLocalToken(tok)
      setAuthenticated(appAuthed)
    }).then((fn) => {
      unlisten = fn
      void emit('sunday:request-local-token').catch(() => {})
      retryTimer1 = window.setTimeout(() => {
        if (!appAuthenticatedRef.current) void emit('sunday:request-local-token').catch(() => {})
      }, 1500)
      retryTimer2 = window.setTimeout(() => {
        if (!appAuthenticatedRef.current) void emit('sunday:request-local-token').catch(() => {})
      }, 4000)
    })
    return () => {
      if (retryTimer1) window.clearTimeout(retryTimer1)
      if (retryTimer2) window.clearTimeout(retryTimer2)
      unlisten?.()
    }
  }, [checkAuth])

  const synthesizeSpeech = useCallback(
    async (text: string): Promise<Blob> => {
      const tok = localTokenRef.current
      const response = await apiClient.stream('/voice/speech', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
        ...(tok ? { token: tok } : { skipAuth: true }),
        skipUnauthorizedHandler: true,
      })
      if (!response.ok) {
        throw new Error('Speech synthesis failed')
      }
      return response.blob()
    },
    [backendUrl],
  )

  return (
    <WakeWordOrb
      authenticated={authenticated}
      authToken={localToken}
      backendUrl={backendUrl}
      onSynthesizeSpeech={synthesizeSpeech}
      onCheckAuth={checkAuth}
      overlayMode
    />
  )
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isNotchOverlay ? (
      <NotchApp />
    ) : isCanvasOverlay ? (
      <CanvasOverlayApp />
    ) : isDockOverlay ? (
      <ArcDockApp />
    ) : isRingOverlay ? (
      <PointRingOverlay />
    ) : isOrbOverlay ? (
      <OrbOverlayApp />
    ) : (
      <App />
    )}
  </React.StrictMode>,
)
