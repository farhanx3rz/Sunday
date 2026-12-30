import React, { useEffect, useRef, useState } from 'react'
import { ArrowUp, Loader2, Square, X } from 'lucide-react'
import { apiRequest } from '../api/apiClient'
import {
  cancelNativeSpeech,
  isNativeAndroid,
  isNativeSpeechAvailable,
  startNativeSpeech,
  stopNativeSpeech,
  subscribeNativeSpeech,
} from '../lib/nativeBridge'

export interface VoicePreferences {
  autoSpeak: boolean
  language: string
  preferPhoneMic: boolean
}

const VOICE_PREFS_KEY = 'sunday_mobile_voice_prefs'

export function getVoicePreferences(): VoicePreferences {
  try {
    const raw =
      (typeof window !== 'undefined' && window.localStorage?.getItem(VOICE_PREFS_KEY)) ||
      (typeof window !== 'undefined' && window.sessionStorage?.getItem(VOICE_PREFS_KEY)) ||
      null
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<VoicePreferences>
      return {
        autoSpeak: Boolean(parsed.autoSpeak),
        language: typeof parsed.language === 'string' && parsed.language ? parsed.language : 'en',
        preferPhoneMic: parsed.preferPhoneMic !== false,
      }
    }
  } catch {
    // ignore storage errors
  }
  return { autoSpeak: false, language: 'en', preferPhoneMic: true }
}

export function setVoicePreferences(patch: Partial<VoicePreferences>): VoicePreferences {
  const next = { ...getVoicePreferences(), ...patch }
  const serialized = JSON.stringify(next)
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(VOICE_PREFS_KEY, serialized)
    }
    if (typeof window !== 'undefined' && window.sessionStorage) {
      window.sessionStorage.setItem(VOICE_PREFS_KEY, serialized)
    }
  } catch {
    // ignore storage errors
  }
  return next
}

