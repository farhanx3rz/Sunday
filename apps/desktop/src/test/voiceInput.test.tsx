import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { VoiceInput } from '../components/VoiceInput'

describe('VoiceInput recording guards and transcript flow', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  function installAudioMocks(capturedChunks: Float32Array[]) {
    const stopTrack = vi.fn()
    const fakeStream = { getTracks: () => [{ stop: stopTrack }] }
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue(fakeStream),
      },
    })

    class MockAudioContext {
      sampleRate = 16000
      destination = {}
      createMediaStreamSource = () => ({ connect: vi.fn(), disconnect: vi.fn() })
      createScriptProcessor = () => {
        const node: { onaudioprocess: ((e: unknown) => void) | null; connect: () => void; disconnect: () => void } = {
          onaudioprocess: null,
          connect: () => {
            for (const chunk of capturedChunks) {
              node.onaudioprocess?.({ inputBuffer: { getChannelData: () => chunk } })
            }
          },
          disconnect: vi.fn(),
        }
        return node
      }
      close = vi.fn().mockResolvedValue(undefined)
    }

    vi.stubGlobal('AudioContext', MockAudioContext)
  }

  it('rejects empty recordings before posting WAV to backend', async () => {
    installAudioMocks([])
    const onTranscribe = vi.fn()
    const onSend = vi.fn()

    render(<VoiceInput enabled onTranscribe={onTranscribe} onSend={onSend} />)
    fireEvent.click(screen.getByRole('button', { name: /start microphone recording/i }))
    await waitFor(() => expect(screen.getByText(/stop & transcribe/i)).toBeTruthy())

    fireEvent.click(screen.getByText(/stop & transcribe/i))
    await waitFor(() => expect(screen.getByText(/no audio captured/i)).toBeTruthy())
    expect(onTranscribe).not.toHaveBeenCalled()
  })

  it('returns to idle with error when transcription is whitespace-only', async () => {
    installAudioMocks([new Float32Array([0.1, -0.1, 0.2])])
    const onTranscribe = vi.fn().mockResolvedValue('   ')
    const onSend = vi.fn()

    render(<VoiceInput enabled onTranscribe={onTranscribe} onSend={onSend} />)
    fireEvent.click(screen.getByRole('button', { name: /start microphone recording/i }))
    await waitFor(() => expect(screen.getByText(/stop & transcribe/i)).toBeTruthy())

    fireEvent.click(screen.getByText(/stop & transcribe/i))
    await waitFor(() => expect(screen.getByText(/no speech detected/i)).toBeTruthy())
    expect(onTranscribe).toHaveBeenCalledTimes(1)
    expect(screen.queryByLabelText(/edit voice transcript/i)).toBeNull()
  })

  it('opens review box and submits edited transcript on valid capture', async () => {
    installAudioMocks([new Float32Array([0.15, -0.2, 0.3])])
    const onTranscribe = vi.fn().mockResolvedValue('  Hello Sunday  ')
    const onSend = vi.fn().mockResolvedValue(undefined)

    render(<VoiceInput enabled onTranscribe={onTranscribe} onSend={onSend} />)
    fireEvent.click(screen.getByRole('button', { name: /start microphone recording/i }))
    await waitFor(() => expect(screen.getByText(/stop & transcribe/i)).toBeTruthy())

    fireEvent.click(screen.getByText(/stop & transcribe/i))
    const input = await screen.findByLabelText(/edit voice transcript/i)
    expect((input as HTMLInputElement).value).toBe('Hello Sunday')

    fireEvent.click(screen.getByRole('button', { name: /send/i }))
    await waitFor(() => expect(onSend).toHaveBeenCalledWith('Hello Sunday'))
  })
})
