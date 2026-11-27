import { describe, expect, it } from 'vitest'
import { MAX_SPEECH_CHUNK_CHARS, takeSpeechChunk } from '../voiceChunking'

describe('takeSpeechChunk', () => {
  it('buffers comma, semicolon, and colon clauses through the sentence ending', () => {
    const text = 'Sunday can organize your calendar, notes, and reminders; then prepare a concise plan: what would you like to do first?'
    const chunk = takeSpeechChunk(text)
    expect(chunk?.text).toBe(text)
    expect(chunk?.remaining).toBe('')
  })

  it('retains question and exclamation punctuation for Kokoro intonation', () => {
    const text = 'That is an excellent question! I can help you compare the choices and make a clear next step.'
    const chunk = takeSpeechChunk(text)
    expect(chunk?.text).toContain('question!')
    expect(chunk?.text.endsWith('.')).toBe(true)
  })

  it('flushes a short completed response without removing its punctuation', () => {
    expect(takeSpeechChunk('Certainly.', true)).toEqual({ text: 'Certainly.', remaining: '' })
    expect(takeSpeechChunk('Certainly.')).toBeNull()
  })

  it('uses a soft boundary only to bound an unusually long stream', () => {
    const text = `${'A considered clause, '.repeat(20)}still continuing`
    const chunk = takeSpeechChunk(text)
    expect(chunk).not.toBeNull()
    expect(chunk!.text.length).toBeLessThanOrEqual(MAX_SPEECH_CHUNK_CHARS)
    expect(chunk!.remaining.length).toBeGreaterThan(0)
  })
})
