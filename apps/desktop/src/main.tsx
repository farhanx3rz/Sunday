import './index.css'
import React, { useCallback, useEffect, useRef, useState } from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { WakeWordOrb } from './components/WakeWordOrb'
import { getStoredToken } from './credentialService'
import { safeTimeline } from './lib/animeMotion'
import { apiClient, setApiBaseUrl } from './services/apiClient'
import { spring } from 'animejs'

const modeParam =
  typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('mode') : null
const isOrbOverlay = modeParam === 'orb'
const isRingOverlay = modeParam === 'ring'

if (isOrbOverlay || isRingOverlay) {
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

  const checkAuth = useCallback(async () => {
    const tok = await getStoredToken()
    const ok = Boolean(tok && tok.trim())
    setAuthenticated(ok)
    return ok
  }, [])

  useEffect(() => {
    setApiBaseUrl(backendUrl)
    void checkAuth()
  }, [checkAuth])

  const synthesizeSpeech = useCallback(
    async (text: string): Promise<Blob> => {
      const response = await apiClient.stream('/voice/speech', {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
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
      backendUrl={backendUrl}
      onSynthesizeSpeech={synthesizeSpeech}
      onCheckAuth={checkAuth}
      overlayMode
    />
  )
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isRingOverlay ? <PointRingOverlay /> : isOrbOverlay ? <OrbOverlayApp /> : <App />}
  </React.StrictMode>,
)
