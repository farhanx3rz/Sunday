import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ChevronDown,
  FileText,
  Menu,
  Mic,
  Plus,
  Square,
  SquarePen,
  X,
} from 'lucide-react'
import { apiClient } from '../api/apiClient'
import { useSession } from '../api/session'
import { streamConversation, type ConversationAttachment, type SseFrame } from '../api/sse'
import { ChatMessageRow, type ChatMessage } from '../components/ChatMessageRow'
import { ChatModelSheet } from '../components/ChatModelSheet'
import { ConversationDrawer, type ConversationSummary } from '../components/ConversationDrawer'
import { SundayLogo } from '../components/SundayLogo'
import { Skeleton } from '../components/ui/skeleton'
import { InlineVoiceComposer, bargeInVoice, getVoicePreferences, speakText, stopSpeaking } from '../components/VoiceSheet'
import { pushBackHandler } from '../lib/backStack'
import { triggerHaptic } from '../lib/nativeBridge'
import { useSundayStore } from '../state/store'

export type { ChatMessage, ChatTaskProgress } from '../components/ChatMessageRow'
export type { ConversationSummary } from '../components/ConversationDrawer'

const MAX_ATTACHMENTS = 6
const MAX_FILE_BYTES = 5 * 1024 * 1024
const EMPTY_SUGGESTIONS: Array<{ text: string; delayMs: number }> = [
  { text: "Summarize what's running on my PC", delayMs: 0 },
  { text: 'Draft a quick plan for today', delayMs: 45 },
  { text: 'Help me debug a problem', delayMs: 80 },
]