/** Encode PCM Float32 buffers into 16-bit mono WAV (44-byte header). */
export function encodeWavBlob(buffers: Float32Array[], sampleRate: number): Blob {
  const frames = buffers.reduce((total, item) => total + item.length, 0)
  const bytes = new ArrayBuffer(44 + frames * 2)
  const view = new DataView(bytes)
  const write = (offset: number, value: string) =>
    [...value].forEach((ch, idx) => view.setUint8(offset + idx, ch.charCodeAt(0)))
  write(0, 'RIFF')
  view.setUint32(4, 36 + frames * 2, true)
  write(8, 'WAVE')
  write(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  write(36, 'data')
  view.setUint32(40, frames * 2, true)
  let cursor = 44
  for (const buf of buffers) {
    for (const sample of buf) {
      view.setInt16(cursor, Math.max(-1, Math.min(1, sample)) * 0x7fff, true)
      cursor += 2
    }
  }
  return new Blob([bytes], { type: 'audio/wav' })
}

let _ttsAudioCtx: AudioContext | null = null
let _ttsSource: AudioBufferSourceNode | null = null
let _ttsAnalyser: AnalyserNode | null = null
let _ttsFreqBuf: Uint8Array<ArrayBuffer> | null = null
let _ttsHtmlAudio: HTMLAudioElement | null = null
let _ttsAbort: AbortController | null = null
let _ttsStopToken = 0

export function sampleTtsWaveBars(barCount = 20, phase = 0): number[] {
  const heights: number[] = []
  if (_ttsAnalyser && _ttsAudioCtx && _ttsAudioCtx.state === 'running') {
    const bins = _ttsAnalyser.frequencyBinCount
    if (!_ttsFreqBuf || _ttsFreqBuf.length !== bins) {
      _ttsFreqBuf = new Uint8Array(new ArrayBuffer(bins))
    }
    _ttsAnalyser.getByteFrequencyData(_ttsFreqBuf)
    for (let i = 0; i < barCount; i++) {
      const bin = Math.min(bins - 1, Math.floor((i * Math.max(1, bins - 4)) / barCount))
      const energy = _ttsFreqBuf[bin] / 255
      const center = 1 - Math.abs((i / Math.max(1, barCount - 1)) * 2 - 1) * 0.35
      const carrier = 0.22 * (0.5 + 0.5 * Math.sin(phase * 0.35 + i * 0.6))
      const norm = Math.min(1, Math.max(0.08, energy * 1.15 * center + carrier))
      heights.push(Math.round(5 + norm * 21))
    }
    return heights
  }
  for (let i = 0; i < barCount; i++) {
    const center = 1 - Math.abs((i / Math.max(1, barCount - 1)) * 2 - 1) * 0.42
    const wave =
      0.5 + 0.5 * Math.sin(phase * 0.34 + i * 0.58) * Math.cos(phase * 0.16 - i * 0.28)
    heights.push(Math.round(5 + (0.2 + 0.8 * wave * center) * 20))
  }
  return heights
}

function splitSpeechChunks(text: string, maxLen = 220): string[] {
  const clean = text.replace(/[`*_#>-]/g, ' ').replace(/\s+/g, ' ').trim()
  if (!clean) return []
  const sentences = clean.split(/(?<=[.!?])\s+/)
  const chunks: string[] = []
  let current = ''
  for (const s of sentences) {
    if (!s) continue
    if ((current + ' ' + s).trim().length <= maxLen) {
      current = (current + ' ' + s).trim()
    } else {
      if (current) chunks.push(current)
      current = s.length <= maxLen ? s : s.slice(0, maxLen)
    }
  }
  if (current) chunks.push(current)
  return chunks
}

export function stopSpeaking(): void {
  _ttsStopToken += 1
  _ttsAbort?.abort()
  _ttsAbort = null
  if (_ttsAnalyser) {
    try {
      _ttsAnalyser.disconnect()
    } catch {
      // ignore disconnect error
    }
    _ttsAnalyser = null
  }
  if (_ttsSource) {
    try {
      _ttsSource.stop()
    } catch {
      // already stopped
    }
    _ttsSource = null
  }
  if (_ttsHtmlAudio) {
    _ttsHtmlAudio.pause()
    _ttsHtmlAudio.currentTime = 0
    _ttsHtmlAudio = null
  }
  if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
    window.speechSynthesis.cancel()
  }
}

export async function speakText(
  text: string,
  onSpeakingChange?: (active: boolean) => void,
): Promise<void> {
  const chunks = splitSpeechChunks(text)
  if (chunks.length === 0) return

  stopSpeaking()
  const myToken = _ttsStopToken
  onSpeakingChange?.(true)

  // Unlock AudioContext synchronously inside user tap gesture (Android WebView)
  if (typeof window !== 'undefined' && typeof AudioContext !== 'undefined') {
    try {
      if (!_ttsAudioCtx || _ttsAudioCtx.state === 'closed') {
        _ttsAudioCtx = new AudioContext()
      }
      if (_ttsAudioCtx.state === 'suspended') {
        await _ttsAudioCtx.resume()
      }
    } catch {
      // fallback below
    }
  }

  try {
    for (const chunk of chunks) {
      if (myToken !== _ttsStopToken) return
      const controller = new AbortController()
      _ttsAbort = controller
      try {
        const res = await apiRequest('/voice/speech', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: chunk }),
          signal: controller.signal,
        })
        if (myToken !== _ttsStopToken) return
        if (res.ok) {
          const arrBuf = await res.arrayBuffer()
          if (myToken !== _ttsStopToken) return
          if (_ttsAudioCtx) {
            try {
              const decoded = await _ttsAudioCtx.decodeAudioData(arrBuf.slice(0))
              if (myToken !== _ttsStopToken) return
              await new Promise<void>((resolve) => {
                const src = _ttsAudioCtx!.createBufferSource()
                const analyser = _ttsAudioCtx!.createAnalyser()
                analyser.fftSize = 64
                analyser.smoothingTimeConstant = 0.72
                src.buffer = decoded
                src.connect(analyser)
                analyser.connect(_ttsAudioCtx!.destination)
                src.onended = () => {
                  if (_ttsSource === src) _ttsSource = null
                  if (_ttsAnalyser === analyser) _ttsAnalyser = null
                  resolve()
                }
                _ttsAnalyser = analyser
                _ttsSource = src
                src.start(0)
              })
              continue
            } catch {
              // fall through to HTMLAudioElement
            }
          }
          const blob = new Blob([arrBuf], { type: 'audio/wav' })
          const url = URL.createObjectURL(blob)
          await new Promise<void>((resolve) => {
            const audio = new Audio(url)
            _ttsHtmlAudio = audio
            audio.onended = () => {
              URL.revokeObjectURL(url)
              if (_ttsHtmlAudio === audio) _ttsHtmlAudio = null
              resolve()
            }
            audio.onerror = () => {
              URL.revokeObjectURL(url)
              if (_ttsHtmlAudio === audio) _ttsHtmlAudio = null
              resolve()
            }
            void audio.play().catch(() => resolve())
          })
          continue
        }
      } catch {
        if (myToken !== _ttsStopToken) return
      }

      if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        await new Promise<void>((resolve) => {
          const utter = new SpeechSynthesisUtterance(chunk)
          utter.onend = () => resolve()
          utter.onerror = () => resolve()
          window.speechSynthesis.speak(utter)
        })
      }
    }
  } finally {
    if (myToken === _ttsStopToken) {
      onSpeakingChange?.(false)
    }
  }
}

export async function bargeInVoice(sessionId = 'mobile'): Promise<void> {
  stopSpeaking()
  try {
    await apiRequest('/voice/barge-in', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, interrupted_at_ms: Date.now() }),
    })
  } catch {
    // local TTS already stopped
  }
}

interface InlineVoiceComposerProps {
  onSendTranscript: (text: string) => void
  onCancel: () => void
  onListeningChange?: (listening: boolean, level?: number) => void
}

const BAR_COUNT = 28

export const InlineVoiceComposer: React.FC<InlineVoiceComposerProps> = ({
  onSendTranscript,
  onCancel,
  onListeningChange,
}) => {
  const [status, setStatus] = useState<'recording' | 'transcribing' | 'ready'>('recording')
  const [transcript, setTranscript] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [bars, setBars] = useState<number[]>(() => Array(BAR_COUNT).fill(0.14))

  const streamRef = useRef<MediaStream | null>(null)
  const ctxRef = useRef<AudioContext | null>(null)
  const procRef = useRef<AudioNode | null>(null)
  const gainRef = useRef<GainNode | null>(null)
  const srcRef = useRef<MediaStreamAudioSourceNode | null>(null)
  const analyserRef = useRef<AnalyserNode | null>(null)
  const samplesRef = useRef<Float32Array[]>([])
  const rafRef = useRef<number | null>(null)
  const liveActiveRef = useRef(false)
  const nativeSpeechRef = useRef(false)
  const nativeUnsubRef = useRef<(() => void) | null>(null)
  const transcriptRef = useRef('')
  const pendingAutoSendRef = useRef(false)
  const cancelledRef = useRef(false)
  const prefsRef = useRef(getVoicePreferences())
  const languageRef = useRef(prefsRef.current.language || 'en')

  const updateTranscript = (next: string) => {
    transcriptRef.current = next
    setTranscript(next)
  }

  const releaseLocalAudio = () => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
    procRef.current?.disconnect()
    gainRef.current?.disconnect()
    srcRef.current?.disconnect()
    analyserRef.current?.disconnect()
    streamRef.current?.getTracks().forEach((t) => t.stop())
    void ctxRef.current?.close()
    procRef.current = null
    gainRef.current = null
    srcRef.current = null
    analyserRef.current = null
    streamRef.current = null
    ctxRef.current = null
    onListeningChange?.(false, 0)
  }

  useEffect(() => {
    cancelledRef.current = false
    const lang = languageRef.current
    let pollTimer: number | null = null
    let browserSttTimer: number | null = null
    let liveBrowserBusy = false

    const startCapture = async () => {
      let phoneMicCaptured = false
      const preferPhone = prefsRef.current.preferPhoneMic !== false

      // 0. On native Android, prefer on-device SpeechRecognizer first (no server STT required)
      if (preferPhone && isNativeAndroid() && (await isNativeSpeechAvailable())) {
        if (cancelledRef.current) return
        const unsub = await subscribeNativeSpeech({
          onPartial: (text) => {
            if (cancelledRef.current) return
            const clean = text.trim()
            if (clean) updateTranscript(clean)
          },
          onResult: (text) => {
            if (cancelledRef.current) return
            nativeSpeechRef.current = false
            onListeningChange?.(false, 0)
            const clean = (text || transcriptRef.current).trim()
            if (clean) {
              updateTranscript(clean)
              if (pendingAutoSendRef.current) {
                pendingAutoSendRef.current = false
                onSendTranscript(clean)
              } else {
                setStatus('ready')
              }
            } else {
              pendingAutoSendRef.current = false
              setError('No speech detected.')
              setStatus('ready')
            }
          },
          onRms: (level) => {
            if (cancelledRef.current) return
            const clamped = Math.max(0.14, Math.min(1, level))
            const nextBars = Array.from({ length: BAR_COUNT }, (_, idx) => {
              const wave = 0.65 + 0.35 * Math.sin(idx * 0.7 + Date.now() / 110)
              return Math.max(0.14, Math.min(1, clamped * wave))
            })
            setBars(nextBars)
            onListeningChange?.(true, clamped)
          },
          onError: (_code, message) => {
            if (cancelledRef.current) return
            nativeSpeechRef.current = false
            pendingAutoSendRef.current = false
            onListeningChange?.(false, 0)
            if (!transcriptRef.current.trim()) {
              setError(message || 'No speech detected.')
            }
            setStatus('ready')
          },
          onState: (listening) => {
            if (!listening && !cancelledRef.current) {
              onListeningChange?.(false, 0)
            }
          },
        })
        if (cancelledRef.current) {
          unsub()
          return
        }
        const started = await startNativeSpeech(lang)
        if (started && !cancelledRef.current) {
          nativeUnsubRef.current = unsub
          nativeSpeechRef.current = true
          onListeningChange?.(true, 0.2)
          return
        }
        unsub()
      }

      // 1. Prefer phone microphone capture first when available
      if (preferPhone && navigator.mediaDevices?.getUserMedia) {
        try {
          const stream = await navigator.mediaDevices.getUserMedia({
            audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
          })
          if (cancelledRef.current) {
            stream.getTracks().forEach((t) => t.stop())
            return
          }
          const context = new AudioContext()
          if (context.state === 'suspended') {
            await context.resume().catch(() => undefined)
          }
          if (cancelledRef.current) {
            stream.getTracks().forEach((t) => t.stop())
            void context.close().catch(() => undefined)
            return
          }
          const source = context.createMediaStreamSource(stream)
          const analyser = context.createAnalyser()
          analyser.fftSize = 64
          const silentGain = context.createGain()
          silentGain.gain.value = 0

          samplesRef.current = []
          let processorNode: AudioNode | null = null
          if (
            typeof AudioWorkletNode !== 'undefined' &&
            context.audioWorklet &&
            typeof URL.createObjectURL === 'function'
          ) {
            try {
              const workletCode =
                'class PcmCap extends AudioWorkletProcessor{process(inputs){const c=inputs[0]?.[0];if(c)this.port.postMessage(new Float32Array(c));return true;}}registerProcessor("sunday-pcm",PcmCap);'
              const blobUrl = URL.createObjectURL(
                new Blob([workletCode], { type: 'application/javascript' }),
              )
              try {
                await context.audioWorklet.addModule(blobUrl)
                if (cancelledRef.current) {
                  stream.getTracks().forEach((t) => t.stop())
                  void context.close().catch(() => undefined)
                  return
                }
                const worklet = new AudioWorkletNode(context, 'sunday-pcm')
                worklet.port.onmessage = (ev) => {
                  if (ev.data instanceof Float32Array) samplesRef.current.push(ev.data)
                }
                processorNode = worklet
              } finally {
                URL.revokeObjectURL(blobUrl)
              }
            } catch {
              processorNode = null
            }
          }

          if (!processorNode) {
            const legacyProc = context.createScriptProcessor(4096, 1, 1)
            legacyProc.onaudioprocess = (ev) => {
              samplesRef.current.push(new Float32Array(ev.inputBuffer.getChannelData(0)))
            }
            processorNode = legacyProc
          }

          source.connect(analyser)
          analyser.connect(processorNode)
          processorNode.connect(silentGain)
          silentGain.connect(context.destination)

          streamRef.current = stream
          ctxRef.current = context
          srcRef.current = source
          analyserRef.current = analyser
          procRef.current = processorNode
          gainRef.current = silentGain
          phoneMicCaptured = true
          onListeningChange?.(true, 0.2)

          const freq = new Uint8Array(analyser.frequencyBinCount)
          const tick = () => {
            if (cancelledRef.current || !analyserRef.current) return
            if (!liveActiveRef.current) {
              analyserRef.current.getByteFrequencyData(freq)
              const nextBars: number[] = []
              let sum = 0
              for (let i = 0; i < BAR_COUNT; i++) {
                const idx = Math.floor((i / BAR_COUNT) * freq.length)
                const v = Math.max(0.14, (freq[idx] ?? 0) / 255)
                nextBars.push(v)
                sum += v
              }
              setBars(nextBars)
              onListeningChange?.(true, Math.min(1, sum / BAR_COUNT))
            }
            rafRef.current = requestAnimationFrame(tick)
          }
          rafRef.current = requestAnimationFrame(tick)
        } catch {
          phoneMicCaptured = false
        }
      }

      // 2. Fallback to host live mic capture on Sunday Core (emulator / desktop mic mode)
      if (!phoneMicCaptured && !cancelledRef.current) {
        try {
          const res = await apiRequest(`/voice/live/start?language=${encodeURIComponent(lang)}`, {
            method: 'POST',
          })
          if (!cancelledRef.current && res.ok) {
            const data = (await res.json()) as { started?: boolean; available?: boolean }
            if (data.started && data.available) {
              liveActiveRef.current = true
              onListeningChange?.(true, 0.25)
            }
          }
        } catch {
          // ignore host fallback error
        }
      }

      if (cancelledRef.current) {
        if (liveActiveRef.current) {
          liveActiveRef.current = false
          void apiRequest(`/voice/live/stop?language=${encodeURIComponent(lang)}`, {
            method: 'POST',
          }).catch(() => undefined)
        }
        releaseLocalAudio()
        return
      }

      if (!phoneMicCaptured && !liveActiveRef.current) {
        setError('Microphone capture unavailable. Allow mic permission or check Sunday Core host audio.')
        setStatus('ready')
      }

      // 3. Poll host live STT & waveform at 350ms
      pollTimer = window.setInterval(() => {
        if (cancelledRef.current || !liveActiveRef.current) return
        void apiRequest('/voice/live/poll', { method: 'POST' })
          .then(async (res) => {
            if (!res.ok || cancelledRef.current) return
            const data = (await res.json()) as {
              active?: boolean
              text?: string
              bars?: number[]
              level?: number
            }
            if (Array.isArray(data.bars) && data.bars.length > 0) {
              const normalized = Array.from({ length: BAR_COUNT }, (_, idx) => {
                const val = data.bars![idx % data.bars!.length] ?? 0.14
                return Math.max(0.14, Math.min(1, val))
              })
              setBars(normalized)
            }
            if (typeof data.level === 'number') {
              onListeningChange?.(Boolean(data.active), data.level)
            }
            if (typeof data.text === 'string' && data.text.trim()) {
              setTranscript(data.text.trim())
            }
          })
          .catch(() => undefined)
      }, 350)

      // 4. Periodic browser WAV partial transcription fallback when host live capture is inactive
      browserSttTimer = window.setInterval(() => {
        if (
          cancelledRef.current ||
          liveActiveRef.current ||
          liveBrowserBusy ||
          samplesRef.current.length === 0
        ) {
          return
        }
        const total = samplesRef.current.reduce((n, b) => n + b.length, 0)
        if (total < 4000) return
        liveBrowserBusy = true
        const snapshot = samplesRef.current.slice()
        const sampleRate = ctxRef.current?.sampleRate || 16000
        const wav = encodeWavBlob(snapshot, sampleRate)
        void apiRequest(`/voice/transcriptions?language=${encodeURIComponent(lang)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'audio/wav' },
          body: wav,
        })
          .then(async (res) => {
            if (!res.ok || cancelledRef.current) return
            const data = (await res.json()) as { text?: string }
            if (typeof data.text === 'string' && data.text.trim()) {
              setTranscript(data.text.trim())
            }
          })
          .catch(() => undefined)
          .finally(() => {
            liveBrowserBusy = false
          })
      }, 1400)
    }

    void startCapture()
    return () => {
      cancelledRef.current = true
      if (pollTimer !== null) window.clearInterval(pollTimer)
      if (browserSttTimer !== null) window.clearInterval(browserSttTimer)
      if (liveActiveRef.current) {
        liveActiveRef.current = false
        void apiRequest(`/voice/live/stop?language=${encodeURIComponent(lang)}`, {
          method: 'POST',
        }).catch(() => undefined)
      }
      if (nativeSpeechRef.current) {
        nativeSpeechRef.current = false
        void cancelNativeSpeech()
      }
      nativeUnsubRef.current?.()
      nativeUnsubRef.current = null
      releaseLocalAudio()
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const handleStopAndTranscribe = async (autoSend = false) => {
    const lang = languageRef.current
    const wasNativeSpeech = nativeSpeechRef.current
    const wasLiveHost = liveActiveRef.current
    liveActiveRef.current = false
    const chunks = samplesRef.current
    const sampleRate = ctxRef.current?.sampleRate || 16000
    samplesRef.current = []
    releaseLocalAudio()

    setStatus('transcribing')
    setError(null)

    if (wasNativeSpeech) {
      pendingAutoSendRef.current = autoSend
      await stopNativeSpeech()
      await new Promise((r) => window.setTimeout(r, 350))
      if (!nativeSpeechRef.current) {
        return
      }
      nativeSpeechRef.current = false
      pendingAutoSendRef.current = false
      onListeningChange?.(false, 0)
      const clean = transcriptRef.current.trim()
      if (clean) {
        if (autoSend) {
          onSendTranscript(clean)
        } else {
          setStatus('ready')
        }
      } else {
        setError('No speech detected.')
        setStatus('ready')
      }
      return
    }

    if (wasLiveHost) {
      try {
        const res = await apiRequest(`/voice/live/stop?language=${encodeURIComponent(lang)}`, {
          method: 'POST',
        })
        if (res.ok) {
          const data = (await res.json()) as { text?: string }
          const text = (data.text || transcript || '').trim()
          if (text) {
            setTranscript(text)
            if (autoSend) {
              onSendTranscript(text)
            } else {
              setStatus('ready')
            }
            return
          }
        }
      } catch {
        // fallback to browser WAV if available
      }
    }

    const totalFrames = chunks.reduce((acc, c) => acc + c.length, 0)
    if (chunks.length === 0 || totalFrames === 0) {
      if (transcript.trim()) {
        if (autoSend) {
          onSendTranscript(transcript.trim())
        } else {
          setStatus('ready')
        }
      } else {
        setError('No speech captured — speak closer to your mic or tap X to cancel.')
        setStatus('ready')
      }
      return
    }

    try {
      const wav = encodeWavBlob(chunks, sampleRate)
      const res = await apiRequest(`/voice/transcriptions?language=${encodeURIComponent(lang)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'audio/wav' },
        body: wav,
      })
      if (res.ok) {
        const data = (await res.json()) as { text?: string }
        const text = (data.text || transcript || '').trim()
        if (!text) {
          setError('No speech detected.')
          setStatus('ready')
          return
        }
        setTranscript(text)
        if (autoSend) {
          onSendTranscript(text)
        } else {
          setStatus('ready')
        }
        return
      }
      if (transcript.trim()) {
        if (autoSend) onSendTranscript(transcript.trim())
        else setStatus('ready')
      } else {
        const errData = (await res.json().catch(() => ({}))) as { detail?: string }
        setError(errData.detail || `Transcription unavailable (${res.status}).`)
        setStatus('ready')
      }
    } catch (err) {
      if (transcript.trim()) {
        if (autoSend) onSendTranscript(transcript.trim())
        else setStatus('ready')
      } else {
        setError(err instanceof Error ? err.message : 'Transcription error.')
        setStatus('ready')
      }
    }
  }

  return (
    <div
      data-testid="voice-sheet"
      className="rounded-2xl bg-card border border-border px-4 pt-3.5 pb-3 shadow-lg space-y-3 sunday-fade-swap"
    >
      <div>
        <textarea
          value={transcript}
          onChange={(e) => updateTranscript(e.target.value)}
          placeholder={status === 'transcribing' ? 'Transcribing…' : 'Speak now...'}
          aria-label="Live voice transcript"
          rows={2}
          className="w-full resize-none bg-transparent text-[16px] leading-[1.42] text-foreground placeholder:text-muted-foreground focus:outline-none min-h-[48px]"
        />
        {error && <div className="mt-1 text-[11.5px] text-destructive">{error}</div>}
      </div>

      <div className="flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => {
            if (liveActiveRef.current) {
              liveActiveRef.current = false
              void apiRequest('/voice/live/stop', { method: 'POST' }).catch(() => undefined)
            }
            if (nativeSpeechRef.current) {
              nativeSpeechRef.current = false
              void cancelNativeSpeech()
            }
            nativeUnsubRef.current?.()
            nativeUnsubRef.current = null
            releaseLocalAudio()
            onCancel()
          }}
          aria-label="Cancel voice recording"
          className="size-11 shrink-0 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors"
        >
          <X size={18} strokeWidth={1.5} />
        </button>

        <div
          aria-hidden="true"
          className="flex-1 flex items-center justify-center gap-[3.5px] h-8 px-1 overflow-hidden"
        >
          {bars.map((val, idx) => (
            <span
              key={idx}
              className="w-[3px] rounded-full bg-foreground transition-[height,opacity] duration-100 ease-sunday"
              style={{
                height: `${Math.max(4, Math.round((status === 'recording' ? val : 0.14) * 28))}px`,
                opacity: status === 'recording' ? 0.96 : 0.4,
              }}
            />
          ))}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {status === 'recording' && (
            <button
              type="button"
              onClick={() => void handleStopAndTranscribe(false)}
              aria-label="Stop recording"
              className="size-11 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors"
            >
              <Square size={14} fill="currentColor" />
            </button>
          )}

          <button
            type="button"
            disabled={status === 'transcribing' || (status === 'ready' && !transcript.trim())}
            onClick={() => {
              if (status === 'recording') {
                void handleStopAndTranscribe(true)
              } else if (transcript.trim()) {
                onSendTranscript(transcript.trim())
              }
            }}
            aria-label="Send voice command"
            className="size-11 rounded-xl bg-primary hover:bg-white text-primary-foreground flex items-center justify-center disabled:opacity-40 transition-colors"
          >
            {status === 'transcribing' ? (
              <Loader2 size={16} className="animate-spin" />
            ) : (
              <ArrowUp size={18} strokeWidth={2} />
            )}
          </button>
        </div>
      </div>
    </div>
  )
}
