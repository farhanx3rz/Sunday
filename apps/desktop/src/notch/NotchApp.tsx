import React, { useCallback, useEffect, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { emit, listen } from '@tauri-apps/api/event'
import { ArrowUp, Check, Eye, Mic, Pencil, Square, Volume2, VolumeX, X } from 'lucide-react'
import { getBackendUrl, getStoredToken, isTauriEnvironment } from '../credentialService'
import { foleyAudio } from '../canvas/foleyAudio'
import { apiClient, setApiBaseUrl } from '../services/apiClient'

interface ProactiveCardItem {
  id: string
  kind: string
  title: string
  summary: string
  suggested_prompt?: string
}

interface NotchTaskItem {
  id: string
  user_request: string
  status: string
}

interface PendingApprovalItem {
  id: string
  approval_id?: string
  task_id: string
  tool_id: string
  status?: string
  summary?: string
}

interface NotchChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  timestamp: string
}

const BACKEND_URL = 'http://127.0.0.1:8000'
const IDLE_SIZE = { width: 116, height: 22 }
const HOVER_SIZE = { width: 154, height: 26 }
const STATUS_PILL_SIZE = { width: 276, height: 32 }
const EXPANDED_SIZE = { width: 396, height: 452 }
const BAR_WEIGHTS = [0.45, 0.82, 1.0, 0.74, 0.48]

function isLoopbackUrl(url: string): boolean {
  return /^https?:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(url.trim())
}

function isMultiTopicWalkthroughPrompt(msg: string): boolean {
  return /\b(?:all\s+(?:the\s+)?\d*\s*topics?|explain\s+them\s+all|every\s+(?:topic|section)|each\s+(?:topic|section)|walk\s+(?:me\s+)?through\s+(?:all|these|the\s+topics?|this\s+page)|go\s+through\s+(?:all|each|\d+)\s+topics?|every(?:thing|\s+topic|\s+section|\s+item|\s+part|\s+one)?\s+(?:on|in|of)\s+(?:my|this|the)\s+(?:page|tab|doc|document|article|webpage|site)|(?:whole|entire|full)\s+(?:page|article|doc|document|webpage|tab)|(?:explain|teach|cover|go\s+over|summarize|summarise|walk\s+(?:me\s+)?through)\s+(?:all|every(?:thing)?)\s+(?:on|in|of)\s+(?:my|this|the)\s+(?:page|tab|doc|document|article))\b/i.test(
    msg || '',
  )
}

function classifyScrollPermissionReply(msg: string): 'grant_auto' | 'grant_once' | 'deny' | null {
  const clean = (msg || '').trim()
  if (!clean) return null
  const isNo =
    /^\s*(?:no|nope|nah|stop(?:\s+scrolling)?|don'?t(?:\s+scroll)?|do\s+not(?:\s+scroll)?|pause|stay\s+here|not\s+now|manual|i'?ll\s+scroll|cancel|that'?s\s+(?:enough|all)|all\s+good)\b/i.test(
      clean,
    )
  const isYes =
    /^\s*(?:yes|yeah|yep|yup|sure|okay|ok|go\s+ahead|do\s+it|please|scroll(?:\s+down)?|keep\s+(?:scrolling|going)|auto[\s-]?scroll|automatically|continue|next(?:\s+(?:topic|section|one))?|proceed)\b/i.test(
      clean,
    ) || /\b(?:keep\s+scrolling|auto[\s-]?scroll|scroll\s+automatically)\b/i.test(clean)
  if (isNo && !isYes) return 'deny'
  if (isYes) {
    return /\b(?:just\s+once|only\s+once|one\s+time|once)\b/i.test(clean) ? 'grant_once' : 'grant_auto'
  }
  return null
}

function formatThreadTime(date = new Date()): string {
  try {
    return date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  } catch {
    return 'Now'
  }
}

function renderInlineMarkdown(line: string): React.ReactNode[] {
  const parts = line.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)
  return parts.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-[#ECEEED]">
          {part.slice(2, -2)}
        </strong>
      )
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return (
        <code key={idx} className="px-1 py-0.5 rounded-[4px] bg-[#202221] text-[#60A5FA] font-mono text-[11.5px]">
          {part.slice(1, -1)}
        </code>
      )
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>
  })
}

