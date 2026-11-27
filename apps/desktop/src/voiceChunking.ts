/**
 * Choose natural, bounded chunks from a model's streamed response.
 *
 * Kokoro already interprets punctuation.  This module therefore retains it
 * verbatim and only decides *when* there is enough context to synthesize.
 * Commas, colons and semicolons are soft boundaries: they are used only to
 * prevent an exceptionally long stream from growing without bound.
 */
export const MIN_NATURAL_SPEECH_CHARS = 40
export const FIRST_CHUNK_MIN_CHARS = 12
export const MAX_SPEECH_CHUNK_CHARS = 220

export interface SpeechChunk {
  text: string
  remaining: string
}

function terminalBoundaries(text: string): number[] {
  return [...text.matchAll(/[.!?](?=\s|$)/g)].map((match) => (match.index ?? 0) + 1)
}

function lastSoftBoundary(text: string, limit: number): number | null {
  const bounded = text.slice(0, limit)
  const matches = [...bounded.matchAll(/[,;:](?=\s|$)|\s+/g)]
  const match = matches.at(-1)
  return match ? (match.index ?? 0) + match[0].length : null
}

/**
 * Returns one chunk when a natural boundary is reached.
 * If isFirstChunk is true, triggers earlier (>= 12 chars) on terminal or comma
 * punctuation so voice starts playing immediately during stream generation.
 */
export function takeSpeechChunk(buffer: string, final = false, isFirstChunk = false): SpeechChunk | null {
  if (!buffer.trim()) return null

  const terminals = terminalBoundaries(buffer)

  if (isFirstChunk) {
    const earlyEnd = terminals.find((end) => end >= FIRST_CHUNK_MIN_CHARS && end <= MAX_SPEECH_CHUNK_CHARS)
    if (earlyEnd !== undefined) {
      return { text: buffer.slice(0, earlyEnd).trim(), remaining: buffer.slice(earlyEnd).trimStart() }
    }
    const commaMatches = [...buffer.matchAll(/[,;:](?=\s|$)/g)].map((m) => (m.index ?? 0) + 1)
    const earlyComma = commaMatches.find((end) => end >= 25 && end <= MAX_SPEECH_CHUNK_CHARS)
    if (earlyComma !== undefined) {
      return { text: buffer.slice(0, earlyComma).trim(), remaining: buffer.slice(earlyComma).trimStart() }
    }
  }

  const naturalEnd = terminals.find((end) => end >= MIN_NATURAL_SPEECH_CHARS && end <= MAX_SPEECH_CHUNK_CHARS)
  if (naturalEnd !== undefined) {
    return { text: buffer.slice(0, naturalEnd).trim(), remaining: buffer.slice(naturalEnd).trimStart() }
  }

  if (buffer.length > MAX_SPEECH_CHUNK_CHARS) {
    const safeEnd = terminals.filter((end) => end <= MAX_SPEECH_CHUNK_CHARS).at(-1)
      ?? lastSoftBoundary(buffer, MAX_SPEECH_CHUNK_CHARS)
      ?? MAX_SPEECH_CHUNK_CHARS
    return { text: buffer.slice(0, safeEnd).trim(), remaining: buffer.slice(safeEnd).trimStart() }
  }

  if (final) return { text: buffer.trim(), remaining: '' }
  return null
}
