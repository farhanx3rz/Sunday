import { Mic, Send, Square, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

type VoiceState = 'idle' | 'recording' | 'transcribing' | 'review'

interface VoiceInputProps {
  enabled: boolean
  disabled?: boolean
  onTranscribe: (wav: Blob) => Promise<string>
  onSend: (transcript: string) => Promise<void>
}

function wavBlob(buffers: Float32Array[], sampleRate: number): Blob {
  const frames = buffers.reduce((total, item) => total + item.length, 0)
  const bytes = new ArrayBuffer(44 + frames * 2)
  const view = new DataView(bytes)
  const write = (offset: number, value: string) => [...value].forEach((char, index) => view.setUint8(offset + index, char.charCodeAt(0)))
  write(0, 'RIFF'); view.setUint32(4, 36 + frames * 2, true); write(8, 'WAVE')
  write(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true)
  view.setUint32(24, sampleRate, true); view.setUint32(28, sampleRate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true)
  write(36, 'data'); view.setUint32(40, frames * 2, true)
  let cursor = 44
  for (const buffer of buffers) for (const sample of buffer) {
    view.setInt16(cursor, Math.max(-1, Math.min(1, sample)) * 0x7fff, true)
    cursor += 2
  }
  return new Blob([bytes], { type: 'audio/wav' })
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
    processorRef.current?.disconnect(); sourceRef.current?.disconnect()
    streamRef.current?.getTracks().forEach((track) => track.stop())
    void contextRef.current?.close()
    processorRef.current = null; sourceRef.current = null; streamRef.current = null; contextRef.current = null
  }
  useEffect(() => release, [])

  const start = async () => {
    setError(null); setTranscript('')
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } })
      const context = new AudioContext()
      const source = context.createMediaStreamSource(stream)
      const processor = context.createScriptProcessor(4096, 1, 1)
      samplesRef.current = []
      processor.onaudioprocess = (event) => samplesRef.current.push(new Float32Array(event.inputBuffer.getChannelData(0)))
      source.connect(processor); processor.connect(context.destination)
      streamRef.current = stream; contextRef.current = context; sourceRef.current = source; processorRef.current = processor
      setState('recording')
    } catch {
      setError('Microphone permission is required for local transcription.')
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
    const audio = wavBlob(chunks, sampleRate)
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

  const cancel = () => { release(); samplesRef.current = []; setTranscript(''); setError(null); setState('idle') }
  const send = async () => { if (!transcript.trim()) return; await onSend(transcript.trim()); cancel() }

  if (!enabled) return <p className="text-[11px] text-white/35">Voice input unavailable: local Whistle is not installed.</p>
  return <div className="rounded-xl border border-white/[0.07] bg-black/10 px-3 py-2.5 space-y-2">
    <div className="flex items-center gap-2">
      {state === 'recording' ? <button type="button" onClick={stop} className="sunday-btn-primary px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center justify-center gap-1.5"><Square size={13}/> Stop &amp; transcribe</button>
        : <button type="button" disabled={disabled || state === 'transcribing'} onClick={start} className="sunday-icon-btn disabled:opacity-40" aria-label="Start microphone recording" title="Start microphone recording"><Mic size={15}/></button>}
      <span className="text-[11.5px] text-white/45">{state === 'recording' ? 'Recording locally…' : state === 'transcribing' ? 'Transcribing locally with Whistle…' : 'Hold no audio after transcription'}</span>
      {state !== 'idle' && <button type="button" onClick={cancel} className="ml-auto sunday-icon-btn" title="Cancel recording"><Trash2 size={14}/></button>}
    </div>
    {state === 'review' && <div className="flex gap-2"><input value={transcript} onChange={(e) => setTranscript(e.target.value)} className="sunday-input flex-1 px-3 py-2 rounded-lg text-[12.5px]" aria-label="Edit voice transcript"/><button type="button" onClick={() => void send()} className="sunday-btn-primary px-3 py-2 rounded-lg text-[12px] font-medium flex items-center justify-center gap-1"><Send size={13}/> Send</button></div>}
    {error && <p className="text-[11.5px] text-[#ff9b8e]">{error}</p>}
  </div>
}
