import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { VoiceInput } from '../components/VoiceInput'
import { SpeechControls } from '../components/SpeechControls'

describe('Phase 8 Desktop Voice Acceptance Gate', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('canceling an active recording stops mic tracks and never submits audio', async () => {
    const stopTrack = vi.fn()
    const closeCtx = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: stopTrack }] }),
      },
    })

    class MockAudioContext {
      sampleRate = 16000
      destination = {}
      createMediaStreamSource = () => ({ connect: vi.fn(), disconnect: vi.fn() })
      createScriptProcessor = () => ({
        onaudioprocess: null,
        connect: vi.fn(),
        disconnect: vi.fn(),
      })
      close = closeCtx
    }
    vi.stubGlobal('AudioContext', MockAudioContext)

    const onTranscribe = vi.fn()
    const onSend = vi.fn()
    render(<VoiceInput enabled onTranscribe={onTranscribe} onSend={onSend} />)

    fireEvent.click(screen.getByRole('button', { name: /start microphone recording/i }))
    await waitFor(() => expect(screen.getByText(/recording locally/i)).toBeTruthy())

    fireEvent.click(screen.getByTitle(/cancel recording/i))
    await waitFor(() => expect(screen.getByRole('button', { name: /start microphone recording/i })).toBeTruthy())
    expect(stopTrack).toHaveBeenCalledTimes(1)
    expect(closeCtx).toHaveBeenCalledTimes(1)
    expect(onTranscribe).not.toHaveBeenCalled()
    expect(onSend).not.toHaveBeenCalled()
  })

  it('prevents stale TTS audio playback when superseded or stopped before synthesis resolves', async () => {
    let resolveFirst!: (b: Blob) => void
    let resolveSecond!: (b: Blob) => void
    const onSynthesize = vi
      .fn()
      .mockImplementationOnce(() => new Promise<Blob>((r) => { resolveFirst = r }))
      .mockImplementationOnce(() => new Promise<Blob>((r) => { resolveSecond = r }))

    const playedUrls: string[] = []
    const pauseFn = vi.fn()
    let urlCounter = 0
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: vi.fn(() => `blob:mock-${++urlCounter}`),
      revokeObjectURL: vi.fn(),
    })

    class MockAudio {
      src: string
      currentTime = 0
      onended: (() => void) | null = null
      constructor(src: string) {
        this.src = src
      }
      play = vi.fn().mockImplementation(async () => {
        playedUrls.push(this.src)
      })
      pause = pauseFn
    }
    vi.stubGlobal('Audio', MockAudio)

    const { rerender } = render(<SpeechControls text="First response" enabled onSynthesize={onSynthesize} />)
    fireEvent.click(screen.getByRole('button', { name: /speak result/i }))

    // Supersede with a newer response text before the first synthesis resolves
    rerender(<SpeechControls text="Second response" enabled onSynthesize={onSynthesize} />)
    const speakBtn = await waitFor(() => {
      const btn = screen.getByRole('button', { name: /speak result/i }) as HTMLButtonElement
      expect(btn.disabled).toBe(false)
      return btn
    })
    fireEvent.click(speakBtn)

    await waitFor(() => expect(resolveSecond).toBeTypeOf('function'))
    resolveSecond(new Blob(['second'], { type: 'audio/wav' }))
    await waitFor(() => expect(playedUrls).toEqual(['blob:mock-1']))

    // Now the stale first request resolves; it MUST NOT play
    resolveFirst(new Blob(['first'], { type: 'audio/wav' }))
    await Promise.resolve()
    await Promise.resolve()
    expect(playedUrls).toEqual(['blob:mock-1'])

    // User interrupts active playback via Stop speech
    fireEvent.click(screen.getByRole('button', { name: /stop speech/i }))
    expect(pauseFn).toHaveBeenCalled()
  })
})
