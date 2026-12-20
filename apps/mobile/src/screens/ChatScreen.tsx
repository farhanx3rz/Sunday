import React, { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowUp,
  Check,
  CheckCircle2,
  Copy,
  FolderKanban,
  Loader2,
  Menu,
  Mic,
  Plus,
  RotateCcw,
  Square,
  SquarePen,
  Volume2,
  X,
} from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import { streamConversation, type ConversationAttachment, type SseFrame } from '../api/sse'
import { parseUtcDate } from '../api/types'
import { MarkdownContent } from '../components/MarkdownContent'
import { SundayLogo } from '../components/SundayLogo'
import { InlineVoiceComposer, bargeInVoice, getVoicePreferences, speakText, stopSpeaking } from '../components/VoiceSheet'
import { useSundayStore } from '../state/store'

export interface ConversationSummary {
  id: string
  title: string
  created_at?: string | null
  updated_at?: string | null
}

export interface ChatTaskProgress {
  taskId: string
  status: string
  steps: string[]
  elapsedSeconds?: number
  error?: string | null
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  timestamp: string
  streaming?: boolean
  routeLabel?: string
  draft?: boolean
  errorDetail?: string
  attachments?: ConversationAttachment[]
  taskProgress?: ChatTaskProgress
}

const MAX_ATTACHMENTS = 6
const MAX_FILE_BYTES = 5 * 1024 * 1024

function greetingForHour(): string {
  const hr = new Date().getHours()
  if (hr < 5) return 'Welcome back'
  if (hr < 12) return 'Good morning'
  if (hr < 17) return 'Good afternoon'
  return 'Good evening'
}

function formatTime(iso: string): string {
  try {
    return parseUtcDate(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  } catch {
    return ''
  }
}

async function readFileAsAttachment(file: File): Promise<ConversationAttachment> {
  const isImage = file.type.startsWith('image/')
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(new Error(`Failed to read ${file.name}`))
    reader.readAsDataURL(file)
  })
  const b64 = dataUrl.includes(',') ? dataUrl.split(',', 2)[1] : dataUrl
  if (isImage) {
    return {
      name: file.name,
      mime_type: file.type || 'image/png',
      kind: 'image',
      data_base64: b64,
    }
  }
  let textContent: string | undefined
  if (file.type.startsWith('text/') || /\.(md|txt|json|py|ts|tsx|js|csv|yaml|yml)$/i.test(file.name)) {
    try {
      textContent = await file.text()
    } catch {
      // fall back to base64
    }
  }
  return {
    name: file.name,
    mime_type: file.type || 'application/octet-stream',
    kind: 'file',
    data_base64: b64,
    ...(textContent !== undefined ? { text_content: textContent } : {}),
  }
}

function getChatStorageKey(): string {
  try {
    const token = window.sessionStorage.getItem('sunday_mobile_token') || 'default'
    return `sunday_mobile_chat_state_${token}`
  } catch {
    return 'sunday_mobile_chat_state_default'
  }
}

interface PersistedChatState {
  conversationId?: string
  messages: ChatMessage[]
}

function loadPersistedChatState(): PersistedChatState {
  try {
    const raw = window.sessionStorage.getItem(getChatStorageKey())
    if (!raw) return { messages: [] }
    const parsed = JSON.parse(raw) as Partial<PersistedChatState>
    const restoredMessages = Array.isArray(parsed.messages)
      ? parsed.messages.slice(-60).map((m) => ({ ...m, streaming: false }))
      : []
    return {
      conversationId: typeof parsed.conversationId === 'string' ? parsed.conversationId : undefined,
      messages: restoredMessages,
    }
  } catch {
    return { messages: [] }
  }
}

function savePersistedChatState(conversationId: string | undefined, messages: ChatMessage[]): void {
  try {
    const payload = JSON.stringify(
      { conversationId, messages: messages.slice(-60) },
      (key, value) => (key === 'data_base64' ? undefined : value),
    )
    window.sessionStorage.setItem(getChatStorageKey(), payload)
  } catch {
    // Ignore storage quota or private-mode errors
  }
}

function detectPowerAction(text: string): 'shutdown' | 'restart' | null {
  const lower = text.trim().toLowerCase()
  if (!lower) return null
  if (
    /\b(?:shut\s*down|shutdown|shuttdown|power\s*off)\b/.test(lower) ||
    /\bturn\s+off\b.*\b(?:pc|computer|laptop|desktop|machine|system|windows)\b/.test(lower)
  ) {
    return 'shutdown'
  }
  if (/\b(?:restart|reboot)\b.*\b(?:pc|computer|laptop|desktop|machine|system|windows)\b/.test(lower) || /^(?:restart|reboot)(?:\s+my\s+pc|\s+pc)?[.!?]*$/.test(lower)) {
    return 'restart'
  }
  return null
}

