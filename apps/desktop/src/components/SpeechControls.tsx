import { Pause, Play, Square, Volume2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

interface SpeechControlsProps {
  text: string
  enabled: boolean
  onSynthesize: (text: string) => Promise<Blob>
}

export function SpeechControls({ text, enabled, onSynthesize }: SpeechControlsProps) {
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const objectUrlRef = useRef<string | null>(null)
  const playbackTokenRef = useRef(0)
  const [playing, setPlaying] = useState(false)
  const [loading, setLoading] = useState(false)

  const stop = () => {
    playbackTokenRef.current += 1
    if (audioRef.current) { audioRef.current.pause(); audioRef.current.currentTime = 0 }
    setPlaying(false)
    setLoading(false)
  }
  useEffect(() => () => { stop(); if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current) }, [])
  useEffect(() => { stop() }, [text])

  const speak = async () => {
    stop()
    const token = ++playbackTokenRef.current
    setLoading(true)
    try {
      const blob = await onSynthesize(text)
      if (playbackTokenRef.current !== token) return
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = URL.createObjectURL(blob)
      const audio = new Audio(objectUrlRef.current)
      audio.onended = () => {
        if (playbackTokenRef.current === token) setPlaying(false)
      }
      audioRef.current = audio
      await audio.play()
      if (playbackTokenRef.current !== token) {
        audio.pause()
        audio.currentTime = 0
        return
      }
      setPlaying(true)
    } finally {
      if (playbackTokenRef.current === token) setLoading(false)
    }
  }
  if (!enabled || !text.trim()) return null
  return <span className="inline-flex items-center gap-1.5 ml-2">
    <button type="button" className="sunday-icon-btn" disabled={loading} onClick={() => void speak()} title="Speak result" aria-label="Speak result"><Volume2 size={14}/></button>
    {playing && <><button type="button" className="sunday-icon-btn" onClick={() => audioRef.current?.pause()} title="Pause speech" aria-label="Pause speech"><Pause size={14}/></button><button type="button" className="sunday-icon-btn" onClick={stop} title="Stop speech" aria-label="Stop speech"><Square size={13}/></button></>}
    {!playing && audioRef.current && <button type="button" className="sunday-icon-btn" onClick={() => void audioRef.current?.play().then(() => setPlaying(true))} title="Resume speech" aria-label="Resume speech"><Play size={13}/></button>}
  </span>
}
