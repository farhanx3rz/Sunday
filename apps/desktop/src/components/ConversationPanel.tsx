import {
  ArrowUpRight,
  AudioLines,
  Bell,
  Check,
  ChevronDown,
  Code2,
  Copy,
  FileText,
  Layers,
  LayoutGrid,
  Maximize2,
  Mic,
  Minimize2,
  Monitor,
  Paperclip,
  Plus,
  RotateCcw,
  Search,
  Send,
  Settings,
  Square,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { encodeWav } from '../lib/audio'
import { cn } from '../lib/utils'
import {
  isPastLogTask,
  isPriorSessionTask,
  parseUtcDate,
  type AutonomyMode,
  type Mode,
  type NavSection,
  type Task,
  type WsEventEntry,
} from '../types'
import { MarkdownContent } from './MarkdownContent'
import { Alert } from './ui/alert'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import {
  Attachment,
  AttachmentAction,
  AttachmentActions,
  AttachmentContent,
  AttachmentDescription,
  AttachmentGroup,
  AttachmentMedia,
  AttachmentTitle,
  Bubble,
  BubbleContent,
  Message,
  MessageContent,
  MessageFooter,
  MessageHeader,
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
} from './ui/chat'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuGroupLabel,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from './ui/dropdown-menu'
import { Popover, PopoverContent, PopoverTrigger } from './ui/popover'

export interface ConversationAttachment {
  id: string
  name: string
  mimeType: string
  kind: 'image' | 'file'
  dataUrl?: string
  base64?: string
  textContent?: string
  size: number
}

export interface LiveExecutionStep {
  id: string
  stage: string
  stepId?: string
  toolId?: string
  toolTarget?: string
  summary: string
  resultSummary?: string
  verificationOutcome?: string
  waitingForApproval?: boolean
  elapsedSeconds?: number
  timestamp: string
}

export interface LiveTaskExecution {
  taskId: string
  taskType?: string
  status: string
  operatingMode?: string
  startedAt: number
  completedAt?: number
  elapsedSeconds?: number
  steps: LiveExecutionStep[]
}

export interface ConversationTurn {
  role: 'user' | 'assistant'
  content: string
  attachments?: ConversationAttachment[]
  extractedText?: string
  routedModel?: string
  routedProvider?: string
  routeReason?: string
  statusText?: string
  execution?: LiveTaskExecution
}

interface LocalModelOption {
  name: string
  capabilities?: string[]
}

interface Props {
  enabled: boolean
  voiceAvailable: boolean
  operatingMode?: Mode
  autonomyMode?: AutonomyMode
  offlineLocked?: boolean
  intelligenceMode?: 'local' | 'online'
  localModels?: LocalModelOption[]
  onlineModels?: string[]
  tasks?: Task[]
  wsEvents?: WsEventEntry[]
  selectedTaskId?: string | null
  onAutonomyModeChange?: (mode: AutonomyMode) => void
  onModeChange?: (mode: Mode) => void
  onClearConversation?: () => void
  onClearEvents?: () => void
  onToggleEvents?: () => void
  onNavigate?: (section: NavSection) => void
  onTranscribe: (wav: Blob) => Promise<string>
  onSend: (
    text: string,
    voiceMode: boolean,
    attachments?: ConversationAttachment[],
    taskHint?: string,
  ) => Promise<void>
  model: string
  onModelChange: (model: string) => void
  onStop: () => void
  onSelectTask?: (taskId: string) => void
  turns: ConversationTurn[]
  streaming: boolean
  speaking?: boolean
}

type ToolScope = 'all' | 'coding' | 'research' | 'document' | 'automation' | 'computer'

interface CapabilityWorkflow {
  id: Exclude<ToolScope, 'all'>
  label: string
  hint: 'auto' | 'vision' | 'reasoning' | 'coding'
  draftPrefix: string
  prompts: string[]
  requiresFullAutonomy?: boolean
  triggersAttachment?: boolean
}

const CAPABILITY_WORKFLOWS: CapabilityWorkflow[] = [
  {
    id: 'coding',
    label: 'Work on a coding task',
    hint: 'coding',
    draftPrefix: 'Help me work on this coding task: ',
    prompts: [
      'Inspect the workspace files and explain the current architecture',
      'Find potential bugs or edge cases in the latest changes',
      'Write clean unit tests for the target module',
    ],
  },
  {
    id: 'research',
    label: 'Research a topic',
    hint: 'reasoning',
    draftPrefix: 'Research this topic and summarize key findings: ',
    prompts: [
      'Compare local vs cloud model routing trade-offs for this system',
      'Analyze how policy enforcement and approvals safeguard execution',
      'Summarize recent architectural changes across the project',
    ],
  },
  {
    id: 'document',
    label: 'Analyze a document',
    hint: 'auto',
    draftPrefix: 'Analyze this document and extract key takeaways and action items.',
    prompts: [
      'Summarize the attached document with structured bullet points',
      'Extract concrete action items and technical requirements',
      'Compare sections and highlight missing details',
    ],
    triggersAttachment: true,
  },
  {
    id: 'automation',
    label: 'Automate a task',
    hint: 'auto',
    draftPrefix: 'Automate this workflow: ',
    prompts: [
      'Check system and PC worker health diagnostics across active devices',
      'Verify project test suites and summarize any failures',
      'Organize recent workspace output files into a summary report',
    ],
    requiresFullAutonomy: true,
  },
  {
    id: 'computer',
    label: 'Use my computer',
    hint: 'auto',
    draftPrefix: 'Use my computer to: ',
    prompts: [
      'Inspect open files and active directories in my user workspace',
      'Launch my default browser and check the target page',
      'Create a structured markdown report directly on my Desktop',
    ],
    requiresFullAutonomy: true,
  },
]

type DictationState = 'idle' | 'listening' | 'transcribing'
type LivePhase = 'off' | 'listening' | 'transcribing' | 'thinking' | 'speaking'

const IMAGE_EXTENSIONS = /\.(png|jpe?g|webp|gif|bmp)$/i
const BINARY_DOCUMENT_OR_AUDIO_EXTENSIONS = /\.(pdf|docx?|xlsx?|pptx?|epub|zip|mp3|wav|m4a|ogg|flac|aac|wma)$/i
const BINARY_MIME_PREFIXES = ['audio/', 'application/pdf', 'application/zip', 'application/epub+zip', 'application/vnd.'] as const
const MAX_TEXT_ATTACHMENT_CHARS = 24000
const VAD_SPEECH_THRESHOLD = 0.020
const VAD_BARGE_IN_THRESHOLD = 0.044
const VAD_SILENCE_THRESHOLD = 0.012
const VAD_SILENCE_HANGOVER_MS = 1000
const VAD_MIN_SPEECH_MS = 260

const readFileAsDataUrl = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(reader.error || new Error('Failed to read image attachment'))
    reader.readAsDataURL(file)
  })

