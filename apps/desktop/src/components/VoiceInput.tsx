import { Mic, Send, Square, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { encodeWav } from '../lib/audio'
import { Button } from './ui/button'
import { Input } from './ui/input'

type VoiceState = 'idle' | 'recording' | 'transcribing' | 'review'

interface VoiceInputProps {
  enabled: boolean
  disabled?: boolean
  onTranscribe: (wav: Blob) => Promise<string>
  onSend: (transcript: string) => Promise<void>
}

export function VoiceInput({ enabled, disabled, onTranscribe, onSend }: VoiceInputProps) {
  const [state, setState] = useState<VoiceState>('idle')
  const [transcript, setTranscript] = useState('')
  const [error, setError] = useState<string | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const contextRef = useRef<AudioContext | null>(null)
  const processorRef = useRef<ScriptProcessorNode | null>(null)
  const sourceRef = useRef<MediaStreamAudioSourceNode | null>(null)
  const samplesRef = useRef<Float32Array[]>([])

  const release = () => {
    processorRef.current?.disconnect()
    sourceRef.current?.disconnect()
    streamRef.current?.getTracks().forEach((track) => track.stop())
    void contextRef.current?.close()
    processorRef.current = null
    sourceRef.current = null
    streamRef.current = null
    contextRef.current = null
  }

  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      release()
    }
  }, [])

  const start = async () => {
    setError(null)
    setTranscript('')
    let stream: MediaStream | null = null
    let context: AudioContext | null = null
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      })
      if (!mountedRef.current) {
        stream.getTracks().forEach((track) => track.stop())
        return
      }
      context = new AudioContext()
      const source = context.createMediaStreamSource(stream)
      const processor = context.createScriptProcessor(4096, 1, 1)
      samplesRef.current = []
      processor.onaudioprocess = (event) =>
        samplesRef.current.push(new Float32Array(event.inputBuffer.getChannelData(0)))
      source.connect(processor)
      processor.connect(context.destination)
      streamRef.current = stream
      contextRef.current = context
      sourceRef.current = source
      processorRef.current = processor
      setState('recording')
    } catch {
      stream?.getTracks().forEach((track) => track.stop())
      void context?.close().catch(() => {})
      if (mountedRef.current) {
        setError('Microphone permission is required for local transcription.')
      }
    }
  }

  const stop = async () => {
    if (!contextRef.current) return
    const chunks = samplesRef.current
    samplesRef.current = []
    const sampleRate = contextRef.current.sampleRate
    release()
    const totalFrames = chunks.reduce((total, item) => total + item.length, 0)
    if (chunks.length === 0 || totalFrames === 0) {
      setError('No audio captured — please try again.')
      setState('idle')
      return
    }
    const audio = encodeWav(chunks, sampleRate)
    setState('transcribing')
    try {
      const text = (await onTranscribe(audio)).trim()
      if (!text) {
        setError('No speech detected — please try again.')
        setState('idle')
        return
      }
      setTranscript(text)
      setState('review')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Whistle transcription failed.')
      setState('idle')
    }
  }

  const cancel = () => {
    release()
    samplesRef.current = []
    setTranscript('')
    setError(null)
    setState('idle')
  }

  const send = async () => {
    if (!transcript.trim()) return
    await onSend(transcript.trim())
    cancel()
  }

  if (!enabled) {
    return (
      <p className="text-[12px] text-muted-foreground">
        Voice input unavailable: local Whistle is not installed.
      </p>
    )
  }

  return (
    <div className="rounded-xl border border-border bg-card px-3 py-2.5 flex flex-col gap-2">
      <div className="flex items-center gap-2">
        {state === 'recording' ? (
          <Button size="sm" onClick={() => void stop()}>
            <Square size={14} strokeWidth={1.5} />
            <span>Stop &amp; transcribe</span>
          </Button>
        ) : (
          <Button
            variant="ghost"
            size="icon"
            disabled={disabled || state === 'transcribing'}
            onClick={() => void start()}
            aria-label="Start microphone recording"
            title="Start microphone recording"
          >
            <Mic size={16} strokeWidth={1.5} />
          </Button>
        )}
        <span aria-live="polite" className="text-[12px] text-muted-foreground">
          {state === 'recording'
            ? 'Recording locally…'
            : state === 'transcribing'
              ? 'Transcribing locally with Whistle…'
              : 'Ready for local voice input'}
        </span>
        {state !== 'idle' && (
          <Button
            variant="ghost"
            size="icon"
            onClick={cancel}
            className="ml-auto"
            aria-label="Cancel recording"
            title="Cancel recording"
          >
            <Trash2 size={16} strokeWidth={1.5} />
          </Button>
        )}
      </div>

      {state === 'review' && (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            void send()
          }}
          className="flex gap-2"
        >
          <Input
            value={transcript}
            onChange={(e) => setTranscript(e.target.value)}
            className="flex-1"
            aria-label="Edit voice transcript"
          />
          <Button type="submit" size="sm">
            <Send size={14} strokeWidth={1.5} />
            <span>Send</span>
          </Button>
        </form>
      )}

      {error && (
        <p role="alert" className="text-[12px] text-[#f28b8f]">
          {error}
        </p>
      )}
    </div>
  )
}