function greetingForHour(): string {
  const hr = new Date().getHours()
  if (hr < 5) return 'Welcome back'
  if (hr < 12) return 'Good morning'
  if (hr < 17) return 'Good afternoon'
  return 'Good evening'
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
  const [convLoadError, setConvLoadError] = useState<string | null>(null)
  const [convSearch, setConvSearch] = useState('')
  const [editingConvId, setEditingConvId] = useState<string | null>(null)
  const [editingConvTitle, setEditingConvTitle] = useState('')
  const [confirmDeleteConvId, setConfirmDeleteConvId] = useState<string | null>(null)
  const [convActionBusyId, setConvActionBusyId] = useState<string | null>(null)
  const [convActionError, setConvActionError] = useState<string | null>(null)
  const [conversationId, setConversationId] = useState<string | undefined>(() => loadPersistedChatState().conversationId)
  const [messages, setMessages] = useState<ChatMessage[]>(() => loadPersistedChatState().messages)
  const [input, setInput] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    if (!input) {
      el.style.height = ''
      return
    }
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 140)}px`
  }, [input])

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
  const [modelSheetOpen, setModelSheetOpen] = useState(false)
  const [voiceOpen, setVoiceOpen] = useState(false)
  const [speakingId, setSpeakingId] = useState<string | null>(null)
  const [copiedId, setCopiedId] = useState<string | null>(null)
  const [loadingMessages, setLoadingMessages] = useState(false)
  const [chatLoadError, setChatLoadError] = useState<{ conv: ConversationSummary; message: string } | null>(null)
  const [showJumpToBottom, setShowJumpToBottom] = useState(false)

  const abortRef = useRef<AbortController | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const scrollContainerRef = useRef<HTMLDivElement | null>(null)
  const bottomRef = useRef<HTMLDivElement | null>(null)
  const isNearBottomRef = useRef(true)
  const seenExternalTurnsRef = useRef<Set<string>>(new Set())
  const freshUserMsgIdsRef = useRef<Set<string>>(new Set())

  const scrollToBottom = useCallback((behavior: ScrollBehavior = 'smooth') => {
    const el = scrollContainerRef.current
    const reduced =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches
    const resolvedBehavior: ScrollBehavior = reduced ? 'auto' : behavior
    if (el && el.scrollHeight > el.clientHeight) {
      if (resolvedBehavior === 'auto') {
        el.scrollTop = el.scrollHeight
      } else if (typeof el.scrollTo === 'function') {
        el.scrollTo({ top: el.scrollHeight, behavior: resolvedBehavior })
      } else {
        el.scrollTop = el.scrollHeight
      }
    }
    bottomRef.current?.scrollIntoView?.({ behavior: resolvedBehavior })
    isNearBottomRef.current = true
    setShowJumpToBottom(false)
  }, [])

  const handleMessageScroll = useCallback(() => {
    const el = scrollContainerRef.current
    if (!el) return
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    const nearBottom = distFromBottom < 72
    isNearBottomRef.current = nearBottom
    setShowJumpToBottom((prev) => (prev === !nearBottom ? prev : !nearBottom))
  }, [])

  useEffect(() => {
    if (!isNearBottomRef.current) return
    scrollToBottom(streaming ? 'auto' : 'smooth')
  }, [messages, streaming, scrollToBottom])

  useEffect(() => {
    const vv = typeof window !== 'undefined' ? window.visualViewport : null
    if (!vv) return
    const onResize = () => {
      if (isNearBottomRef.current) {
        scrollToBottom('auto')
      }
    }
    vv.addEventListener('resize', onResize)
    return () => vv.removeEventListener('resize', onResize)
  }, [scrollToBottom])

  useEffect(() => {
    if (!voiceOpen) return
    return pushBackHandler(() => {
      setVoiceOpen(false)
      return true
    })
  }, [voiceOpen])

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
              ? m.streaming
                ? m
                : {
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
    setConvLoadError(null)
    try {
      const res = await apiClient.getJson<{ conversations: ConversationSummary[] }>('/conversations?limit=50')
      setConversations(res.conversations ?? [])
    } catch (err) {
      setConvLoadError(err instanceof Error ? err.message : 'Unable to load conversations.')
    } finally {
      setLoadingConvs(false)
    }
  }

  const openConversation = async (conv: ConversationSummary) => {
    setDrawerOpen(false)
    setLoadingMessages(true)
    setChatLoadError(null)
    freshUserMsgIdsRef.current.clear()
    isNearBottomRef.current = true
    setShowJumpToBottom(false)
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
    } catch (err) {
      setChatLoadError({
        conv,
        message: err instanceof Error ? err.message : 'Unable to load conversation messages.',
      })
    } finally {
      setLoadingMessages(false)
    }
  }

  const startNewConversation = () => {
    abortRef.current?.abort()
    setStreaming(false)
    setConversationId(undefined)
    setMessages([])
    freshUserMsgIdsRef.current.clear()
    try {
      window.sessionStorage.removeItem(getChatStorageKey())
    } catch {
      // Ignore storage errors
    }
    setAttachments([])
    setAttachmentError(null)
    setEditingConvId(null)
    setConfirmDeleteConvId(null)
    setConvActionError(null)
    setDrawerOpen(false)
  }

  const handleRenameConversation = async (convId: string) => {
    const trimmedTitle = editingConvTitle.trim()
    if (!trimmedTitle) {
      setConvActionError('Chat title cannot be empty.')
      return
    }
    setConvActionBusyId(convId)
    setConvActionError(null)
    try {
      const updated = await apiClient.patchJson<ConversationSummary>(`/conversations/${convId}`, {
        title: trimmedTitle,
      })
      setConversations((prev) =>
        prev.map((c) => (c.id === convId ? { ...c, title: updated.title || trimmedTitle } : c)),
      )
      setEditingConvId(null)
      setEditingConvTitle('')
    } catch (err) {
      setConvActionError(err instanceof Error ? err.message : 'Failed to rename conversation.')
    } finally {
      setConvActionBusyId(null)
    }
  }

  const handleDeleteConversation = async (convId: string) => {
    setConvActionBusyId(convId)
    setConvActionError(null)
    try {
      await apiClient.deleteJson(`/conversations/${convId}`)
      setConversations((prev) => prev.filter((c) => c.id !== convId))
      setConfirmDeleteConvId(null)
      if (editingConvId === convId) {
        setEditingConvId(null)
        setEditingConvTitle('')
      }
      if (convId === conversationId) {
        abortRef.current?.abort()
        setStreaming(false)
        setConversationId(undefined)
        setMessages([])
        try {
          window.sessionStorage.removeItem(getChatStorageKey())
        } catch {
          // Ignore storage errors
        }
      }
    } catch (err) {
      setConvActionError(err instanceof Error ? err.message : 'Failed to delete conversation.')
    } finally {
      setConvActionBusyId(null)
    }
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
    baseMessagesOverride?: ChatMessage[],
  ) => {
    const trimmed = textToSend.trim()
    const msgAttachments = retryAttachments ?? attachments
    if ((!trimmed && msgAttachments.length === 0) || streaming) return

    triggerHaptic('light')
    isNearBottomRef.current = true
    setShowJumpToBottom(false)
    const nowIso = new Date().toISOString()
    const userMsgId = retryDraftId || `u-${Date.now()}`
    if (!retryDraftId) {
      freshUserMsgIdsRef.current.add(userMsgId)
    }
    const sourceMessages = baseMessagesOverride ?? messages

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

    const historyTurns = sourceMessages
      .filter((m) => !m.draft && m.content.trim())
      .slice(-10)
      .map((m) => ({ role: m.role, content: m.content }))

    const assistantMsgId = `a-${Date.now()}`
    setMessages(() => {
      const base = retryDraftId
        ? sourceMessages.map((m) => (m.id === retryDraftId ? { ...m, draft: false, errorDetail: undefined } : m))
        : [
            ...sourceMessages,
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
        const modelStr = String(frame.model || '').trim()
        const routeLabel = modelStr.toLowerCase().endsWith(`(${scopeTag.toLowerCase()})`)
          ? modelStr
          : `${modelStr} (${scopeTag})`
        updateAssistant((m) => ({
          ...m,
          routeLabel,
          ...(frame.provider === 'my_gpu' ? { statusText: 'Starting GPU…' } : {}),
        }))
        pushActivity('Generating response', 'STREAM')
      } else if (frame.type === 'status') {
        updateAssistant((m) => ({ ...m, statusText: frame.text }))
      } else if (frame.type === 'delta') {
        streamedAssistantText += frame.text
        setVoiceState({ thinking: true })
        emitCoreSignal({ type: 'conversation.stream', phase: 'delta' })
        updateAssistant((m) => ({ ...m, content: m.content + frame.text, statusText: undefined }))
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
          statusText: undefined,
          emptyResponse: !m.content.trim(),
          errorDetail: frame.detail || 'Stream failed.',
        }))
      } else if (frame.type === 'done') {
        receivedDone = true
        pushActivity('Response delivered', 'DONE')
        setVoiceState({ thinking: false })
        emitCoreSignal({ type: 'conversation.stream', phase: 'done' })
        updateAssistant((m) => {
          const isEmpty = !m.content.trim() && !m.taskProgress
          return {
            ...m,
            streaming: false,
            statusText: undefined,
            ...(isEmpty
              ? {
                  emptyResponse: true,
                  errorDetail: m.errorDetail || 'No response returned by the model.',
                }
              : {}),
          }
        })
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
        updateAssistant((m) => {
          const isEmpty = !m.content.trim() && !m.taskProgress
          return {
            ...m,
            streaming: false,
            statusText: undefined,
            ...(isEmpty
              ? {
                  emptyResponse: true,
                  errorDetail: m.errorDetail || 'No response returned by the model.',
                }
              : {}),
          }
        })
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

  const handleCopyMessage = useCallback((msgId: string, content: string) => {
    void navigator.clipboard?.writeText(content)
    setCopiedId(msgId)
    window.setTimeout(() => setCopiedId((prev) => (prev === msgId ? null : prev)), 1500)
  }, [])

  const handleToggleSpeak = useCallback(
    (msgId: string, content: string) => {
      if (speakingId === msgId) {
        stopSpeaking()
        setSpeakingId(null)
        setVoiceState({ speaking: false })
      } else {
        setSpeakingId(msgId)
        void speakText(content, (active) => {
          setVoiceState({ speaking: active })
        }).finally(() => {
          setSpeakingId((prev) => (prev === msgId ? null : prev))
          setVoiceState({ speaking: false })
        })
      }
    },
    [speakingId, setVoiceState],
  )

  const handleInterruptSpeak = useCallback(() => {
    void bargeInVoice(conversationId || 'mobile')
    setSpeakingId(null)
    setVoiceState({ speaking: false })
    setVoiceOpen(true)
  }, [conversationId, setVoiceState])

  const handleRetryDraft = useCallback(
    (msg: ChatMessage) => {
      void sendMessage(msg.content, msg.id, msg.attachments)
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [conversationId, streaming, connectionState],
  )

  const handleEditUserMessage = useCallback(
    (msgId: string, nextContent: string) => {
      const idx = messages.findIndex((m) => m.id === msgId)
      if (idx < 0) return
      const target = messages[idx]
      const priorMessages = messages.slice(0, idx)
      void sendMessage(nextContent, undefined, target.attachments, priorMessages)
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [messages, conversationId, streaming, connectionState],
  )

  const handleRetryEmpty = useCallback(
    (msgId: string) => {
      const idx = messages.findIndex((m) => m.id === msgId)
      if (idx < 0) return
      const prevUser = [...messages.slice(0, idx)].reverse().find((m) => m.role === 'user')
      if (!prevUser) return
      void sendMessage(prevUser.content, undefined, prevUser.attachments)
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [messages, conversationId, streaming, connectionState],
  )

  const handleRegenerate = useCallback(
    (msgId: string) => {
      const idx = messages.findIndex((m) => m.id === msgId)
      if (idx < 0) return
      let prevUserIdx = -1
      for (let i = idx - 1; i >= 0; i -= 1) {
        if (messages[i].role === 'user') {
          prevUserIdx = i
          break
        }
      }
      if (prevUserIdx < 0) return
      const prevUser = messages[prevUserIdx]
      const baseBeforeUser = messages.slice(0, prevUserIdx)
      void sendMessage(prevUser.content, undefined, prevUser.attachments, baseBeforeUser)
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [messages, conversationId, streaming, connectionState],
  )

  const handleCancelTaskCb = useCallback((taskId: string) => {
    void handleCancelTask(taskId)
  }, [])

  const pcOnline = devices.some((d) => !d.revoked && d.online)
  const activeModelLabel = systemStatus?.active_model || 'Auto'

  return (
    <div className="flex flex-col flex-1 min-h-0 h-full relative">
      {/* Minimalist Chat Top Bar */}
      <div className="shrink-0 pt-safe border-b border-border bg-background/95 backdrop-blur-md">
        <div className="h-14 px-2 flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => {
              setDrawerOpen(true)
              void loadConversations()
            }}
            aria-label="Open conversations"
            className="size-11 rounded-xl hover:bg-secondary/70 flex items-center justify-center text-foreground transition-colors shrink-0 sunday-press"
          >
            <Menu size={20} strokeWidth={1.6} />
          </button>

          <button
            type="button"
            onClick={() => {
              triggerHaptic('light')
              setModelSheetOpen(true)
            }}
            aria-label="Model and connection"
            className="min-h-[44px] px-3 rounded-xl hover:bg-secondary/60 flex flex-col items-center justify-center min-w-0 max-w-[65%] transition-colors sunday-press"
          >
            <span className="flex items-center gap-1.5">
              <SundayLogo size={16} />
              <span className="text-[15px] font-medium tracking-[-0.015em] text-foreground">
                Sunday
              </span>
              <ChevronDown size={14} className="text-muted-foreground shrink-0" />
            </span>
            <span className="flex items-center gap-1.5 min-w-0 max-w-full">
              <span
                className={`size-1.5 rounded-full shrink-0 ${
                  pcOnline ? 'bg-positive' : 'bg-muted-foreground/60'
                }`}
              />
              <span className="font-mono text-[11px] text-muted-foreground truncate max-w-[180px]">
                {activeModelLabel}
              </span>
            </span>
          </button>

          <button
            type="button"
            onClick={startNewConversation}
            aria-label="New conversation"
            className="size-11 rounded-xl hover:bg-secondary/70 flex items-center justify-center text-foreground transition-colors shrink-0 sunday-press"
          >
            <SquarePen size={19} strokeWidth={1.6} />
          </button>
        </div>
      </div>

      {/* Model & Connection Sheet */}
      <ChatModelSheet open={modelSheetOpen} onClose={() => setModelSheetOpen(false)} />

      {/* Shared Conversation Drawer */}
      <ConversationDrawer
        open={drawerOpen}
        onOpen={() => {
          setDrawerOpen(true)
          void loadConversations()
        }}
        onClose={() => setDrawerOpen(false)}
        conversations={conversations}
        activeConversationId={conversationId}
        loading={loadingConvs}
        loadError={convLoadError}
        onRetryLoad={() => void loadConversations()}
        searchQuery={convSearch}
        onSearchChange={setConvSearch}
        onNewChat={startNewConversation}
        onSelectConversation={(c) => void openConversation(c)}
        editingConvId={editingConvId}
        editingConvTitle={editingConvTitle}
        onStartRename={(c) => {
          setConfirmDeleteConvId(null)
          setEditingConvId(c.id)
          setEditingConvTitle(c.title)
          setConvActionError(null)
        }}
        onEditingTitleChange={setEditingConvTitle}
        onSaveRename={(id) => void handleRenameConversation(id)}
        onCancelRename={() => {
          setEditingConvId(null)
          setEditingConvTitle('')
        }}
        confirmDeleteConvId={confirmDeleteConvId}
        onToggleConfirmDelete={(id) => {
          setEditingConvId(null)
          setConfirmDeleteConvId(id)
          setConvActionError(null)
        }}
        onDeleteConversation={(id) => void handleDeleteConversation(id)}
        actionBusyId={convActionBusyId}
        actionError={convActionError}
      />

      {/* Messages Stream */}
      <div className="relative flex-1 min-h-0 flex flex-col">
        <div
          ref={scrollContainerRef}
          onScroll={handleMessageScroll}
          className={
            messages.length === 0 && !loadingMessages && !chatLoadError
              ? 'flex-1 min-h-0 overflow-hidden flex flex-col items-center justify-center px-5 text-center'
              : 'flex-1 min-h-0 overflow-y-auto overscroll-contain px-4 py-4 space-y-6'
          }
        >
          {loadingMessages ? (
            <div className="space-y-4 py-2" aria-label="Loading conversation">
              <div className="flex justify-end pl-12">
                <Skeleton className="h-12 w-3/4 rounded-2xl" />
              </div>
              <div className="space-y-2 pr-8">
                <Skeleton className="h-5 w-32 rounded-full" />
                <Skeleton className="h-20 w-full rounded-2xl" />
              </div>
              <div className="flex justify-end pl-16">
                <Skeleton className="h-10 w-2/3 rounded-2xl" />
              </div>
            </div>
          ) : chatLoadError ? (
            <div className="rounded-2xl border border-destructive/35 bg-destructive/10 p-4 flex items-center justify-between gap-3 text-xs text-destructive-foreground">
              <div className="flex items-center gap-2 min-w-0">
                <AlertTriangle size={16} className="text-destructive shrink-0" />
                <span className="truncate">{chatLoadError.message}</span>
              </div>
              <button
                type="button"
                onClick={() => void openConversation(chatLoadError.conv)}
                className="min-h-[44px] px-3.5 rounded-xl border border-destructive/40 bg-destructive/20 font-mono text-[11px] shrink-0 sunday-press"
              >
                Retry
              </button>
            </div>
          ) : messages.length === 0 ? (
            <div className="w-full flex flex-col items-center justify-center text-center space-y-5">
              <div className="flex flex-col items-center space-y-2.5">
                <div className="size-13 rounded-2xl border border-border bg-card flex items-center justify-center">
                  <SundayLogo size={34} />
                </div>
                <h2 className="text-[24px] font-medium tracking-[-0.02em] text-foreground">
                  {greetingForHour()}
                </h2>
              </div>

              <div className="w-full max-w-[320px] flex flex-col gap-2">
                {EMPTY_SUGGESTIONS.map((item) => (
                  <button
                    key={item.text}
                    type="button"
                    style={{ animationDelay: `${item.delayMs}ms` }}
                    onClick={() => {
                      void sendMessage(item.text)
                    }}
                    className="w-full min-h-[44px] px-4 py-3 rounded-2xl border border-border bg-card hover:bg-secondary text-left text-[14.5px] leading-snug text-foreground/90 transition-colors sunday-press sunday-chip-enter"
                  >
                    {item.text}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg, msgIdx) => {
              const hasPrevUser = messages.slice(0, msgIdx).some((m) => m.role === 'user')
              return (
                <ChatMessageRow
                  key={msg.id}
                  msg={msg}
                  isNew={msg.role === 'user' && freshUserMsgIdsRef.current.has(msg.id)}
                  streaming={streaming}
                  copiedId={copiedId}
                  speakingId={speakingId}
                  canRetryEmpty={hasPrevUser}
                  canRegenerate={hasPrevUser}
                  onRetryDraft={handleRetryDraft}
                  onEditUserMessage={handleEditUserMessage}
                  onRetryEmpty={handleRetryEmpty}
                  onRegenerate={handleRegenerate}
                  onCancelTask={handleCancelTaskCb}
                  onCopy={handleCopyMessage}
                  onToggleSpeak={handleToggleSpeak}
                  onInterruptSpeak={handleInterruptSpeak}
                />
              )
            })
          )}
          <div ref={bottomRef} />
        </div>

        {/* Floating Jump-to-Bottom Button */}
        <div className="pointer-events-none absolute inset-x-0 bottom-3 z-20 flex justify-center">
          <button
            type="button"
            onClick={() => scrollToBottom('smooth')}
            aria-label="Jump to bottom"
            tabIndex={showJumpToBottom ? 0 : -1}
            aria-hidden={!showJumpToBottom}
            className={`size-11 rounded-full bg-card/95 backdrop-blur-md border border-white/[0.14] shadow-lg flex items-center justify-center text-foreground hover:bg-secondary sunday-press transition-[transform,opacity] duration-[180ms] ease-sunday ${
              showJumpToBottom
                ? 'opacity-100 scale-100 translate-y-0 pointer-events-auto'
                : 'opacity-0 scale-90 translate-y-2 pointer-events-none'
            }`}
          >
            <ArrowDown size={18} strokeWidth={1.75} />
          </button>
        </div>
      </div>

      <div className="shrink-0 px-3.5 pt-1.5 pb-2">
        {/* Attachment chips & image thumbnail previews */}
        {(attachments.length > 0 || attachmentError) && (
          <div className="pb-2 space-y-1.5">
            {attachmentError && <div className="text-[11.5px] text-accent">{attachmentError}</div>}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {attachments.map((att, idx) =>
                  att.kind === 'image' && att.data_base64 ? (
                    <div
                      key={`${att.name}-${idx}`}
                      className="relative rounded-xl border border-border bg-card p-1 flex items-center gap-2 pr-1"
                    >
                      <img
                        src={`data:${att.mime_type || 'image/png'};base64,${att.data_base64}`}
                        alt={att.name}
                        width={48}
                        height={48}
                        className="size-12 rounded-lg object-cover block shrink-0"
                      />
                      <span className="font-mono text-[10.5px] text-foreground truncate max-w-[96px]">
                        {att.name}
                      </span>
                      <button
                        type="button"
                        onClick={() => setAttachments((prev) => prev.filter((_, i) => i !== idx))}
                        aria-label={`Remove ${att.name}`}
                        className="size-11 rounded-lg flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-secondary sunday-press"
                      >
                        <X size={14} />
                      </button>
                    </div>
                  ) : (
                    <span
                      key={`${att.name}-${idx}`}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-card pl-2.5 pr-1 min-h-[44px] font-mono text-[11px] text-foreground"
                    >
                      <FileText size={13} className="text-muted-foreground shrink-0" />
                      <span className="truncate max-w-[130px]">{att.name}</span>
                      <button
                        type="button"
                        onClick={() => setAttachments((prev) => prev.filter((_, i) => i !== idx))}
                        aria-label={`Remove ${att.name}`}
                        className="size-11 rounded-lg flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-secondary sunday-press"
                      >
                        <X size={13} />
                      </button>
                    </span>
                  ),
                )}
              </div>
            )}
          </div>
        )}

        {/* Inline Voice Composer OR Floating Rounded Message Composer */}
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
          (() => {
            const canSend = Boolean(input.trim() || attachments.length > 0)
            return (
              <form
                onSubmit={(e) => {
                  e.preventDefault()
                  void sendMessage(input)
                }}
                className="w-full rounded-[28px] border border-white/[0.11] bg-card/95 backdrop-blur-md shadow-[0_8px_28px_rgba(0,0,0,0.42)] focus-within:border-white/[0.24] px-1.5 py-1.5 flex items-end gap-1 transition-colors duration-150"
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
                  className="size-11 rounded-full text-secondary-foreground hover:text-foreground hover:bg-secondary/75 flex items-center justify-center transition-colors shrink-0 sunday-press"
                >
                  <Plus size={19} strokeWidth={1.75} />
                </button>

                <textarea
                  ref={textareaRef}
                  rows={1}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault()
                      void sendMessage(input)
                    }
                  }}
                  enterKeyHint="send"
                  placeholder="Message Sunday..."
                  aria-label="Message Sunday"
                  className="flex-1 min-w-0 min-h-[44px] max-h-[140px] overflow-y-auto resize-none bg-transparent text-foreground text-[16px] leading-[1.4] placeholder:text-muted-foreground focus:outline-none px-1.5 py-2.5"
                />

                <button
                  type="button"
                  onClick={() => setVoiceOpen(true)}
                  title="Voice input"
                  aria-label="Voice input"
                  className="size-11 rounded-full text-secondary-foreground hover:text-foreground hover:bg-secondary/75 flex items-center justify-center transition-colors shrink-0 sunday-press"
                >
                  <Mic size={18} strokeWidth={1.65} />
                </button>

                <button
                  type={streaming ? 'button' : 'submit'}
                  disabled={!streaming && !canSend}
                  onClick={
                    streaming
                      ? () => {
                          triggerHaptic('light')
                          abortRef.current?.abort()
                        }
                      : undefined
                  }
                  aria-label={streaming ? 'Stop streaming' : 'Send message'}
                  className={`relative size-11 shrink-0 rounded-full flex items-center justify-center sunday-press transition-[transform,opacity,background-color] duration-[180ms] ease-sunday ${
                    streaming || canSend
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-secondary text-muted-foreground opacity-55'
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className={`absolute inset-0 flex items-center justify-center transition-[transform,opacity] duration-[180ms] ease-sunday sunday-morph-icon ${
                      streaming
                        ? 'opacity-0 scale-75 rotate-45'
                        : 'opacity-100 scale-100 rotate-0'
                    }`}
                  >
                    <ArrowUp size={18} strokeWidth={2.1} />
                  </span>
                  <span
                    aria-hidden="true"
                    className={`absolute inset-0 flex items-center justify-center transition-[transform,opacity] duration-[180ms] ease-sunday sunday-morph-icon ${
                      streaming
                        ? 'opacity-100 scale-100 rotate-0'
                        : 'opacity-0 scale-75 -rotate-45'
                    }`}
                  >
                    <Square size={13} fill="currentColor" />
                  </span>
                </button>
              </form>
            )
          })()
        )}
      </div>
    </div>
  )
}
