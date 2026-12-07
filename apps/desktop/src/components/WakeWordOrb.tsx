import React, { useCallback, useEffect, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { emit, listen, type UnlistenFn } from '@tauri-apps/api/event'
import { Eye, X } from 'lucide-react'
import { ApiError, apiClient } from '../services/apiClient'
import { isTauriEnvironment } from '../credentialService'
import { useSpringEntrance, useStaggerReveal } from '../lib/animeMotion'
import { BorderTrail, Magnetic, TextShimmer } from './motion-primitives'

export type OrbTheme = 'sunday_orb' | 'jarvis_hud' | 'talking_dot' | 'notch_bar' | 'typing_cursor'

interface WakeWordOrbProps {
  authenticated: boolean
  authToken?: string | null
  backendUrl: string
  onSynthesizeSpeech: (text: string) => Promise<Blob>
  onModeSwitched?: (mode: 'local' | 'online' | 'auto') => void
  onRequireAuth?: () => void
  onCheckAuth?: () => Promise<boolean>
  enabled?: boolean
  overlayMode?: boolean
  idleTimeoutMs?: number
  initialTheme?: OrbTheme
}

interface FastAssistResponse {
  wake_detected?: boolean
  open_app?: boolean
  requires_auth?: boolean
  dismiss_orb?: boolean
  handled_fast?: boolean
  tts_played_on_host?: boolean
  switched_mode?: 'local' | 'online' | 'auto'
  needs_mode_escalation?: boolean
  requires_approval?: boolean
  approval_id?: string
  human_summary?: string
  spoken_status?: string
  task_id?: string
  follow_up_window_seconds?: number
  interrupted?: boolean
  action?: string
  reply?: string
  walkthrough_active?: boolean
  walkthrough_scroll_granted?: boolean
  auto_scroll?: boolean
  draw_ops?: Array<Record<string, unknown>>
  point?: {
    x: number
    y: number
    label?: string
  }
  execution?: {
    action?: string
    target?: string
    latency_ms?: number
  }
}

function encodeWavMono(chunks: Float32Array[], sampleRate: number): Blob {
  const frames = chunks.reduce((acc, c) => acc + c.length, 0)
  const buffer = new ArrayBuffer(44 + frames * 2)
  const view = new DataView(buffer)
  const writeStr = (off: number, s: string) => {
    for (let i = 0; i < s.length; i += 1) view.setUint8(off + i, s.charCodeAt(i))
  }
  writeStr(0, 'RIFF')
  view.setUint32(4, 36 + frames * 2, true)
  writeStr(8, 'WAVE')
  writeStr(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  writeStr(36, 'data')
  view.setUint32(40, frames * 2, true)
  let offset = 44
  for (const ch of chunks) {
    for (let i = 0; i < ch.length; i += 1) {
      const clamped = Math.max(-1, Math.min(1, ch[i]))
      view.setInt16(offset, clamped * 0x7fff, true)
      offset += 2
    }
  }
  return new Blob([buffer], { type: 'audio/wav' })
}

export const WakeWordOrb: React.FC<WakeWordOrbProps> = ({
  authenticated,
  authToken,
  backendUrl,
  onSynthesizeSpeech,
  onModeSwitched,
  onRequireAuth,
  onCheckAuth,
  enabled = true,
  overlayMode = false,
  idleTimeoutMs = 5000,
  initialTheme = 'sunday_orb',
}) => {
  const [awake, setAwake] = useState(false)
  const [wakeEnabled] = useState(true)
  const [alwaysOnEnabled, setAlwaysOnEnabled] = useState(enabled)
  const [audioLevel, setAudioLevel] = useState(0)
  const [speaking, setSpeaking] = useState(false)
  const [busy, setBusy] = useState(false)
  const [statusLine, setStatusLine] = useState<string>('Listening…')
  const [lastActionMeta, setLastActionMeta] = useState<string | null>(null)
  const [pendingApproval, setPendingApproval] = useState<{ approvalId?: string; summary: string } | null>(null)
  const [partialTranscript, setPartialTranscript] = useState('')
  const [liveSteps, setLiveSteps] = useState<string[]>([])
  const [pttActive, setPttActive] = useState(false)
  const [holdToTalk, setHoldToTalk] = useState(false)
  const [orbPosition, setOrbPosition] = useState<'bottom_right' | 'bottom_left' | 'top_right' | 'top_left'>('bottom_right')
  const [orbTheme, setOrbTheme] = useState<OrbTheme>(initialTheme)
  const [liveCallMode, setLiveCallMode] = useState(false)
  const [scrollPrompt, setScrollPrompt] = useState<{ active: boolean; prompt: string; seq?: number } | null>(null)
  const scrollPromptRef = useRef<{ active: boolean; prompt: string; seq?: number } | null>(null)
  scrollPromptRef.current = scrollPrompt
  const liveCallModeRef = useRef(false)
  liveCallModeRef.current = liveCallMode

  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const audioLevelRef = useRef(0)
  const speakingRef = useRef(false)
  const awakeRef = useRef(false)
  const alwaysOnRef = useRef(alwaysOnEnabled)
  alwaysOnRef.current = alwaysOnEnabled
  const holdToTalkRef = useRef(holdToTalk)
  holdToTalkRef.current = holdToTalk
  const pttActiveRef = useRef(pttActive)
  pttActiveRef.current = pttActive
  const busyRef = useRef(false)
  const queuedUtteranceRef = useRef<{ transcript: string; fromHostAwake?: boolean } | null>(null)
  const lastActivityAtRef = useRef<number>(Date.now())
  const playbackUrlRef = useRef<string | null>(null)
  const audioElemRef = useRef<HTMLAudioElement | null>(null)
  const closeBtnRef = useRef<HTMLButtonElement | null>(null)
  const lastHandledSeqRef = useRef<number>(0)
  const activeTimeoutMsRef = useRef<number>(idleTimeoutMs)
  const specTimerRef = useRef<number | null>(null)
  const lastSpecKeyRef = useRef<string>('')
  const canvasStateRef = useRef<string>('')
  const orbAwakeRef = useRef<HTMLDivElement | null>(null)
  const stepsRef = useRef<HTMLDivElement | null>(null)
  const approvalRef = useRef<HTMLDivElement | null>(null)
  const scrollActionsRef = useRef<HTMLDivElement | null>(null)

  useSpringEntrance(orbAwakeRef, awake, { fromScale: 0.84, fromY: 14, duration: 420, bounce: 0.28 })
  useStaggerReveal(stepsRef, '[data-live-step]', [liveSteps.length], {
    fromX: 10,
    fromY: 0,
    fromScale: 0.96,
    staggerMs: 35,
    duration: 300,
  })
  useSpringEntrance(approvalRef, Boolean(pendingApproval), { fromScale: 0.94, fromY: 6, duration: 320, bounce: 0.2 })

  useEffect(() => {
    audioLevelRef.current = audioLevel
  }, [audioLevel])

  useEffect(() => {
    speakingRef.current = speaking
    if (!speaking) {
      lastActivityAtRef.current = Date.now()
    }
  }, [speaking])

  useEffect(() => {
    awakeRef.current = awake
    if (awake) {
      lastActivityAtRef.current = Date.now()
    } else {
      setLastActionMeta(null)
      setPendingApproval(null)
      setScrollPrompt(null)
      setPartialTranscript('')
      setLiveSteps([])
      setPttActive(false)
    }
    if (overlayMode && isTauriEnvironment()) {
      if (awake) {
        void invoke('show_orb_window').catch(() => {})
      } else {
        void invoke('hide_orb_window').catch(() => {})
      }
    }
  }, [awake, overlayMode])

  const notifyWakeActivate = useCallback(
    (active: boolean, seconds?: number, conversationActive?: boolean) => {
      void apiClient
        .postJson(
          '/voice/wake-activate',
          {
            active,
            ...(seconds !== undefined ? { seconds } : {}),
            ...(conversationActive !== undefined ? { conversation_active: conversationActive } : {}),
          },
          { baseUrl: backendUrl, skipAuth: true, skipUnauthorizedHandler: true },
        )
        .catch(() => {})
    },
    [backendUrl],
  )

  const interruptPlayback = useCallback(() => {
    if (audioElemRef.current) {
      try {
        audioElemRef.current.pause()
      } catch {}
      audioElemRef.current = null
    }
    try {
      if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel()
      }
    } catch {}
    if (isTauriEnvironment()) {
      void invoke('dispatch_canvas_subtitle', { text: '', speaking: false, clear: true }).catch(() => {})
      void invoke('dispatch_tts_line', { flush: true }).catch(() => {})
    }
    window.dispatchEvent(new CustomEvent('sunday:canvas-subtitle', { detail: { text: '', clear: true } }))
    window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { flush: true } }))
    setSpeaking(false)
  }, [])

  const dismissOrb = useCallback(() => {
    interruptPlayback()
    setPendingApproval(null)
    setAwake(false)
    notifyWakeActivate(false)
    if (overlayMode && isTauriEnvironment()) {
      void invoke('hide_orb_window').catch(() => {})
    }
  }, [interruptPlayback, notifyWakeActivate, overlayMode])

  useEffect(() => {
    setAlwaysOnEnabled(enabled)
  }, [enabled])

  useEffect(() => {
    if (!alwaysOnEnabled) {
      if (awakeRef.current || speakingRef.current) {
        dismissOrb()
      } else {
        setAwake(false)
        setSpeaking(false)
        if (overlayMode && isTauriEnvironment()) {
          void invoke('hide_orb_window').catch(() => {})
        }
      }
    }
  }, [alwaysOnEnabled, dismissOrb, overlayMode])

  // Automatically disappear back to dormant background (5s if nothing said after wake; 15s after conversation)
  useEffect(() => {
    if (!awake) {
      activeTimeoutMsRef.current = idleTimeoutMs
      return
    }
    const timer = window.setInterval(() => {
      if (busyRef.current || speakingRef.current) {
        lastActivityAtRef.current = Date.now()
        return
      }
      if (Date.now() - lastActivityAtRef.current >= activeTimeoutMsRef.current) {
        setAwake(false)
        notifyWakeActivate(false)
      }
    }, 250)
    return () => window.clearInterval(timer)
  }, [awake, idleTimeoutMs, notifyWakeActivate])

  // Render ChatGPT-inspired cobalt blue + soft white billowing cloud orb ONLY while awake (0% GPU/CPU when dormant)
  useEffect(() => {
    if (!awake) return
    const canvas = canvasRef.current
    if (!canvas || typeof canvas.getContext !== 'function') return
    let ctx: CanvasRenderingContext2D | null = null
    try {
      ctx = canvas.getContext('2d')
    } catch {
      ctx = null
    }
    if (!ctx || typeof ctx.clip !== 'function') return

    let rafId = 0
    const start = performance.now()
    const draw = (now: number) => {
      const t = (now - start) / 1000
      const w = canvas.width
      const h = canvas.height
      const r = w / 2
      const level = audioLevelRef.current
      const isThinking = busyRef.current && !speakingRef.current
      const energy = speakingRef.current ? Math.max(0.32, level) : isThinking ? Math.max(0.24, level) : level

      ctx!.clearRect(0, 0, w, h)
      ctx!.save()
      ctx!.beginPath()
      ctx!.arc(r, r, r - 2, 0, Math.PI * 2)
      ctx!.clip()

      // Dynamic radial sphere reflecting cognitive state: Thinking (cyan-indigo), Speaking/Listening (cobalt-sky)
      const sky = ctx!.createRadialGradient(r * 0.42, r * 0.28, r * 0.08, r, r, r)
      if (isThinking) {
        sky.addColorStop(0, '#38bdf8')
        sky.addColorStop(0.45, '#4f46e5')
        sky.addColorStop(1, '#1e1b4b')
      } else if (speakingRef.current) {
        sky.addColorStop(0, '#93c5fd')
        sky.addColorStop(0.42, '#2563eb')
        sky.addColorStop(1, '#1d4ed8')
      } else {
        sky.addColorStop(0, '#60a5fa')
        sky.addColorStop(0.42, '#2563eb')
        sky.addColorStop(1, '#1d4ed8')
      }
      ctx!.fillStyle = sky
      ctx!.fillRect(0, 0, w, h)

      // Soft undulating white/ice-blue cloud layer across lower half
      const speedMul = isThinking ? 1.75 : speakingRef.current ? 1.25 : 1.0
      const layers = [
        { base: 0.56, amp: 8 + energy * 16, speed: 1.8 * speedMul, freq: 2.3, color: isThinking ? 'rgba(165, 243, 252, 0.55)' : 'rgba(191, 219, 254, 0.55)' },
        { base: 0.63, amp: 7 + energy * 18, speed: -2.4 * speedMul, freq: 3.1, color: 'rgba(239, 246, 255, 0.80)' },
        { base: 0.69, amp: 6 + energy * 20, speed: 3.0 * speedMul, freq: 3.8, color: 'rgba(255, 255, 255, 0.96)' },
      ]
      for (const layer of layers) {
        ctx!.beginPath()
        ctx!.moveTo(0, h)
        for (let x = 0; x <= w; x += 2) {
          const nx = x / w
          const wave =
            Math.sin(nx * Math.PI * layer.freq + t * layer.speed) * layer.amp +
            Math.cos(nx * Math.PI * (layer.freq + 1.4) - t * layer.speed * 0.7) * (layer.amp * 0.55)
          const y = h * layer.base + wave - energy * 14
          ctx!.lineTo(x, y)
        }
        ctx!.lineTo(w, h)
        ctx!.closePath()
        ctx!.fillStyle = layer.color
        ctx!.fill()
      }

      // Soft bottom atmospheric haze
      const mist = ctx!.createLinearGradient(0, h * 0.48, 0, h)
      mist.addColorStop(0, 'rgba(255,255,255,0)')
      mist.addColorStop(0.6, 'rgba(239,246,255,0.45)')
      mist.addColorStop(1, 'rgba(255,255,255,0.88)')
      ctx!.fillStyle = mist
      ctx!.fillRect(0, h * 0.45, w, h * 0.55)

      ctx!.restore()
      rafId = window.requestAnimationFrame(draw)
    }

    rafId = window.requestAnimationFrame(draw)
    return () => {
      if (rafId) window.cancelAnimationFrame(rafId)
    }
  }, [awake])

  const speakConfirmation = useCallback(
    async (text: string) => {
      if (!text.trim()) return
      try {
        setSpeaking(true)
        const blob = await onSynthesizeSpeech(text)
        if (audioElemRef.current) {
          try {
            audioElemRef.current.pause()
          } catch {}
        }
        if (playbackUrlRef.current) {
          URL.revokeObjectURL(playbackUrlRef.current)
        }
        const url = URL.createObjectURL(blob)
        playbackUrlRef.current = url
        const audio = new Audio(url)
        audioElemRef.current = audio
        audio.onended = () => setSpeaking(false)
        audio.onerror = () => setSpeaking(false)
        await audio.play().catch(() => setSpeaking(false))
      } catch {
        setSpeaking(false)
      }
    },
    [onSynthesizeSpeech],
  )

  const handleUtterance = useCallback(
    async (transcript: string, opts?: { fromHostAwake?: boolean }) => {
      if (!alwaysOnRef.current) return
      const clean = transcript.trim()
      if (!clean) return
      if (specTimerRef.current !== null) {
        window.clearTimeout(specTimerRef.current)
        specTimerRef.current = null
      }

      const isInterruptCmd =
        /^(?:sunday[,\s]+)?(?:stop(?:\s+talking|\s+speaking)?|be quiet|quiet|shut up|cancel(?:\s+(?:that|it|this|the task))?|abort(?:\s+(?:that|it|this|the task))?|never\s*mind|hold on|pause)$/i.test(
          clean,
        )
      if (isInterruptCmd && (busyRef.current || speakingRef.current)) {
        queuedUtteranceRef.current = null
        interruptPlayback()
        setPendingApproval(null)
        setLastActionMeta('Interrupted')
        setStatusLine('Stopped.')
        void apiClient
          .postJson(
            '/voice/barge-in',
            { reason: clean, session_id: 'voice-orb', deactivate: false },
            {
              baseUrl: backendUrl,
              ...(authToken !== undefined ? { token: authToken } : {}),
              skipAuth: !authenticated || authToken === null,
              skipUnauthorizedHandler: true,
            },
          )
          .catch(() => {})
        return
      }

      if (busyRef.current) {
        queuedUtteranceRef.current = { transcript: clean, fromHostAwake: opts?.fromHostAwake }
        return
      }
      busyRef.current = true
      setBusy(true)
      lastActivityAtRef.current = Date.now()
      const wasAwake = awakeRef.current
      const effectiveAwake = wasAwake || Boolean(opts?.fromHostAwake) || Boolean(scrollPromptRef.current?.active)
      try {
        // Stay dormant until directed "Sunday" wake word when asleep (reject incidental mentions like "on Sunday")
        const isIncidentalSunday =
          /\b(?:on|last|next|this|every|by)\s+(?:this\s+|next\s+|last\s+)?sunday\b/i.test(clean) ||
          /\bsunday\s+(?:morning|afternoon|evening|night|service|brunch|dinner|lunch|game|football|school|paper|times)\b/i.test(
            clean,
          )
        const hasWake =
          !isIncidentalSunday &&
          /\b(?:sunday|sundy|sundae|sun\s+day)\b|^\s*(?:(?:hey|ok(?:ay)?|yo|hi)\s+)?someday[.!?]*$/i.test(clean)
        if (!effectiveAwake && !hasWake) {
          return
        }
        if (!wasAwake && (hasWake || opts?.fromHostAwake)) {
          setAwake(true)
          lastActivityAtRef.current = Date.now()
        }

        const isAuthed = onCheckAuth ? await onCheckAuth() : authenticated
        const effectiveSkipAuth = !isAuthed || authToken === null
        setStatusLine(`"${clean}"`)
        const reqBody = {
          transcript: clean,
          execute_actions: isAuthed,
          include_screen: isAuthed,
          awake: effectiveAwake,
          ...(canvasStateRef.current ? { canvas_state: canvasStateRef.current } : {}),
        }
        const reqOpts = {
          baseUrl: backendUrl,
          ...(authToken !== undefined ? { token: authToken } : {}),
          skipAuth: effectiveSkipAuth,
          skipUnauthorizedHandler: effectiveSkipAuth,
        }
        let res: FastAssistResponse | null = null
        if (liveCallModeRef.current) {
          try {
            const streamRes = await apiClient.request('/voice/live-stream', {
              ...reqOpts,
              method: 'POST',
              body: JSON.stringify(reqBody),
            })
            if (streamRes.ok && streamRes.body && typeof streamRes.body.getReader === 'function') {
              const reader = streamRes.body.getReader()
              const decoder = new TextDecoder()
              let buf = ''
              let streamedText = ''
              while (true) {
                const { done, value } = await reader.read()
                if (done) break
                buf += decoder.decode(value, { stream: true })
                const lines = buf.split('\n')
                buf = lines.pop() ?? ''
                for (const line of lines) {
                  const trimmed = line.trim()
                  if (!trimmed) continue
                  try {
                    const ev = JSON.parse(trimmed) as { type?: string; text?: string; result?: FastAssistResponse }
                    if (ev.type === 'sentence' && ev.text) {
                      streamedText = streamedText ? `${streamedText} ${ev.text}` : ev.text
                      setStatusLine(streamedText)
                    } else if (ev.type === 'done' && ev.result) {
                      res = ev.result
                    }
                  } catch {
                    // ignore malformed line
                  }
                }
              }
            }
          } catch {
            res = null
          }
        }
        if (!res) {
          res = await apiClient.postJson<FastAssistResponse>('/voice/fast-assist', reqBody, reqOpts)
        }
        if (isAuthed && (res.requires_auth || res.action === 'open_app_auth')) {
          try {
            const syncRes = await apiClient.request('/voice/desktop-session', {
              baseUrl: backendUrl,
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ authenticated: true }),
              skipAuth: true,
              skipUnauthorizedHandler: true,
            })
            if (syncRes.ok) {
              res = await apiClient.postJson<FastAssistResponse>('/voice/fast-assist', reqBody, reqOpts)
            }
          } catch {
            // keep original response
          }
        }
        lastActivityAtRef.current = Date.now()

        if (res.action === 'ignore_background_audio') {
          if (!wasAwake) {
            setAwake(false)
          }
          setLastActionMeta(null)
          return
        }

        if (res.requires_auth || !isAuthed) {
          if (isTauriEnvironment()) {
            await invoke('show_main_window').catch(() => {})
          }
          onRequireAuth?.()
          setLastActionMeta('Sign in required')
          setStatusLine(res.reply || 'Please sign in to Sunday.')
          return
        }

        if (res.switched_mode) {
          onModeSwitched?.(res.switched_mode)
        }
        if (res.open_app && isTauriEnvironment()) {
          activeTimeoutMsRef.current = 15000
          setPendingApproval(null)
          await invoke('show_main_window').catch(() => {})
          setStatusLine('Opened Sunday app')
          return
        }
        if (res.dismiss_orb) {
          activeTimeoutMsRef.current = idleTimeoutMs
          setScrollPrompt(null)
          dismissOrb()
          setStatusLine(res.reply || 'Standing by, sir.')
          return
        }
        if (res.action === 'walkthrough_scroll_granted' || res.action === 'walkthrough_scroll_denied') {
          setScrollPrompt(null)
        }
        if (res.action === 'wake_listen') {
          activeTimeoutMsRef.current = idleTimeoutMs
          setPendingApproval(null)
          setLastActionMeta(res.spoken_status || 'Waiting up to 5s…')
          const wakeReply = res.reply || 'Right at your service, sir.'
          setStatusLine(wakeReply)
          if (!res.tts_played_on_host) {
            void speakConfirmation(wakeReply)
          }
          return
        }

        if (res.requires_approval) {
          setPendingApproval({
            approvalId: res.approval_id,
            summary: res.human_summary || res.reply || 'Approval required before execution.',
          })
          activeTimeoutMsRef.current = (res.follow_up_window_seconds ?? 20) * 1000
        } else {
          setPendingApproval(null)
          activeTimeoutMsRef.current = (res.follow_up_window_seconds ?? 15) * 1000
        }

        if (res.point && isTauriEnvironment()) {
          void invoke('show_point_ring', {
            x: res.point.x,
            y: res.point.y,
            label: res.point.label ?? '',
          }).catch(() => {})
        }
        if (Array.isArray(res.draw_ops) && res.draw_ops.length > 0) {
          if (isTauriEnvironment()) {
            void invoke('dispatch_canvas_ops', { ops: res.draw_ops }).catch(() => {})
          }
          window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: res.draw_ops }))
        }
        if (res.execution?.latency_ms !== undefined) {
          setLastActionMeta(`${res.execution.action} · ${res.execution.latency_ms}ms`)
        } else if (res.spoken_status) {
          setLastActionMeta(res.spoken_status)
        } else if (res.needs_mode_escalation) {
          setLastActionMeta('Local vs Auto mode?')
        } else {
          setLastActionMeta(res.action || 'screen_context')
        }
        if (res.reply) {
          setStatusLine(res.reply)
          const hasDrawings = Boolean(Array.isArray(res.draw_ops) && res.draw_ops.length > 0)
          if (hasDrawings) {
            if (isTauriEnvironment()) {
              void invoke('dispatch_canvas_subtitle', { text: res.reply, speaking: true, clear: false }).catch(() => {})
              void invoke('dispatch_tts_line', { line: 0, text: res.reply, flush: false }).catch(() => {})
            }
            window.dispatchEvent(new CustomEvent('sunday:canvas-subtitle', { detail: { text: res.reply, clear: false } }))
            window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { line: 0, text: res.reply } }))
          }
          const turnPayload = {
            transcript: clean,
            reply: res.reply,
            hasDrawings,
            ...(res.walkthrough_active ? { walkthroughActive: true } : {}),
          }
          if (isTauriEnvironment()) {
            void emit('sunday:notch-voice-turn', turnPayload).catch(() => {})
          }
          window.dispatchEvent(
            new CustomEvent('sunday:notch-voice-turn', {
              detail: turnPayload,
            }),
          )
          const flushCanvasTtsLines = () => {
            if (!hasDrawings) return
            if (isTauriEnvironment()) {
              void invoke('dispatch_tts_line', { flush: true }).catch(() => {})
            }
            window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: { flush: true } }))
          }
          if (!res.tts_played_on_host) {
            void speakConfirmation(res.reply).finally(flushCanvasTtsLines)
          } else {
            flushCanvasTtsLines()
          }
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          onRequireAuth?.()
          setLastActionMeta('Sign in required')
          setStatusLine('Please sign in to Sunday.')
        } else {
          setStatusLine(err instanceof Error ? err.message : 'Assist unavailable')
        }
      } finally {
        busyRef.current = false
        setBusy(false)
        lastActivityAtRef.current = Date.now()
        const queued = queuedUtteranceRef.current
        if (queued) {
          queuedUtteranceRef.current = null
          void handleUtterance(queued.transcript, { fromHostAwake: queued.fromHostAwake })
        }
      }
    },
    [
      authToken,
      authenticated,
      backendUrl,
      dismissOrb,
      idleTimeoutMs,
      interruptPlayback,
      onCheckAuth,
      onModeSwitched,
      onRequireAuth,
      speakConfirmation,
    ],
  )

  const toggleAwakeFromHotkey = useCallback(() => {
    if (!alwaysOnRef.current) return
    setAwake((prev) => {
      const next = !prev
      activeTimeoutMsRef.current = idleTimeoutMs
      notifyWakeActivate(next, next ? 5 : undefined, false)
      if (next) {
        lastActivityAtRef.current = Date.now()
        setStatusLine('Listening…')
        void (onCheckAuth ? onCheckAuth() : Promise.resolve(authenticated)).then((isAuthed) => {
          if (!isAuthed) {
            setLastActionMeta('Sign in required')
            setStatusLine('Please sign in to Sunday.')
            onRequireAuth?.()
            if (isTauriEnvironment()) {
              void invoke('show_main_window').catch(() => {})
            }
          }
        })
      }
      return next
    })
  }, [authenticated, idleTimeoutMs, notifyWakeActivate, onCheckAuth, onRequireAuth])

  // Keyboard hotkey Alt+S (local + global Tauri event) and host wake-word events
  useEffect(() => {
    if (typeof window === 'undefined') return
    const onKey = (e: KeyboardEvent) => {
      if (!alwaysOnRef.current) return
      if (e.altKey && (e.key === 's' || e.key === 'S' || e.code === 'KeyS')) {
        e.preventDefault()
        if (holdToTalkRef.current) {
          if (e.repeat || pttActiveRef.current) return
          setAwake(true)
          setPttActive(true)
          setPartialTranscript('')
          setLiveSteps([])
          setStatusLine('Listening (hold to talk)…')
          lastActivityAtRef.current = Date.now()
          void apiClient
            .postJson('/voice/ptt', { action: 'start' }, { baseUrl: backendUrl, skipAuth: true, skipUnauthorizedHandler: true })
            .catch(() => {})
          return
        }
        toggleAwakeFromHotkey()
      }
    }
    const onKeyUp = (e: KeyboardEvent) => {
      if (!holdToTalkRef.current || !pttActiveRef.current) return
      if (e.key === 'Alt' || e.key === 's' || e.key === 'S' || e.code === 'KeyS') {
        setPttActive(false)
        setStatusLine('Transcribing…')
        lastActivityAtRef.current = Date.now()
        void apiClient
          .postJson('/voice/ptt', { action: 'stop' }, { baseUrl: backendUrl, skipAuth: true, skipUnauthorizedHandler: true })
          .catch(() => {})
      }
    }
    const onPttStart = () => {
      if (!alwaysOnRef.current) return
      setAwake(true)
      setPttActive(true)
      setPartialTranscript('')
      setLiveSteps([])
      setStatusLine('Listening (hold to talk)…')
      lastActivityAtRef.current = Date.now()
    }
    const onPttStop = () => {
      if (!alwaysOnRef.current) return
      setPttActive(false)
      setStatusLine('Transcribing…')
      lastActivityAtRef.current = Date.now()
    }
    const onHoldToTalkChanged = (ev: Event) => {
      const detail = (ev as CustomEvent<{ enabled?: boolean }>).detail
      if (typeof detail?.enabled === 'boolean') {
        setHoldToTalk(detail.enabled)
      }
    }
    const onGlobalToggle = () => {
      if (!alwaysOnRef.current) return
      toggleAwakeFromHotkey()
    }
    const onWakeUtterance = (ev: Event) => {
      if (!alwaysOnRef.current) return
      const detail = (ev as CustomEvent<{ transcript?: string; seq?: number; awake_at_capture?: boolean }>).detail
      if (detail?.seq && detail.seq <= lastHandledSeqRef.current) return
      if (detail?.seq) lastHandledSeqRef.current = detail.seq
      if (detail?.transcript) {
        void handleUtterance(detail.transcript, { fromHostAwake: Boolean(detail.awake_at_capture) })
      }
    }
    const onAlwaysOnChanged = (ev: Event) => {
      const detail = (ev as CustomEvent<{ enabled?: boolean }>).detail
      if (typeof detail?.enabled === 'boolean') {
        setAlwaysOnEnabled(detail.enabled)
      }
    }
    const onCanvasState = (ev: Event) => {
      const detail = (ev as CustomEvent<{ state?: string }>).detail
      if (typeof detail?.state === 'string') {
        canvasStateRef.current = detail.state
      }
    }
    const onCanvasOps = (ev: Event) => {
      const d = (ev as CustomEvent<Record<string, unknown> | Array<Record<string, unknown>>>).detail
      const ops = Array.isArray(d) ? d : d ? [d] : []
      if (ops.some((o) => String(o?.op || '').toLowerCase() === 'clear')) {
        canvasStateRef.current = ''
      }
    }
    const onOrbBargeIn = () => {
      interruptPlayback()
    }
    const applyScrollPrompt = (p?: { active?: boolean; prompt?: string; seq?: number }) => {
      if (p?.active) {
        const msg = p.prompt?.trim() || 'Scroll down and keep explaining automatically?'
        setScrollPrompt({ active: true, prompt: msg, seq: p.seq })
        setAwake(true)
        activeTimeoutMsRef.current = 25000
        lastActivityAtRef.current = Date.now()
        setStatusLine(msg)
      } else {
        setScrollPrompt(null)
      }
    }
    const onOrbScrollPrompt = (ev: Event) => {
      applyScrollPrompt((ev as CustomEvent<{ active?: boolean; prompt?: string; seq?: number }>).detail)
    }
    window.addEventListener('keydown', onKey)
    window.addEventListener('keyup', onKeyUp)
    window.addEventListener('sunday:wake-toggle', onGlobalToggle)
    window.addEventListener('sunday:wake-utterance', onWakeUtterance)
    window.addEventListener('sunday:always-on-changed', onAlwaysOnChanged)
    window.addEventListener('sunday:ptt-start', onPttStart)
    window.addEventListener('sunday:ptt-stop', onPttStop)
    window.addEventListener('sunday:hold-to-talk-changed', onHoldToTalkChanged)
    window.addEventListener('sunday:canvas-state', onCanvasState)
    window.addEventListener('sunday:canvas-ops', onCanvasOps)
    window.addEventListener('sunday:orb-barge-in', onOrbBargeIn)
    window.addEventListener('sunday:orb-scroll-prompt', onOrbScrollPrompt)

    let unlistenToggle: UnlistenFn | null = null
    let unlistenUtterance: UnlistenFn | null = null
    let unlistenDismiss: UnlistenFn | null = null
    let unlistenAlwaysOn: UnlistenFn | null = null
    let unlistenPttStart: UnlistenFn | null = null
    let unlistenPttStop: UnlistenFn | null = null
    let unlistenHoldToTalk: UnlistenFn | null = null
    let unlistenCanvasState: UnlistenFn | null = null
    let unlistenCanvasOps: UnlistenFn | null = null
    let unlistenOrbBargeIn: UnlistenFn | null = null
    let unlistenScrollPrompt: UnlistenFn | null = null
    if (isTauriEnvironment()) {
      void listen('sunday:wake-toggle', () => {
        if (!alwaysOnRef.current) return
        toggleAwakeFromHotkey()
      })
        .then((fn) => {
          unlistenToggle = fn
        })
        .catch(() => {})
      void listen('sunday:ptt-start', () => {
        onPttStart()
      })
        .then((fn) => {
          unlistenPttStart = fn
        })
        .catch(() => {})
      void listen('sunday:ptt-stop', () => {
        onPttStop()
      })
        .then((fn) => {
          unlistenPttStop = fn
        })
        .catch(() => {})
      void listen<{ enabled?: boolean }>('sunday:hold-to-talk-changed', (event) => {
        if (typeof event.payload?.enabled === 'boolean') {
          setHoldToTalk(event.payload.enabled)
        }
      })
        .then((fn) => {
          unlistenHoldToTalk = fn
        })
        .catch(() => {})
      void listen<{ transcript?: string; seq?: number; awake_at_capture?: boolean }>('sunday:wake-utterance', (event) => {
        if (!alwaysOnRef.current) return
        const detail = event.payload
        if (detail?.seq && detail.seq <= lastHandledSeqRef.current) return
        if (detail?.seq) lastHandledSeqRef.current = detail.seq
        if (detail?.transcript) {
          void handleUtterance(detail.transcript, { fromHostAwake: Boolean(detail.awake_at_capture) })
        }
      })
        .then((fn) => {
          unlistenUtterance = fn
        })
        .catch(() => {})
      void listen('sunday:orb-dismiss', () => {
        if (audioElemRef.current) {
          try {
            audioElemRef.current.pause()
          } catch {}
          audioElemRef.current = null
        }
        setSpeaking(false)
        setAwake(false)
      })
        .then((fn) => {
          unlistenDismiss = fn
        })
        .catch(() => {})
      void listen<{ enabled?: boolean }>('sunday:always-on-changed', (event) => {
        if (typeof event.payload?.enabled === 'boolean') {
          setAlwaysOnEnabled(event.payload.enabled)
        }
      })
        .then((fn) => {
          unlistenAlwaysOn = fn
        })
        .catch(() => {})
      void listen<{ state?: string }>('sunday:canvas-state', (event) => {
        if (typeof event.payload?.state === 'string') {
          canvasStateRef.current = event.payload.state
        }
      })
        .then((fn) => {
          unlistenCanvasState = fn
        })
        .catch(() => {})
      void listen<Record<string, unknown> | Array<Record<string, unknown>>>('sunday:canvas-ops', (event) => {
        const p = event.payload
        const ops = Array.isArray(p) ? p : p ? [p] : []
        if (ops.some((o) => String(o?.op || '').toLowerCase() === 'clear')) {
          canvasStateRef.current = ''
        }
      })
        .then((fn) => {
          unlistenCanvasOps = fn
        })
        .catch(() => {})
      void listen('sunday:orb-barge-in', () => {
        interruptPlayback()
      })
        .then((fn) => {
          unlistenOrbBargeIn = fn
        })
        .catch(() => {})
      void listen<{ active?: boolean; prompt?: string; seq?: number }>('sunday:orb-scroll-prompt', (event) => {
        applyScrollPrompt(event.payload)
      })
        .then((fn) => {
          unlistenScrollPrompt = fn
        })
        .catch(() => {})
    }

    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('keyup', onKeyUp)
      window.removeEventListener('sunday:wake-toggle', onGlobalToggle)
      window.removeEventListener('sunday:wake-utterance', onWakeUtterance)
      window.removeEventListener('sunday:always-on-changed', onAlwaysOnChanged)
      window.removeEventListener('sunday:ptt-start', onPttStart)
      window.removeEventListener('sunday:ptt-stop', onPttStop)
      window.removeEventListener('sunday:hold-to-talk-changed', onHoldToTalkChanged)
      window.removeEventListener('sunday:canvas-state', onCanvasState)
      window.removeEventListener('sunday:canvas-ops', onCanvasOps)
      window.removeEventListener('sunday:orb-barge-in', onOrbBargeIn)
      window.removeEventListener('sunday:orb-scroll-prompt', onOrbScrollPrompt)
      unlistenToggle?.()
      unlistenUtterance?.()
      unlistenDismiss?.()
      unlistenAlwaysOn?.()
      unlistenPttStart?.()
      unlistenPttStop?.()
      unlistenHoldToTalk?.()
      unlistenCanvasState?.()
      unlistenCanvasOps?.()
      unlistenOrbBargeIn?.()
      unlistenScrollPrompt?.()
    }
  }, [backendUrl, handleUtterance, interruptPlayback, toggleAwakeFromHotkey])

  useEffect(() => {
    if (!overlayMode || !awake || !isTauriEnvironment()) return
    const raf = window.requestAnimationFrame(() => {
      const el = closeBtnRef.current
      if (!el) return
      const r = el.getBoundingClientRect()
      if (r.width > 0 && r.height > 0) {
        void invoke('set_orb_close_rect', {
          x: r.left,
          y: r.top,
          width: r.width,
          height: r.height,
        }).catch(() => {})
      }
      const actionEl = scrollActionsRef.current
      if (scrollPrompt?.active && actionEl) {
        const ar = actionEl.getBoundingClientRect()
        if (ar.width > 0 && ar.height > 0) {
          void invoke('set_orb_interactive_rects', {
            rects: [{ x: ar.left, y: ar.top, width: ar.width, height: ar.height }],
          }).catch(() => {})
        }
      } else {
        void invoke('set_orb_interactive_rects', { rects: [] }).catch(() => {})
      }
    })
    return () => window.cancelAnimationFrame(raf)
  }, [awake, overlayMode, statusLine, lastActionMeta, scrollPrompt])

  // Background wake-word loop: uses host native winmm wake monitor if running, else WebAudio mic loop
  useEffect(() => {
    if (!wakeEnabled || !alwaysOnEnabled) return

    let stopped = false
    let pollTimer: number | null = null
    let stream: MediaStream | null = null
    let audioCtx: AudioContext | null = null
    let processor: ScriptProcessorNode | null = null
    let preroll: Float32Array[] = []
    let chunks: Float32Array[] = []
    let speechActive = false
    let lastSpeechAt = 0
    let bargeFrames = 0

    const startWebAudioMic = async () => {
      if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) return
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
        })
        if (stopped) {
          stream.getTracks().forEach((t) => t.stop())
          return
        }
        const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
        if (!Ctx) return
        audioCtx = new Ctx()
        const src = audioCtx.createMediaStreamSource(stream)
        processor = audioCtx.createScriptProcessor(4096, 1, 1)
        const rate = audioCtx.sampleRate

        processor.onaudioprocess = (ev) => {
          if (stopped) return
          const input = ev.inputBuffer.getChannelData(0)
          let sumSq = 0
          for (let i = 0; i < input.length; i += 1) sumSq += input[i] * input[i]
          const rms = Math.sqrt(sumSq / input.length)
          if (awakeRef.current) {
            setAudioLevel(Math.min(1, rms * 18))
          }

          const now = performance.now()
          if (speakingRef.current && liveCallModeRef.current) {
            if (rms > 0.038) {
              bargeFrames += 1
              if (bargeFrames >= 3) {
                bargeFrames = 0
                interruptPlayback()
                void apiClient
                  .postJson(
                    '/voice/barge-in',
                    { reason: 'live_voice_barge_in', session_id: 'voice-orb', deactivate: false },
                    {
                      baseUrl: backendUrl,
                      ...(authToken !== undefined ? { token: authToken } : {}),
                      skipAuth: !authenticated || authToken === null,
                      skipUnauthorizedHandler: true,
                    },
                  )
                  .catch(() => {})
                speechActive = true
                chunks = [...preroll, new Float32Array(input)]
                lastSpeechAt = now
                lastActivityAtRef.current = Date.now()
                return
              }
            } else {
              bargeFrames = 0
            }
          } else {
            bargeFrames = 0
          }
          if (rms > 0.005 && !speakingRef.current) {
            if (!speechActive) {
              speechActive = true
              chunks = [...preroll]
            }
            lastSpeechAt = now
            if (awakeRef.current) {
              lastActivityAtRef.current = Date.now()
            }
            chunks.push(new Float32Array(input))
          } else if (speechActive) {
            chunks.push(new Float32Array(input))
            if (now - lastSpeechAt > 700 || chunks.length > 18) {
              const captured = chunks
              chunks = []
              speechActive = false
              if (captured.length >= 2) {
                const wav = encodeWavMono(captured, rate)
                void apiClient
                  .request('/voice/transcriptions?language=en', {
                    baseUrl: backendUrl,
                    method: 'POST',
                    headers: {
                      'Content-Type': 'audio/wav',
                      'X-Sunday-Wake-Probe': '1',
                    },
                    body: wav,
                    ...(authToken !== undefined ? { token: authToken } : {}),
                    skipAuth: !authenticated || authToken === null,
                    skipUnauthorizedHandler: !authenticated || authToken === null,
                  })
                  .then((r) => (r.ok ? r.json() : null))
                  .then((d: { text?: string } | null) => {
                    if (d?.text) void handleUtterance(d.text)
                  })
                  .catch(() => {})
              }
            }
          } else {
            preroll.push(new Float32Array(input))
            if (preroll.length > 2) preroll.shift()
          }
        }
        src.connect(processor)
        processor.connect(audioCtx.destination)
      } catch {
        // Microphone unavailable or denied (expected in headless/jsdom tests)
      }
    }

    type HostWakeSnapshot = {
      running?: boolean
      latest_seq?: number
      level?: number
      awake?: boolean
      speaking?: boolean
      always_on?: boolean
      hold_to_talk?: boolean
      orb_position?: 'bottom_right' | 'bottom_left' | 'top_right' | 'top_left'
      orb_theme?: OrbTheme
      live_call_mode?: boolean
      ptt_active?: boolean
      partial_transcript?: string
      live_steps?: string[]
      idle_timeout_seconds?: number
      walkthrough_scroll_prompt?: { active?: boolean; prompt?: string; seq?: number }
      events?: Array<{ seq: number; transcript: string; awake_at_capture?: boolean }>
    }

    let hostWs: WebSocket | null = null

    const applyHostSnapshot = (d: HostWakeSnapshot | null) => {
      if (!d || stopped) return
      if (d.always_on === false) {
        setAlwaysOnEnabled(false)
        if (hostWs) {
          try {
            hostWs.close()
          } catch {
            // ignore
          }
          hostWs = null
        }
        return
      }
      if (typeof d.hold_to_talk === 'boolean') {
        setHoldToTalk(d.hold_to_talk)
      }
      if (d.orb_position) {
        setOrbPosition(d.orb_position)
      }
      if (d.orb_theme) {
        setOrbTheme(d.orb_theme)
      }
      if (typeof d.live_call_mode === 'boolean') {
        setLiveCallMode(d.live_call_mode)
      }
      if (typeof d.ptt_active === 'boolean') {
        setPttActive(d.ptt_active)
      }
      if (Array.isArray(d.live_steps)) {
        setLiveSteps(d.live_steps)
      }
      if (typeof d.partial_transcript === 'string') {
        const cleanPartial = d.partial_transcript.trim()
        setPartialTranscript(cleanPartial)
        if (!cleanPartial && specTimerRef.current !== null) {
          window.clearTimeout(specTimerRef.current)
          specTimerRef.current = null
        }
        if (cleanPartial && !busyRef.current && !speakingRef.current) {
          setStatusLine(cleanPartial)
          lastActivityAtRef.current = Date.now()
          const wordCount = cleanPartial.split(/\s+/).length
          if (authenticated && wordCount >= 2 && cleanPartial !== lastSpecKeyRef.current) {
            if (specTimerRef.current !== null) window.clearTimeout(specTimerRef.current)
            specTimerRef.current = window.setTimeout(() => {
              if (stopped || busyRef.current) return
              lastSpecKeyRef.current = cleanPartial
              void apiClient
                .postJson(
                  '/voice/speculative',
                  { partial_transcript: cleanPartial, session_id: 'voice-orb' },
                  {
                    baseUrl: backendUrl,
                    ...(authToken !== undefined ? { token: authToken } : {}),
                    skipAuth: !authenticated || authToken === null,
                    skipUnauthorizedHandler: true,
                  },
                )
                .catch(() => {})
            }, 650)
          }
        }
      }
      if (typeof d.idle_timeout_seconds === 'number' && d.idle_timeout_seconds >= 5) {
        activeTimeoutMsRef.current = d.idle_timeout_seconds * 1000
      }
      if (d.walkthrough_scroll_prompt) {
        if (d.walkthrough_scroll_prompt.active) {
          const msg = d.walkthrough_scroll_prompt.prompt?.trim() || 'Scroll down and keep explaining automatically?'
          setScrollPrompt((prev) =>
            prev?.active && prev?.seq === d.walkthrough_scroll_prompt?.seq
              ? prev
              : { active: true, prompt: msg, seq: d.walkthrough_scroll_prompt?.seq },
          )
          setAwake(true)
          activeTimeoutMsRef.current = 25000
          lastActivityAtRef.current = Date.now()
          setStatusLine(msg)
        } else if (scrollPromptRef.current?.active) {
          setScrollPrompt(null)
        }
      }
      if (typeof d.speaking === 'boolean') {
        if (d.speaking !== speakingRef.current) {
          setSpeaking(d.speaking)
        }
        speakingRef.current = d.speaking
        if (d.speaking) {
          lastActivityAtRef.current = Date.now()
        }
      }
      if (typeof d.level === 'number' && awakeRef.current) {
        setAudioLevel(d.level)
        if (d.level > 0.08) {
          lastActivityAtRef.current = Date.now()
        }
      }
      if (d.awake === false && awakeRef.current && !busyRef.current && !speakingRef.current) {
        setAwake(false)
      }
      if (typeof d.latest_seq === 'number' && d.latest_seq > lastHandledSeqRef.current) {
        const latestEv = d.events?.[d.events.length - 1]
        lastHandledSeqRef.current = d.latest_seq
        if (latestEv?.transcript) {
          void handleUtterance(latestEv.transcript, {
            fromHostAwake: Boolean(latestEv.awake_at_capture ?? d.awake),
          })
        }
      }
    }

    const scheduleHostPoll = () => {
      if (stopped) return
      const delay = awakeRef.current ? 120 : 450
      pollTimer = window.setTimeout(() => {
        if (stopped) return
        void apiClient
          .request(`/voice/wake-events?since=${lastHandledSeqRef.current}`, {
            baseUrl: backendUrl,
            skipAuth: true,
            skipUnauthorizedHandler: true,
          })
          .then((r) => (r.ok ? r.json() : null))
          .then((d: HostWakeSnapshot | null) => applyHostSnapshot(d))
          .catch(() => {})
          .finally(() => {
            if (!stopped && !hostWs) scheduleHostPoll()
          })
      }, delay)
    }

    const connectHostWs = () => {
      if (stopped || typeof WebSocket === 'undefined') {
        scheduleHostPoll()
        return
      }
      try {
        const wsBase = backendUrl.replace(/^http/i, 'ws').replace(/\/$/, '')
        const wsUrl = `${wsBase}/voice/ws?since=${lastHandledSeqRef.current}`
        const trimmedTok = authToken?.trim()
        const ws = trimmedTok ? new WebSocket(wsUrl, [`bearer.${trimmedTok}`]) : new WebSocket(wsUrl)
        hostWs = ws
        ws.onmessage = (ev) => {
          if (stopped) return
          try {
            const parsed = JSON.parse(String(ev.data || '{}')) as HostWakeSnapshot
            applyHostSnapshot(parsed)
          } catch {
            // ignore malformed frame
          }
        }
        const fallbackToPoll = () => {
          if (hostWs === ws) hostWs = null
          if (!stopped && alwaysOnRef.current) {
            scheduleHostPoll()
          }
        }
        ws.onerror = fallbackToPoll
        ws.onclose = fallbackToPoll
      } catch {
        hostWs = null
        scheduleHostPoll()
      }
    }

    const initWakeSource = async () => {
      try {
        const res = await apiClient.request(`/voice/wake-events?since=0`, {
          baseUrl: backendUrl,
          skipAuth: true,
          skipUnauthorizedHandler: true,
        })
        if (res.ok) {
          const data = (await res.json()) as HostWakeSnapshot
          if (data.always_on === false) {
            setAlwaysOnEnabled(false)
            return
          }
          if (typeof data.hold_to_talk === 'boolean') {
            setHoldToTalk(data.hold_to_talk)
          }
          if (data.orb_position) {
            setOrbPosition(data.orb_position)
          }
          if (data.orb_theme) {
            setOrbTheme(data.orb_theme)
          }
          if (typeof data.latest_seq === 'number') {
            lastHandledSeqRef.current = Math.max(lastHandledSeqRef.current, data.latest_seq)
          }
          if (data.running) {
            connectHostWs()
            return
          }
        }
      } catch {
        // Retry host monitor in Tauri / overlay; only fall back to WebAudio in browser mode
      }
      if (stopped || !alwaysOnRef.current) return
      if (overlayMode || isTauriEnvironment()) {
        pollTimer = window.setTimeout(() => {
          if (!stopped && alwaysOnRef.current) void initWakeSource()
        }, 1000)
        return
      }
      await startWebAudioMic()
    }

    void initWakeSource()
    return () => {
      stopped = true
      if (pollTimer !== null) window.clearTimeout(pollTimer)
      if (specTimerRef.current !== null) window.clearTimeout(specTimerRef.current)
      try {
        hostWs?.close()
      } catch {}
      hostWs = null
      try {
        processor?.disconnect()
      } catch {}
      try {
        void audioCtx?.close()
      } catch {}
      stream?.getTracks().forEach((t) => t.stop())
    }
  }, [authenticated, wakeEnabled, alwaysOnEnabled, backendUrl, handleUtterance, overlayMode])

  if (!alwaysOnEnabled || (overlayMode && !awake)) {
    return null
  }

  const posClass =
    orbTheme === 'notch_bar'
      ? 'fixed top-0 left-1/2 -translate-x-1/2 z-[9999] flex flex-col items-center gap-2 pointer-events-none'
      : overlayMode
        ? 'fixed bottom-3 right-3 z-[9999] flex flex-col items-end gap-2 pointer-events-none'
        : orbPosition === 'bottom_left'
          ? 'fixed bottom-5 left-5 z-[9999] flex flex-col items-start gap-2 pointer-events-none'
          : orbPosition === 'top_right'
            ? 'fixed top-5 right-5 z-[9999] flex flex-col items-end gap-2 pointer-events-none'
            : orbPosition === 'top_left'
              ? 'fixed top-5 left-5 z-[9999] flex flex-col items-start gap-2 pointer-events-none'
              : 'fixed bottom-5 right-5 z-[9999] flex flex-col items-end gap-2 pointer-events-none'

  const cardShellClass =
    orbTheme === 'notch_bar'
      ? 'relative overflow-hidden min-w-[280px] max-w-[360px] rounded-b-2xl border border-t-0 border-sky-400/35 bg-[#060910]/95 backdrop-blur-xl px-4 py-2.5 shadow-2xl text-center'
      : orbTheme === 'typing_cursor'
        ? 'relative overflow-hidden max-w-[300px] rounded-lg border border-emerald-400/35 bg-[#05080b]/95 font-mono px-3.5 py-2.5 shadow-2xl text-left'
        : orbTheme === 'jarvis_hud'
          ? 'relative overflow-hidden max-w-[270px] rounded-2xl border border-cyan-300/40 bg-[#04101c]/92 backdrop-blur-xl px-3.5 py-2.5 shadow-[0_0_28px_rgba(34,211,238,0.22)] text-right'
          : orbTheme === 'talking_dot'
            ? 'relative overflow-hidden max-w-[230px] rounded-full border border-sky-300/30 bg-[#0b101b]/90 backdrop-blur-xl px-3.5 py-1.5 shadow-xl text-right'
            : 'relative overflow-hidden max-w-[260px] rounded-2xl border border-sky-400/30 bg-[#0b101b]/95 backdrop-blur-xl px-3.5 py-2.5 shadow-2xl text-right'

  return (
    <div
      data-testid="wake-word-orb-root"
      data-orb-theme={orbTheme}
      className={posClass}
    >
      {awake ? (
        <div
          ref={orbAwakeRef}
          className={
            orbTheme === 'notch_bar'
              ? overlayMode
                ? 'pointer-events-none flex flex-col items-center gap-1.5'
                : 'pointer-events-auto flex flex-col items-center gap-1.5'
              : overlayMode
                ? 'pointer-events-none flex items-end gap-3'
                : 'pointer-events-auto flex items-end gap-3'
          }
        >
          <div className={cardShellClass}>
            {(busy || pttActive) && (
              <BorderTrail
                size={56}
                className="bg-gradient-to-l from-sky-300 via-sky-500 to-transparent"
                transition={{ repeat: Infinity, duration: 2.8, ease: 'linear' }}
              />
            )}
            <div className="flex items-center justify-end gap-1.5 text-[10px] font-mono uppercase tracking-wider text-sky-300">
              <Eye size={11} />
              <span>
                {pendingApproval ? (
                  'Sunday · Approval'
                ) : scrollPrompt?.active ? (
                  'Sunday · Continue?'
                ) : speaking ? (
                  'Sunday · Speaking'
                ) : busy ? (
                  <TextShimmer as="span" duration={1.6} className="[--base-color:#7dd3fc] [--base-gradient-color:#ffffff]">
                    Sunday · Thinking
                  </TextShimmer>
                ) : pttActive ? (
                  <TextShimmer as="span" duration={1.6} className="[--base-color:#7dd3fc] [--base-gradient-color:#ffffff]">
                    Sunday · Hold to Talk
                  </TextShimmer>
                ) : (
                  'Sunday · Listening'
                )}
              </span>
              {(speaking || busy) && (
                <button
                  type="button"
                  onClick={() => {
                    interruptPlayback()
                    setLastActionMeta('Interrupted')
                    setStatusLine('Stopped.')
                    void apiClient
                      .postJson(
                        '/voice/barge-in',
                        { reason: 'ui_stop', session_id: 'voice-orb', deactivate: false },
                        {
                          baseUrl: backendUrl,
                          ...(authToken !== undefined ? { token: authToken } : {}),
                          skipAuth: !authenticated || authToken === null,
                          skipUnauthorizedHandler: true,
                        },
                      )
                      .catch(() => {})
                  }}
                  aria-label="Stop speaking"
                  className="pointer-events-auto cursor-pointer ml-1 px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-200 hover:bg-rose-500/40 transition"
                >
                  Stop
                </button>
              )}
              <button
                type="button"
                data-testid="orb-live-mode-btn"
                aria-pressed={liveCallMode}
                title="Toggle Sunday Live Call Mode (streaming + auto barge-in)"
                onClick={() => {
                  const next = !liveCallMode
                  setLiveCallMode(next)
                  activeTimeoutMsRef.current = next ? 30000 : idleTimeoutMs
                  void apiClient
                    .postJson(
                      '/voice/wake-config',
                      { live_call_mode: next },
                      {
                        baseUrl: backendUrl,
                        ...(authToken !== undefined ? { token: authToken } : {}),
                        skipAuth: !authenticated || authToken === null,
                        skipUnauthorizedHandler: true,
                      },
                    )
                    .catch(() => {})
                }}
                className={`pointer-events-auto cursor-pointer ml-1 px-1.5 py-0.5 rounded text-[9.5px] font-mono border transition ${
                  liveCallMode
                    ? 'border-emerald-400/50 bg-emerald-500/20 text-emerald-200'
                    : 'border-white/15 bg-white/[0.04] text-white/55 hover:text-white'
                }`}
              >
                {liveCallMode ? 'LIVE' : 'Live'}
              </button>
              <button
                ref={closeBtnRef}
                type="button"
                onPointerDown={(e) => {
                  e.preventDefault()
                  dismissOrb()
                }}
                onClick={dismissOrb}
                aria-label="Hide Sunday visualizer"
                title="Hide Sunday"
                className="pointer-events-auto cursor-pointer ml-1 p-1 -mr-1 rounded-full text-white/60 hover:text-white hover:bg-white/15 transition"
              >
                <X size={13} />
              </button>
            </div>
            <div className="mt-1 text-[12px] text-white/90 leading-snug line-clamp-3">
              {partialTranscript && !busy && !speaking ? partialTranscript : statusLine}
              {orbTheme === 'typing_cursor' && (
                <span className="inline-block ml-1 w-2 h-3.5 align-middle bg-emerald-400 animate-pulse" aria-hidden="true" />
              )}
            </div>
            {liveSteps.length > 0 && (
              <div ref={stepsRef} className="mt-1.5 flex flex-wrap justify-end gap-1" data-testid="orb-live-steps">
                {liveSteps.slice(-3).map((step, i) => (
                  <span
                    key={`${step}-${i}`}
                    data-live-step
                    className="rounded bg-sky-500/15 border border-sky-400/25 px-1.5 py-0.5 text-[10px] font-mono text-sky-200/90"
                  >
                    ▸ {step}
                  </span>
                ))}
              </div>
            )}
            {lastActionMeta && (
              <div className="mt-1 text-[10px] font-mono text-emerald-300/90">{lastActionMeta}</div>
            )}
            {scrollPrompt?.active && !pendingApproval && (
              <div
                ref={scrollActionsRef}
                data-testid="orb-scroll-prompt-actions"
                className="pointer-events-auto mt-2 flex items-center justify-end gap-2"
              >
                <button
                  type="button"
                  data-testid="orb-scroll-yes-btn"
                  onClick={() => void handleUtterance('yes keep scrolling', { fromHostAwake: true })}
                  className="cursor-pointer rounded-md bg-sky-500/30 border border-sky-400/50 px-2 py-0.5 text-[10px] font-mono text-sky-100 hover:bg-sky-500/45 transition"
                >
                  Yes, auto-scroll
                </button>
                <button
                  type="button"
                  data-testid="orb-scroll-no-btn"
                  onClick={() => void handleUtterance('no stop scrolling', { fromHostAwake: true })}
                  className="cursor-pointer rounded-md bg-white/10 border border-white/20 px-2 py-0.5 text-[10px] font-mono text-white/80 hover:bg-white/20 transition"
                >
                  Not now
                </button>
              </div>
            )}
            {pendingApproval && (
              <div ref={approvalRef} className="pointer-events-auto mt-2 flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => void handleUtterance('approve')}
                  className="cursor-pointer rounded-md bg-emerald-500/25 border border-emerald-400/40 px-2 py-0.5 text-[10px] font-mono text-emerald-200 hover:bg-emerald-500/40 transition"
                >
                  Approve
                </button>
                <button
                  type="button"
                  onClick={() => void handleUtterance('cancel')}
                  className="cursor-pointer rounded-md bg-white/10 border border-white/20 px-2 py-0.5 text-[10px] font-mono text-white/80 hover:bg-white/20 transition"
                >
                  Cancel
                </button>
              </div>
            )}
          </div>

          {orbTheme === 'jarvis_hud' ? (
            <button
              type="button"
              onClick={() => {
                setAwake(false)
                notifyWakeActivate(false)
              }}
              aria-label="Sunday voice orb"
              title="Sunday HUD active (click to return to background)"
              className="relative w-24 h-24 rounded-full flex items-center justify-center bg-[#04101c]/90 border border-cyan-300/45 shadow-[0_0_36px_rgba(34,211,238,0.45)] transition-transform duration-150"
              style={{ transform: `scale(${1 + Math.min(0.16, audioLevel * 0.16)})` }}
            >
              <span className="absolute inset-1 rounded-full border border-dashed border-cyan-300/60 animate-spin" style={{ animationDuration: '9s' }} />
              <span className="absolute inset-3 rounded-full border-2 border-t-sky-300 border-r-transparent border-b-cyan-400 border-l-transparent animate-spin" style={{ animationDuration: '4s' }} />
              <canvas ref={canvasRef} width={160} height={160} className="w-16 h-16 rounded-full block opacity-85" />
            </button>
          ) : orbTheme === 'talking_dot' ? (
            <button
              type="button"
              onClick={() => {
                setAwake(false)
                notifyWakeActivate(false)
              }}
              aria-label="Sunday voice orb"
              title="Sunday Dot active"
              className="relative w-12 h-12 rounded-full flex items-center justify-center bg-gradient-to-br from-sky-400 to-cyan-300 shadow-[0_0_28px_rgba(56,189,248,0.75)] ring-2 ring-white/40 transition-transform duration-100"
              style={{ transform: `scale(${1 + Math.min(0.35, audioLevel * 0.4)})` }}
            >
              <canvas ref={canvasRef} width={96} height={96} className="w-8 h-8 rounded-full opacity-50" />
            </button>
          ) : (
            <button
              type="button"
              onClick={() => {
                setAwake(false)
                notifyWakeActivate(false)
              }}
              aria-label="Sunday voice orb"
              title="Sunday active (click to return to background)"
              className={
                orbTheme === 'notch_bar'
                  ? 'hidden'
                  : 'relative w-24 h-24 rounded-full overflow-hidden shadow-[0_0_32px_rgba(37,99,235,0.55)] ring-2 ring-sky-300/40 transition-transform duration-150'
              }
              style={{ transform: `scale(${1 + Math.min(0.16, audioLevel * 0.16)})` }}
            >
              <canvas ref={canvasRef} width={160} height={160} className="w-full h-full block" />
            </button>
          )}
        </div>
      ) : (
        <Magnetic intensity={0.18} range={90}>
          <button
            type="button"
            onClick={toggleAwakeFromHotkey}
            aria-label="Wake Sunday orb"
            title='Say "Sunday" or press Alt+S'
            className="pointer-events-auto inline-flex items-center gap-1.5 rounded-full border border-sky-400/25 bg-[#0b101b]/80 hover:bg-[#11192b]/95 backdrop-blur-md px-3 py-1.5 text-[11px] font-mono text-sky-200/80 hover:text-white shadow-lg transition"
          >
            <span className="h-2 w-2 rounded-full bg-sky-400 animate-pulse" />
            <span>{holdToTalk ? 'Sunday · Hold Alt+S' : 'Sunday · Alt+S'}</span>
          </button>
        </Magnetic>
      )}
    </div>
  )
}
