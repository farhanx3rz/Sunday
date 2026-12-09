import { Loader2, Pause, Play, Square, Volume2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Button } from './ui/button'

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
  const [paused, setPaused] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const stop = () => {
    playbackTokenRef.current += 1
    if (audioRef.current) {
      audioRef.current.pause()
      audioRef.current.currentTime = 0
      audioRef.current = null
    }
    setPlaying(false)
    setPaused(false)
    setLoading(false)
  }

  useEffect(
    () => () => {
      stop()
      if (objectUrlRef.current) {
        URL.revokeObjectURL(objectUrlRef.current)
        objectUrlRef.current = null
      }
    },
    [],
  )

  useEffect(() => {
    stop()
    setError(null)
  }, [text])

  const speak = async () => {
    stop()
    setError(null)
    const token = ++playbackTokenRef.current
    setLoading(true)
    try {
      const blob = await onSynthesize(text)
      if (playbackTokenRef.current !== token) return
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = URL.createObjectURL(blob)
      const audio = new Audio(objectUrlRef.current)
      audio.onended = () => {
        if (playbackTokenRef.current === token) {
          audioRef.current = null
          setPlaying(false)
          setPaused(false)
        }
      }
      audioRef.current = audio
      await audio.play()
      if (playbackTokenRef.current !== token) {
        audio.pause()
        audio.currentTime = 0
        audioRef.current = null
        return
      }
      setPlaying(true)
      setPaused(false)
    } catch {
      if (playbackTokenRef.current === token) {
        setError('Speech playback failed')
        setPlaying(false)
        setPaused(false)
      }
    } finally {
      if (playbackTokenRef.current === token) setLoading(false)
    }
  }

  const pause = () => {
    if (!audioRef.current) return
    audioRef.current.pause()
    setPlaying(false)
    setPaused(true)
  }

  const resume = async () => {
    if (!audioRef.current) return
    try {
      await audioRef.current.play()
      setPlaying(true)
      setPaused(false)
    } catch {
      setError('Speech playback failed')
      setPlaying(false)
      setPaused(false)
    }
  }

  if (!enabled || !text.trim()) return null

  return (
    <span className="inline-flex items-center gap-1">
      <Button
        variant="ghost"
        size="icon"
        disabled={loading}
        aria-busy={loading}
        onClick={() => void speak()}
        title="Speak result"
        aria-label="Speak result"
      >
        {loading ? (
          <Loader2 size={16} strokeWidth={1.5} className="animate-spin" />
        ) : (
          <Volume2 size={16} strokeWidth={1.5} />
        )}
      </Button>
      {playing && (
        <>
          <Button
            variant="ghost"
            size="icon"
            onClick={pause}
            title="Pause speech"
            aria-label="Pause speech"
          >
            <Pause size={16} strokeWidth={1.5} />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            onClick={stop}
            title="Stop speech"
            aria-label="Stop speech"
          >
            <Square size={14} strokeWidth={1.5} />
          </Button>
        </>
      )}
      {!playing && paused && audioRef.current && (
        <Button
          variant="ghost"
          size="icon"
          onClick={() => void resume()}
          title="Resume speech"
          aria-label="Resume speech"
        >
          <Play size={14} strokeWidth={1.5} />
        </Button>
      )}
      {error && (
        <span role="alert" className="text-[11.5px] text-[#f28b8f]">
          {error}
        </span>
      )}
    </span>
  )
}