const FormattedReply: React.FC<{ text: string }> = ({ text }) => {
  const normalized = text
    .replace(/\r\n/g, '\n')
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
  const lines = normalized ? normalized.split('\n') : []
  return (
    <div data-testid="notch-formatted-reply" className="space-y-1.5 text-[13px] text-[#ECEEED] leading-[1.48] tracking-normal break-words" style={{ fontFeatureSettings: 'normal' }}>
      {lines.map((raw, idx) => {
        const line = raw.trimEnd()
        if (!line.trim()) {
          return <div key={idx} className="h-1" />
        }
        const headingMatch = line.match(/^(#{1,3})\s+(.*)$/)
        if (headingMatch) {
          return (
            <div key={idx} className="font-semibold text-[#ECEEED] text-[13.5px] pt-0.5">
              {renderInlineMarkdown(headingMatch[2])}
            </div>
          )
        }
        const bulletMatch = line.match(/^\s*[-*•]\s+(.*)$/)
        if (bulletMatch) {
          return (
            <div key={idx} className="flex items-start gap-2 pl-1">
              <span className="text-[#6B736F] select-none">•</span>
              <span className="flex-1 min-w-0 text-[#ADB5B2]">{renderInlineMarkdown(bulletMatch[1])}</span>
            </div>
          )
        }
        const numMatch = line.match(/^\s*(\d+\.)\s+(.*)$/)
        if (numMatch) {
          return (
            <div key={idx} className="flex items-start gap-2 pl-1">
              <span className="text-[#6B736F] font-mono text-[11.5px] pt-[1px] shrink-0">{numMatch[1]}</span>
              <span className="flex-1 min-w-0 text-[#ADB5B2]">{renderInlineMarkdown(numMatch[2])}</span>
            </div>
          )
        }
        return (
          <p key={idx} className="text-[#ECEEED]">
            {renderInlineMarkdown(line)}
          </p>
        )
      })}
    </div>
  )
}

export const NotchApp: React.FC = () => {
  const [expanded, setExpanded] = useState(false)
  const [hovered, setHovered] = useState(false)
  const [tab, setTab] = useState<'ask' | 'brief' | 'jobs'>('ask')
  const [status, setStatus] = useState<'idle' | 'listening' | 'thinking' | 'speaking' | 'working'>('idle')
  const [audioLevel, setAudioLevel] = useState(0)
  const [liveCaption, setLiveCaption] = useState('')
  const [inputText, setInputText] = useState('')
  const [messages, setMessages] = useState<NotchChatMessage[]>([])
  const [hasActiveDrawings, setHasActiveDrawings] = useState(false)
  const [screenAware, setScreenAware] = useState(true)
  const [drawingEnabled, setDrawingEnabled] = useState(true)
  const [sfxMuted, setSfxMuted] = useState(false)
  const [ttsProvider, setTtsProvider] = useState<'elevenlabs' | 'kokoro'>(() => {
    try {
      return localStorage.getItem('sunday.notch.ttsProvider') === 'kokoro' ? 'kokoro' : 'elevenlabs'
    } catch {
      return 'elevenlabs'
    }
  })
  const [token, setToken] = useState<string | null>(null)
  const [briefCards, setBriefCards] = useState<ProactiveCardItem[]>([])
  const [tasks, setTasks] = useState<NotchTaskItem[]>([])
  const [approvals, setApprovals] = useState<PendingApprovalItem[]>([])
  const [awaitingScrollPermission, setAwaitingScrollPermission] = useState(false)
  const [autoScrollEnabled, setAutoScrollEnabled] = useState(false)
  const [liveSessionActive, setLiveSessionActive] = useState(false)
  const [liveSessionId, setLiveSessionId] = useState<string | null>(null)

  const tokenRef = useRef<string | null>(null)
  const rejectedTokensRef = useRef<Set<string>>(new Set())
  const refreshInFlightRef = useRef(false)
  const lastRefreshAtRef = useRef(0)
  const appAuthenticatedRef = useRef(false)
  const captionTimerRef = useRef<number | null>(null)
  const expandedRef = useRef(false)
  const tabRef = useRef(tab)
  const streamAbortRef = useRef<AbortController | null>(null)
  const audioElemRef = useRef<HTMLAudioElement | null>(null)
  const ttsAudioCtxRef = useRef<AudioContext | null>(null)
  const audioSourceRef = useRef<AudioBufferSourceNode | null>(null)
  const audioChainRef = useRef<Promise<void>>(Promise.resolve())
  const speechGenRef = useRef(0)
  const activeSpeechCountRef = useRef(0)
  const sfxMutedRef = useRef(false)
  const ttsProviderRef = useRef<'elevenlabs' | 'kokoro'>(ttsProvider)
  const speechAbortRef = useRef<AbortController | null>(null)
  const speechAbortsRef = useRef<Set<AbortController>>(new Set())
  const audioFinishRef = useRef<(() => void) | null>(null)
  const lastVisualShownAtRef = useRef<number>(0)
  const ttsLineTotalRef = useRef<number>(0)
  const streamDoneForGenRef = useRef<number>(-1)
  const speakingResetTimerRef = useRef<number | null>(null)
  const threadEndRef = useRef<HTMLDivElement | null>(null)
  const threadScrollRef = useRef<HTMLDivElement | null>(null)
  const composerRef = useRef<HTMLTextAreaElement | null>(null)
  const stickToBottomRef = useRef(true)
  const savedScrollTopRef = useRef<number | null>(null)
  const pendingScrollRestoreRef = useRef(false)
  const canvasStateRef = useRef<string>('')
  const scrollWatchActiveRef = useRef(false)
  const autoContinueWalkthroughRef = useRef(false)
  const lastAutoContinueAtRef = useRef(0)
  const autoContinueTurnsRef = useRef(0)
  const awaitingScrollPermissionRef = useRef(false)
  const walkthroughActiveRef = useRef(false)
  const autoScrollApprovedRef = useRef(false)
  const rememberedAutoScrollRef = useRef(false)
  const autoScrollTimerRef = useRef<number | null>(null)
  const scrollAdvanceInFlightRef = useRef(false)
  const eventsWsRef = useRef<WebSocket | null>(null)
  const notchConversationIdRef = useRef<string | null>(null)
  const sendPromptRef = useRef<
    ((
      overrideText?: string,
      opts?: {
        backgroundHandoff?: boolean
        includeScreen?: boolean
        forceFreshScreen?: boolean
        scrollContinuation?: boolean
        displayUserText?: string
        fromVoice?: boolean
      },
    ) => Promise<void>) | null
  >(null)

  expandedRef.current = expanded
  tabRef.current = tab
  sfxMutedRef.current = sfxMuted
  ttsProviderRef.current = ttsProvider

  useEffect(() => {
    const el = composerRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(84, el.scrollHeight)}px`
  }, [inputText, expanded, tab])

  const setTemporaryCaption = useCallback((caption: string, durationMs = 2400) => {
    setLiveCaption(caption)
    if (captionTimerRef.current) {
      window.clearTimeout(captionTimerRef.current)
      captionTimerRef.current = null
    }
    if (caption && durationMs > 0) {
      captionTimerRef.current = window.setTimeout(() => {
        setLiveCaption('')
        captionTimerRef.current = null
      }, durationMs)
    }
  }, [])

  const stopSpeechPlayback = useCallback(() => {
    speechGenRef.current += 1
    activeSpeechCountRef.current = 0
    ttsLineTotalRef.current = 0
    streamDoneForGenRef.current = -1
    if (speakingResetTimerRef.current) {
      window.clearTimeout(speakingResetTimerRef.current)
      speakingResetTimerRef.current = null
    }
    if (speechAbortRef.current) {
      try {
        speechAbortRef.current.abort()
      } catch {}
      speechAbortRef.current = null
    }
    speechAbortsRef.current.forEach((ctrl) => {
      try {
        ctrl.abort()
      } catch {}
    })
    speechAbortsRef.current.clear()
    if (audioFinishRef.current) {
      try {
        audioFinishRef.current()
      } catch {}
      audioFinishRef.current = null
    }
    if (audioElemRef.current) {
      try {
        audioElemRef.current.pause()
      } catch {}
      audioElemRef.current = null
    }
    if (audioSourceRef.current) {
      try {
        audioSourceRef.current.stop()
      } catch {}
      audioSourceRef.current = null
    }
    audioChainRef.current = Promise.resolve()
  }, [])

  const queueSpeechSentence = useCallback(
    (text: string, tok: string | null, lineIdx?: number, deferEmit = false) => {
      const clean = (text || '').trim()
      if (!clean) return
      const isJsdomEnv = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)
      const myGen = speechGenRef.current
      activeSpeechCountRef.current += 1

      // Prefetch TTS audio immediately in parallel while earlier sentences play
      let audioBlobPromise: Promise<Blob | null> | null = null
      if (!sfxMutedRef.current && typeof Audio !== 'undefined' && !isJsdomEnv) {
        const speechCtrl = new AbortController()
        speechAbortRef.current = speechCtrl
        speechAbortsRef.current.add(speechCtrl)
        audioBlobPromise = apiClient
          .request('/voice/speech', {
            baseUrl: BACKEND_URL,
            method: 'POST',
            signal: speechCtrl.signal,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ text: clean, provider: ttsProviderRef.current }),
            ...(tok ? { token: tok } : { skipAuth: true }),
            skipUnauthorizedHandler: true,
          })
          .then(async (res) => {
            if (!res.ok) return null
            const blob = await res.blob()
            return blob && blob.size >= 32 ? blob : null
          })
          .catch(() => null)
          .finally(() => {
            speechAbortsRef.current.delete(speechCtrl)
            if (speechAbortRef.current === speechCtrl) speechAbortRef.current = null
          })
      }

      audioChainRef.current = audioChainRef.current.then(async () => {
        try {
          if (myGen !== speechGenRef.current) return
          let emitted = false
          const emitCueOnce = () => {
            if (emitted || myGen !== speechGenRef.current) return
            emitted = true
            if (deferEmit) {
              if (typeof lineIdx === 'number') emitCanvasTtsLine({ line: lineIdx, text: clean })
              emitCanvasSubtitle(clean, false)
              lastVisualShownAtRef.current = Date.now()
              if (
                streamDoneForGenRef.current === myGen &&
                typeof lineIdx === 'number' &&
                lineIdx >= ttsLineTotalRef.current - 1
              ) {
                emitCanvasTtsLine({ flush: true })
              }
            }
            if (!sfxMutedRef.current) {
              setStatus('speaking')
              setTemporaryCaption('Speaking', 4500)
            }
          }
          const paceFallback = async () => {
            if ((deferEmit || walkthroughActiveRef.current) && !isJsdomEnv && myGen === speechGenRef.current) {
              const paceMs = Math.min(3200, Math.max(1500, clean.split(/\s+/).length * 145))
              await new Promise<void>((r) => window.setTimeout(r, paceMs))
            }
          }
          if (sfxMutedRef.current || typeof Audio === 'undefined' || isJsdomEnv) {
            emitCueOnce()
            await paceFallback()
            return
          }
          try {
            const blob = audioBlobPromise ? await audioBlobPromise : null
            if (myGen !== speechGenRef.current || sfxMutedRef.current) return
            if (!blob) {
              emitCueOnce()
              await paceFallback()
              return
            }
            const url = URL.createObjectURL(blob)
            const htmlPlayed = await new Promise<boolean>((resolve) => {
              let started = false
              let settled = false
              const audio = new Audio(url)
              audioElemRef.current = audio
              const finish = (ok: boolean) => {
                if (settled) return
                settled = true
                if (audioFinishRef.current === finishFalse) audioFinishRef.current = null
                URL.revokeObjectURL(url)
                if (audioElemRef.current === audio) audioElemRef.current = null
                resolve(ok)
              }
              const finishFalse = () => finish(false)
              audioFinishRef.current = finishFalse
              audio.onplay = () => {
                started = true
                emitCueOnce()
              }
              audio.onended = () => {
                emitCueOnce()
                finish(started)
              }
              audio.onerror = () => {
                finish(false)
              }
              if (sfxMutedRef.current || myGen !== speechGenRef.current) {
                finish(false)
                return
              }
              void audio.play().catch(() => finish(false))
            })
            if (!htmlPlayed && myGen === speechGenRef.current && !sfxMutedRef.current) {
              let webAudioPlayed = false
              try {
                const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
                if (AudioCtx) {
                  const ctx = ttsAudioCtxRef.current || new AudioCtx()
                  ttsAudioCtxRef.current = ctx
                  if (ctx.state === 'suspended') {
                    await ctx.resume()
                  }
                  const ab = await blob.arrayBuffer()
                  const decoded = await ctx.decodeAudioData(ab.slice(0))
                  if (myGen !== speechGenRef.current || sfxMutedRef.current) return
                  await new Promise<void>((resolve) => {
                    const src = ctx.createBufferSource()
                    src.buffer = decoded
                    src.connect(ctx.destination)
                    audioSourceRef.current = src
                    emitCueOnce()
                    src.onended = () => {
                      if (audioSourceRef.current === src) audioSourceRef.current = null
                      resolve()
                    }
                    src.start(0)
                  })
                  webAudioPlayed = true
                }
              } catch {
                webAudioPlayed = false
              }
              if (!webAudioPlayed && myGen === speechGenRef.current) {
                emitCueOnce()
                await paceFallback()
              }
            }
          } catch {
            emitCueOnce()
            await paceFallback()
          }
        } finally {
          if (myGen === speechGenRef.current) {
            activeSpeechCountRef.current = Math.max(0, activeSpeechCountRef.current - 1)
            if (activeSpeechCountRef.current === 0 && !streamAbortRef.current) {
              setStatus((prev) => (prev === 'speaking' || prev === 'thinking' ? 'idle' : prev))
              setTemporaryCaption('', 0)
              emitCanvasSubtitle('', true)
            }
          }
        }
      })
    },
    [setTemporaryCaption],
  )

  const isStatusPill = !expanded && (status !== 'idle' || Boolean(liveCaption))
  const activeDims = expanded
    ? EXPANDED_SIZE
    : isStatusPill
      ? STATUS_PILL_SIZE
      : hovered
        ? HOVER_SIZE
        : IDLE_SIZE

  const resolveLocalToken = useCallback(async (): Promise<string | null> => {
    const cur = tokenRef.current?.trim() || null
    if (cur && !rejectedTokensRef.current.has(cur)) {
      return cur
    }

    const tauri = isTauriEnvironment()
    let useStored = !tauri
    if (tauri) {
      try {
        const configuredUrl = await getBackendUrl()
        useStored = isLoopbackUrl(configuredUrl)
      } catch {
        useStored = false
      }
    }

    if (useStored) {
      const stored = (await getStoredToken())?.trim() || null
      if (stored && !rejectedTokensRef.current.has(stored)) {
        tokenRef.current = stored
        setToken(stored)
        return stored
      }
    }

    if (tauri && appAuthenticatedRef.current) {
      try {
        const res = await apiClient.request('/voice/desktop-session', {
          baseUrl: BACKEND_URL,
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ authenticated: true, issue_local_token: true }),
          skipUnauthorizedHandler: true,
        })
        if (res.ok) {
          const data = (await res.json().catch(() => ({}))) as { local_token?: string }
          const issued = data?.local_token?.trim() || null
          if (issued && !rejectedTokensRef.current.has(issued)) {
            tokenRef.current = issued
            setToken(issued)
            return issued
          }
        }
      } catch {
        // local backend may still be starting
      }
    }

    return null
  }, [])

  const refreshProactiveAndTasks = useCallback(async (overrideToken?: string, force = false) => {
    const tok = (overrideToken?.trim() || tokenRef.current)?.trim() || null
    if (!tok || rejectedTokensRef.current.has(tok)) return
    if (refreshInFlightRef.current) return
    const now = Date.now()
    if (!force && now - lastRefreshAtRef.current < 2000) return

    refreshInFlightRef.current = true
    lastRefreshAtRef.current = now
    try {
      const [deckRes, tasksRes] = await Promise.all([
        apiClient.request('/proactive/deck', { baseUrl: BACKEND_URL, token: tok, skipUnauthorizedHandler: true }),
        apiClient.request('/tasks?limit=8', { baseUrl: BACKEND_URL, token: tok, skipUnauthorizedHandler: true }),
      ])
      if (deckRes.status === 401 || tasksRes.status === 401) {
        rejectedTokensRef.current.add(tok)
        tokenRef.current = null
        setToken(null)
        if (isTauriEnvironment()) {
          void emit('sunday:request-local-token').catch(() => {})
        }
        return
      }
      if (deckRes.ok) {
        const deck = (await deckRes.json()) as { cards?: ProactiveCardItem[] }
        setBriefCards(deck.cards || [])
      }
      if (tasksRes.ok) {
        const tjson = (await tasksRes.json()) as { tasks?: NotchTaskItem[] } | NotchTaskItem[]
        const list = Array.isArray(tjson) ? tjson : tjson.tasks || []
        setTasks(list.slice(0, 8))
        const waiting = list.filter((t) => String(t.status).toLowerCase() === 'waiting_approval')
        const gathered: PendingApprovalItem[] = []
        for (const wt of waiting.slice(0, 3)) {
          const apRes = await apiClient.request(`/tasks/${wt.id}/approvals`, {
            baseUrl: BACKEND_URL,
            token: tok,
            skipUnauthorizedHandler: true,
          })
          if (apRes.ok) {
            const apData = (await apRes.json()) as { approvals?: PendingApprovalItem[] } | PendingApprovalItem[]
            const rows = Array.isArray(apData) ? apData : apData.approvals || []
            for (const row of rows) {
              const status = String(row.status || 'pending').toLowerCase()
              if (status !== 'pending') continue
              const approvalId = String(row.approval_id || row.id || '').trim()
              if (!approvalId) continue
              gathered.push({ ...row, id: approvalId, approval_id: approvalId, task_id: wt.id })
            }
          }
        }
        setApprovals(gathered)
      }
    } catch {
      // ignore transient poll failures
    } finally {
      refreshInFlightRef.current = false
    }
  }, [])

  const toggleExpanded = useCallback(
    async (nextExpanded: boolean) => {
      expandedRef.current = nextExpanded
      setExpanded(nextExpanded)
      foleyAudio.play(nextExpanded ? 'text_open' : 'text_close')
      if (!nextExpanded) {
        setHovered(false)
      } else {
        const tok = await resolveLocalToken()
        if (tok) void refreshProactiveAndTasks(tok)
      }
      if (isTauriEnvironment()) {
        const dims = nextExpanded ? EXPANDED_SIZE : IDLE_SIZE
        void invoke('set_notch_expanded', {
          expanded: nextExpanded,
          width: dims.width,
          height: dims.height,
        }).catch(() => {})
      }
    },
    [refreshProactiveAndTasks, resolveLocalToken],
  )

  const syncThreadScrollOnOpen = useCallback(() => {
    const el = threadScrollRef.current
    if (!el) return
    if (stickToBottomRef.current) {
      el.scrollTop = el.scrollHeight
      threadEndRef.current?.scrollIntoView?.({ behavior: 'auto', block: 'end' })
      pendingScrollRestoreRef.current = false
      return
    }
    if (savedScrollTopRef.current !== null && el.clientHeight > 0) {
      el.scrollTop = savedScrollTopRef.current
      if (el.scrollHeight - el.clientHeight >= savedScrollTopRef.current) {
        pendingScrollRestoreRef.current = false
      }
    }
  }, [])

  useEffect(() => {
    if (!expanded || tab !== 'ask') return
    pendingScrollRestoreRef.current = true
    syncThreadScrollOnOpen()

    const rafId = window.requestAnimationFrame(() => {
      syncThreadScrollOnOpen()
    })

    const el = threadScrollRef.current
    if (!el || typeof ResizeObserver === 'undefined') {
      return () => window.cancelAnimationFrame(rafId)
    }

    const observer = new ResizeObserver(() => {
      if (stickToBottomRef.current || pendingScrollRestoreRef.current) {
        syncThreadScrollOnOpen()
      }
    })
    observer.observe(el)

    return () => {
      window.cancelAnimationFrame(rafId)
      observer.disconnect()
    }
  }, [expanded, tab, syncThreadScrollOnOpen])

  useEffect(() => {
    if (!expandedRef.current || tabRef.current !== 'ask') return
    if (stickToBottomRef.current) {
      threadEndRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'end' })
    }
  }, [messages])

  useEffect(() => {
    if (!isTauriEnvironment()) return
    void invoke('set_notch_interactive_rect', {
      width: activeDims.width,
      height: activeDims.height,
    }).catch(() => {})
  }, [activeDims.width, activeDims.height])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && expanded) {
        void toggleExpanded(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [expanded, toggleExpanded])

  const emitCanvasSubtitle = useCallback((text: string, clear = false) => {
    if (isTauriEnvironment()) {
      void invoke('dispatch_canvas_subtitle', { text, speaking: !clear, clear }).catch(() => {})
    }
    window.dispatchEvent(new CustomEvent('sunday:canvas-subtitle', { detail: { text, clear } }))
  }, [])

  const emitCanvasTtsLine = useCallback((payload: { line?: number; text?: string; flush?: boolean; reset?: boolean }) => {
    if (isTauriEnvironment()) {
      void invoke('dispatch_tts_line', {
        line: payload.line ?? null,
        text: payload.text ?? null,
        flush: Boolean(payload.flush),
        reset: Boolean(payload.reset),
      }).catch(() => {})
    }
    window.dispatchEvent(new CustomEvent('sunday:tts-line', { detail: payload }))
  }, [])

  const startScrollWatch = useCallback(
    async (autoContinue: boolean, tok?: string | null) => {
      const authTok = tok?.trim() || (await resolveLocalToken())
      if (!authTok) return
      scrollWatchActiveRef.current = true
      autoContinueWalkthroughRef.current = autoContinue
      void apiClient
        .request('/canvas/scroll-watch/start', {
          baseUrl: BACKEND_URL,
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            hwnd: 0,
            auto_continue: autoContinue,
            settle_delay_s: 0.75,
            section_threshold_px: 110,
          }),
          token: authTok,
          skipUnauthorizedHandler: true,
        })
        .catch(() => {})
    },
    [resolveLocalToken],
  )

  const stopScrollWatch = useCallback(
    async (tok?: string | null) => {
      scrollWatchActiveRef.current = false
      autoContinueWalkthroughRef.current = false
      autoContinueTurnsRef.current = 0
      const authTok = tok?.trim() || (await resolveLocalToken())
      if (!authTok) return
      void apiClient
        .request('/canvas/scroll-watch/stop', {
          baseUrl: BACKEND_URL,
          method: 'POST',
          token: authTok,
          skipUnauthorizedHandler: true,
        })
        .catch(() => {})
    },
    [resolveLocalToken],
  )

  const triggerTopicTransitionFade = useCallback(() => {
    const op = { op: 'transition_topic' }
    if (isTauriEnvironment()) {
      void invoke('dispatch_canvas_ops', { ops: op }).catch(() => {})
    } else {
      window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: op }))
    }
  }, [])

  const clearWalkthroughSession = useCallback((dismissOrb = true) => {
    if (autoScrollTimerRef.current) {
      window.clearTimeout(autoScrollTimerRef.current)
      autoScrollTimerRef.current = null
    }
    walkthroughActiveRef.current = false
    autoScrollApprovedRef.current = false
    setAutoScrollEnabled(false)
    awaitingScrollPermissionRef.current = false
    setAwaitingScrollPermission(false)
    scrollAdvanceInFlightRef.current = false
    if (dismissOrb) {
      window.dispatchEvent(new CustomEvent('sunday:orb-scroll-prompt', { detail: { active: false } }))
      if (isTauriEnvironment()) {
        void emit('sunday:orb-scroll-prompt', { active: false }).catch(() => {})
      }
    }
  }, [])

  const performAutoScrollAndContinue = useCallback(
    async (overrideTok?: string | null) => {
      if (scrollAdvanceInFlightRef.current || !walkthroughActiveRef.current || autoContinueTurnsRef.current >= 15) {
        return
      }
      scrollAdvanceInFlightRef.current = true
      try {
        const authTok = overrideTok?.trim() || (await resolveLocalToken())
        triggerTopicTransitionFade()
        const res = await apiClient.request('/canvas/walkthrough/scroll-next', {
          baseUrl: BACKEND_URL,
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ wheel_steps: 10, delta_per_step: -120, settle_s: 0.18 }),
          ...(authTok ? { token: authTok } : { skipAuth: true }),
          skipUnauthorizedHandler: true,
        })
        const data = (res.ok ? await res.json().catch(() => ({})) : {}) as {
          scrolled?: boolean
          reached_end?: boolean
        }
        if (data?.reached_end) {
          clearWalkthroughSession(true)
          void stopScrollWatch(authTok)
          const doneMsg = 'Reached the end of the page.'
          setMessages((prev) => [
            ...prev,
            { id: `a-${Date.now()}`, role: 'assistant', text: doneMsg, timestamp: formatThreadTime() },
          ])
          if (!sfxMutedRef.current) {
            queueSpeechSentence(doneMsg, authTok)
          }
          return
        }
        autoContinueTurnsRef.current += 1
        lastAutoContinueAtRef.current = Date.now()
        scrollAdvanceInFlightRef.current = false
        void sendPromptRef.current?.(
          'The page scrolled down to the next section. Previous diagrams have faded away. Visually explain ONLY the newly visible topic(s) on screen now (skip any topic already explained) with a relevant visual diagram and a detailed explanation board in the calm side margins.',
          {
            backgroundHandoff: false,
            includeScreen: true,
            forceFreshScreen: true,
            scrollContinuation: true,
            fromVoice: true,
            displayUserText: 'Auto-scrolled to next section',
          },
        )
      } catch {
        // ignore transient scroll-next error
      } finally {
        scrollAdvanceInFlightRef.current = false
      }
    },
    [clearWalkthroughSession, queueSpeechSentence, resolveLocalToken, stopScrollWatch, triggerTopicTransitionFade],
  )

  const promptUserForScrollPermission = useCallback(
    async (overrideTok?: string | null) => {
      if (!walkthroughActiveRef.current || awaitingScrollPermissionRef.current || autoScrollApprovedRef.current) {
        return
      }
      const authTok = overrideTok?.trim() || (await resolveLocalToken())
      const isJsdomEnv = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)
      if (!isJsdomEnv && authTok) {
        try {
          const checkRes = await apiClient.request('/canvas/walkthrough/can-scroll', {
            baseUrl: BACKEND_URL,
            method: 'GET',
            token: authTok,
            skipUnauthorizedHandler: true,
          })
          if (checkRes.ok) {
            const checkData = (await checkRes.json().catch(() => ({}))) as { can_scroll?: boolean }
            if (checkData?.can_scroll === false) {
              clearWalkthroughSession(false)
              return
            }
          }
        } catch {
          // fall through to prompting if scrollability probe fails
        }
      }
      if (!walkthroughActiveRef.current || awaitingScrollPermissionRef.current || autoScrollApprovedRef.current) {
        return
      }
      awaitingScrollPermissionRef.current = true
      setAwaitingScrollPermission(true)
      const promptShort = 'Scroll down and keep explaining automatically?'
      const promptFull = 'I finished the visible section. Want me to scroll down and keep explaining the rest of the page automatically?'
      setMessages((prev) => [
        ...prev,
        { id: `a-${Date.now()}`, role: 'assistant', text: promptFull, timestamp: formatThreadTime() },
      ])
      window.dispatchEvent(new CustomEvent('sunday:orb-scroll-prompt', { detail: { active: true, prompt: promptShort } }))
      if (isTauriEnvironment()) {
        void emit('sunday:orb-scroll-prompt', { active: true, prompt: promptShort }).catch(() => {})
        void invoke('show_orb_window').catch(() => {})
      }
      if (authTok) {
        void apiClient
          .request('/canvas/walkthrough/prompt-scroll', {
            baseUrl: BACKEND_URL,
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ prompt: promptShort, activate_mic: false }),
            token: authTok,
            skipUnauthorizedHandler: true,
          })
          .catch(() => {})
      }
      if (!sfxMutedRef.current && !isJsdomEnv) {
        queueSpeechSentence('Want me to scroll down and keep going automatically?', authTok)
        audioChainRef.current = audioChainRef.current.then(() => {
          if (awaitingScrollPermissionRef.current && authTok) {
            void apiClient
              .request('/canvas/walkthrough/prompt-scroll', {
                baseUrl: BACKEND_URL,
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ prompt: promptShort, activate_mic: true, listen_seconds: 25 }),
                token: authTok,
                skipUnauthorizedHandler: true,
              })
              .catch(() => {})
          }
        })
      } else if (authTok) {
        void apiClient
          .request('/canvas/walkthrough/prompt-scroll', {
            baseUrl: BACKEND_URL,
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ prompt: promptShort, activate_mic: true, listen_seconds: 25 }),
            token: authTok,
            skipUnauthorizedHandler: true,
          })
          .catch(() => {})
      }
    },
    [clearWalkthroughSession, queueSpeechSentence, resolveLocalToken],
  )

  const handleScrollPermissionDecision = useCallback(
    async (granted: boolean, autoScroll: boolean, source: 'notch' | 'orb', displayUserReply?: string) => {
      awaitingScrollPermissionRef.current = false
      setAwaitingScrollPermission(false)
      const authTok = await resolveLocalToken()
      if (source === 'notch') {
        if (authTok) {
          void apiClient
            .request('/canvas/walkthrough/permission', {
              baseUrl: BACKEND_URL,
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ granted, auto_scroll: autoScroll, source: 'notch' }),
              token: authTok,
              skipUnauthorizedHandler: true,
            })
            .catch(() => {})
        }
        window.dispatchEvent(new CustomEvent('sunday:orb-scroll-prompt', { detail: { active: false } }))
        if (isTauriEnvironment()) {
          void emit('sunday:orb-scroll-prompt', { active: false }).catch(() => {})
          void emit('sunday:orb-dismiss', { source: 'notch_permission' }).catch(() => {})
        }
      }
      const nowStr = formatThreadTime()
      if (granted) {
        walkthroughActiveRef.current = true
        autoScrollApprovedRef.current = autoScroll
        setAutoScrollEnabled(autoScroll)
        if (autoScroll) {
          rememberedAutoScrollRef.current = true
        }
        if (displayUserReply) {
          setMessages((prev) => [
            ...prev,
            { id: `u-${Date.now()}`, role: 'user', text: displayUserReply, timestamp: nowStr },
          ])
        }
        void performAutoScrollAndContinue(authTok)
      } else {
        autoScrollApprovedRef.current = false
        setAutoScrollEnabled(false)
        rememberedAutoScrollRef.current = false
        if (displayUserReply) {
          setMessages((prev) => [
            ...prev,
            { id: `u-${Date.now()}`, role: 'user', text: displayUserReply, timestamp: nowStr },
            {
              id: `a-${Date.now() + 1}`,
              role: 'assistant',
              text: "Okay, I won't auto-scroll. Scroll manually whenever you're ready.",
              timestamp: nowStr,
            },
          ])
        }
      }
    },
    [performAutoScrollAndContinue, resolveLocalToken],
  )

  const clearCanvasOverlay = useCallback(() => {
    setHasActiveDrawings(false)
    canvasStateRef.current = ''
    clearWalkthroughSession(true)
    void stopScrollWatch()
    const op = { op: 'clear' }
    if (isTauriEnvironment()) {
      void invoke('dispatch_canvas_ops', { ops: op }).catch(() => {})
    }
    window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: op }))
    emitCanvasSubtitle('', true)
  }, [clearWalkthroughSession, emitCanvasSubtitle, stopScrollWatch])

  const handleStopActive = useCallback(async () => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    stopSpeechPlayback()
    clearWalkthroughSession(true)
    void stopScrollWatch()
    foleyAudio.play('barge_in')
    emitCanvasTtsLine({ flush: true })
    emitCanvasSubtitle('', true)
    if (isTauriEnvironment()) {
      void emit('sunday:orb-barge-in').catch(() => {})
    }
    window.dispatchEvent(new CustomEvent('sunday:orb-barge-in'))
    setStatus('idle')
    setTemporaryCaption('', 0)
    const tok = await resolveLocalToken()
    void apiClient
      .request('/voice/barge-in', {
        baseUrl: BACKEND_URL,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: 'notch', reason: 'user_stop' }),
        ...(tok ? { token: tok } : { skipAuth: true }),
        skipUnauthorizedHandler: true,
      })
      .catch(() => {})
  }, [clearWalkthroughSession, emitCanvasSubtitle, emitCanvasTtsLine, resolveLocalToken, setTemporaryCaption, stopScrollWatch, stopSpeechPlayback])

  useEffect(() => {
    setApiBaseUrl(BACKEND_URL)
    void resolveLocalToken().then((t) => {
      if (t) void refreshProactiveAndTasks(t, true)
    })

    const onWindowCanvasOps = (ev: Event) => {
      const d = (ev as CustomEvent<Record<string, unknown> | Array<Record<string, unknown>>>).detail
      const ops = Array.isArray(d) ? d : d ? [d] : []
      if (ops.some((o) => String(o?.op || '').toLowerCase() === 'clear')) {
        setHasActiveDrawings(false)
      } else if (ops.length > 0) {
        setHasActiveDrawings(true)
      }
    }
    const onVoiceTurnWindow = (ev: Event) => {
      const detail = (ev as CustomEvent<{ transcript?: string; reply?: string; hasDrawings?: boolean; walkthroughActive?: boolean }>).detail
      if (!detail?.reply) return
      const nowStr = formatThreadTime()
      stickToBottomRef.current = true
      setMessages((prev) => [
        ...prev,
        ...(detail.transcript
          ? [{ id: `u-${Date.now()}`, role: 'user' as const, text: detail.transcript, timestamp: nowStr }]
          : []),
        { id: `a-${Date.now() + 1}`, role: 'assistant' as const, text: detail.reply!, timestamp: nowStr },
      ])
      if (detail.walkthroughActive) {
        walkthroughActiveRef.current = true
        void startScrollWatch(true)
        window.setTimeout(() => {
          if (walkthroughActiveRef.current && !autoScrollApprovedRef.current && !awaitingScrollPermissionRef.current) {
            void promptUserForScrollPermission()
          }
        }, 2500)
      }
      if (detail.hasDrawings) {
        setHasActiveDrawings(true)
        if (!sfxMutedRef.current) {
          setStatus('speaking')
          setTemporaryCaption('Speaking', 4000)
          if (speakingResetTimerRef.current) window.clearTimeout(speakingResetTimerRef.current)
          speakingResetTimerRef.current = window.setTimeout(() => {
            speakingResetTimerRef.current = null
            if (activeSpeechCountRef.current === 0 && !streamAbortRef.current) {
              setStatus((prev) => (prev === 'speaking' ? 'idle' : prev))
            }
          }, 4000)
        }
      }
    }
    const onCanvasStateWindow = (ev: Event) => {
      const detail = (ev as CustomEvent<{ state?: string }>).detail
      if (typeof detail?.state === 'string') {
        canvasStateRef.current = detail.state
      }
    }
    const onFollowupWindow = (ev: Event) => {
      const prompt = (ev as CustomEvent<{ prompt?: string }>).detail?.prompt?.trim()
      if (prompt) {
        void sendPromptRef.current?.(prompt, { backgroundHandoff: false, includeScreen: false })
      }
    }
    const onCanvasClearedWindow = () => {
      setHasActiveDrawings(false)
      canvasStateRef.current = ''
      clearWalkthroughSession(true)
      void stopScrollWatch()
    }
    window.addEventListener('sunday:canvas-ops', onWindowCanvasOps)
    window.addEventListener('sunday:notch-voice-turn', onVoiceTurnWindow)
    window.addEventListener('sunday:canvas-state', onCanvasStateWindow)
    window.addEventListener('sunday:followup-prompt', onFollowupWindow)
    window.addEventListener('sunday:canvas-cleared', onCanvasClearedWindow)

    if (!isTauriEnvironment()) {
      return () => {
        window.removeEventListener('sunday:canvas-ops', onWindowCanvasOps)
        window.removeEventListener('sunday:notch-voice-turn', onVoiceTurnWindow)
        window.removeEventListener('sunday:canvas-state', onCanvasStateWindow)
        window.removeEventListener('sunday:followup-prompt', onFollowupWindow)
        window.removeEventListener('sunday:canvas-cleared', onCanvasClearedWindow)
      }
    }

    const unlisteners: Array<() => void> = []
    void listen('sunday:ptt-start', () => {
      setStatus('listening')
      setTemporaryCaption('Listening', 0)
      foleyAudio.play('barge_in')
    }).then((fn) => unlisteners.push(fn))
    void listen('sunday:ptt-stop', () => {
      setStatus('thinking')
      setTemporaryCaption('Thinking', 4000)
    }).then((fn) => unlisteners.push(fn))
    void listen<{ transcript?: string }>('sunday:wake-utterance', (ev) => {
      const tr = ev.payload?.transcript?.trim()
      if (tr) setTemporaryCaption(tr, 2800)
    }).then((fn) => unlisteners.push(fn))
    void listen<{ state?: string }>('sunday:canvas-state', (ev) => {
      if (typeof ev.payload?.state === 'string') {
        canvasStateRef.current = ev.payload.state
      }
    }).then((fn) => unlisteners.push(fn))
    void listen<{ prompt?: string }>('sunday:followup-prompt', (ev) => {
      const prompt = ev.payload?.prompt?.trim()
      if (prompt) {
        void sendPromptRef.current?.(prompt, { backgroundHandoff: false, includeScreen: false })
      }
    }).then((fn) => unlisteners.push(fn))
    void listen('sunday:canvas-cleared', () => {
      setHasActiveDrawings(false)
      canvasStateRef.current = ''
      clearWalkthroughSession(true)
      void stopScrollWatch()
    }).then((fn) => unlisteners.push(fn))
    void listen<Record<string, unknown> | Array<Record<string, unknown>>>('sunday:canvas-ops', (ev) => {
      const p = ev.payload
      const ops = Array.isArray(p) ? p : p ? [p] : []
      if (ops.some((o) => String(o?.op || '').toLowerCase() === 'clear')) {
        setHasActiveDrawings(false)
      } else if (ops.length > 0) {
        setHasActiveDrawings(true)
      }
    }).then((fn) => unlisteners.push(fn))
    void listen<{ transcript?: string; reply?: string; hasDrawings?: boolean; walkthroughActive?: boolean }>('sunday:notch-voice-turn', (ev) => {
      const d = ev.payload
      if (!d?.reply) return
      const nowStr = formatThreadTime()
      stickToBottomRef.current = true
      setMessages((prev) => [
        ...prev,
        ...(d.transcript ? [{ id: `u-${Date.now()}`, role: 'user' as const, text: d.transcript, timestamp: nowStr }] : []),
        { id: `a-${Date.now() + 1}`, role: 'assistant' as const, text: d.reply!, timestamp: nowStr },
      ])
      if (d.walkthroughActive) {
        walkthroughActiveRef.current = true
        void startScrollWatch(true)
        window.setTimeout(() => {
          if (walkthroughActiveRef.current && !autoScrollApprovedRef.current && !awaitingScrollPermissionRef.current) {
            void promptUserForScrollPermission()
          }
        }, 2500)
      }
      if (d.hasDrawings) {
        setHasActiveDrawings(true)
        if (!sfxMutedRef.current) {
          setStatus('speaking')
          setTemporaryCaption('Speaking', 4000)
          if (speakingResetTimerRef.current) window.clearTimeout(speakingResetTimerRef.current)
          speakingResetTimerRef.current = window.setTimeout(() => {
            speakingResetTimerRef.current = null
            if (activeSpeechCountRef.current === 0 && !streamAbortRef.current) {
              setStatus((prev) => (prev === 'speaking' ? 'idle' : prev))
            }
          }, 4000)
        }
      }
    }).then((fn) => unlisteners.push(fn))
    void listen<{ expanded?: boolean }>('sunday:notch-expanded-changed', (ev) => {
      if (typeof ev.payload?.expanded === 'boolean') {
        expandedRef.current = ev.payload.expanded
        setExpanded(ev.payload.expanded)
        if (!ev.payload.expanded) setHovered(false)
      }
    }).then((fn) => unlisteners.push(fn))
    void listen<{ token?: string | null; authenticated?: boolean }>('sunday:local-token', (ev) => {
      const t = ev.payload?.token?.trim() || null
      appAuthenticatedRef.current = Boolean(ev.payload?.authenticated || t)
      if (t && !rejectedTokensRef.current.has(t)) {
        tokenRef.current = t
        setToken(t)
        void refreshProactiveAndTasks(t, true)
      } else if (!t && appAuthenticatedRef.current && (!tokenRef.current || rejectedTokensRef.current.has(tokenRef.current))) {
        void resolveLocalToken().then((lt) => {
          if (lt) void refreshProactiveAndTasks(lt, true)
        })
      }
    }).then((fn) => {
      unlisteners.push(fn)
      void emit('sunday:request-local-token').catch(() => {})
    })

    const retry1 = window.setTimeout(() => {
      if (!tokenRef.current) void emit('sunday:request-local-token').catch(() => {})
    }, 1200)
    const retry2 = window.setTimeout(() => {
      if (!tokenRef.current) void emit('sunday:request-local-token').catch(() => {})
    }, 3500)

    return () => {
      window.clearTimeout(retry1)
      window.clearTimeout(retry2)
      window.removeEventListener('sunday:canvas-ops', onWindowCanvasOps)
      window.removeEventListener('sunday:notch-voice-turn', onVoiceTurnWindow)
      window.removeEventListener('sunday:canvas-state', onCanvasStateWindow)
      window.removeEventListener('sunday:followup-prompt', onFollowupWindow)
      window.removeEventListener('sunday:canvas-cleared', onCanvasClearedWindow)
      unlisteners.forEach((fn) => fn())
    }
  }, [clearWalkthroughSession, promptUserForScrollPermission, refreshProactiveAndTasks, resolveLocalToken, setTemporaryCaption, startScrollWatch, stopScrollWatch])

  useEffect(() => {
    const tok = token?.trim()
    if (!tok || typeof WebSocket === 'undefined') return
    let stopped = false
    let reconnectTimer: number | null = null

    const connectEventsWs = () => {
      if (stopped) return
      try {
        const wsBase = BACKEND_URL.replace(/^http/i, 'ws').replace(/\/$/, '')
        const ws = new WebSocket(`${wsBase}/events`, [`bearer.${tok}`])
        eventsWsRef.current = ws
        ws.onmessage = (ev) => {
          if (stopped) return
          try {
            const msg = JSON.parse(String(ev.data || '{}')) as {
              type?: string
              payload?: {
                dx?: number
                dy?: number
                keep_notes?: boolean
                reason?: string
                direction?: string
                granted?: boolean
                auto_scroll?: boolean
                source?: string
                session_id?: string
                state?: string
                x?: number
                y?: number
                w?: number
                h?: number
                cx?: number
                cy?: number
                label?: string
                tier?: string
                action?: string
                tone?: string
                text?: string
              }
            }
            const dispatchLiveCanvasOp = (op: Record<string, unknown>) => {
              if (isTauriEnvironment()) {
                void invoke('dispatch_canvas_ops', { ops: op }).catch(() => {})
              } else {
                window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: op }))
              }
            }
            if (msg.type === 'live.intent' && msg.payload) {
              setLiveSessionActive(true)
              if (msg.payload.session_id) setLiveSessionId(msg.payload.session_id)
              dispatchLiveCanvasOp({ op: 'cursor_intent', ...msg.payload })
            } else if (msg.type === 'live.takeback') {
              setLiveSessionActive(false)
              setLiveSessionId(null)
              setStatus('idle')
              setTemporaryCaption('You took control', 2200)
              dispatchLiveCanvasOp({ op: 'takeback_flash', reason: msg.payload?.reason || 'user_take_back' })
            } else if (msg.type === 'live.session_state') {
              const st = String(msg.payload?.state || '')
              const running = st === 'running'
              setLiveSessionActive(running)
              setLiveSessionId(running ? msg.payload?.session_id || null : null)
              if (running) {
                setStatus('working')
              } else {
                setStatus((prev) => (prev === 'working' ? 'idle' : prev))
                dispatchLiveCanvasOp({ op: 'live_clear' })
              }
            } else if (msg.type === 'voice.live_partial' && msg.payload?.text) {
              setTemporaryCaption(String(msg.payload.text).slice(0, 56), 2400)
            } else if (msg.type === 'canvas.walkthrough_permission') {
              if (msg.payload?.source === 'orb') {
                void handleScrollPermissionDecision(
                  Boolean(msg.payload?.granted),
                  Boolean(msg.payload?.auto_scroll),
                  'orb',
                )
              }
            } else if (msg.type === 'canvas.scroll_delta') {
              const p = { dx: Number(msg.payload?.dx || 0), dy: Number(msg.payload?.dy || 0) }
              window.dispatchEvent(new CustomEvent('sunday:canvas-scroll', { detail: p }))
              if (isTauriEnvironment()) {
                void emit('sunday:canvas-scroll', p).catch(() => {})
              }
            } else if (msg.type === 'canvas.stale_screen') {
              const p = { keep_notes: msg.payload?.keep_notes ?? true, reason: msg.payload?.reason }
              window.dispatchEvent(new CustomEvent('sunday:canvas-stale', { detail: p }))
              if (isTauriEnvironment()) {
                void emit('sunday:canvas-stale', p).catch(() => {})
              }
              if (msg.payload?.reason === 'window_switched') {
                scrollWatchActiveRef.current = false
                autoContinueWalkthroughRef.current = false
              }
            } else if (msg.type === 'canvas.scroll_settled') {
              const now = Date.now()
              if (
                autoContinueWalkthroughRef.current &&
                now - lastAutoContinueAtRef.current >= 1800 &&
                autoContinueTurnsRef.current < 15
              ) {
                lastAutoContinueAtRef.current = now
                autoContinueTurnsRef.current += 1
                awaitingScrollPermissionRef.current = false
                setAwaitingScrollPermission(false)
                triggerTopicTransitionFade()
                void sendPromptRef.current?.(
                  'The user scrolled to the next visible topic on screen. Previous diagrams have faded away. Visually explain ONLY the newly visible topic(s) with a relevant visual diagram and a detailed explanation board in the calm side margins.',
                  {
                    backgroundHandoff: false,
                    includeScreen: true,
                    forceFreshScreen: true,
                    scrollContinuation: true,
                    fromVoice: true,
                    displayUserText: 'Scrolled to next topic',
                  },
                )
              }
            }
          } catch {
            // ignore malformed WS frames
          }
        }
        const scheduleReconnect = () => {
          if (eventsWsRef.current === ws) eventsWsRef.current = null
          if (!stopped && reconnectTimer === null) {
            reconnectTimer = window.setTimeout(() => {
              reconnectTimer = null
              connectEventsWs()
            }, 2500)
          }
        }
        ws.onerror = scheduleReconnect
        ws.onclose = scheduleReconnect
      } catch {
        // ignore transient WS connect errors
      }
    }

    connectEventsWs()
    return () => {
      stopped = true
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
      try {
        eventsWsRef.current?.close()
      } catch {}
      eventsWsRef.current = null
    }
  }, [handleScrollPermissionDecision, token, triggerTopicTransitionFade])

  useEffect(() => {
    if (status === 'idle' || status === 'speaking') {
      setAudioLevel(status === 'speaking' ? 0.55 : 0)
      if (status === 'idle') return
    }
    if (status === 'speaking') {
      const timer = window.setInterval(() => {
        setAudioLevel(0.35 + Math.random() * 0.55)
      }, 150)
      return () => window.clearInterval(timer)
    }
    let cancelled = false
    const poll = async () => {
      try {
        const res = await apiClient.request('/voice/wake-events?since=0', {
          baseUrl: BACKEND_URL,
          skipAuth: true,
          skipUnauthorizedHandler: true,
        })
        if (!res.ok || cancelled) return
        const data = (await res.json()) as {
          level?: number
          partial_transcript?: string
          live_steps?: string[]
        }
        if (typeof data.level === 'number') {
          setAudioLevel(Math.max(0, Math.min(1, data.level)))
        }
        const snippet = data.partial_transcript?.trim() || data.live_steps?.[data.live_steps.length - 1]?.trim()
        if (snippet) {
          setTemporaryCaption(snippet, 2600)
        }
      } catch {
        // ignore transient wake poll failure
      }
    }
    void poll()
    const timer = window.setInterval(() => void poll(), 180)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [status, setTemporaryCaption])

  useEffect(() => {
    return () => {
      if (captionTimerRef.current) window.clearTimeout(captionTimerRef.current)
      streamAbortRef.current?.abort()
    }
  }, [])

  const toggleVoiceMic = useCallback(async () => {
    const nextAction = status === 'listening' ? 'stop' : 'start'
    if (nextAction === 'start') {
      foleyAudio.play('barge_in')
      setStatus('listening')
      setTemporaryCaption('Listening', 0)
    } else {
      setStatus('thinking')
      setTemporaryCaption('Thinking', 3500)
    }
    try {
      await apiClient.request('/voice/ptt', {
        baseUrl: BACKEND_URL,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: nextAction }),
        skipAuth: true,
        skipUnauthorizedHandler: true,
      })
    } catch {
      if (nextAction === 'start') {
        setStatus('idle')
        setTemporaryCaption('', 0)
      }
    }
  }, [status, setTemporaryCaption])

  const sendPrompt = useCallback(
    async (
      overrideText?: string,
      opts?: {
        backgroundHandoff?: boolean
        includeScreen?: boolean
        forceFreshScreen?: boolean
        scrollContinuation?: boolean
        displayUserText?: string
        fromVoice?: boolean
      },
    ) => {
      const msg = (overrideText ?? inputText).trim()
      if (!msg) return
      if (!opts?.scrollContinuation) {
        if (awaitingScrollPermissionRef.current) {
          const decision = classifyScrollPermissionReply(msg)
          if (decision === 'grant_auto' || decision === 'grant_once') {
            if (!overrideText) setInputText('')
            await handleScrollPermissionDecision(true, decision === 'grant_auto', 'notch', msg)
            return
          }
          if (decision === 'deny') {
            if (!overrideText) setInputText('')
            await handleScrollPermissionDecision(false, false, 'notch', msg)
            return
          }
          awaitingScrollPermissionRef.current = false
          setAwaitingScrollPermission(false)
          window.dispatchEvent(new CustomEvent('sunday:orb-scroll-prompt', { detail: { active: false } }))
          if (isTauriEnvironment()) {
            void emit('sunday:orb-scroll-prompt', { active: false }).catch(() => {})
          }
        } else if (walkthroughActiveRef.current) {
          if (/^\s*(?:stop|pause)\s+(?:auto[\s-]?)?scrolling\b/i.test(msg)) {
            if (!overrideText) setInputText('')
            rememberedAutoScrollRef.current = false
            clearWalkthroughSession(true)
            setMessages((prev) => [
              ...prev,
              { id: `u-${Date.now()}`, role: 'user', text: msg, timestamp: formatThreadTime() },
              { id: `a-${Date.now() + 1}`, role: 'assistant', text: 'Stopped auto-scrolling.', timestamp: formatThreadTime() },
            ])
            return
          }
          if (/\b(?:keep\s+scrolling\s+automatically|auto[\s-]?scroll)\b/i.test(msg)) {
            if (!overrideText) setInputText('')
            await handleScrollPermissionDecision(true, true, 'notch', msg)
            return
          }
        }
      }
      foleyAudio.play('text_send')
      stopSpeechPlayback()
      const myStreamSpeechGen = speechGenRef.current
      streamAbortRef.current?.abort()
      const controller = new AbortController()
      streamAbortRef.current = controller

      let tok = await resolveLocalToken()
      const stamp = formatThreadTime()
      const userId = `u-${Date.now()}`
      const assistantId = `a-${Date.now() + 1}`

      const historyPayload = messages.slice(-16).map((m) => ({ role: m.role, content: m.text }))

      stickToBottomRef.current = true
      setMessages((prev) => [
        ...prev,
        { id: userId, role: 'user', text: opts?.displayUserText || msg, timestamp: stamp },
        { id: assistantId, role: 'assistant', text: '', timestamp: stamp },
      ])
      setStatus('thinking')
      setTemporaryCaption('Thinking', 0)
      if (!overrideText) setInputText('')

      let turnDrew = false
      let turnHasAnchoredOps = false
      let turnHasScrollCue = false
      let turnHadError = false
      let turnProducedContent = false
      const isWalkthroughPrompt = isMultiTopicWalkthroughPrompt(msg)
      if (drawingEnabled || isWalkthroughPrompt || opts?.scrollContinuation) {
        emitCanvasTtsLine({ reset: true })
      }
      if (!opts?.scrollContinuation && isWalkthroughPrompt) {
        walkthroughActiveRef.current = true
        autoContinueTurnsRef.current = 0
        autoScrollApprovedRef.current = rememberedAutoScrollRef.current
        setAutoScrollEnabled(rememberedAutoScrollRef.current)
      }

      const updateAssistantText = (appendOrSet: (cur: string) => string) => {
        setMessages((prev) =>
          prev.map((m) => (m.id === assistantId ? { ...m, text: appendOrSet(m.text) } : m)),
        )
      }

      try {
        const doStream = (authTok: string | null) =>
          apiClient.stream('/conversation/stream', {
            baseUrl: BACKEND_URL,
            method: 'POST',
            signal: controller.signal,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              message: msg,
              history: historyPayload,
              model: 'auto',
              voice_mode: Boolean(opts?.fromVoice),
              ...(notchConversationIdRef.current ? { conversation_id: notchConversationIdRef.current } : {}),
              include_highlight: !opts?.scrollContinuation,
              include_screen_context: opts?.includeScreen ?? screenAware,
              enable_drawing: drawingEnabled,
              force_fresh_screen: Boolean(opts?.forceFreshScreen),
              scroll_continuation: Boolean(opts?.scrollContinuation),
              auto_scroll_approved: autoScrollApprovedRef.current,
              background_handoff: opts?.backgroundHandoff ?? true,
              ...(canvasStateRef.current ? { canvas_state: canvasStateRef.current } : {}),
            }),
            ...(authTok ? { token: authTok } : { skipAuth: true }),
            skipUnauthorizedHandler: true,
          })

        let res = await doStream(tok)
        if (res.status === 401) {
          if (tok) {
            rejectedTokensRef.current.add(tok)
            tokenRef.current = null
            setToken(null)
          }
          const nextTok = await resolveLocalToken()
          if (nextTok && nextTok !== tok) {
            tok = nextTok
            res = await doStream(nextTok)
          }
        }
        if (!res.ok || !res.body) {
          updateAssistantText(() =>
            res.status === 429
              ? 'Rate limit active for a moment — wait a few seconds and try again'
              : `Error (${res.status})`,
          )
          setStatus('idle')
          setTemporaryCaption('', 0)
          return
        }
        const reader = res.body.getReader()
        const dec = new TextDecoder()
        let buf = ''
        while (true) {
          const { value, done } = await reader.read()
          if (done) break
          buf += dec.decode(value, { stream: true })
          const lines = buf.split('\n')
          buf = lines.pop() || ''
          for (const line of lines) {
            if (!line.startsWith('data: ')) continue
            try {
              const ev = JSON.parse(line.slice(6)) as {
                type?: string
                text?: string
                message?: string
                error?: string
                line?: number
                op?: Record<string, unknown>
                task_id?: string
                user_request?: string
                conversation_id?: string
              }
              const isJsdomEnv = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)
              if (ev.type === 'route' && typeof ev.conversation_id === 'string' && ev.conversation_id.trim()) {
                notchConversationIdRef.current = ev.conversation_id
              } else if (ev.type === 'error') {
                turnHadError = true
                const errText = (ev.message || ev.error || 'Upstream model temporarily unavailable').trim()
                updateAssistantText((prev) => (prev ? prev : errText))
              } else if (ev.type === 'delta' && ev.text) {
                turnProducedContent = true
                updateAssistantText((prev) => prev + ev.text)
              } else if (ev.type === 'subtitle' && ev.text) {
                turnProducedContent = true
                const lineNum = typeof ev.line === 'number' ? ev.line : ttsLineTotalRef.current
                ttsLineTotalRef.current = Math.max(ttsLineTotalRef.current, lineNum + 1)
                const shouldSpeakTurn = Boolean(opts?.fromVoice) || turnDrew || !expandedRef.current
                if (shouldSpeakTurn && !isJsdomEnv) {
                  queueSpeechSentence(ev.text, tok, lineNum, true)
                } else {
                  emitCanvasTtsLine({ line: ev.line, text: ev.text })
                  emitCanvasSubtitle(ev.text, false)
                  if (shouldSpeakTurn && !sfxMutedRef.current) {
                    setStatus('speaking')
                    setTemporaryCaption('Speaking', 4000)
                    queueSpeechSentence(ev.text, tok, lineNum, false)
                  }
                }
              } else if (ev.type === 'draw_op' && ev.op) {
                const opLow = String(ev.op.op || '').toLowerCase()
                if (opLow === 'clear') {
                  setHasActiveDrawings(false)
                  canvasStateRef.current = ''
                } else if (opLow !== 'followups') {
                  turnDrew = true
                  if (opLow !== 'transition_topic') {
                    turnProducedContent = true
                  }
                  if (['board', 'board_add', 'figure3d', 'graph', 'timeline', 'reference_card'].includes(opLow)) {
                    lastVisualShownAtRef.current = Date.now()
                  }
                  if (opLow === 'scroll_cue') {
                    turnHasScrollCue = true
                  }
                  if (['highlight', 'underline', 'ring', 'frame', 'spotlight', 'check', 'cross', 'target', 'scroll_cue'].includes(opLow)) {
                    turnHasAnchoredOps = true
                  }
                  setHasActiveDrawings(true)
                  if (!sfxMutedRef.current) {
                    setStatus('speaking')
                    setTemporaryCaption('Speaking', 4500)
                  }
                  if (expandedRef.current) {
                    void toggleExpanded(false)
                  }
                }
                if (isTauriEnvironment()) {
                  void invoke('dispatch_canvas_ops', { ops: ev.op }).catch(() => {})
                } else {
                  window.dispatchEvent(new CustomEvent('sunday:canvas-ops', { detail: ev.op }))
                }
              } else if (ev.type === 'task_handoff' && ev.task_id) {
                setStatus('working')
                setTemporaryCaption('Working in background', 3000)
                if (isTauriEnvironment()) {
                  void emit('sunday:task-handoff', { task_id: ev.task_id, user_request: ev.user_request || msg }).catch(() => {})
                  void invoke('show_dock_window').catch(() => {})
                }
              }
            } catch {
              // ignore partial SSE JSON
            }
          }
        }
        const isJsdomFlush = typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)
        streamDoneForGenRef.current = myStreamSpeechGen
        if (!isJsdomFlush && (Boolean(opts?.fromVoice) || turnDrew || !expandedRef.current)) {
          audioChainRef.current = audioChainRef.current.then(() => {
            if (myStreamSpeechGen === speechGenRef.current) {
              emitCanvasTtsLine({ flush: true })
              if (turnDrew) lastVisualShownAtRef.current = Date.now()
            }
          })
        } else {
          emitCanvasTtsLine({ flush: true })
        }
        if (isWalkthroughPrompt || turnHasScrollCue || opts?.scrollContinuation) {
          if (!scrollWatchActiveRef.current) {
            void startScrollWatch(true, tok)
          }
        } else if (turnHasAnchoredOps && (opts?.includeScreen ?? screenAware)) {
          void startScrollWatch(false, tok)
        }
        if (
          (isWalkthroughPrompt || opts?.scrollContinuation) &&
          walkthroughActiveRef.current &&
          !controller.signal.aborted &&
          !turnHadError &&
          turnProducedContent
        ) {
          const scheduleNextStep = () => {
            if (controller.signal.aborted || !walkthroughActiveRef.current || myStreamSpeechGen !== speechGenRef.current) return
            const postSpeechDwellMs = isJsdomFlush ? 0 : 1500
            const minBoardVisibleMs = isJsdomFlush ? 0 : 3200
            const sinceLastVisual =
              lastVisualShownAtRef.current > 0 ? Date.now() - lastVisualShownAtRef.current : minBoardVisibleMs
            if (autoScrollApprovedRef.current) {
              if (autoScrollTimerRef.current) window.clearTimeout(autoScrollTimerRef.current)
              const delayMs = isJsdomFlush ? 0 : Math.max(postSpeechDwellMs, minBoardVisibleMs - sinceLastVisual)
              autoScrollTimerRef.current = window.setTimeout(() => {
                autoScrollTimerRef.current = null
                if (walkthroughActiveRef.current && autoScrollApprovedRef.current && !streamAbortRef.current) {
                  void performAutoScrollAndContinue(tok)
                }
              }, delayMs)
            } else {
              const promptDelayMs = isJsdomFlush ? 0 : Math.max(1200, minBoardVisibleMs - sinceLastVisual)
              if (promptDelayMs > 0) {
                if (autoScrollTimerRef.current) window.clearTimeout(autoScrollTimerRef.current)
                autoScrollTimerRef.current = window.setTimeout(() => {
                  autoScrollTimerRef.current = null
                  if (walkthroughActiveRef.current && !autoScrollApprovedRef.current && !streamAbortRef.current) {
                    void promptUserForScrollPermission(tok)
                  }
                }, promptDelayMs)
              } else {
                void promptUserForScrollPermission(tok)
              }
            }
          }
          if (!isJsdomFlush) {
            audioChainRef.current = audioChainRef.current.then(scheduleNextStep)
          } else {
            scheduleNextStep()
          }
        }
      } catch (err) {
        if ((err as Error)?.name !== 'AbortError') {
          updateAssistantText(() => 'Could not connect to Sunday backend')
        }
      } finally {
        if (streamAbortRef.current === controller) streamAbortRef.current = null
        if (activeSpeechCountRef.current === 0) {
          setStatus((prev) => (prev === 'listening' ? prev : 'idle'))
          setTemporaryCaption('', 0)
        } else {
          audioChainRef.current = audioChainRef.current.then(() => {
            if (activeSpeechCountRef.current === 0 && !streamAbortRef.current) {
              setStatus((prev) => (prev === 'speaking' || prev === 'thinking' ? 'idle' : prev))
              setTemporaryCaption('', 0)
            }
          })
        }
        void refreshProactiveAndTasks()
      }
    },
    [
      clearWalkthroughSession,
      drawingEnabled,
      emitCanvasSubtitle,
      emitCanvasTtsLine,
      handleScrollPermissionDecision,
      inputText,
      messages,
      performAutoScrollAndContinue,
      promptUserForScrollPermission,
      queueSpeechSentence,
      refreshProactiveAndTasks,
      resolveLocalToken,
      screenAware,
      setTemporaryCaption,
      startScrollWatch,
      stopSpeechPlayback,
      toggleExpanded,
    ],
  )
  sendPromptRef.current = sendPrompt

  const runBrief = useCallback(async () => {
    const tok = await resolveLocalToken()
    if (!tok) return
    try {
      const res = await apiClient.request('/proactive/brief', {
        baseUrl: BACKEND_URL,
        method: 'POST',
        token: tok,
        skipUnauthorizedHandler: true,
      })
      if (res.ok) {
        const card = (await res.json()) as ProactiveCardItem
        if (card?.id) {
          setBriefCards((prev) => [card, ...prev.filter((c) => c.id !== card.id)])
          foleyAudio.play('card_pop')
        }
      }
    } catch {
      // ignore transient brief error
    }
  }, [resolveLocalToken])

  const handleApproval = useCallback(
    async (item: PendingApprovalItem, approve: boolean) => {
      const tok = await resolveLocalToken()
      const approvalId = String(item.approval_id || item.id || '').trim()
      if (!tok || !approvalId) return
      const action = approve ? 'approve' : 'reject'
      try {
        const res = await apiClient.request(`/tasks/${item.task_id}/approvals/${approvalId}/${action}`, {
          baseUrl: BACKEND_URL,
          method: 'POST',
          token: tok,
          skipUnauthorizedHandler: true,
        })
        if (res.ok) {
          foleyAudio.play(approve ? 'task_done' : 'paper_rustle')
        }
      } catch {
        // Leave item pending and refresh state below
      }
      void refreshProactiveAndTasks(tok, true)
    },
    [refreshProactiveAndTasks, resolveLocalToken],
  )

  const clearPastJobs = useCallback(async () => {
    const tok = await resolveLocalToken()
    if (!tok) return
    try {
      const res = await apiClient.request('/tasks/past-logs', {
        baseUrl: BACKEND_URL,
        method: 'DELETE',
        token: tok,
        skipUnauthorizedHandler: true,
      })
      if (!res.ok) return
      const data = (await res.json().catch(() => ({}))) as { deleted_ids?: string[] }
      const deletedSet = new Set((data?.deleted_ids ?? []).map(String))
      const keepStatuses = new Set(['running', 'verifying', 'queued', 'planning', 'waiting_approval'])
      setTasks((prev) =>
        prev.filter((t) =>
          deletedSet.size > 0 ? !deletedSet.has(t.id) : keepStatuses.has(String(t.status).toLowerCase()),
        ),
      )
    } catch {
      // ignore transient delete failures
    }
  }, [resolveLocalToken])

  const deleteJob = useCallback(
    async (taskId: string) => {
      const tok = await resolveLocalToken()
      if (!tok) return
      try {
        const res = await apiClient.request(`/tasks/${taskId}`, {
          baseUrl: BACKEND_URL,
          method: 'DELETE',
          token: tok,
          skipUnauthorizedHandler: true,
        })
        if (!res.ok) return
        setTasks((prev) => prev.filter((t) => t.id !== taskId))
        setApprovals((prev) => prev.filter((a) => a.task_id !== taskId))
      } catch {
        // ignore transient delete failures
      }
    },
    [resolveLocalToken],
  )

  const statusDotColor =
    status === 'listening'
      ? 'bg-[#34D399]'
      : status === 'thinking' || status === 'speaking' || status === 'working'
        ? 'bg-[#60A5FA]'
        : 'bg-[#6B736F]'

  const statusLabel =
    status === 'listening'
      ? 'Listening'
      : status === 'thinking'
        ? 'Thinking'
        : status === 'speaking'
          ? 'Speaking'
          : status === 'working'
            ? 'Working'
            : 'Ready'

  const radiusClass = expanded
    ? 'rounded-b-[18px] rounded-t-none shadow-[0_14px_40px_rgba(0,0,0,0.56)]'
    : isStatusPill
      ? 'rounded-b-[14px] rounded-t-none'
      : hovered
        ? 'rounded-b-[13px] rounded-t-none'
        : 'rounded-b-[12px] rounded-t-none'

  return (
    <div className="w-full h-full flex justify-center items-start bg-transparent pointer-events-none select-none overflow-hidden">
      <div
        style={{ width: `${activeDims.width}px`, height: `${activeDims.height}px` }}
        onMouseEnter={() => {
          if (!expanded) setHovered(true)
        }}
        onMouseLeave={() => {
          setHovered(false)
        }}
        className={`pointer-events-auto flex flex-col overflow-hidden bg-[#101211] border-x border-b border-[#373B39] text-[#ECEEED] transition-[width,height,border-radius,background-color] duration-[240ms] ease-[cubic-bezier(0.2,0.9,0.25,1)] ${radiusClass}`}
      >
        {!expanded ? (
          <div
            role="button"
            tabIndex={0}
            data-testid="notch-collapsed-pill"
            onClick={() => void toggleExpanded(true)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') void toggleExpanded(true)
            }}
            className="w-full h-full flex items-center justify-between px-3 hover:bg-[#171918] active:scale-[0.985] transition-[background-color,transform] duration-150 cursor-pointer"
          >
            {isStatusPill ? (
              <div data-testid="notch-status-pill" className="w-full flex items-center justify-between gap-2 min-w-0">
                <div className="flex items-center gap-2 min-w-0">
                  <span data-testid="notch-live-bars" className="flex items-center gap-[2px] h-3.5 shrink-0" aria-hidden="true">
                    {BAR_WEIGHTS.map((weight, idx) => {
                      const eff = status === 'listening' || status === 'speaking' ? Math.max(0.26, audioLevel) : 0.35
                      const px = Math.round(4 + eff * 10 * weight)
                      return (
                        <span
                          key={idx}
                          style={{ height: `${px}px` }}
                          className={`w-[2px] rounded-full transition-[height] duration-75 ${
                            status === 'listening' ? 'bg-[#34D399]' : 'bg-[#60A5FA]'
                          }`}
                        />
                      )
                    })}
                  </span>
                  <span className="text-[11px] font-medium text-[#ECEEED] truncate leading-none">
                    {liveCaption || statusLabel}
                  </span>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  {approvals.length > 0 && (
                    <span className="px-1 rounded-[4px] bg-[#202221] border border-[#373B39] text-[#F1A10D] text-[10px] font-medium tabular-nums">
                      {approvals.length}
                    </span>
                  )}
                  {(status === 'speaking' || status === 'thinking' || status === 'listening' || hasActiveDrawings) && (
                    <button
                      type="button"
                      data-testid="notch-stop-btn"
                      aria-label="Stop"
                      onClick={(e) => {
                        e.stopPropagation()
                        void handleStopActive()
                      }}
                      className="h-[19px] px-2 rounded-full bg-[#E5484D] hover:bg-[#DC383D] text-white text-[10px] font-medium flex items-center gap-1 transition-colors duration-150"
                    >
                      <Square className="w-2 h-2 fill-current" />
                    </button>
                  )}
                </div>
              </div>
            ) : (
              <div className="w-full flex items-center justify-center gap-2">
                <span className={`w-1.5 h-1.5 rounded-full shrink-0 transition-colors duration-150 ${statusDotColor}`} />
                <span className="text-[11px] font-medium tracking-normal text-[#ECEEED] leading-none">Sunday</span>
                {hovered && (
                  <Mic
                    data-testid="notch-hover-mic"
                    className="w-3 h-3 text-[#6B736F] shrink-0 transition-opacity duration-150"
                    strokeWidth={1.5}
                  />
                )}
                {approvals.length > 0 && (
                  <span className="px-1 rounded-[4px] bg-[#202221] border border-[#373B39] text-[#F1A10D] text-[10px] font-medium tabular-nums leading-tight">
                    {approvals.length}
                  </span>
                )}
                {liveSessionActive && (
                  <button
                    type="button"
                    data-testid="notch-stop-live-btn"
                    onClick={(e) => {
                      e.stopPropagation()
                      void (async () => {
                        const tok = tokenRef.current || (await resolveLocalToken())
                        if (!tok) return
                        await fetch(`${BACKEND_URL}/companion/live/stop`, {
                          method: 'POST',
                          headers: {
                            'Content-Type': 'application/json',
                            Authorization: `Bearer ${tok}`,
                          },
                          body: JSON.stringify({ session_id: liveSessionId }),
                        }).catch(() => {})
                        setLiveSessionActive(false)
                        setLiveSessionId(null)
                      })()
                    }}
                    className="px-1.5 py-0.5 rounded-[4px] bg-[#3A1D21] border border-[#F59E0B]/50 text-[#FDE68A] text-[10px] font-medium leading-tight hover:bg-[#52242B]"
                  >
                    Stop Live
                  </button>
                )}
              </div>
            )}
          </div>
        ) : (
          <div data-testid="notch-expanded-panel" className="w-full h-full flex flex-col overflow-hidden">
            {/* Header */}
            <div className="flex items-center justify-between px-4 py-3 border-b border-[#373B39] shrink-0">
              <div className="flex items-center gap-2">
                <span className={`w-2 h-2 rounded-full transition-colors duration-150 ${statusDotColor}`} />
                <span className="text-[14px] font-semibold text-[#ECEEED] leading-none">Sunday</span>
              </div>

              <div className="flex items-center gap-2">
                <span className="text-[12px] font-medium text-[#6B736F]">{statusLabel}</span>
                <button
                  type="button"
                  data-testid="notch-collapse-btn"
                  aria-label="Close notch"
                  onClick={() => void toggleExpanded(false)}
                  className="w-5 h-5 rounded-full bg-white/[0.08] hover:bg-white/[0.14] text-[#ADB5B2] hover:text-[#ECEEED] flex items-center justify-center transition-colors duration-150"
                >
                  <X className="w-3 h-3" strokeWidth={1.75} />
                </button>
              </div>
            </div>

            {/* Tabs & Quiet Controls */}
            <div className="flex items-center justify-between px-4 py-2 border-b border-[#373B39] shrink-0">
              <div className="flex items-center gap-1">
                {(['ask', 'brief', 'jobs'] as const).map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => setTab(t)}
                    className={`px-2.5 py-1 rounded-[6px] text-[12px] font-medium transition-colors duration-150 ${
                      tab === t ? 'bg-[#202221] text-[#ECEEED]' : 'text-[#6B736F] hover:text-[#ADB5B2]'
                    }`}
                  >
                    {t === 'brief' ? `Brief (${briefCards.length})` : t === 'jobs' ? `Jobs (${tasks.length})` : 'Ask'}
                  </button>
                ))}
              </div>

              <div className="flex items-center gap-1">
                <button
                  type="button"
                  data-testid="notch-tts-provider-btn"
                  title={
                    ttsProvider === 'elevenlabs'
                      ? 'Voice: ElevenLabs (click to switch to Kokoro)'
                      : 'Voice: Kokoro (click to switch to ElevenLabs)'
                  }
                  onClick={() => {
                    const next = ttsProviderRef.current === 'elevenlabs' ? 'kokoro' : 'elevenlabs'
                    ttsProviderRef.current = next
                    setTtsProvider(next)
                    try {
                      localStorage.setItem('sunday.notch.ttsProvider', next)
                    } catch {}
                  }}
                  className="h-7 px-2 rounded-[6px] bg-[#202221] border border-[#373B39] text-[10.5px] font-medium text-[#ADB5B2] hover:text-[#ECEEED] flex items-center justify-center transition-colors duration-150"
                >
                  {ttsProvider === 'elevenlabs' ? 'EL' : 'Kokoro'}
                </button>
                <button
                  type="button"
                  title="Screen-aware context"
                  onClick={() => setScreenAware((v) => !v)}
                  className={`w-7 h-7 rounded-[6px] flex items-center justify-center transition-colors duration-150 ${
                    screenAware
                      ? 'bg-[#202221] border border-[#373B39] text-[#ECEEED]'
                      : 'text-[#6B736F] hover:text-[#ADB5B2]'
                  }`}
                >
                  <Eye className="w-4 h-4" strokeWidth={1.5} />
                </button>
                <button
                  type="button"
                  title="Screen drawing"
                  onClick={() => setDrawingEnabled((v) => !v)}
                  className={`w-7 h-7 rounded-[6px] flex items-center justify-center transition-colors duration-150 ${
                    drawingEnabled
                      ? 'bg-[#202221] border border-[#373B39] text-[#ECEEED]'
                      : 'text-[#6B736F] hover:text-[#ADB5B2]'
                  }`}
                >
                  <Pencil className="w-4 h-4" strokeWidth={1.5} />
                </button>
                <button
                  type="button"
                  data-testid="notch-mute-btn"
                  title={sfxMuted ? 'Unmute audio cues' : 'Mute audio cues'}
                  onClick={() => {
                    const next = !sfxMutedRef.current
                    sfxMutedRef.current = next
                    setSfxMuted(next)
                    foleyAudio.setMuted(next)
                    if (next) {
                      stopSpeechPlayback()
                      setStatus((prev) => (prev === 'speaking' ? 'idle' : prev))
                      setTemporaryCaption('', 0)
                      emitCanvasSubtitle('', true)
                      emitCanvasTtsLine({ flush: true })
                      void resolveLocalToken().then((lt) =>
                        apiClient
                          .request('/voice/barge-in', {
                            baseUrl: BACKEND_URL,
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ session_id: 'notch', reason: 'user_mute' }),
                            ...(lt ? { token: lt } : { skipAuth: true }),
                            skipUnauthorizedHandler: true,
                          })
                          .catch(() => {}),
                      )
                    }
                  }}
                  className="w-7 h-7 rounded-[6px] text-[#ADB5B2] hover:bg-[#202221] hover:text-[#ECEEED] flex items-center justify-center transition-colors duration-150"
                >
                  {sfxMuted ? <VolumeX className="w-4 h-4" strokeWidth={1.5} /> : <Volume2 className="w-4 h-4" strokeWidth={1.5} />}
                </button>
              </div>
            </div>

            {/* Approvals Banner */}
            {approvals.length > 0 && (
              <div className="mx-4 mt-2.5 p-2.5 rounded-[10px] bg-[#171918] border border-[#373B39] flex items-center justify-between gap-2 shrink-0">
                <div className="text-[12px] text-[#F1A10D] truncate">
                  Approval needed: <span className="font-medium text-[#ECEEED]">{approvals[0].tool_id}</span>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => void handleApproval(approvals[0], true)}
                    className="px-2.5 py-1 rounded-[6px] bg-[#2563EB] hover:bg-[#1D4ED8] text-white text-[11px] font-medium flex items-center gap-1 transition-colors duration-150"
                  >
                    <Check className="w-3 h-3" strokeWidth={1.75} /> Approve
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleApproval(approvals[0], false)}
                    className="px-2.5 py-1 rounded-[6px] bg-[#202221] hover:bg-[#272A29] text-[#ADB5B2] text-[11px] font-medium transition-colors duration-150"
                  >
                    Reject
                  </button>
                </div>
              </div>
            )}

            {/* Body */}
            {tab === 'ask' ? (
              <div className="flex-1 min-h-0 flex flex-col">
                {/* Scrollable Clicky Conversational Thread */}
                <div
                  ref={threadScrollRef}
                  data-testid="notch-chat-thread"
                  onScroll={(e) => {
                    const el = e.currentTarget
                    if (el.clientHeight <= 0) return
                    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
                    stickToBottomRef.current = distanceFromBottom <= 24
                    savedScrollTopRef.current = el.scrollTop
                    pendingScrollRestoreRef.current = false
                  }}
                  className="flex-1 overflow-y-auto px-4 py-3 space-y-2.5"
                >
                  {messages.length === 0 ? (
                    <div className="space-y-2.5 pt-1">
                      <p className="text-[12px] text-[#6B736F] leading-[1.45]">
                        {token
                          ? 'Ask anything, highlight text anywhere, or visualize concepts on screen'
                          : 'Connecting to local session'}
                      </p>
                      <div className="flex flex-wrap gap-1.5">
                        <button
                          type="button"
                          onClick={() =>
                            void sendPrompt(
                              'Summarize what is currently open on my screen in 2-3 clear sentences.',
                              { backgroundHandoff: false, includeScreen: true },
                            )
                          }
                          className="px-2.5 py-1 rounded-[6px] bg-[#171918] hover:bg-[#202221] border border-[#373B39] text-[11px] font-medium text-[#ADB5B2] hover:text-[#ECEEED] transition-colors duration-150"
                        >
                          Summarize screen
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            void sendPrompt(
                              'Draw a clear Clicky whiteboard diagram explaining what is currently on my screen.',
                              { backgroundHandoff: false, includeScreen: true },
                            )
                          }
                          className="px-2.5 py-1 rounded-[6px] bg-[#171918] hover:bg-[#202221] border border-[#373B39] text-[11px] font-medium text-[#ADB5B2] hover:text-[#ECEEED] transition-colors duration-150"
                        >
                          Draw diagram
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            void sendPrompt('Explain what I currently have highlighted.', {
                              backgroundHandoff: false,
                              includeScreen: true,
                            })
                          }
                          className="px-2.5 py-1 rounded-[6px] bg-[#171918] hover:bg-[#202221] border border-[#373B39] text-[11px] font-medium text-[#ADB5B2] hover:text-[#ECEEED] transition-colors duration-150"
                        >
                          Explain highlight
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <div className="text-center text-[11px] text-[#6B736F] py-0.5">
                        Today {messages[0].timestamp}
                      </div>
                      {messages.map((m) =>
                        m.role === 'user' ? (
                          <div key={m.id} className="flex justify-end">
                            <div
                              data-testid="notch-user-bubble"
                              style={{ fontFeatureSettings: 'normal' }}
                              className="max-w-[82%] px-3.5 py-2 rounded-[16px] rounded-br-[4px] bg-[#ECEEED] text-[#101211] text-[13px] font-medium leading-[1.4] tracking-normal break-words select-text"
                            >
                              {m.text}
                            </div>
                          </div>
                        ) : m.text ? (
                          <div key={m.id} className="flex justify-start">
                            <div
                              data-testid="notch-assistant-bubble"
                              className="max-w-[94%] px-3.5 py-2.5 rounded-[16px] rounded-bl-[4px] bg-[#1B1D22] border border-[#2D3138] select-text"
                            >
                              <FormattedReply text={m.text} />
                            </div>
                          </div>
                        ) : null,
                      )}
                      {hasActiveDrawings && (
                        <div className="flex justify-start pt-1">
                          <button
                            type="button"
                            onClick={clearCanvasOverlay}
                            className="px-2.5 py-1 rounded-full bg-[#1B1D22] hover:bg-[#23262D] border border-[#373B39] text-[11px] font-medium text-[#ADB5B2] hover:text-[#ECEEED] transition-colors duration-150"
                          >
                            Clear screen
                          </button>
                        </div>
                      )}
                      <div ref={threadEndRef} />
                    </>
                  )}
                </div>

                {awaitingScrollPermission && (
                  <div
                    data-testid="notch-scroll-permission-banner"
                    className="mx-3.5 mb-2 px-3 py-2 rounded-[10px] bg-[#161E2E] border border-[#2B7FFF]/45 flex items-center justify-between gap-2 shrink-0"
                  >
                    <span className="text-[11.5px] text-[#E2E8F0] leading-tight">Scroll down & keep explaining?</span>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        data-testid="notch-scroll-yes-btn"
                        onClick={() => void handleScrollPermissionDecision(true, true, 'notch', 'Yes, keep scrolling')}
                        className="px-2 py-1 rounded-[6px] bg-[#2563EB] hover:bg-[#1D4ED8] text-white text-[10.5px] font-medium transition-colors duration-150"
                      >
                        Yes, keep scrolling
                      </button>
                      <button
                        type="button"
                        data-testid="notch-scroll-no-btn"
                        onClick={() => void handleScrollPermissionDecision(false, false, 'notch', 'Not now')}
                        className="px-2 py-1 rounded-[6px] bg-[#202221] hover:bg-[#272A29] text-[#ADB5B2] text-[10.5px] font-medium transition-colors duration-150"
                      >
                        Not now
                      </button>
                    </div>
                  </div>
                )}
                {autoScrollEnabled && !awaitingScrollPermission && (
                  <div
                    data-testid="notch-autoscroll-pill"
                    className="mx-3.5 mb-1.5 px-2.5 py-1 rounded-[8px] bg-[#141A24] border border-[#2B7FFF]/30 flex items-center justify-between text-[10.5px] text-[#93C5FD] shrink-0"
                  >
                    <span>Auto-scrolling page</span>
                    <button
                      type="button"
                      onClick={() => clearWalkthroughSession(true)}
                      className="text-[#ADB5B2] hover:text-white font-medium"
                    >
                      Pause
                    </button>
                  </div>
                )}
                {/* Clicky Bottom Rounded Composer Pill */}
                <div className="px-3.5 pb-3 pt-1.5 shrink-0">
                  <div className="flex items-end gap-2 rounded-[14px] bg-[#1B1D22] border border-[#34383F] focus-within:border-[#4A505A] px-3 py-2 transition-colors duration-150">
                    <textarea
                      ref={composerRef}
                      rows={1}
                      value={inputText}
                      onChange={(e) => setInputText(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault()
                          void sendPrompt()
                        }
                      }}
                      placeholder="Ask Sunday"
                      style={{ fontFeatureSettings: 'normal' }}
                      className="flex-1 min-w-0 max-h-[84px] resize-none overflow-y-auto bg-transparent py-1 text-[13px] font-normal tracking-normal leading-[1.4] text-[#ECEEED] placeholder:text-[#6B736F] focus:outline-none select-text"
                    />
                    <button
                      type="button"
                      aria-label="Voice Hold"
                      onClick={() => void toggleVoiceMic()}
                      className={`w-7 h-7 shrink-0 rounded-full flex items-center justify-center transition-colors duration-150 ${
                        status === 'listening'
                          ? 'bg-[#202221] text-[#34D399]'
                          : 'text-[#ADB5B2] hover:bg-white/[0.08] hover:text-[#ECEEED]'
                      }`}
                    >
                      <Mic className="w-3.5 h-3.5" strokeWidth={1.6} />
                    </button>
                    <button
                      type="button"
                      aria-label="Send"
                      onClick={() => void sendPrompt()}
                      className="w-7 h-7 shrink-0 rounded-full bg-[#ECEEED] hover:bg-white text-[#101211] flex items-center justify-center active:scale-[0.95] transition-[background-color,transform] duration-150"
                    >
                      <ArrowUp className="w-3.5 h-3.5" strokeWidth={2.2} />
                    </button>
                  </div>
                </div>
              </div>
            ) : (
              <div className="flex-1 overflow-y-auto p-4 space-y-3">
                {tab === 'brief' && (
                  <div className="space-y-2.5">
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] text-[#6B736F]">Screen & context summary</span>
                      <button
                        type="button"
                        data-testid="notch-run-brief-btn"
                        onClick={() => void runBrief()}
                        className="px-2.5 py-1 rounded-[6px] bg-[#202221] hover:bg-[#272A29] border border-[#373B39] text-[11px] font-medium text-[#ECEEED] transition-colors duration-150"
                      >
                        Run brief
                      </button>
                    </div>
                    {briefCards.map((c) => (
                      <div key={c.id} className="rounded-[12px] bg-[#171918] border border-[#373B39] p-3 space-y-2">
                        <div className="text-[13px] font-medium text-[#ECEEED]">{c.title}</div>
                        <p className="text-[12px] text-[#ADB5B2] leading-[1.4]">{c.summary}</p>
                        {c.suggested_prompt && (
                          <button
                            type="button"
                            onClick={() => {
                              void (async () => {
                                const tok = await resolveLocalToken()
                                if (tok) {
                                  void apiClient
                                    .request(`/proactive/cards/${c.id}/accept`, {
                                      baseUrl: BACKEND_URL,
                                      method: 'POST',
                                      token: tok,
                                      skipUnauthorizedHandler: true,
                                    })
                                    .catch(() => {})
                                }
                              })()
                              setTab('ask')
                              void sendPrompt(c.suggested_prompt, {
                                backgroundHandoff: false,
                                includeScreen: true,
                              })
                            }}
                            className="text-[11px] font-medium px-2.5 py-1 rounded-[6px] bg-[#2563EB] hover:bg-[#1D4ED8] text-white transition-colors duration-150"
                          >
                            Run suggestion
                          </button>
                        )}
                      </div>
                    ))}
                    {briefCards.length === 0 && <p className="text-[12px] text-[#6B736F]">No suggestions right now</p>}
                  </div>
                )}

                {tab === 'jobs' && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] text-[#6B736F]">Background jobs</span>
                      {tasks.some(
                        (t) =>
                          !['running', 'verifying', 'queued', 'planning', 'waiting_approval'].includes(
                            String(t.status).toLowerCase(),
                          ),
                      ) && (
                        <button
                          type="button"
                          data-testid="notch-clear-jobs-btn"
                          onClick={() => void clearPastJobs()}
                          className="px-2.5 py-1 rounded-[6px] bg-[#202221] hover:bg-[#272A29] border border-[#373B39] text-[11px] font-medium text-[#ECEEED] transition-colors duration-150"
                        >
                          Clear
                        </button>
                      )}
                    </div>
                    {tasks.map((t) => {
                      const canClear = !['running', 'verifying'].includes(String(t.status).toLowerCase())
                      return (
                        <div
                          key={t.id}
                          data-testid={`notch-job-${t.id}`}
                          className="rounded-[10px] bg-[#171918] border border-[#373B39] px-3 py-2 flex items-center justify-between gap-2"
                        >
                          <span className="text-[12px] text-[#ECEEED] truncate">{t.user_request}</span>
                          <div className="flex items-center gap-1.5 shrink-0">
                            <span className="text-[11px] px-2 py-0.5 rounded-[4px] bg-[#202221] text-[#ADB5B2]">
                              {t.status}
                            </span>
                            {canClear && (
                              <button
                                type="button"
                                data-testid={`notch-clear-job-${t.id}`}
                                aria-label={`Clear job ${t.user_request}`}
                                onClick={() => void deleteJob(t.id)}
                                className="w-5 h-5 rounded-[4px] text-[#6B736F] hover:text-[#ECEEED] hover:bg-[#202221] flex items-center justify-center transition-colors duration-150"
                              >
                                <X className="w-3 h-3" strokeWidth={1.75} />
                              </button>
                            )}
                          </div>
                        </div>
                      )
                    })}
                    {tasks.length === 0 && <p className="text-[12px] text-[#6B736F]">No background jobs</p>}
                  </div>
                )}
              </div>
            )}

            {/* Footer */}
            <div className="flex items-center justify-between px-4 py-2 border-t border-[#373B39] text-[11px] shrink-0">
              <span className="text-[#6B736F]">
                Hold{' '}
                <kbd className="px-1.5 py-0.5 rounded-[4px] bg-[#202221] border border-[#373B39] text-[#ADB5B2] font-mono text-[10px]">
                  Alt+S
                </kbd>{' '}
                to talk
              </span>
              <button
                type="button"
                onClick={() => {
                  if (isTauriEnvironment()) void invoke('show_main_window').catch(() => {})
                }}
                className="text-[#ADB5B2] hover:text-[#ECEEED] font-medium transition-colors duration-150"
              >
                Open app
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
