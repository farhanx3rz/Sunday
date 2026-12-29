import { apiRequest } from './apiClient'

export interface ConversationAttachment {
  name: string
  mime_type: string
  kind: 'image' | 'file'
  data_base64?: string
  text_content?: string
}

export interface ConversationHistoryTurn {
  role: 'user' | 'assistant'
  content: string
}

export interface ConversationStreamPayload {
  message: string
  model?: string
  provider?: string
  conversation_id?: string
  voice_mode?: boolean
  attachments?: ConversationAttachment[]
  history?: ConversationHistoryTurn[]
}

export type SseFrame =
  | {
      type: 'route'
      provider: string
      model: string
      is_local: boolean
      autonomy_mode?: string
      reason?: string
      conversation_id?: string
      has_images?: boolean
    }
  | { type: 'status'; text: string; provider?: string }
  | { type: 'delta'; text: string }
  | {
      type: 'task_started'
      task_id: string
      task_type?: string
      status?: string
      request?: string
      operating_mode?: string
      autonomy_mode?: string
      timestamp?: string
    }
  | {
      type: 'task_progress'
      task_id?: string
      stage?: string
      summary?: string
      tool_id?: string
      tool_target?: string
      tool_result_summary?: string
      step?: string
      message?: string
      phase?: string
      elapsed_seconds?: number
      timestamp?: string
    }
  | {
      type: 'task_heartbeat'
      task_id: string
      elapsed_seconds?: number
      timestamp?: string
    }
  | {
      type: 'task_completed'
      task_id: string
      status?: string
      elapsed_seconds?: number
      steps_count?: number
      error?: string | null
      timestamp?: string
    }
  | { type: 'memory_edit'; edits: unknown[] }
  | { type: 'done' }
  | { type: 'error'; detail?: string }

/** Parse buffered SSE lines, returning parsed frames and remaining partial buffer. */
export function parseSseBuffer(buffer: string): { frames: SseFrame[]; rest: string } {
  const frames: SseFrame[] = []
  const normalized = buffer.replace(/\r\n/g, '\n')
  const parts = normalized.split('\n\n')
  const rest = parts.pop() ?? ''

  for (const block of parts) {
    const dataLines = block
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
    if (dataLines.length === 0) continue
    const raw = dataLines.join('\n').trim()
    if (!raw) continue
    try {
      frames.push(JSON.parse(raw) as SseFrame)
    } catch {
      // Ignore malformed SSE comment/fragment
    }
  }

  return { frames, rest }
}

export async function streamConversation(
  payload: ConversationStreamPayload,
  onFrame: (frame: SseFrame) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await apiRequest('/conversation/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      model: 'auto',
      voice_mode: false,
      attachments: [],
      history: [],
      ...payload,
    }),
    signal,
  })

  if (!response.ok) {
    const text = await response.text().catch(() => '')
    let detail = `Conversation stream failed (${response.status})`
    try {
      const parsed = JSON.parse(text) as { detail?: string; error?: string }
      detail = parsed.detail || parsed.error || detail
    } catch {
      if (text) detail = text
    }
    throw new Error(detail)
  }

  if (!response.body) {
    throw new Error('Streaming response body unavailable')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const { frames, rest } = parseSseBuffer(buffer)
      buffer = rest
      for (const frame of frames) {
        onFrame(frame)
      }
    }
    buffer += decoder.decode()
    if (buffer.trim()) {
      const { frames } = parseSseBuffer(`${buffer}\n\n`)
      for (const frame of frames) {
        onFrame(frame)
      }
    }
  } finally {
    reader.releaseLock()
  }
}