const readFileAsText = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(reader.error || new Error('Failed to read file attachment'))
    reader.readAsText(file)
  })

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function formatCapabilityBadges(name: string, capabilities: string[] = [], isOnline = false): string {
  const lower = name.toLowerCase()
  const tags: string[] = []
  const hasVision =
    capabilities.includes('vision') ||
    /(vision|2-vision|llava|ui-tars|-vl|vl-|moondream|minicpm-v|gemma3|grok-4|grok-2-latest)/.test(lower)
  const hasReasoning =
    /(qwen3|deepseek-r1|-r1|:r1|qwq|reason|grok-3|grok-4|mini)/.test(lower) && !lower.includes('non-reasoning')
  const hasCode = capabilities.includes('code') || /(devstral|code|coder)/.test(lower)

  if (hasVision) tags.push('Vision')
  if (hasReasoning) tags.push('Reasoning')
  if (hasCode) tags.push('Code')

  const scope = isOnline ? 'online' : 'local'
  return tags.length > 0 ? `${scope} · ${tags.join(', ')}` : scope
}

export const ConversationPanel = memo(function ConversationPanel({
  enabled,
  voiceAvailable,
  operatingMode = 'local',
  autonomyMode = 'restricted',
  offlineLocked = false,
  intelligenceMode = 'local',
  localModels = [],
  onlineModels = [],
  tasks = [],
  wsEvents,
  selectedTaskId = null,
  onAutonomyModeChange,
  onModeChange,
  onClearConversation,
  onClearEvents,
  onToggleEvents,
  onNavigate,
  onTranscribe,
  onSend,
  onStop,
  onSelectTask,
  model,
  onModelChange,
  turns,
  streaming,
  speaking = false,
}: Props) {
  const [text, setText] = useState('')
  const [voiceMode, setVoiceMode] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [attachments, setAttachments] = useState<ConversationAttachment[]>([])
  const [taskHint, setTaskHint] = useState<'auto' | 'vision' | 'reasoning' | 'coding'>('auto')
  const [toolScope, setToolScope] = useState<ToolScope>('all')
  const [activeCapability, setActiveCapability] = useState<CapabilityWorkflow['id'] | null>(null)
  const [notificationsOpen, setNotificationsOpen] = useState(false)
  const [toolsOpen, setToolsOpen] = useState(false)
  const [copiedTurnIdx, setCopiedTurnIdx] = useState<number | null>(null)
  const [dragActive, setDragActive] = useState(false)
  const [attachmentError, setAttachmentError] = useState<string | null>(null)
  const panelRef = useRef<HTMLElement>(null)

  // Claude-style inline dictation state
  const [dictationState, setDictationState] = useState<DictationState>('idle')
  const [dictationPreview, setDictationPreview] = useState('')
  const dictationRunRef = useRef(0)
  const dictationBusyRef = useRef(false)
  const lastPreviewSamplesRef = useRef(0)
  // ChatGPT-style continuous voice conversation state
  const [liveMode, setLiveMode] = useState(false)
  const [liveTranscribing, setLiveTranscribing] = useState(false)
  const [micLevel, setMicLevel] = useState(0)
  const [voiceError, setVoiceError] = useState<string | null>(null)

  const fileInputRef = useRef<HTMLInputElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  // Shared audio capture refs
  const streamRef = useRef<MediaStream | null>(null)
  const contextRef = useRef<AudioContext | null>(null)
  const processorRef = useRef<ScriptProcessorNode | null>(null)
  const sourceRef = useRef<MediaStreamAudioSourceNode | null>(null)
  const samplesRef = useRef<Float32Array[]>([])
  const liveModeRef = useRef(false)
  const busyRef = useRef(false)
  const speakingRef = useRef(false)
  const streamingRef = useRef(false)
  const speakingStartedAtRef = useRef<number>(0)
  const echoFloorRef = useRef<number>(0.018)
  const transcribingRef = useRef(false)
  const onStopRef = useRef(onStop)
  const bargeInFramesRef = useRef<Float32Array[]>([])
  const speechStartedAtRef = useRef<number | null>(null)
  const lastVoiceAtRef = useRef<number>(0)
  const vadProcessingRef = useRef(false)

  liveModeRef.current = liveMode
  if (speaking && !speakingRef.current) {
    speakingStartedAtRef.current = performance.now()
    echoFloorRef.current = 0.018
    bargeInFramesRef.current = []
  }
  speakingRef.current = speaking
  streamingRef.current = streaming
  transcribingRef.current = liveTranscribing
  onStopRef.current = onStop
  busyRef.current = streaming || speaking || liveTranscribing

  const releaseAudio = useCallback(() => {
    try {
      processorRef.current?.disconnect()
      sourceRef.current?.disconnect()
    } catch {
      // ignore disconnect errors
    }
    streamRef.current?.getTracks().forEach((track) => track.stop())
    void contextRef.current?.close()
    processorRef.current = null
    sourceRef.current = null
    streamRef.current = null
    contextRef.current = null
    samplesRef.current = []
    speechStartedAtRef.current = null
    lastVoiceAtRef.current = 0
    setMicLevel(0)
  }, [])

  useEffect(() => releaseAudio, [releaseAudio])

  // Auto-resize composer textarea
  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 140)}px`
  }, [text])

  const showLocalOptions = operatingMode === 'local' || operatingMode === 'auto' || offlineLocked
  const showOnlineOptions = !offlineLocked && (operatingMode === 'online' || operatingMode === 'auto') && onlineModels.length > 0

  const effectiveLocalModels = useMemo<LocalModelOption[]>(() => {
    if (localModels.length > 0) return localModels
    return [
      { name: 'qwen3.5-9b:latest', capabilities: ['text_generation', 'streaming'] },
      { name: 'bonsai-2.5-27b', capabilities: ['text_generation', 'streaming', 'code'] },
      { name: 'devstral-small-2:latest', capabilities: ['text_generation', 'code'] },
      { name: 'hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M', capabilities: ['text_generation', 'vision'] },
    ]
  }, [localModels])

  const processFiles = async (fileList: FileList | File[]) => {
    const incoming = Array.from(fileList)
    if (incoming.length === 0) return
    setAttachmentError(null)

    const nextAttachments: ConversationAttachment[] = []
    for (const file of incoming) {
      const isImage = file.type.startsWith('image/') || IMAGE_EXTENSIONS.test(file.name)
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
      try {
        const mimeLower = (file.type || '').toLowerCase()
        const isBinaryDocOrAudio =
          BINARY_DOCUMENT_OR_AUDIO_EXTENSIONS.test(file.name) ||
          BINARY_MIME_PREFIXES.some((prefix) => mimeLower.startsWith(prefix))
        if (isImage) {
          const dataUrl = await readFileAsDataUrl(file)
          const base64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : dataUrl
          nextAttachments.push({
            id,
            name: file.name || `clipboard-image-${Date.now()}.png`,
            mimeType: file.type || 'image/png',
            kind: 'image',
            dataUrl,
            base64,
            size: file.size || base64.length,
          })
        } else if (isBinaryDocOrAudio) {
          const dataUrl = await readFileAsDataUrl(file)
          const base64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : dataUrl
          nextAttachments.push({
            id,
            name: file.name || 'attached-document.bin',
            mimeType: file.type || 'application/octet-stream',
            kind: 'file',
            base64,
            size: file.size || base64.length,
          })
        } else {
          const rawText = await readFileAsText(file)
          nextAttachments.push({
            id,
            name: file.name || 'attached-file.txt',
            mimeType: file.type || 'text/plain',
            kind: 'file',
            textContent: rawText.slice(0, MAX_TEXT_ATTACHMENT_CHARS),
            size: file.size || rawText.length,
          })
        }
      } catch (err) {
        setAttachmentError(err instanceof Error ? err.message : `Could not read ${file.name}`)
      }
    }

    if (nextAttachments.length > 0) {
      setAttachments((prev) => [...prev, ...nextAttachments].slice(0, 6))
    }
  }

  const handlePaste = (e: React.ClipboardEvent) => {
    const items = Array.from(e.clipboardData?.items || [])
    const pastedFiles: File[] = []
    for (const item of items) {
      if (item.kind === 'file') {
        const f = item.getAsFile()
        if (f) {
          const normalized =
            f.name && f.name.trim()
              ? f
              : new File([f], `clipboard-image-${Date.now()}.png`, { type: f.type || 'image/png' })
          pastedFiles.push(normalized)
        }
      }
    }
    if (pastedFiles.length === 0 && e.clipboardData?.files?.length) {
      pastedFiles.push(...Array.from(e.clipboardData.files))
    }
    if (pastedFiles.length > 0) {
      e.preventDefault()
      void processFiles(pastedFiles)
    }
  }

  const removeAttachment = (id: string) => {
    setAttachments((prev) => prev.filter((item) => item.id !== id))
  }

  const send = useCallback(
    async (message: string, fromVoice = false) => {
      const trimmed = message.trim()
      if ((!trimmed && attachments.length === 0) || streaming) return
      const pendingAttachments = attachments
      const currentHint = taskHint
      setText('')
      setAttachments([])
      setAttachmentError(null)
      if (pendingAttachments.some((att) => att.kind === 'image') && currentHint === 'vision') {
        setTaskHint('auto')
      }
      await onSend(trimmed, voiceMode || fromVoice, pendingAttachments, currentHint)
    },
    [attachments, onSend, streaming, taskHint, voiceMode],
  )

  // Start microphone for either Dictation or Live Conversation Mode
  const startCapture = useCallback(
    async (mode: 'dictation' | 'live') => {
      setVoiceError(null)
      releaseAudio()
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        })
        const context = new AudioContext()
        const source = context.createMediaStreamSource(stream)
        const processor = context.createScriptProcessor(4096, 1, 1)
        samplesRef.current = []
        speechStartedAtRef.current = null
        lastVoiceAtRef.current = 0

        processor.onaudioprocess = (event) => {
          const channel = event.inputBuffer.getChannelData(0)
          // Compute RMS for UI waveform & VAD
          let sumSq = 0
          for (let i = 0; i < channel.length; i++) {
            sumSq += channel[i] * channel[i]
          }
          const rms = Math.sqrt(sumSq / channel.length)
          setMicLevel(Math.min(1, rms * 8))

          if (mode === 'dictation') {
            samplesRef.current.push(new Float32Array(channel))
            return
          }

          // Live conversation mode: monitor for user barge-in while Sunday is speaking
          if (!liveModeRef.current || vadProcessingRef.current || transcribingRef.current) {
            return
          }

          if (speakingRef.current || streamingRef.current) {
            const nowBargeCheck = performance.now()
            // Brief 180ms grace window when speaker audio starts to ignore speaker onset transient
            if (speakingRef.current && nowBargeCheck - speakingStartedAtRef.current < 180) {
              return
            }
            const dynamicThreshold = speakingRef.current
              ? Math.max(VAD_BARGE_IN_THRESHOLD, Math.min(0.085, echoFloorRef.current * 1.85))
              : VAD_SPEECH_THRESHOLD
            if (rms >= dynamicThreshold) {
              bargeInFramesRef.current.push(new Float32Array(channel))
              if (bargeInFramesRef.current.length >= 3) {
                onStopRef.current()
                speakingRef.current = false
                streamingRef.current = false
                busyRef.current = false
                samplesRef.current = [...bargeInFramesRef.current]
                bargeInFramesRef.current = []
                speechStartedAtRef.current = nowBargeCheck
                lastVoiceAtRef.current = nowBargeCheck
              }
            } else {
              bargeInFramesRef.current = []
              if (speakingRef.current) {
                echoFloorRef.current = echoFloorRef.current * 0.88 + rms * 0.12
              }
            }
            return
          }

          if (busyRef.current) {
            return
          }

          const now = performance.now()
          if (rms >= VAD_SPEECH_THRESHOLD) {
            if (speechStartedAtRef.current === null) {
              speechStartedAtRef.current = now
            }
            lastVoiceAtRef.current = now
            samplesRef.current.push(new Float32Array(channel))
          } else if (speechStartedAtRef.current !== null) {
            samplesRef.current.push(new Float32Array(channel))
            const speechDuration = lastVoiceAtRef.current - speechStartedAtRef.current
            const silenceDuration = now - lastVoiceAtRef.current

            if (silenceDuration >= VAD_SILENCE_HANGOVER_MS) {
              if (speechDuration >= VAD_MIN_SPEECH_MS && samplesRef.current.length > 0 && contextRef.current) {
                const captured = samplesRef.current
                const sr = contextRef.current.sampleRate
                samplesRef.current = []
                speechStartedAtRef.current = null
                lastVoiceAtRef.current = 0
                vadProcessingRef.current = true
                setLiveTranscribing(true)

                void (async () => {
                  try {
                    const wav = encodeWav(captured, sr)
                    const transcript = (await onTranscribe(wav)).trim()
                    if (transcript && liveModeRef.current) {
                      await onSend(transcript, true, [], taskHint)
                    }
                  } catch (err) {
                    if (liveModeRef.current) {
                      setVoiceError(err instanceof Error ? err.message : 'Transcription failed.')
                    }
                  } finally {
                    setLiveTranscribing(false)
                    vadProcessingRef.current = false
                  }
                })()
              } else {
                // Too short (cough/click); reset buffer
                samplesRef.current = []
                speechStartedAtRef.current = null
                lastVoiceAtRef.current = 0
              }
            }
          }
        }

        source.connect(processor)
        processor.connect(context.destination)
        streamRef.current = stream
        contextRef.current = context
        sourceRef.current = source
        processorRef.current = processor

        if (mode === 'dictation') {
          dictationRunRef.current += 1
          lastPreviewSamplesRef.current = 0
          setDictationPreview('')
          setDictationState('listening')
        }
      } catch {
        setVoiceError('Microphone permission is required for voice input.')
        setDictationState('idle')
        setLiveMode(false)
      }
    },
    [onSend, onTranscribe, releaseAudio, taskHint],
  )

  // Live speech-to-text during dictation
  // Instead of re-transcribing incomplete audio every second (which causes text to jump/morph),
  // we use stable phrase accumulation: only update when the new transcript extends or stabilizes.
  useEffect(() => {
    if (dictationState !== 'listening') return
    const runId = dictationRunRef.current

    const timer = window.setInterval(() => {
      if (
        dictationBusyRef.current ||
        !contextRef.current ||
        samplesRef.current.length === 0 ||
        samplesRef.current.length === lastPreviewSamplesRef.current
      ) {
        return
      }

      // Need at least ~1.5s of audio before running initial preview to avoid half-word hallucinations
      const sr = contextRef.current.sampleRate
      const totalFrames = samplesRef.current.reduce((acc, b) => acc + b.length, 0)
      if (totalFrames < sr * 1.5) {
        return
      }

      const snapshot = [...samplesRef.current]
      lastPreviewSamplesRef.current = snapshot.length
      dictationBusyRef.current = true

      void (async () => {
        try {
          const wav = encodeWav(snapshot, sr)
          const result = (await onTranscribe(wav)).trim()
          if (dictationRunRef.current === runId && result) {
            setDictationPreview((prev) => {
              // If the new result starts with or extends what we had, or is longer, use it
              if (!prev) return result
              // If the new result is a natural continuation or refinement, adopt it
              if (result.startsWith(prev) || result.length >= prev.length) {
                return result
              }
              // If Whistle briefly trimmed trailing words during silence, retain the longer confident preview
              if (prev.startsWith(result) && prev.length - result.length < 8) {
                return prev
              }
              return result
            })
          }
        } catch {
          // Ignore transient preview errors; final pass handles errors
        } finally {
          dictationBusyRef.current = false
        }
      })()
    }, 1800)
    return () => window.clearInterval(timer)
  }, [dictationState, onTranscribe])

  const stopDictationAndInsert = async () => {
    if (!contextRef.current) return
    const runId = ++dictationRunRef.current
    const audio = encodeWav(samplesRef.current, contextRef.current.sampleRate)
    releaseAudio()
    setDictationState('transcribing')
    try {
      const transcript = (await onTranscribe(audio)).trim()
      const finalText = transcript || dictationPreview.trim()
      if (dictationRunRef.current === runId && finalText) {
        setText((prev) => (prev.trim() ? `${prev.trim()} ${finalText}` : finalText))
        textareaRef.current?.focus()
      }
    } catch (err) {
      setVoiceError(err instanceof Error ? err.message : 'Whistle transcription failed.')
    } finally {
      setDictationPreview('')
      setDictationState('idle')
    }
  }

  const cancelDictation = () => {
    dictationRunRef.current += 1
    dictationBusyRef.current = false
    setDictationPreview('')
    releaseAudio()
    setVoiceError(null)
    setDictationState('idle')
  }

  const toggleLiveConversation = async () => {
    if (liveMode) {
      setLiveMode(false)
      setLiveTranscribing(false)
      vadProcessingRef.current = false
      releaseAudio()
      if (streaming || speaking) {
        onStop()
      }
      return
    }
    if (dictationState !== 'idle') {
      cancelDictation()
    }
    if (streaming || speaking) {
      onStop()
    }
    setVoiceMode(true)
    setLiveMode(true)
    await startCapture('live')
  }

  const livePhase: LivePhase = !liveMode
    ? 'off'
    : liveTranscribing
      ? 'transcribing'
      : speaking
        ? 'speaking'
        : streaming
          ? 'thinking'
          : 'listening'

  const liveStatusLabel =
    livePhase === 'listening'
      ? 'Listening… speak naturally'
      : livePhase === 'transcribing'
        ? 'Transcribing locally…'
        : livePhase === 'thinking'
          ? 'Thinking…'
          : livePhase === 'speaking'
            ? 'Speaking…'
            : ''

  const modeTag = operatingMode === 'online' ? 'Online' : operatingMode === 'auto' ? 'Auto' : 'Local'
  const activeTaskList = useMemo(
    () =>
      tasks.filter(
        (t) =>
          !isPriorSessionTask(t) &&
          ['running', 'verifying', 'queued', 'planning', 'waiting_approval'].includes(t.status.toLowerCase()),
      ),
    [tasks],
  )
  const pastLogTasks = useMemo(() => tasks.filter((t) => isPastLogTask(t)), [tasks])
  const sessionEvents = wsEvents ?? []
  const activeTaskSelectValue =
    selectedTaskId && tasks.some((t) => t.id === selectedTaskId) ? selectedTaskId : activeTaskList[0]?.id || ''
  const selectedCapabilityObj = CAPABILITY_WORKFLOWS.find((c) => c.id === activeCapability) || null

  const activateCapability = (cap: CapabilityWorkflow) => {
    if (activeCapability === cap.id) {
      setActiveCapability(null)
      setToolScope('all')
      setTaskHint('auto')
      setText('')
      window.setTimeout(() => textareaRef.current?.focus(), 0)
      return
    }
    setActiveCapability(cap.id)
    setToolScope(cap.id)
    setTaskHint(cap.hint)
    if (cap.requiresFullAutonomy && autonomyMode !== 'full_autonomy' && onAutonomyModeChange) {
      onAutonomyModeChange('full_autonomy')
    }
    if (cap.triggersAttachment && attachments.length === 0) {
      fileInputRef.current?.click()
    }
    setText(cap.draftPrefix)
    window.setTimeout(() => textareaRef.current?.focus(), 0)
  }

  return (
    <section
      ref={panelRef}
      className={cn(
        'rounded-xl border border-border bg-card flex flex-col transition-colors duration-150 ease-sunday',
        dragActive && 'border-white/[0.28] bg-secondary/40',
      )}
      onDragOver={(e) => {
        e.preventDefault()
        if (!dragActive) setDragActive(true)
      }}
      onDragLeave={() => setDragActive(false)}
      onDrop={(e) => {
        e.preventDefault()
        setDragActive(false)
        if (e.dataTransfer?.files?.length) {
          void processFiles(e.dataTransfer.files)
        }
      }}
    >
      {/* Top Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 px-4 py-3 bg-sidebar border-b border-border rounded-t-xl">
        {/* Left Cluster: Sunday menu + Worker badge + Autonomy Pill */}
        <div className="flex items-center gap-2 flex-wrap">
          <DropdownMenu>
            <DropdownMenuTrigger
              render={
                <Button variant="ghost" size="sm" className="px-2.5 text-[14px] font-medium text-foreground">
                  <span>Sunday</span>
                  <ChevronDown size={14} strokeWidth={1.5} className="text-muted-foreground" />
                </Button>
              }
            />
            <DropdownMenuContent align="start" className="w-52">
              {onClearConversation && (
                <DropdownMenuItem
                  onClick={() => {
                    onClearConversation()
                    setActiveCapability(null)
                  }}
                >
                  <RotateCcw size={14} strokeWidth={1.5} className="text-muted-foreground" />
                  <span>New Conversation</span>
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onClick={() => setExpanded((v) => !v)}>
                {expanded ? (
                  <Minimize2 size={14} strokeWidth={1.5} className="text-muted-foreground" />
                ) : (
                  <Maximize2 size={14} strokeWidth={1.5} className="text-muted-foreground" />
                )}
                <span>{expanded ? 'Compact View' : 'Expand View'}</span>
              </DropdownMenuItem>
              {onModeChange && (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuGroup>
                    <DropdownMenuGroupLabel>Operating mode</DropdownMenuGroupLabel>
                    {(['local', 'online', 'auto'] as Mode[]).map((m) => (
                      <DropdownMenuItem
                        key={m}
                        onClick={() => onModeChange(m)}
                        className="justify-between"
                      >
                        <span className="capitalize">{m}</span>
                        {operatingMode === m && (
                          <Check size={14} strokeWidth={1.5} className="text-positive" />
                        )}
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuGroup>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>

          <Badge variant="outline" className="h-7 px-2.5 font-normal text-secondary-foreground">
            {intelligenceMode === 'online' ? 'Online / Worker' : 'Local / Worker'}
          </Badge>

          <button
            type="button"
            data-testid="conversation-autonomy-badge"
            onClick={() => {
              if (enabled && onAutonomyModeChange) {
                onAutonomyModeChange(autonomyMode === 'full_autonomy' ? 'restricted' : 'full_autonomy')
              }
            }}
            disabled={!enabled || !onAutonomyModeChange}
            title={
              onAutonomyModeChange
                ? 'Click to toggle Full Autonomy vs Restricted mode'
                : 'Autonomy governance status'
            }
            className={cn(
              'inline-flex items-center gap-1.5 h-7 px-2.5 rounded-md border text-[12px] font-medium transition-colors duration-150 cursor-pointer disabled:cursor-default',
              autonomyMode === 'full_autonomy'
                ? 'bg-positive/12 text-positive border-positive/30 hover:bg-positive/20'
                : 'bg-secondary text-muted-foreground border-border hover:text-foreground',
            )}
          >
            <span
              className={cn(
                'size-1.5 rounded-full shrink-0',
                autonomyMode === 'full_autonomy' ? 'bg-positive' : 'bg-muted-foreground/50',
              )}
            />
            {autonomyMode === 'full_autonomy' ? (
              <>
                <span>Full Autonomy ({modeTag})</span>
                <span className="sr-only"> Full Autonomy · Tasks Enabled</span>
              </>
            ) : (
              <>
                <span>Restricted ({modeTag})</span>
                <span className="sr-only"> Restricted · Chat Only</span>
              </>
            )}
          </button>
        </div>

        {/* Right Cluster: Model + Active Task + Bell + Settings */}
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <select
            value={model}
            onChange={(e) => onModelChange(e.target.value)}
            disabled={streaming}
            aria-label="Conversation model"
            className="sunday-input h-8 px-3 rounded-lg text-[12px] font-medium cursor-pointer max-w-[190px]"
          >
            <option value="auto">Auto (Gateway Route)</option>
            {showLocalOptions &&
              effectiveLocalModels.map((lm) => (
                <option key={`local-${lm.name}`} value={lm.name}>
                  {lm.name} ({formatCapabilityBadges(lm.name, lm.capabilities, false)})
                </option>
              ))}
            {showOnlineOptions &&
              onlineModels.map((om) => (
                <option key={`online-${om}`} value={om}>
                  {om} ({formatCapabilityBadges(om, [], true)})
                </option>
              ))}
          </select>

          <div className="flex items-center h-8 rounded-lg bg-sidebar border border-border hover:border-white/[0.16] pl-2.5 pr-1.5 transition-colors">
            <Layers size={14} strokeWidth={1.5} className="text-muted-foreground shrink-0 mr-1.5 pointer-events-none" />
            <select
              value={activeTaskSelectValue}
              onChange={(e) => {
                if (e.target.value) {
                  onSelectTask?.(e.target.value)
                }
              }}
              aria-label="Active task selector"
              className="bg-transparent text-[12px] font-medium text-foreground focus:outline-none cursor-pointer max-w-[220px] pr-1 truncate"
            >
              <option value="">
                {activeTaskList.length > 0
                  ? `${activeTaskList.length} Active Task${activeTaskList.length > 1 ? 's' : ''}`
                  : 'No Active Tasks'}
              </option>
              {activeTaskList.length > 0 && (
                <optgroup label="Active Tasks">
                  {activeTaskList.slice(0, 12).map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.user_request.slice(0, 40)} ({t.status})
                    </option>
                  ))}
                </optgroup>
              )}
              {pastLogTasks.length > 0 && (
                <optgroup label="Past Logs">
                  {pastLogTasks.slice(0, 12).map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.user_request.slice(0, 40)} ({t.status})
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </div>

          {wsEvents !== undefined ? (
            <Popover open={notificationsOpen} onOpenChange={setNotificationsOpen}>
              <PopoverTrigger
                render={
                  <Button
                    variant="secondary"
                    size="icon"
                    className="relative"
                    title="Toggle notifications"
                    aria-label="Toggle chat event notifications"
                  >
                    <Bell size={16} strokeWidth={1.5} />
                    {(activeTaskList.length > 0 || sessionEvents.length > 0) && (
                      <span className="absolute top-1.5 right-1.5 size-1.5 rounded-full bg-accent" />
                    )}
                  </Button>
                }
              />
              <PopoverContent
                align="end"
                role="dialog"
                aria-label="Notifications"
                className="w-80 p-3"
              >
                <div className="flex items-center justify-between gap-2 pb-2 mb-2 border-b border-border">
                  <span className="text-[12.5px] font-medium text-foreground tabular-nums">
                    Notifications ({activeTaskList.length + sessionEvents.length})
                  </span>
                  <div className="flex items-center gap-1.5">
                    {onClearEvents && sessionEvents.length > 0 && (
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-6 px-2 text-[11.5px]"
                        onClick={() => onClearEvents()}
                      >
                        Clear
                      </Button>
                    )}
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={() => setNotificationsOpen(false)}
                      aria-label="Close notifications"
                    >
                      <X size={14} strokeWidth={1.5} />
                    </Button>
                  </div>
                </div>
                <div className="max-h-64 overflow-y-auto flex flex-col gap-1.5">
                  {activeTaskList.slice(0, 6).map((t) => (
                    <button
                      key={`notif-task-${t.id}`}
                      type="button"
                      onClick={() => {
                        onSelectTask?.(t.id)
                        setNotificationsOpen(false)
                      }}
                      className="w-full text-left p-2 rounded-lg border border-accent/25 bg-accent/[0.06] hover:bg-accent/[0.12] transition-colors cursor-pointer"
                    >
                      <div className="flex items-center justify-between gap-2 text-[11.5px] font-mono">
                        <span className="text-accent">{t.status}</span>
                        <span className="text-muted-foreground tabular-nums">
                          {parseUtcDate(t.created_at).toLocaleTimeString([], {
                            hour: '2-digit',
                            minute: '2-digit',
                          })}
                        </span>
                      </div>
                      <div className="text-[12px] text-foreground truncate mt-0.5">
                        {t.user_request}
                      </div>
                    </button>
                  ))}
                  {sessionEvents.slice(0, 12).map((ev) => (
                    <div
                      key={ev.id}
                      className="p-2 rounded-lg border border-border bg-sidebar text-[11.5px] font-mono"
                    >
                      <div className="flex justify-between text-accent">
                        <span>{ev.type}</span>
                        <span className="text-muted-foreground tabular-nums">
                          {parseUtcDate(ev.timestamp).toLocaleTimeString()}
                        </span>
                      </div>
                      {ev.task_id && (
                        <div className="text-muted-foreground truncate mt-0.5">
                          task: {ev.task_id}
                        </div>
                      )}
                    </div>
                  ))}
                  {activeTaskList.length === 0 && sessionEvents.length === 0 && (
                    <p className="text-[12px] text-muted-foreground py-3 text-center">
                      No notifications in this session yet.
                    </p>
                  )}
                </div>
              </PopoverContent>
            </Popover>
          ) : (
            <Button
              variant="secondary"
              size="icon"
              onClick={() => {
                if (onToggleEvents) onToggleEvents()
                else setVoiceMode((v) => !v)
              }}
              title="Toggle notifications"
              aria-label="Toggle chat event notifications"
            >
              <Bell size={16} strokeWidth={1.5} />
            </Button>
          )}

          <DropdownMenu>
            <DropdownMenuTrigger
              render={
                <Button
                  variant={voiceMode ? 'accent' : 'secondary'}
                  size="icon"
                  title="Chat and voice preferences"
                  aria-label="Chat and voice preferences"
                >
                  <Settings size={16} strokeWidth={1.5} />
                </Button>
              }
            />
            <DropdownMenuContent align="end" className="w-60">
              <DropdownMenuItem
                onClick={() => setVoiceMode((value) => !value)}
                className="justify-between"
              >
                <span className="inline-flex items-center gap-2">
                  {voiceMode ? (
                    <Volume2 size={14} strokeWidth={1.5} className="text-online" />
                  ) : (
                    <VolumeX size={14} strokeWidth={1.5} className="text-muted-foreground" />
                  )}
                  <span>Voice {voiceMode ? 'on' : 'off'}</span>
                </span>
                <span className={cn('text-[11.5px] font-mono', voiceMode ? 'text-online' : 'text-muted-foreground')}>
                  {voiceMode ? 'Spoken' : 'Muted'}
                </span>
              </DropdownMenuItem>
              <DropdownMenuItem onClick={() => setExpanded((v) => !v)}>
                {expanded ? (
                  <Minimize2 size={14} strokeWidth={1.5} className="text-muted-foreground" />
                ) : (
                  <Maximize2 size={14} strokeWidth={1.5} className="text-muted-foreground" />
                )}
                <span>{expanded ? 'Compact height' : 'Expand height'}</span>
              </DropdownMenuItem>
              {onNavigate && (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    onClick={() => onNavigate('models')}
                    className="justify-between"
                  >
                    <span>Models &amp; Routing Settings</span>
                    <ArrowUpRight size={14} strokeWidth={1.5} className="text-muted-foreground" />
                  </DropdownMenuItem>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {/* Chat Thread */}
      <MessageScrollerProvider>
        <div
          className={cn(
            'relative flex flex-col transition-[max-height] duration-200 ease-out',
            expanded ? 'min-h-[480px] max-h-[72vh]' : 'min-h-[320px] max-h-[540px]',
          )}
          aria-live="polite"
        >
          <MessageScroller className="flex-1 min-h-0">
            <MessageScrollerViewport className="px-5 pt-4 pb-2">
              <MessageScrollerContent watchKey={turns} className="flex flex-col gap-4">
                {turns.length === 0 && !liveMode && (
                  <div className="py-8 sm:py-10 px-4 flex flex-col items-center justify-center text-center">
                    <h2 className="text-[22px] sm:text-[24px] text-foreground font-medium tracking-[-0.02em]">
                      How can I help you today?
                    </h2>
                    <p className="text-[13px] text-muted-foreground mt-2 max-w-lg leading-relaxed">
                      Talk naturally about anything, or ask me to code, research, analyze files, or run tasks on your PC.
                    </p>
                    <div className="flex flex-wrap items-center justify-center gap-2 mt-6">
                      {CAPABILITY_WORKFLOWS.map((cap) => {
                        const isSelected = activeCapability === cap.id
                        const IconComp =
                          cap.id === 'coding'
                            ? Code2
                            : cap.id === 'research'
                              ? Search
                              : cap.id === 'document'
                                ? FileText
                                : cap.id === 'automation'
                                  ? LayoutGrid
                                  : Monitor
                        return (
                          <button
                            key={cap.id}
                            type="button"
                            disabled={!enabled || streaming}
                            onClick={() => activateCapability(cap)}
                            aria-pressed={isSelected}
                            className={cn(
                              'sunday-press inline-flex items-center gap-2.5 pl-2.5 pr-3.5 py-2 rounded-xl border text-[12.5px] font-medium transition-colors disabled:opacity-40 cursor-pointer',
                              isSelected
                                ? 'border-accent/45 bg-accent/12 text-foreground'
                                : 'border-border bg-secondary hover:bg-[#2a2a2d] text-secondary-foreground',
                            )}
                          >
                            <span
                              className={cn(
                                'size-6 rounded-lg flex items-center justify-center border',
                                isSelected
                                  ? 'border-accent/40 bg-accent/15 text-accent'
                                  : 'border-border bg-background text-muted-foreground',
                              )}
                            >
                              <IconComp size={13} strokeWidth={1.5} />
                            </span>
                            <span>{cap.label}</span>
                          </button>
                        )
                      })}
                    </div>

                    {selectedCapabilityObj && (
                      <div className="flex flex-wrap items-center justify-center gap-1.5 mt-4 animate-fade-in">
                        {selectedCapabilityObj.prompts.map((promptText) => (
                          <button
                            key={promptText}
                            type="button"
                            disabled={!enabled || streaming}
                            onClick={() => {
                              setText(promptText)
                              textareaRef.current?.focus()
                            }}
                            className="px-3 py-1 rounded-full border border-border bg-secondary hover:bg-[#2a2a2d] text-[12px] text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                          >
                            {promptText}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {turns.map((turn, index) => (
                  <MessageScrollerItem key={`${turn.role}-${index}`}>
                    {turn.role === 'user' ? (
                      <Message variant="user">
                        <Bubble variant="user">
                          <BubbleContent>
                            {turn.attachments && turn.attachments.length > 0 && (
                              <AttachmentGroup className="mb-2">
                                {turn.attachments.map((att) => (
                                  <Attachment key={att.id}>
                                    {att.kind === 'image' && att.dataUrl ? (
                                      <AttachmentMedia>
                                        <img src={att.dataUrl} alt={att.name} className="size-full object-cover" />
                                      </AttachmentMedia>
                                    ) : (
                                      <FileText size={12} strokeWidth={1.5} className="text-muted-foreground shrink-0" />
                                    )}
                                    <AttachmentContent>
                                      <AttachmentTitle>{att.name}</AttachmentTitle>
                                    </AttachmentContent>
                                  </Attachment>
                                ))}
                              </AttachmentGroup>
                            )}
                            <div className="whitespace-pre-wrap">{turn.content}</div>
                          </BubbleContent>
                        </Bubble>
                      </Message>
                    ) : (
                      <Message variant="assistant">
                        <MessageHeader className="flex-wrap">
                          <span className="text-[12px] font-medium text-foreground shrink-0">Sunday</span>
                          {turn.routedModel && (
                            <Badge
                              variant="outline"
                              data-testid="conversation-routed-badge"
                              title={turn.routeReason || ''}
                              className="font-mono text-[11px] whitespace-nowrap"
                            >
                              {turn.routedProvider ? `${turn.routedProvider} / ` : ''}
                              {turn.routedModel}
                            </Badge>
                          )}
                        </MessageHeader>
                        {turn.execution && (
                          <div data-testid="conversation-live-activity" hidden className="hidden" aria-hidden="true" />
                        )}
                        <MessageContent>
                          {turn.content ? (
                            <MarkdownContent content={turn.content} />
                          ) : (
                            !turn.execution &&
                            streaming &&
                            index === turns.length - 1 && (
                              <div className="text-[13px] leading-relaxed text-muted-foreground">
                                {turn.statusText || 'Thinking…'}
                              </div>
                            )
                          )}
                        </MessageContent>
                        {turn.content && !(streaming && index === turns.length - 1) && (
                          <MessageFooter>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-6 px-1.5 -ml-1.5 text-[11.5px] text-muted-foreground"
                              onClick={() => {
                                void navigator.clipboard?.writeText(turn.content)
                                setCopiedTurnIdx(index)
                                window.setTimeout(() => {
                                  setCopiedTurnIdx((curr) => (curr === index ? null : curr))
                                }, 1500)
                              }}
                              aria-label="Copy response"
                            >
                              {copiedTurnIdx === index ? (
                                <>
                                  <Check size={12} strokeWidth={1.5} className="text-positive" />
                                  <span>Copied</span>
                                </>
                              ) : (
                                <>
                                  <Copy size={12} strokeWidth={1.5} />
                                  <span>Copy</span>
                                </>
                              )}
                            </Button>
                          </MessageFooter>
                        )}
                      </Message>
                    )}
                  </MessageScrollerItem>
                ))}
              </MessageScrollerContent>
            </MessageScrollerViewport>
            <MessageScrollerButton />
          </MessageScroller>
        </div>
      </MessageScrollerProvider>

      {/* Live Voice Conversation Ambient Bar */}
      {liveMode && (
        <div
          data-testid="live-voice-panel"
          className="mx-4 mb-3 rounded-xl border border-accent/25 bg-card px-4 py-3 flex items-center justify-between gap-4"
        >
          <div className="flex items-center gap-3.5">
            <div className="relative flex items-center justify-center size-10">
              <span
                className={cn(
                  'size-8 rounded-full border transition-transform duration-150 ease-sunday',
                  livePhase === 'speaking'
                    ? 'bg-online/20 border-online/45'
                    : livePhase === 'thinking' || livePhase === 'transcribing'
                      ? 'bg-accent/20 border-accent/45'
                      : 'bg-positive/20 border-positive/45',
                )}
                style={{
                  transform: `scale(${0.92 + micLevel * 0.2})`,
                }}
              />
            </div>
            <div>
              <div className="text-[13px] font-medium text-foreground">{liveStatusLabel}</div>
              <div className="text-[12px] text-muted-foreground">
                Hands-free conversation active — pauses automatically while Sunday speaks
              </div>
            </div>
          </div>

          <Button
            variant="destructive"
            size="sm"
            onClick={() => void toggleLiveConversation()}
            title="Exit Live Voice conversation"
            className="shrink-0"
          >
            <X size={14} strokeWidth={1.5} /> End Voice
          </Button>
        </div>
      )}

      {/* Attachments Tray */}
      {attachments.length > 0 && (
        <AttachmentGroup data-testid="conversation-attachments-tray" className="px-4 mb-2.5">
          {attachments.map((att) => (
            <Attachment key={att.id}>
              {att.kind === 'image' && att.dataUrl ? (
                <AttachmentMedia>
                  <img src={att.dataUrl} alt={att.name} className="size-full object-cover" />
                </AttachmentMedia>
              ) : (
                <FileText size={14} strokeWidth={1.5} className="text-muted-foreground shrink-0" />
              )}
              <AttachmentContent>
                <AttachmentTitle>{att.name}</AttachmentTitle>
                <AttachmentDescription>
                  {att.kind === 'image' ? 'Image' : formatFileSize(att.size)}
                </AttachmentDescription>
              </AttachmentContent>
              <AttachmentActions>
                <AttachmentAction
                  onClick={() => removeAttachment(att.id)}
                  aria-label={`Remove ${att.name}`}
                >
                  <X size={12} strokeWidth={1.5} />
                </AttachmentAction>
              </AttachmentActions>
            </Attachment>
          ))}
        </AttachmentGroup>
      )}

      {(attachmentError || voiceError) && (
        <Alert variant="destructive" className="mx-4 mb-2.5 text-[12px]">
          {attachmentError || voiceError}
        </Alert>
      )}

      {/* Machined Graphite Composer */}
      <div className="mx-4 mb-4 rounded-xl border border-border bg-sidebar px-4 pt-3 pb-2.5 transition-colors focus-within:border-white/[0.24]">
        <input
          ref={fileInputRef}
          type="file"
          multiple
          data-testid="conversation-file-input"
          accept="image/*,audio/*,.pdf,.docx,.xlsx,.xls,.pptx,.ppt,.epub,.zip,.txt,.md,.markdown,.json,.csv,.py,.ts,.tsx,.js,.jsx,.rs,.go,.yaml,.yml,.toml,.log,.html,.htm,.css,.sql,.xml,.sh"
          onChange={(e) => {
            if (e.target.files?.length) {
              void processFiles(e.target.files)
            }
            e.target.value = ''
          }}
          className="hidden"
        />

        {dictationState !== 'idle' ? (
          <div className="flex flex-col gap-3">
            <div className="text-[13.5px] min-h-[28px] px-0.5 leading-relaxed">
              {dictationPreview ? (
                <span className="text-foreground">
                  {dictationPreview}
                  {dictationState === 'listening' && (
                    <span className="inline-block w-1.5 h-3.5 ml-1 align-middle bg-foreground/75 rounded-sm" />
                  )}
                </span>
              ) : (
                <span className="text-muted-foreground">
                  {dictationState === 'transcribing' ? 'Finalizing transcription…' : 'Listening…'}
                </span>
              )}
            </div>
            <div className="flex items-center justify-end gap-2 pt-1">
              <div className="flex items-center gap-[3px] px-2 h-6" aria-hidden="true">
                {[0.35, 0.7, 1.0, 0.8, 0.5, 0.9, 0.6, 0.4, 0.75, 0.45].map((weight, idx) => {
                  const height =
                    dictationState === 'transcribing'
                      ? 4
                      : Math.max(3, Math.round(3 + micLevel * weight * 16))
                  return (
                    <span
                      key={idx}
                      className="w-[2.5px] rounded-full bg-foreground/75 transition-[height] duration-75"
                      style={{ height: `${height}px` }}
                    />
                  )
                })}
              </div>
              <Button
                variant="secondary"
                size="icon-sm"
                onClick={cancelDictation}
                title="Cancel dictation"
                aria-label="Cancel dictation"
              >
                <X size={15} strokeWidth={1.5} />
              </Button>
              <Button
                variant="default"
                size="icon-sm"
                onClick={() => void stopDictationAndInsert()}
                disabled={dictationState === 'transcribing'}
                title="Finish dictation and insert text"
                aria-label="Finish dictation"
              >
                <Check size={15} strokeWidth={1.5} />
              </Button>
            </div>
          </div>
        ) : (
          <>
            <textarea
              ref={textareaRef}
              rows={1}
              value={text}
              onChange={(event) => setText(event.target.value)}
              onPaste={handlePaste}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault()
                  void send(text)
                }
              }}
              disabled={!enabled || streaming}
              placeholder="Ask Sunday anything..."
              aria-label="Ask Sunday anything"
              className="w-full resize-none bg-transparent text-[13.5px] text-foreground placeholder:text-muted-foreground focus:outline-none leading-relaxed max-h-[140px]"
            />

            <div className="flex items-center justify-between gap-2 mt-3">
              <div className="flex items-center gap-1.5 relative">
                {/* + Action Menu */}
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={
                      <Button
                        variant="secondary"
                        size="icon-sm"
                        disabled={!enabled || streaming}
                        title="Quick actions"
                        aria-label="More actions"
                      >
                        <Plus size={15} strokeWidth={1.5} />
                      </Button>
                    }
                  />
                  <DropdownMenuContent align="start" side="top" className="w-48">
                    <DropdownMenuItem onClick={() => fileInputRef.current?.click()}>
                      <Paperclip size={13} strokeWidth={1.5} className="text-muted-foreground" />
                      <span>Attach image or file</span>
                    </DropdownMenuItem>
                    {onClearConversation && (
                      <DropdownMenuItem
                        onClick={() => {
                          onClearConversation()
                          setActiveCapability(null)
                        }}
                      >
                        <RotateCcw size={13} strokeWidth={1.5} className="text-muted-foreground" />
                        <span>New conversation</span>
                      </DropdownMenuItem>
                    )}
                  </DropdownMenuContent>
                </DropdownMenu>

                {/* Tools Popover */}
                <Popover open={toolsOpen} onOpenChange={setToolsOpen}>
                  <PopoverTrigger
                    render={
                      <Button
                        variant={toolsOpen || toolScope !== 'all' || taskHint !== 'auto' ? 'default' : 'secondary'}
                        size="sm"
                        disabled={!enabled || streaming}
                        className="h-8 px-2.5"
                      >
                        <Layers size={13} strokeWidth={1.5} />
                        <span>
                          {toolScope === 'all'
                            ? 'Tools'
                            : toolScope === 'coding'
                              ? 'Tools · Coding'
                              : toolScope === 'research'
                                ? 'Tools · Research'
                                : toolScope === 'document'
                                  ? 'Tools · Docs'
                                  : toolScope === 'automation'
                                    ? 'Tools · Auto'
                                    : 'Tools · PC'}
                        </span>
                        <ChevronDown size={12} strokeWidth={1.5} />
                      </Button>
                    }
                  />
                  <PopoverContent align="start" side="top" className="w-64 p-3 flex flex-col gap-2.5">
                    <div>
                      <div className="text-[11.5px] font-medium text-muted-foreground mb-1.5">
                        Capability focus
                      </div>
                      <div className="grid grid-cols-2 gap-1.5">
                        {([
                          { id: 'all' as ToolScope, label: 'All Tools', hint: 'auto' as const },
                          { id: 'coding' as ToolScope, label: 'Coding', hint: 'coding' as const },
                          { id: 'research' as ToolScope, label: 'Research', hint: 'reasoning' as const },
                          { id: 'document' as ToolScope, label: 'Documents', hint: 'auto' as const },
                          { id: 'automation' as ToolScope, label: 'Automation', hint: 'auto' as const },
                          { id: 'computer' as ToolScope, label: 'Computer', hint: 'auto' as const },
                        ]).map((item) => (
                          <button
                            key={item.id}
                            type="button"
                            onClick={() => {
                              setToolScope(item.id)
                              setTaskHint(item.hint)
                              if (item.id === 'all') {
                                setActiveCapability(null)
                                setText('')
                              } else {
                                const matchedCap = CAPABILITY_WORKFLOWS.find((c) => c.id === item.id)
                                setActiveCapability(item.id)
                                if (matchedCap) {
                                  setText(matchedCap.draftPrefix)
                                }
                                if ((item.id === 'computer' || item.id === 'automation') && autonomyMode !== 'full_autonomy') {
                                  onAutonomyModeChange?.('full_autonomy')
                                }
                              }
                            }}
                            className={cn(
                              'px-2.5 py-1.5 rounded-lg text-[12px] text-left transition-colors cursor-pointer',
                              toolScope === item.id
                                ? 'bg-primary text-primary-foreground font-medium'
                                : 'bg-secondary text-secondary-foreground hover:bg-[#2a2a2d]',
                            )}
                          >
                            {item.label}
                          </button>
                        ))}
                      </div>
                    </div>

                    <div className="pt-2 border-t border-border">
                      <label
                        htmlFor="conversation-routing-intent"
                        className="block text-[11.5px] font-medium text-muted-foreground mb-1"
                      >
                        Routing intent
                      </label>
                      <select
                        id="conversation-routing-intent"
                        value={taskHint}
                        onChange={(e) => setTaskHint(e.target.value as 'auto' | 'vision' | 'reasoning' | 'coding')}
                        disabled={streaming}
                        aria-label="Conversation routing intent"
                        className="w-full h-8 px-2.5 rounded-lg text-[12px] text-foreground bg-background border border-border focus:outline-none"
                      >
                        <option value="auto">Auto intent</option>
                        <option value="vision">Vision / Image</option>
                        <option value="reasoning">Reasoning</option>
                        <option value="coding">Coding</option>
                      </select>
                    </div>

                    <div className="pt-2 border-t border-border flex items-center justify-between">
                      <span className="text-[12px] text-secondary-foreground">Spoken replies</span>
                      <button
                        type="button"
                        onClick={() => setVoiceMode((v) => !v)}
                        aria-pressed={voiceMode}
                        className={cn(
                          'px-2.5 py-1 rounded-md text-[11.5px] font-medium border transition-colors cursor-pointer',
                          voiceMode
                            ? 'bg-accent/15 text-accent border-accent/30'
                            : 'bg-secondary text-muted-foreground border-border',
                        )}
                      >
                        Voice {voiceMode ? 'on' : 'off'}
                      </button>
                    </div>
                  </PopoverContent>
                </Popover>

                {/* Paperclip File/Image Attach Button */}
                <Button
                  variant="secondary"
                  size="icon-sm"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={!enabled || streaming}
                  title="Attach image or file (or paste Ctrl+V)"
                  aria-label="Attach image or file"
                >
                  <Paperclip size={15} strokeWidth={1.5} />
                </Button>

                {/* Voice Dictation & Live Voice Controls */}
                {voiceAvailable && (
                  <>
                    <Button
                      variant="secondary"
                      size="icon-sm"
                      disabled={!enabled || streaming || liveMode}
                      onClick={() => void startCapture('dictation')}
                      aria-label="Start microphone recording"
                      title="Dictate into prompt (Whistle)"
                    >
                      <Mic size={15} strokeWidth={1.5} />
                    </Button>
                    <Button
                      variant={liveMode ? 'accent' : 'secondary'}
                      size="sm"
                      disabled={!enabled}
                      onClick={() => void toggleLiveConversation()}
                      aria-pressed={liveMode}
                      aria-label={liveMode ? 'End live voice conversation' : 'Start live voice conversation'}
                      title={liveMode ? 'End live voice conversation' : 'Live Voice Conversation (Hands-Free)'}
                      className="h-8 px-2.5"
                    >
                      <AudioLines size={14} strokeWidth={1.5} />
                      <span className="hidden sm:inline">{liveMode ? 'Live' : 'Voice'}</span>
                    </Button>
                  </>
                )}
              </div>

              <div className="flex items-center gap-1.5">
                {streaming ? (
                  <Button
                    variant="default"
                    size="icon-sm"
                    onClick={onStop}
                    title="Stop response and speech"
                    aria-label="Stop response and speech"
                  >
                    <Square size={12} fill="currentColor" />
                  </Button>
                ) : (
                  <Button
                    variant="default"
                    size="icon-sm"
                    onClick={() => void send(text)}
                    disabled={!enabled || (!text.trim() && attachments.length === 0)}
                    aria-label="Send"
                    title="Send message"
                  >
                    <Send size={14} strokeWidth={1.5} />
                  </Button>
                )}
              </div>
            </div>
          </>
        )}
      </div>
    </section>
  )
})