export const ChatScreen: React.FC = () => {
  const { connectionState, setConnectionState } = useSession()
  const { systemStatus, devices, recentEvents, pushActivity, setVoiceState, emitCoreSignal } = useSundayStore()
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [loadingConvs, setLoadingConvs] = useState(false)
  const [conversationId, setConversationId] = useState<string | undefined>(() => loadPersistedChatState().conversationId)
  const [messages, setMessages] = useState<ChatMessage[]>(() => loadPersistedChatState().messages)
  const [input, setInput] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  React.useEffect(() => {
    if (!conversationId && messages.length === 0) {
      try {
        window.sessionStorage.removeItem(getChatStorageKey())
      } catch {
        // Ignore storage errors
      }
      return
    }
    savePersistedChatState(conversationId, messages)
  }, [conversationId, messages])
  const [attachments, setAttachments] = useState<ConversationAttachment[]>([])
  const [attachmentError, setAttachmentError] = useState<string | null>(null)
  const [streaming, setStreaming] = useState(false)
  const [voiceOpen, setVoiceOpen] = useState(false)
  const [speakingId, setSpeakingId] = useState<string | null>(null)
  const [copiedId, setCopiedId] = useState<string | null>(null)

  const abortRef = useRef<AbortController | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const bottomRef = useRef<HTMLDivElement | null>(null)
  const seenExternalTurnsRef = useRef<Set<string>>(new Set())

  useEffect(() => {
    bottomRef.current?.scrollIntoView?.({ behavior: 'smooth' })
  }, [messages])

  useEffect(() => {
    const onOpenVoice = () => setVoiceOpen(true)
    const onSharedChat = (ev: Event) => {
      const detail = (ev as CustomEvent<{ text?: string; imageBase64?: string; mimeType?: string }>).detail
      if (!detail) return
      if (detail.text) {
        setInput((prev) => (prev ? `${prev}\n${detail.text}` : detail.text || ''))
      }
      if (detail.imageBase64) {
        setAttachments((prev) =>
          prev.length >= MAX_ATTACHMENTS
            ? prev
            : [
                ...prev,
                {
                  name: 'shared-image.png',
                  mime_type: detail.mimeType || 'image/png',
                  kind: 'image',
                  data_base64: detail.imageBase64,
                },
              ],
        )
      }
    }
    window.addEventListener('sunday:open-voice', onOpenVoice)
    window.addEventListener('sunday:shared-chat', onSharedChat)
    return () => {
      window.removeEventListener('sunday:open-voice', onOpenVoice)
      window.removeEventListener('sunday:shared-chat', onSharedChat)
    }
  }, [])

  useEffect(() => {
    if (!recentEvents.length) return
    const ordered = [...recentEvents].reverse()
    for (const ev of ordered) {
      if (ev.type !== 'conversation.turn') continue
      if (seenExternalTurnsRef.current.has(ev.id)) continue
      const p = ev.payload || {}
      const taskId = typeof p.task_id === 'string' && p.task_id ? p.task_id : ev.task_id || ''
      const phase = typeof p.phase === 'string' ? p.phase : ''
      const userMsg = typeof p.user_message === 'string' ? p.user_message.trim() : ''
      const asstMsg = typeof p.assistant_message === 'string' ? p.assistant_message : ''
      const modelLabel = typeof p.model === 'string' ? p.model : 'sunday-orchestrator'
      const taskStatus = typeof p.status === 'string' ? p.status : phase === 'completed' ? 'completed' : 'running'
      if (!taskId || (phase !== 'started' && phase !== 'completed')) continue
      seenExternalTurnsRef.current.add(ev.id)
      if (seenExternalTurnsRef.current.size > 400) {
        const first = seenExternalTurnsRef.current.values().next().value
        if (first) seenExternalTurnsRef.current.delete(first)
      }

      const nowIso = ev.timestamp || new Date().toISOString()
      setMessages((prev) => {
        const existingIdx = prev.findIndex((m) => m.taskProgress?.taskId === taskId)
        if (phase === 'started') {
          if (
            existingIdx >= 0 ||
            prev.some((m) => m.streaming) ||
            (userMsg && prev.some((m) => m.role === 'user' && m.content.trim() === userMsg && Date.now() - Date.parse(m.timestamp) < 15000))
          ) {
            return prev
          }
          const next = [...prev]
          if (userMsg) {
            next.push({
              id: `ext-u-${taskId}`,
              role: 'user',
              content: userMsg,
              timestamp: nowIso,
            })
          }
          next.push({
            id: `ext-a-${taskId}`,
            role: 'assistant',
            content: '',
            timestamp: nowIso,
            streaming: true,
            routeLabel: modelLabel,
            taskProgress: {
              taskId,
              status: 'running',
              steps: ['Executing on Sunday Core'],
            },
          })
          return next
        }

        if (existingIdx >= 0) {
          return prev.map((m, idx) =>
            idx === existingIdx
              ? {
                  ...m,
                  streaming: false,
                  content: m.content || asstMsg,
                  taskProgress: {
                    ...(m.taskProgress ?? { taskId, steps: [] }),
                    status: taskStatus,
                  },
                }
              : m,
          )
        }
        if (prev.some((m) => m.streaming)) {
          return prev
        }
        const next = [...prev]
        if (userMsg) {
          next.push({
            id: `ext-u-${taskId}`,
            role: 'user',
            content: userMsg,
            timestamp: nowIso,
          })
        }
        next.push({
          id: `ext-a-${taskId}`,
          role: 'assistant',
          content: asstMsg || `Task ${taskStatus}.`,
          timestamp: nowIso,
          streaming: false,
          routeLabel: modelLabel,
          taskProgress: {
            taskId,
            status: taskStatus,
            steps: [],
          },
        })
        return next
      })
    }
  }, [recentEvents])

  const loadConversations = async () => {
    setLoadingConvs(true)
    try {
      const res = await apiClient.getJson<{ conversations: ConversationSummary[] }>('/conversations?limit=50')
      setConversations(res.conversations ?? [])
    } catch {
      // keep previous list if unreachable
    } finally {
      setLoadingConvs(false)
    }
  }

  const openConversation = async (conv: ConversationSummary) => {
    setDrawerOpen(false)
    try {
      const res = await apiClient.getJson<{
        conversation_id: string
        messages: Array<{ id: string; role: string; content: string; created_at?: string | null }>
      }>(`/conversations/${conv.id}/messages`)
      setConversationId(res.conversation_id)
      setMessages(
        (res.messages ?? []).map((m) => ({
          id: m.id,
          role: m.role === 'user' ? 'user' : 'assistant',
          content: m.content,
          timestamp: m.created_at || new Date().toISOString(),
        })),
      )
    } catch {
      // ignore error
    }
  }

  const startNewConversation = () => {
    abortRef.current?.abort()
    setStreaming(false)
    setConversationId(undefined)
    setMessages([])
    try {
      window.sessionStorage.removeItem(getChatStorageKey())
    } catch {
      // Ignore storage errors
    }
    setAttachments([])
    setAttachmentError(null)
    setDrawerOpen(false)
  }

  const handleAttachFiles = async (files: FileList | null) => {
    if (!files || files.length === 0) return
    setAttachmentError(null)
    const next: ConversationAttachment[] = [...attachments]
    for (const file of Array.from(files)) {
      if (next.length >= MAX_ATTACHMENTS) {
        setAttachmentError(`Maximum ${MAX_ATTACHMENTS} attachments allowed.`)
        break
      }
      if (file.size > MAX_FILE_BYTES) {
        setAttachmentError(`${file.name} exceeds 5 MB limit.`)
        continue
      }
      try {
        next.push(await readFileAsAttachment(file))
      } catch (err) {
        setAttachmentError(err instanceof Error ? err.message : 'Failed to attach file.')
      }
    }
    setAttachments(next)
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  const handleCancelTask = async (taskId: string) => {
    try {
      await apiClient.postJson(`/tasks/${taskId}/cancel`, {})
    } catch {
      // ignore
    }
  }

  const sendMessage = async (
    textToSend: string,
    retryDraftId?: string,
    retryAttachments?: ConversationAttachment[],
  ) => {
    const trimmed = textToSend.trim()
    const msgAttachments = retryAttachments ?? attachments
    if ((!trimmed && msgAttachments.length === 0) || streaming) return

    const nowIso = new Date().toISOString()
    const userMsgId = retryDraftId || `u-${Date.now()}`

    const isOffline =
      (typeof navigator !== 'undefined' && navigator.onLine === false) ||
      connectionState === 'offline'

    if (isOffline) {
      setMessages((prev) => {
        const filtered = retryDraftId ? prev.filter((m) => m.id !== retryDraftId) : prev
        return [
          ...filtered,
          {
            id: userMsgId,
            role: 'user',
            content: trimmed,
            timestamp: nowIso,
            draft: true,
            errorDetail: 'Offline — saved as unsent draft.',
            attachments: msgAttachments.length > 0 ? msgAttachments : undefined,
          },
        ]
      })
      if (!retryDraftId) {
        setInput('')
        setAttachments([])
      }
      return
    }

    const historyTurns = messages
      .filter((m) => !m.draft && m.content.trim())
      .slice(-10)
      .map((m) => ({ role: m.role, content: m.content }))

    const assistantMsgId = `a-${Date.now()}`
    setMessages((prev) => {
      const base = retryDraftId
        ? prev.map((m) => (m.id === retryDraftId ? { ...m, draft: false, errorDetail: undefined } : m))
        : [
            ...prev,
            {
              id: userMsgId,
              role: 'user' as const,
              content: trimmed,
              timestamp: nowIso,
              attachments: msgAttachments.length > 0 ? msgAttachments : undefined,
            },
          ]
      return [
        ...base,
        {
          id: assistantMsgId,
          role: 'assistant' as const,
          content: '',
          timestamp: nowIso,
          streaming: true,
        },
      ]
    })

    if (!retryDraftId) {
      setInput('')
      setAttachments([])
    }

    const controller = new AbortController()
    abortRef.current = controller
    setStreaming(true)
    setVoiceState({ thinking: true })
    pushActivity('Analyzing your request', 'THINK')
    emitCoreSignal({ type: 'command.received', source: 'conversation' })

    let receivedAnyFrame = false
    let receivedDone = false
    let streamedAssistantText = ''
    const powerAction = msgAttachments.length === 0 ? detectPowerAction(trimmed) : null
    const powerCompletionText =
      powerAction === 'shutdown'
        ? 'Shutdown executed on your PC. Connection closed as the PC powered off.'
        : powerAction === 'restart'
          ? 'Restart executed on your PC. Connection closed while the PC reboots.'
          : ''

    const updateAssistant = (updater: (msg: ChatMessage) => ChatMessage) => {
      setMessages((prev) => prev.map((m) => (m.id === assistantMsgId ? updater(m) : m)))
    }

    const onFrame = (frame: SseFrame) => {
      receivedAnyFrame = true
      if (frame.type === 'route') {
        if (frame.conversation_id) setConversationId(frame.conversation_id)
        const scopeTag = frame.is_local ? 'Local' : 'Online'
        updateAssistant((m) => ({ ...m, routeLabel: `${frame.model} (${scopeTag})` }))
        pushActivity('Generating response', 'STREAM')
      } else if (frame.type === 'delta') {
        streamedAssistantText += frame.text
        setVoiceState({ thinking: true })
        emitCoreSignal({ type: 'conversation.stream', phase: 'delta' })
        updateAssistant((m) => ({ ...m, content: m.content + frame.text }))
      } else if (frame.type === 'task_started') {
        pushActivity(`Executing ${frame.task_type || 'task'}`, 'ACT')
        emitCoreSignal({ type: 'task.event', eventType: 'task.started', taskType: frame.task_type })
        updateAssistant((m) => ({
          ...m,
          taskProgress: {
            taskId: frame.task_id,
            status: frame.status || 'running',
            steps: [`Started ${frame.task_type || 'task'}`],
          },
        }))
      } else if (frame.type === 'task_progress') {
        const stage = (frame.stage || frame.phase || 'ACT').toUpperCase()
        const rawSummary = frame.summary || frame.message || frame.step || stage || 'Executing step...'
        const baseLabel =
          frame.tool_id && !rawSummary.includes(frame.tool_id)
            ? `${frame.tool_id}: ${rawSummary}`
            : rawSummary
        const stepLine = frame.tool_result_summary
          ? `[${stage}] ${baseLabel} — ${frame.tool_result_summary}`
          : `[${stage}] ${baseLabel}`
        pushActivity(baseLabel, stage)
        emitCoreSignal({ type: 'task.event', eventType: 'task.progress' })
        updateAssistant((m) => {
          const priorSteps = m.taskProgress?.steps ?? []
          const nextSteps =
            priorSteps[priorSteps.length - 1] === stepLine ? priorSteps : [...priorSteps, stepLine]
          return {
            ...m,
            taskProgress: {
              taskId: frame.task_id || m.taskProgress?.taskId || '',
              status: 'running',
              elapsedSeconds: frame.elapsed_seconds,
              steps: nextSteps,
            },
          }
        })
      } else if (frame.type === 'task_heartbeat') {
        updateAssistant((m) => ({
          ...m,
          taskProgress: m.taskProgress
            ? { ...m.taskProgress, elapsedSeconds: frame.elapsed_seconds }
            : { taskId: frame.task_id, status: 'running', steps: [], elapsedSeconds: frame.elapsed_seconds },
        }))
      } else if (frame.type === 'task_completed') {
        receivedDone = true
        pushActivity('Completed operation', 'DONE')
        emitCoreSignal({ type: 'task.event', eventType: 'task.completed' })
        updateAssistant((m) => ({
          ...m,
          taskProgress: {
            taskId: frame.task_id,
            status: frame.status || 'completed',
            elapsedSeconds: frame.elapsed_seconds,
            error: frame.error,
            steps: m.taskProgress?.steps ?? [],
          },
        }))
      } else if (frame.type === 'error') {
        pushActivity('Error in stream', 'ERROR')
        updateAssistant((m) => ({
          ...m,
          streaming: false,
          content: m.content || `Error: ${frame.detail || 'Stream failed.'}`,
        }))
      } else if (frame.type === 'done') {
        receivedDone = true
        pushActivity('Response delivered', 'DONE')
        setVoiceState({ thinking: false })
        emitCoreSignal({ type: 'conversation.stream', phase: 'done' })
        updateAssistant((m) => ({ ...m, streaming: false }))
        if (getVoicePreferences().autoSpeak && streamedAssistantText.trim()) {
          setSpeakingId(assistantMsgId)
          void speakText(streamedAssistantText, (active) => {
            setVoiceState({ speaking: active })
          }).finally(() => {
            setSpeakingId((prev) => (prev === assistantMsgId ? null : prev))
            setVoiceState({ speaking: false })
          })
        }
      }
    }

    try {
      await streamConversation(
        {
          message: trimmed,
          conversation_id: conversationId,
          attachments: msgAttachments,
          history: historyTurns,
        },
        onFrame,
        controller.signal,
      )
      if (powerAction !== null && !receivedDone) {
        pushActivity(powerAction === 'shutdown' ? 'PC powered off' : 'PC rebooting', 'DONE')
        setConnectionState('disconnected')
        updateAssistant((m) => ({
          ...m,
          streaming: false,
          content: m.content || powerCompletionText,
          taskProgress: m.taskProgress
            ? { ...m.taskProgress, status: 'completed' }
            : undefined,
        }))
      } else {
        updateAssistant((m) => ({ ...m, streaming: false }))
      }
    } catch (err) {
      const aborted = err instanceof Error && err.name === 'AbortError'
      if (!aborted && powerAction !== null) {
        pushActivity(powerAction === 'shutdown' ? 'PC powered off' : 'PC rebooting', 'DONE')
        setConnectionState('disconnected')
        updateAssistant((m) => ({
          ...m,
          streaming: false,
          content: m.content || powerCompletionText,
          taskProgress: m.taskProgress
            ? { ...m.taskProgress, status: 'completed' }
            : undefined,
        }))
      } else if (!receivedAnyFrame && !aborted) {
        const errMsg = err instanceof Error ? err.message : 'Unable to send message.'
        setMessages((prev) =>
          prev
            .filter((m) => m.id !== assistantMsgId)
            .map((m) => (m.id === userMsgId ? { ...m, draft: true, errorDetail: errMsg } : m)),
        )
      } else {
        updateAssistant((m) => ({
          ...m,
          streaming: false,
          content: m.content || (aborted ? '_Stopped by user._' : '_Connection interrupted._'),
        }))
      }
    } finally {
      setStreaming(false)
      setVoiceState({ thinking: false })
      abortRef.current = null
    }
  }

  const mode = systemStatus?.mode ?? 'local'
  const isOnline = mode === 'online'
  const modeBadge = mode.toUpperCase()
  const pcOnline = devices.some((d) => !d.revoked && d.online)
  const activeConvTitle =
    conversations.find((c) => c.id === conversationId)?.title ||
    'Sunday Assistant & PC Workflow'

  return (
    <div className="flex flex-col flex-1 min-h-0 h-full relative">
      {/* Context & Engine Telemetry Sub-rail */}
      <div className="rounded-2xl border border-border bg-card shrink-0 w-full p-2.5 flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2 font-mono text-[11px] text-muted-foreground">
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="size-2 rounded-full bg-accent shrink-0" />
            <span className="text-foreground font-medium truncate">
              {systemStatus?.active_provider || (isOnline ? 'Cloud API' : 'Ollama')} ·{' '}
              {systemStatus?.active_model || 'Auto'}
            </span>
            <span className="bg-secondary px-1.5 py-0.5 rounded text-secondary-foreground text-[10px] shrink-0">
              {modeBadge}
            </span>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <span className="bg-secondary border border-border px-2 py-0.5 rounded-full flex items-center gap-1 text-foreground text-[10px]">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  pcOnline ? 'bg-positive' : 'bg-muted-foreground'
                }`}
              />
              PC Link
            </span>
            <button
              type="button"
              onClick={() => {
                setDrawerOpen(true)
                void loadConversations()
              }}
              aria-label="Open conversations"
              className="w-7 h-7 rounded-lg border border-[#1e2636] bg-[#161c26] flex items-center justify-center text-[#94a3b8] hover:text-[#e3e2e5] transition-colors"
            >
              <Menu size={14} />
            </button>
            <button
              type="button"
              onClick={startNewConversation}
              aria-label="New conversation"
              className="w-7 h-7 rounded-lg border border-[#1e2636] bg-[#161c26] flex items-center justify-center text-[#94a3b8] hover:text-[#e3e2e5] transition-colors"
            >
              <SquarePen size={14} />
            </button>
          </div>
        </div>

        <div className="flex items-center gap-1.5 truncate pt-0.5">
          <FolderKanban size={14} className="text-[#94a3b8] shrink-0" />
          <span className="text-[12px] text-[#c1c7d2] truncate">{activeConvTitle}</span>
        </div>
      </div>

      {/* Shared Conversation Drawer */}
      {drawerOpen && (
        <div className="fixed inset-0 z-50 flex">
          <div className="w-72 max-w-[82vw] bg-[#0f131a] border-r border-[#1e2636] h-full p-4 flex flex-col pt-safe pb-safe">
            <div className="flex items-center justify-between pb-3 border-b border-[#1e2636]">
              <span className="font-display text-sm font-semibold text-[#e3e2e5]">Conversations</span>
              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                aria-label="Close drawer"
                className="p-2 text-[#94a3b8] hover:text-[#e3e2e5]"
              >
                <X size={17} />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto py-3 space-y-1">
              {loadingConvs && <div className="text-xs text-[#94a3b8] px-2">Loading shared threads…</div>}
              {!loadingConvs && conversations.length === 0 && (
                <div className="text-xs text-[#94a3b8] px-2">No shared conversations yet.</div>
              )}
              {conversations.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => void openConversation(c)}
                  className={`w-full text-left px-3 py-2.5 rounded-lg border text-xs transition-colors ${
                    c.id === conversationId
                      ? 'border-[#ff8a00]/40 bg-[#ff8a00]/10 text-[#e3e2e5]'
                      : 'border-transparent hover:bg-white/[0.04] text-[#94a3b8]'
                  }`}
                >
                  <div className="font-medium truncate text-[#e3e2e5]">{c.title}</div>
                  {c.updated_at && (
                    <div className="font-mono text-[10px] text-[#94a3b8] mt-0.5">
                      {formatTime(c.updated_at)}
                    </div>
                  )}
                </button>
              ))}
            </div>
          </div>
          <div className="flex-1 bg-black/60" onClick={() => setDrawerOpen(false)} />
        </div>
      )}

      {/* Messages Stream */}
      <div
        className={
          messages.length === 0
            ? 'flex-1 min-h-0 overflow-hidden flex flex-col items-center justify-center px-4 text-center'
            : 'flex-1 min-h-0 overflow-y-auto overscroll-contain py-3 space-y-5'
        }
      >
        {messages.length === 0 ? (
          <div className="flex flex-col items-center justify-center text-center space-y-2.5 px-4">
            <div className="size-14 rounded-2xl border border-border bg-card flex items-center justify-center">
              <SundayLogo size={36} />
            </div>
            <h2 className="text-[22px] font-medium tracking-tight text-foreground">
              {greetingForHour()}
            </h2>
            <p className="text-[13px] text-muted-foreground">Ready when you are.</p>
          </div>
        ) : (
          messages.map((msg) =>
            msg.role === 'user' ? (
              <div key={msg.id} className="flex flex-col items-end w-full pl-6">
                <div
                  className={`max-w-[90%] rounded-xl border px-3.5 py-2.5 text-[14px] leading-relaxed ${
                    msg.draft
                      ? 'border-accent/45 bg-accent/10 text-foreground'
                      : 'border-border bg-secondary text-foreground'
                  }`}
                >
                  <div className="whitespace-pre-wrap break-words">{msg.content}</div>
                  {msg.attachments && msg.attachments.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {msg.attachments.map((a, idx) => (
                        <span
                          key={`${msg.id}-att-${idx}`}
                          className="rounded-md border border-[#1e2636] bg-[#080a0f] px-2 py-0.5 font-mono text-[10.5px] text-[#94a3b8]"
                        >
                          {a.name}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
                <div className="flex items-center gap-1.5 mt-1 pr-1 font-mono text-[10px] text-[#94a3b8]">
                  {msg.draft ? (
                    <>
                      <AlertTriangle size={11} className="text-[#ffb77f]" />
                      <span className="text-[#ffb77f] font-medium">Unsent draft</span>
                      <button
                        type="button"
                        onClick={() => void sendMessage(msg.content, msg.id, msg.attachments)}
                        className="ml-1 inline-flex items-center gap-1 rounded border border-[#ff8a00]/40 px-1.5 py-0.5 text-[10px] text-[#ffb77f]"
                      >
                        <RotateCcw size={10} /> Retry
                      </button>
                    </>
                  ) : (
                    <span>{formatTime(msg.timestamp)} · Sent</span>
                  )}
                </div>
                {msg.draft && msg.errorDetail && (
                  <span className="text-[10px] text-[#ffb77f] px-1 mt-0.5">{msg.errorDetail}</span>
                )}
              </div>
            ) : (
              <div key={msg.id} className="flex flex-col items-start w-full pr-1">
                {/* Status Badge */}
                <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-[#101620] border border-[#1e2636] mb-2">
                  <CheckCircle2 size={13} className="text-[#ffb77f]" />
                  <span className="font-mono text-[10px] text-[#94a3b8]">
                    {msg.routeLabel ? `Executed via ${msg.routeLabel}` : 'Sunday Response'}
                  </span>
                </div>

                {msg.taskProgress && (
                  <div className="w-full rounded-xl border border-border bg-card p-3 mb-2 flex flex-col gap-1.5 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[11px] text-[#f5a623]">
                        Task · {msg.taskProgress.status}
                      </span>
                      {msg.taskProgress.taskId &&
                        ['running', 'queued', 'verifying'].includes(
                          msg.taskProgress.status.toLowerCase(),
                        ) && (
                          <button
                            type="button"
                            onClick={() => void handleCancelTask(msg.taskProgress!.taskId)}
                            className="rounded-md bg-[#93000a]/70 px-2 py-0.5 font-mono text-[10px] text-[#ffdad6]"
                          >
                            Cancel
                          </button>
                        )}
                    </div>
                    {msg.taskProgress.steps.length > 0 && (
                      <ul className="space-y-1 font-mono text-[11px] text-[#94a3b8]">
                        {msg.taskProgress.steps.slice(-4).map((st, idx) => (
                          <li key={idx} className="truncate">
                            › {st}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}

                <div className="w-full text-[#e3e2e5] text-[14px]">
                  {msg.content ? (
                    <MarkdownContent content={msg.content} />
                  ) : (
                    msg.streaming && (
                      <div className="flex items-center gap-2 text-xs text-[#94a3b8]">
                        <Loader2 size={14} className="animate-spin text-[#ff8a00]" />
                        <span>Thinking…</span>
                      </div>
                    )
                  )}
                </div>

                {/* Compact Action Row (Copy + Play, no thumbs up/down) */}
                <div className="w-full pt-2 flex items-center justify-between text-[#94a3b8]">
                  {!msg.streaming && msg.content ? (
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => {
                          void navigator.clipboard?.writeText(msg.content)
                          setCopiedId(msg.id)
                          window.setTimeout(
                            () => setCopiedId((prev) => (prev === msg.id ? null : prev)),
                            1500,
                          )
                        }}
                        aria-label="Copy response"
                        className="h-8 px-2.5 rounded-xl bg-[#1f2022] border border-[#292d33] hover:bg-[#292a2c] text-[#c1c7d2] hover:text-[#e3e2e5] transition-colors flex items-center gap-1"
                      >
                        {copiedId === msg.id ? (
                          <Check size={13} className="text-[#ffb77f]" />
                        ) : (
                          <Copy size={13} />
                        )}
                        <span className="font-mono text-[10px]">
                          {copiedId === msg.id ? 'Copied' : 'Copy'}
                        </span>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          if (speakingId === msg.id) {
                            stopSpeaking()
                            setSpeakingId(null)
                            setVoiceState({ speaking: false })
                          } else {
                            setSpeakingId(msg.id)
                            void speakText(msg.content, (active) => {
                              setVoiceState({ speaking: active })
                            }).finally(() => {
                              setSpeakingId((prev) => (prev === msg.id ? null : prev))
                              setVoiceState({ speaking: false })
                            })
                          }
                        }}
                        aria-label={speakingId === msg.id ? 'Stop speaking' : 'Read aloud'}
                        className="h-8 px-2.5 rounded-xl bg-[#1f2022] border border-[#292d33] hover:bg-[#292a2c] text-[#ffb77f] transition-colors flex items-center gap-1"
                      >
                        <Volume2 size={13} />
                        <span className="font-mono text-[10px]">
                          {speakingId === msg.id ? 'Stop' : 'Play'}
                        </span>
                      </button>
                      {speakingId === msg.id && (
                        <button
                          type="button"
                          onClick={() => {
                            void bargeInVoice(conversationId || 'mobile')
                            setSpeakingId(null)
                            setVoiceState({ speaking: false })
                            setVoiceOpen(true)
                          }}
                          aria-label="Interrupt and speak"
                          className="h-8 px-2.5 rounded-xl bg-[#93000a]/35 border border-[#ffb4ab]/35 text-[#ffb4ab] transition-colors flex items-center gap-1"
                        >
                          <Mic size={12} />
                          <span className="font-mono text-[10px]">Interrupt</span>
                        </button>
                      )}
                    </div>
                  ) : (
                    <span />
                  )}
                  <span className="font-mono text-[10px]">{formatTime(msg.timestamp)}</span>
                </div>
              </div>
            ),
          )
        )}
        <div ref={bottomRef} />
      </div>

      <div className="shrink-0 pt-2 pb-1">
        {/* Attachment chips & validation banner */}
        {(attachments.length > 0 || attachmentError) && (
          <div className="pb-2 space-y-1">
            {attachmentError && <div className="text-[11px] text-[#ffb77f]">{attachmentError}</div>}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {attachments.map((att, idx) => (
                  <span
                    key={`${att.name}-${idx}`}
                    className="inline-flex items-center gap-1 rounded-lg border border-[#1e2636] bg-[#161c26] px-2.5 py-1 font-mono text-[11px] text-[#e3e2e5]"
                  >
                    <span className="truncate max-w-[140px]">{att.name}</span>
                    <button
                      type="button"
                      onClick={() => setAttachments((prev) => prev.filter((_, i) => i !== idx))}
                      aria-label={`Remove ${att.name}`}
                      className="text-[#94a3b8] hover:text-[#e3e2e5]"
                    >
                      <X size={12} />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Inline Voice Composer OR Message Composer */}
        {voiceOpen ? (
          <InlineVoiceComposer
            onSendTranscript={(voiceText) => {
              setVoiceOpen(false)
              void sendMessage(voiceText)
            }}
            onCancel={() => setVoiceOpen(false)}
            onListeningChange={(isListening, level) =>
              setVoiceState({ listening: isListening, audioLevel: level ?? 0 })
            }
          />
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault()
              void sendMessage(input)
            }}
            className="w-full rounded-2xl border border-border bg-card focus-within:border-white/[0.25] px-2.5 py-2 flex items-end gap-2 transition-colors"
          >
            <input
              ref={fileInputRef}
              type="file"
              multiple
              className="hidden"
              onChange={(e) => void handleAttachFiles(e.target.files)}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              aria-label="Attach file"
              className="size-11 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors shrink-0"
            >
              <Plus size={18} strokeWidth={1.5} />
            </button>

            <textarea
              ref={textareaRef}
              rows={1}
              value={input}
              onChange={(e) => {
                setInput(e.target.value)
                const el = e.target
                el.style.height = 'auto'
                el.style.height = `${Math.min(el.scrollHeight, 120)}px`
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault()
                  void sendMessage(input)
                }
              }}
              placeholder="Message Sunday..."
              aria-label="Message Sunday"
              className="flex-1 min-w-0 max-h-[120px] resize-none bg-transparent text-foreground text-[15px] leading-relaxed placeholder:text-muted-foreground focus:outline-none px-1.5 py-2"
            />

            <button
              type="button"
              onClick={() => setVoiceOpen(true)}
              title="Voice input"
              aria-label="Voice input"
              className="size-11 rounded-xl bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground transition-colors flex items-center justify-center shrink-0"
            >
              <Mic size={17} strokeWidth={1.5} />
            </button>

            {streaming ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                aria-label="Stop streaming"
                className="size-11 shrink-0 rounded-xl bg-primary hover:bg-white text-primary-foreground flex items-center justify-center transition-transform active:scale-95"
              >
                <Square size={14} fill="currentColor" />
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim() && attachments.length === 0}
                aria-label="Send message"
                className="size-11 shrink-0 rounded-xl bg-primary hover:bg-white text-primary-foreground flex items-center justify-center disabled:opacity-35 transition-transform active:scale-95"
              >
                <ArrowUp size={18} strokeWidth={2} />
              </button>
            )}
          </form>
        )}
      </div>
    </div>
  )
}
