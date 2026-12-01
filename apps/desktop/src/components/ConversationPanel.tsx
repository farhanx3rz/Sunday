import {
  Activity,
  AlertCircle,
  ArrowUpRight,
  AudioLines,
  Bell,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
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
  XCircle,
} from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { isPastLogTask, isPriorSessionTask, parseUtcDate, type AutonomyMode, type Mode, type NavSection, type Task, type WsEventEntry } from '../types'
import { MarkdownContent } from './MarkdownContent'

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

function encodeWav(buffers: Float32Array[], sampleRate: number): Blob {
  const frames = buffers.reduce((total, item) => total + item.length, 0)
  const bytes = new ArrayBuffer(44 + frames * 2)
  const view = new DataView(bytes)
  const write = (offset: number, value: string) =>
    [...value].forEach((char, index) => view.setUint8(offset + index, char.charCodeAt(0)))
  write(0, 'RIFF')
  view.setUint32(4, 36 + frames * 2, true)
  write(8, 'WAVE')
  write(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  write(36, 'data')
  view.setUint32(40, frames * 2, true)
  let cursor = 44
  for (const buffer of buffers) {
    for (const sample of buffer) {
      view.setInt16(cursor, Math.max(-1, Math.min(1, sample)) * 0x7fff, true)
      cursor += 2
    }
  }
  return new Blob([bytes], { type: 'audio/wav' })
}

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

function stageBadgeClass(stage: string): string {
  const s = stage.toUpperCase()
  if (s === 'COMPLETED' || s === 'APPROVED') {
    return 'bg-emerald-500/15 text-emerald-300 border-emerald-400/30'
  }
  if (s === 'FAILED' || s === 'ERROR' || s === 'REJECTED') {
    return 'bg-rose-500/15 text-rose-300 border-rose-400/30'
  }
  if (s === 'WAITING_APPROVAL' || s === 'REPLAN') {
    return 'bg-amber-500/15 text-amber-200 border-amber-400/30'
  }
  if (s === 'STARTED' || s === 'ACT' || s === 'CHECK_POLICY') {
    return 'bg-sky-500/15 text-sky-300 border-sky-400/30'
  }
  if (s === 'UNDERSTAND' || s === 'RECALL' || s === 'PLAN' || s === 'OBSERVE' || s === 'EVALUATE' || s === 'SYNTHESIZE') {
    return 'bg-white/[0.04] text-white/75 border-white/[0.12]'
  }
  return 'bg-white/[0.05] text-white/70 border-white/[0.1]'
}

function isExecutionActive(status: string): boolean {
  return ['created', 'planning', 'queued', 'running', 'verifying', 'waiting_approval'].includes(status.toLowerCase())
}

function LiveExecutionCard({
  execution,
  onSelectTask,
}: {
  execution: LiveTaskExecution
  onSelectTask?: (taskId: string) => void
}) {
  const active = isExecutionActive(execution.status)
  const [userExpanded, setUserExpanded] = useState<boolean | null>(null)
  const expanded = userExpanded !== null ? userExpanded : active
  const latestStep = execution.steps[execution.steps.length - 1]
  const statusLow = execution.status.toLowerCase()

  const headline = active
    ? latestStep?.summary || 'Executing command via Orchestrator…'
    : statusLow === 'completed'
      ? `Completed in ${execution.elapsedSeconds != null ? `${execution.elapsedSeconds.toFixed(1)}s` : 'done'}`
      : statusLow === 'waiting_approval'
        ? 'Waiting for explicit approval in Approvals tray'
        : `Execution ${execution.status}`

  return (
    <div
      data-testid="conversation-live-activity"
      hidden
      className="hidden"
      aria-hidden="true"
    >
      <div className="flex items-center justify-between gap-2 px-3.5 py-2.5 bg-[#13131b]">
        <button
          type="button"
          onClick={() => setUserExpanded((prev) => (prev === null ? !active : !prev))}
          className="flex items-center gap-2 min-w-0 text-left flex-1"
          aria-expanded={expanded}
        >
          {expanded ? (
            <ChevronDown size={13} className="text-white/50 shrink-0" />
          ) : (
            <ChevronRight size={13} className="text-white/50 shrink-0" />
          )}
          {active ? (
            <span className="inline-flex rounded-full size-2.5 bg-[#f5a623] shrink-0" />
          ) : statusLow === 'completed' ? (
            <CheckCircle2 size={15} strokeWidth={1.5} className="text-[#4cc38a] shrink-0" />
          ) : statusLow === 'waiting_approval' ? (
            <AlertCircle size={15} strokeWidth={1.5} className="text-[#f5a623] shrink-0" />
          ) : (
            <XCircle size={15} strokeWidth={1.5} className="text-[#e5484d] shrink-0" />
          )}
          <span className="text-[13px] font-medium text-foreground truncate">{headline}</span>
        </button>

        <div className="flex items-center gap-2 shrink-0 text-[11.5px] font-mono text-muted-foreground tabular-nums">
          {execution.operatingMode && (
            <span className="px-2 py-0.5 rounded-md border border-border bg-secondary text-foreground capitalize">
              {execution.operatingMode}
            </span>
          )}
          {execution.elapsedSeconds != null && <span>{execution.elapsedSeconds.toFixed(1)}s</span>}
          {execution.steps.length > 0 && <span>{execution.steps.length} steps</span>}
          {onSelectTask && execution.taskId && (
            <button
              type="button"
              onClick={() => onSelectTask(execution.taskId)}
              title="Inspect in Current Task & Command panel"
              className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md border border-border bg-secondary hover:bg-[#2a2a2d] text-foreground transition-colors font-sans font-medium"
            >
              <span>Inspect</span>
              <ArrowUpRight size={12} strokeWidth={1.5} />
            </button>
          )}
        </div>
      </div>

      {expanded && (
        <div className="px-3.5 py-1 border-t border-border divide-y divide-border max-h-60 overflow-y-auto">
          {execution.steps.length === 0 ? (
            <div className="flex items-center gap-2 text-[12px] text-muted-foreground py-2">
              <Activity size={14} strokeWidth={1.5} className="text-[#f5a623] shrink-0" />
              <span>Dispatching command to Sunday Orchestrator…</span>
            </div>
          ) : (
            execution.steps.map((step) => (
              <div
                key={step.id}
                className="text-[12px] leading-snug py-2"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    <span
                      className={`text-[11px] font-mono font-medium px-2 py-0.5 rounded-md border shrink-0 ${stageBadgeClass(step.stage)}`}
                    >
                      {step.stage}
                    </span>
                    {step.toolId && (
                      <span className="text-[10.5px] font-mono px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-200/90 border border-amber-400/20 shrink-0">
                        {step.toolId}
                      </span>
                    )}
                    <span className="text-white/85 break-words">{step.summary}</span>
                  </div>
                  <div className="flex items-center gap-2 shrink-0 tabular-nums">
                    {step.verificationOutcome && (
                      <span
                        className={`text-[10px] font-mono px-1.5 py-0.5 rounded ${
                          step.verificationOutcome === 'SUCCESS'
                            ? 'bg-emerald-500/15 text-emerald-300'
                            : 'bg-rose-500/15 text-rose-300'
                        }`}
                      >
                        {step.verificationOutcome}
                      </span>
                    )}
                    <span className="text-[11px] font-mono text-white/40">
                      {parseUtcDate(step.timestamp).toLocaleTimeString([], {
                        hour: '2-digit',
                        minute: '2-digit',
                        second: '2-digit',
                      })}
                    </span>
                  </div>
                </div>
                {step.resultSummary && (
                  <div className="mt-1 pl-1 text-[11px] font-mono text-white/55 break-all">
                    {step.resultSummary}
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  )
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
  const [sundayMenuOpen, setSundayMenuOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [notificationsOpen, setNotificationsOpen] = useState(false)
  const [plusMenuOpen, setPlusMenuOpen] = useState(false)
  const [toolsMenuOpen, setToolsMenuOpen] = useState(false)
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
  const threadRef = useRef<HTMLDivElement>(null)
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

  // Close anchored dropdown menus and notification popover on Escape or outside click
  useEffect(() => {
    if (!sundayMenuOpen && !settingsOpen && !notificationsOpen && !plusMenuOpen && !toolsMenuOpen) {
      return
    }
    const handlePointerDown = (e: PointerEvent) => {
      if (panelRef.current && !panelRef.current.contains(e.target as Node)) {
        setSundayMenuOpen(false)
        setSettingsOpen(false)
        setNotificationsOpen(false)
        setPlusMenuOpen(false)
        setToolsMenuOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSundayMenuOpen(false)
        setSettingsOpen(false)
        setNotificationsOpen(false)
        setPlusMenuOpen(false)
        setToolsMenuOpen(false)
      }
    }
    document.addEventListener('pointerdown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [sundayMenuOpen, settingsOpen, notificationsOpen, plusMenuOpen, toolsMenuOpen])

  // Auto-scroll to bottom on new turns or streaming tokens
  useEffect(() => {
    const el = threadRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [turns, streaming])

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
    let stablePrefix = ''
    let lastCommittedSampleIndex = 0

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
      className={`obsidian-card rounded-2xl overflow-visible mb-5 xl:mb-0 transition flex flex-col ${
        dragActive ? 'ring-1 ring-white/30 bg-white/[0.03]' : ''
      }`}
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
      <div className="relative flex flex-wrap items-center justify-between gap-2.5 px-4 py-3 bg-black/35 border-b border-white/[0.08] rounded-t-2xl">
        {/* Left Cluster: Sunday menu + Local/Worker + Autonomy Pill */}
        <div className="flex items-center gap-2 flex-wrap">
          <div className="relative">
            <button
              type="button"
              onClick={() => {
                setSundayMenuOpen((v) => !v)
                setSettingsOpen(false)
                setNotificationsOpen(false)
              }}
              aria-expanded={sundayMenuOpen}
              className="inline-flex items-center gap-1.5 px-2 py-1 rounded-lg text-[15px] font-semibold tracking-[-0.015em] text-white hover:bg-white/[0.05] active:scale-[0.98] transition cursor-pointer"
            >
              <span>Sunday</span>
              <ChevronDown size={14} className="text-white/55" />
            </button>

            {sundayMenuOpen && (
              <div className="absolute left-0 mt-1.5 w-52 rounded-xl border border-white/[0.1] bg-[#13131a] p-1.5 shadow-2xl z-30">
                {onClearConversation && (
                  <button
                    type="button"
                    onClick={() => {
                      onClearConversation()
                      setActiveCapability(null)
                      setSundayMenuOpen(false)
                    }}
                    className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] text-white/85 hover:bg-white/[0.06] text-left"
                  >
                    <RotateCcw size={13} className="text-white/55" />
                    New Conversation
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setExpanded((v) => !v)
                    setSundayMenuOpen(false)
                  }}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] text-white/85 hover:bg-white/[0.06] text-left"
                >
                  {expanded ? <Minimize2 size={13} className="text-white/55" /> : <Maximize2 size={13} className="text-white/55" />}
                  {expanded ? 'Compact View' : 'Expand View'}
                </button>
                {onModeChange && (
                  <div className="mt-1 pt-1 border-t border-border">
                    <div className="px-2.5 py-1 text-[11px] font-medium text-muted-foreground">
                      Operating mode
                    </div>
                    {(['local', 'online', 'auto'] as Mode[]).map((m) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => {
                          onModeChange(m)
                          setSundayMenuOpen(false)
                        }}
                        className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded-lg text-[12px] text-left ${
                          operatingMode === m ? 'bg-white/[0.08] text-white font-medium' : 'text-white/70 hover:bg-white/[0.05]'
                        }`}
                      >
                        <span className="capitalize">{m}</span>
                        {operatingMode === m && <Check size={12} className="text-emerald-400" />}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          <span className="inline-flex items-center px-3 py-1 rounded-full bg-[#15151d] border border-white/[0.08] text-[12px] font-medium text-white/75">
            {intelligenceMode === 'online' ? 'Online / Worker' : 'Local / Worker'}
          </span>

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
            className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full border text-[12px] font-medium transition disabled:cursor-default ${
              autonomyMode === 'full_autonomy'
                ? 'bg-emerald-500/10 text-emerald-300 border-emerald-500/30 hover:bg-emerald-500/15'
                : 'bg-[#15151d] text-white/60 border-white/[0.09] hover:border-white/[0.16]'
            }`}
          >
            <span
              className={`h-2 w-2 rounded-full shrink-0 ${
                autonomyMode === 'full_autonomy' ? 'bg-emerald-400' : 'bg-white/35'
              }`}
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

        {/* Right Cluster: Models Pill + Active Task Pill + Bell + Settings */}
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <select
            value={model}
            onChange={(e) => onModelChange(e.target.value)}
            disabled={streaming}
            aria-label="Conversation model"
            className="h-8 pl-3.5 pr-7 rounded-full text-[12px] font-medium text-white/85 bg-[#15151d] border border-white/[0.08] hover:border-white/[0.16] focus:outline-none focus:border-white/25 transition-colors cursor-pointer max-w-[190px]"
          >
            <option value="auto" className="bg-[#141419] text-[#ededef]">
              Auto (Gateway Route)
            </option>
            {showLocalOptions &&
              effectiveLocalModels.map((lm) => (
                <option key={`local-${lm.name}`} value={lm.name} className="bg-[#141419] text-[#ededef]">
                  {lm.name} ({formatCapabilityBadges(lm.name, lm.capabilities, false)})
                </option>
              ))}
            {showOnlineOptions &&
              onlineModels.map((om) => (
                <option key={`online-${om}`} value={om} className="bg-[#11161f] text-sky-200">
                  {om} ({formatCapabilityBadges(om, [], true)})
                </option>
              ))}
          </select>

          <div className="relative flex items-center h-8 rounded-full bg-[#15151d] border border-white/[0.08] hover:border-white/[0.16] pl-3 pr-2 transition-colors">
            <Layers size={13} className="text-white/50 shrink-0 mr-1.5 pointer-events-none" />
            <select
              value={activeTaskSelectValue}
              onChange={(e) => {
                if (e.target.value) {
                  onSelectTask?.(e.target.value)
                }
              }}
              aria-label="Active task selector"
              className="bg-transparent text-[12px] font-medium text-white/80 focus:outline-none cursor-pointer max-w-[140px] pr-1"
            >
              <option value="" className="bg-[#141419] text-white/80">
                {activeTaskList.length > 0 ? `${activeTaskList.length} Active Task${activeTaskList.length > 1 ? 's' : ''}` : 'No Active Tasks'}
              </option>
              {activeTaskList.length > 0 && (
                <optgroup label="Active Tasks" className="bg-[#141419] text-white/60">
                  {activeTaskList.slice(0, 12).map((t) => (
                    <option key={t.id} value={t.id} className="bg-[#141419] text-[#ededef]">
                      [{t.status}] {t.user_request.slice(0, 36)}
                    </option>
                  ))}
                </optgroup>
              )}
              {pastLogTasks.length > 0 && (
                <optgroup label="Past Logs" className="bg-[#141419] text-white/50">
                  {pastLogTasks.slice(0, 12).map((t) => (
                    <option key={t.id} value={t.id} className="bg-[#141419] text-[#ededef]">
                      [{t.status}] {t.user_request.slice(0, 36)}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </div>

          <div className="relative">
            <button
              type="button"
              onClick={() => {
                if (wsEvents !== undefined) {
                  setNotificationsOpen((v) => !v)
                  setSettingsOpen(false)
                  setSundayMenuOpen(false)
                  setPlusMenuOpen(false)
                  setToolsMenuOpen(false)
                } else if (onToggleEvents) {
                  onToggleEvents()
                } else {
                  setVoiceMode((v) => !v)
                }
              }}
              title="Toggle notifications"
              aria-label="Toggle chat event notifications"
              aria-expanded={wsEvents !== undefined ? notificationsOpen : undefined}
              className={`relative w-8 h-8 rounded-full border flex items-center justify-center transition active:scale-[0.95] cursor-pointer ${
                notificationsOpen
                  ? 'bg-[#1c1c28] border-white/[0.18] text-white'
                  : 'bg-[#15151d] border-white/[0.08] text-white/60 hover:text-white hover:border-white/[0.16]'
              }`}
            >
              <Bell size={14} />
              {(activeTaskList.length > 0 || sessionEvents.length > 0) && (
                <span className="absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full bg-amber-400" />
              )}
            </button>

            {notificationsOpen && wsEvents !== undefined && (
              <div
                role="dialog"
                aria-label="Notifications"
                className="absolute right-0 mt-1.5 w-80 max-w-[calc(100vw-2rem)] rounded-xl border border-white/[0.1] bg-[#13131a] p-3 shadow-2xl z-40 animate-slide-up"
              >
                <div className="flex items-center justify-between gap-2 pb-2 mb-2 border-b border-white/[0.07]">
                  <span className="text-[12.5px] font-semibold text-white/90">
                    Notifications ({activeTaskList.length + sessionEvents.length})
                  </span>
                  <div className="flex items-center gap-1.5">
                    {onClearEvents && sessionEvents.length > 0 && (
                      <button
                        type="button"
                        onClick={() => onClearEvents()}
                        className="px-2 py-0.5 rounded-md border border-white/[0.08] text-[11px] text-white/60 hover:text-white hover:bg-white/[0.06] active:scale-[0.97] transition cursor-pointer"
                      >
                        Clear
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setNotificationsOpen(false)}
                      className="sunday-icon-btn !w-6 !h-6"
                      aria-label="Close notifications"
                    >
                      <X size={13} />
                    </button>
                  </div>
                </div>
                <div className="max-h-64 overflow-y-auto space-y-1.5">
                  {activeTaskList.slice(0, 6).map((t) => (
                    <button
                      key={`notif-task-${t.id}`}
                      type="button"
                      onClick={() => {
                        onSelectTask?.(t.id)
                        setNotificationsOpen(false)
                      }}
                      className="w-full text-left p-2 rounded-lg border border-amber-400/20 bg-amber-400/[0.05] hover:bg-amber-400/[0.1] transition cursor-pointer"
                    >
                      <div className="flex items-center justify-between gap-2 text-[11px] font-mono">
                        <span className="text-amber-300 uppercase">{t.status}</span>
                        <span className="text-white/40 tabular-nums">
                          {parseUtcDate(t.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                        </span>
                      </div>
                      <div className="text-[12px] text-white/85 truncate mt-0.5">{t.user_request}</div>
                    </button>
                  ))}
                  {sessionEvents.slice(0, 12).map((ev) => (
                    <div
                      key={ev.id}
                      className="p-2 rounded-lg border border-white/[0.05] bg-white/[0.02] text-[11.5px] font-mono"
                    >
                      <div className="flex justify-between text-gold-200/90">
                        <span>{ev.type}</span>
                        <span className="text-white/35 tabular-nums">
                          {parseUtcDate(ev.timestamp).toLocaleTimeString()}
                        </span>
                      </div>
                      {ev.task_id && <div className="text-white/45 truncate mt-0.5">task: {ev.task_id}</div>}
                    </div>
                  ))}
                  {activeTaskList.length === 0 && sessionEvents.length === 0 && (
                    <p className="text-[12px] text-white/45 py-3 text-center">No notifications in this session yet.</p>
                  )}
                </div>
              </div>
            )}
          </div>

          <div className="relative">
            <button
              type="button"
              onClick={() => {
                setSettingsOpen((v) => !v)
                setSundayMenuOpen(false)
                setNotificationsOpen(false)
                setPlusMenuOpen(false)
                setToolsMenuOpen(false)
              }}
              title="Chat and voice preferences"
              aria-label="Chat and voice preferences"
              aria-expanded={settingsOpen}
              className={`w-8 h-8 rounded-full border flex items-center justify-center transition ${
                settingsOpen || voiceMode
                  ? 'bg-[#1c1c28] border-white/[0.18] text-white'
                  : 'bg-[#15151d] border-white/[0.08] text-white/60 hover:text-white hover:border-white/[0.16]'
              }`}
            >
              <Settings size={14} />
            </button>

            {settingsOpen && (
              <div className="absolute right-0 mt-1.5 w-60 rounded-xl border border-white/[0.1] bg-[#13131a] p-2 shadow-2xl z-30 space-y-1">
                <button
                  type="button"
                  onClick={() => setVoiceMode((value) => !value)}
                  aria-pressed={voiceMode}
                  className="w-full flex items-center justify-between px-2.5 py-2 rounded-lg text-[12px] text-white/85 hover:bg-white/[0.06]"
                >
                  <span className="inline-flex items-center gap-2">
                    {voiceMode ? <Volume2 size={13} className="text-sky-300" /> : <VolumeX size={13} className="text-white/50" />}
                    Voice {voiceMode ? 'on' : 'off'}
                  </span>
                  <span className={`text-[11px] font-mono ${voiceMode ? 'text-sky-300' : 'text-white/40'}`}>
                    {voiceMode ? 'Spoken' : 'Muted'}
                  </span>
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setExpanded((v) => !v)
                    setSettingsOpen(false)
                  }}
                  aria-label={expanded ? 'Compact conversation height' : 'Expand conversation height'}
                  className="w-full flex items-center justify-between px-2.5 py-2 rounded-lg text-[12px] text-white/85 hover:bg-white/[0.06]"
                >
                  <span className="inline-flex items-center gap-2">
                    {expanded ? <Minimize2 size={13} className="text-white/55" /> : <Maximize2 size={13} className="text-white/55" />}
                    {expanded ? 'Compact height' : 'Expand height'}
                  </span>
                </button>

                {onNavigate && (
                  <button
                    type="button"
                    onClick={() => {
                      onNavigate('models')
                      setSettingsOpen(false)
                    }}
                    className="w-full flex items-center justify-between px-2.5 py-2 rounded-lg text-[12px] text-white/80 hover:bg-white/[0.06]"
                  >
                    <span>Models &amp; Routing Settings</span>
                    <ArrowUpRight size={12} className="text-white/45" />
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Chat Thread */}
      <div
        ref={threadRef}
        className={`overflow-y-auto space-y-4 px-5 pt-4 pb-2 scroll-smooth transition-[max-height] duration-200 ease-out ${
          expanded ? 'min-h-[400px] max-h-[640px]' : 'min-h-[240px] max-h-[420px]'
        }`}
        aria-live="polite"
      >
        {turns.length === 0 && !liveMode && (
          <div className="py-8 sm:py-10 px-4 flex flex-col items-center justify-center text-center">
            <h2 className="text-[23px] sm:text-[26px] text-white font-semibold tracking-[-0.025em]">
              How can I help you today?
            </h2>
            <p className="text-[13px] text-white/55 mt-2 max-w-lg leading-relaxed">
              Tell me what you need, and I&apos;ll plan, use the right tools, and carry it out for you.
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
                    className={`sunday-press inline-flex items-center gap-2.5 pl-2.5 pr-4 py-2 rounded-xl border text-[12.5px] font-medium transition-all disabled:opacity-40 cursor-pointer ${
                      isSelected
                        ? 'border-[#f5a623]/45 bg-[#f5a623]/12 text-foreground shadow-[0_0_24px_-6px_rgba(245,166,35,0.28)]'
                        : 'border-white/[0.09] bg-white/[0.03] hover:bg-white/[0.06] hover:border-white/[0.16] text-secondary-foreground'
                    }`}
                  >
                    <span
                      className={`size-6 rounded-lg flex items-center justify-center border ${
                        isSelected
                          ? 'border-[#f5a623]/40 bg-[#f5a623]/15 text-[#f5a623]'
                          : 'border-white/[0.08] bg-black/40 text-muted-foreground'
                      }`}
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
                    className="px-3 py-1 rounded-full border border-white/[0.07] bg-white/[0.03] hover:bg-white/[0.07] text-[11.5px] text-white/65 hover:text-white transition"
                  >
                    {promptText}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {turns.map((turn, index) =>
          turn.role === 'user' ? (
            <div key={`user-${index}`} className="flex justify-end">
              <div className="max-w-[82%] rounded-2xl rounded-br-sm bg-white/[0.09] border border-white/[0.13] px-4 py-2.5 text-[13px] leading-relaxed text-[#f4f4f6] shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]">
                {turn.attachments && turn.attachments.length > 0 && (
                  <div className="flex flex-wrap gap-2 mb-2">
                    {turn.attachments.map((att) =>
                      att.kind === 'image' && att.dataUrl ? (
                        <img
                          key={att.id}
                          src={att.dataUrl}
                          alt={att.name}
                          className="max-h-28 rounded-lg border border-white/15 object-cover"
                        />
                      ) : (
                        <span
                          key={att.id}
                          className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md bg-white/[0.08] text-[11px] text-white/80"
                        >
                          <FileText size={12} /> {att.name}
                        </span>
                      ),
                    )}
                  </div>
                )}
                <div className="whitespace-pre-wrap">{turn.content}</div>
              </div>
            </div>
          ) : (
            <div key={`assistant-${index}`} className="flex flex-col items-start max-w-[94%] w-full">
              <div className="flex items-center gap-2 mb-1.5">
                <span className="text-[12px] font-semibold text-white/85">Sunday</span>
                {turn.routedModel && (
                  <>
                    <span className="text-white/20 text-[11px]" aria-hidden="true">|</span>
                    <span
                      data-testid="conversation-routed-badge"
                      title={turn.routeReason || ''}
                      className="text-[11px] font-mono px-2 py-0.5 rounded-md bg-[#14141c] border border-white/[0.08] text-white/60"
                    >
                      {turn.routedProvider ? `${turn.routedProvider} / ` : ''}
                      {turn.routedModel}
                    </span>
                  </>
                )}
              </div>
              {turn.execution && (
                <LiveExecutionCard execution={turn.execution} onSelectTask={onSelectTask} />
              )}
              {turn.content ? (
                <div className="pl-0.5 w-full">
                  <MarkdownContent content={turn.content} />
                </div>
              ) : (
                !turn.execution &&
                streaming &&
                index === turns.length - 1 && (
                  <div className="text-[13px] leading-relaxed text-white/55 pl-0.5">Thinking…</div>
                )
              )}
            </div>
          ),
        )}
      </div>

      {/* Live Voice Conversation Ambient Bar */}
      {liveMode && (
        <div
          data-testid="live-voice-panel"
          className="mx-4 mb-3 rounded-xl border border-[#f5a623]/25 bg-card px-4 py-3 flex items-center justify-between gap-4"
        >
          <div className="flex items-center gap-3.5">
            <div className="relative flex items-center justify-center size-10">
              <span
                className={`size-8 rounded-full border transition-transform duration-150 ease-sunday ${
                  livePhase === 'speaking'
                    ? 'bg-sky-400/20 border-sky-400/45'
                    : livePhase === 'thinking' || livePhase === 'transcribing'
                      ? 'bg-[#f5a623]/20 border-[#f5a623]/45'
                      : 'bg-[#4cc38a]/20 border-[#4cc38a]/45'
                }`}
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

          <button
            type="button"
            onClick={() => void toggleLiveConversation()}
            className="px-3 py-1.5 rounded-lg bg-[#e5484d]/15 hover:bg-[#e5484d]/25 text-[#f28b8f] border border-[#e5484d]/25 text-[12px] font-medium flex items-center gap-1.5 transition-colors shrink-0"
            title="Exit Live Voice conversation"
          >
            <X size={14} strokeWidth={1.5} /> End Voice
          </button>
        </div>
      )}

      {/* Attachments Tray */}
      {attachments.length > 0 && (
        <div data-testid="conversation-attachments-tray" className="flex flex-wrap gap-2 px-4 mb-2.5">
          {attachments.map((att) => (
            <div
              key={att.id}
              className="flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-[#15151d] border border-white/[0.09] text-[11.5px] text-white/85"
            >
              {att.kind === 'image' && att.dataUrl ? (
                <img
                  src={att.dataUrl}
                  alt={att.name}
                  className="w-8 h-8 rounded object-cover border border-white/15 shrink-0"
                />
              ) : (
                <FileText size={14} className="text-white/60 shrink-0" />
              )}
              <div className="min-w-0 max-w-[160px]">
                <div className="truncate font-medium">{att.name}</div>
                <div className="text-[10px] text-white/45">
                  {att.kind === 'image' ? 'Image' : formatFileSize(att.size)}
                </div>
              </div>
              <button
                type="button"
                onClick={() => removeAttachment(att.id)}
                aria-label={`Remove ${att.name}`}
                className="p-0.5 rounded hover:bg-white/10 text-white/55 hover:text-white"
              >
                <X size={12} />
              </button>
            </div>
          ))}
        </div>
      )}

      {(attachmentError || voiceError) && (
        <p className="text-[11.5px] text-rose-300 px-5 mb-2">{attachmentError || voiceError}</p>
      )}

      {/* Watermelon Double-Bezel Unified Bottom Composer */}
      <div className="mx-4 mb-4 rounded-[22px] p-[1px] bg-gradient-to-b from-white/[0.16] via-white/[0.08] to-white/[0.03] focus-within:from-[#f5a623]/45 focus-within:via-white/[0.18] transition-colors shadow-[0_14px_36px_-12px_rgba(0,0,0,0.85)]">
      <div className="relative rounded-[21px] bg-[#0b0c10]/95 backdrop-blur-xl px-4 pt-3.5 pb-2.5">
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
          /* Inline Dictation State with Live Transcription */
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
              <button
                type="button"
                onClick={cancelDictation}
                title="Cancel dictation"
                aria-label="Cancel dictation"
                className="size-8 rounded-lg bg-secondary hover:bg-[#2a2a2d] border border-border text-foreground flex items-center justify-center transition-colors"
              >
                <X size={15} strokeWidth={1.5} />
              </button>
              <button
                type="button"
                onClick={() => void stopDictationAndInsert()}
                disabled={dictationState === 'transcribing'}
                title="Finish dictation and insert text"
                aria-label="Finish dictation"
                className="size-8 rounded-lg bg-primary text-primary-foreground hover:bg-white flex items-center justify-center transition-colors disabled:opacity-40"
              >
                <Check size={15} strokeWidth={1.5} />
              </button>
            </div>
          </div>
        ) : (
          /* Standard Composer matching reference layout */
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
              className="w-full resize-none bg-transparent text-[13.5px] text-[#ededef] placeholder:text-white/40 focus:outline-none leading-relaxed max-h-[140px]"
            />

            <div className="flex items-center justify-between gap-2 mt-3">
              <div className="flex items-center gap-2 relative">
                {/* + Action Menu */}
                <div className="relative">
                  <button
                    type="button"
                    onClick={() => {
                      setPlusMenuOpen((v) => !v)
                      setToolsMenuOpen(false)
                      setNotificationsOpen(false)
                    }}
                    disabled={!enabled || streaming}
                    title="Quick actions"
                    aria-label="More actions"
                    aria-expanded={plusMenuOpen}
                    className="w-8 h-8 rounded-full bg-white/[0.06] hover:bg-white/[0.12] text-white/75 hover:text-white flex items-center justify-center transition disabled:opacity-40"
                  >
                    <Plus size={15} />
                  </button>

                  {plusMenuOpen && (
                    <div className="absolute left-0 bottom-10 w-48 rounded-xl border border-white/[0.1] bg-[#15151e] p-1.5 shadow-2xl z-30 space-y-0.5">
                      <button
                        type="button"
                        onClick={() => {
                          setPlusMenuOpen(false)
                          fileInputRef.current?.click()
                        }}
                        className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] text-white/85 hover:bg-white/[0.07] text-left"
                      >
                        <Paperclip size={13} className="text-white/55" />
                        Attach image or file
                      </button>
                      {onClearConversation && (
                        <button
                          type="button"
                          onClick={() => {
                            onClearConversation()
                            setActiveCapability(null)
                            setPlusMenuOpen(false)
                          }}
                          className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] text-white/85 hover:bg-white/[0.07] text-left"
                        >
                          <RotateCcw size={13} className="text-white/55" />
                          New conversation
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {/* Tools Dropdown Pill */}
                <div className="relative">
                  <button
                    type="button"
                    onClick={() => {
                      setToolsMenuOpen((v) => !v)
                      setPlusMenuOpen(false)
                      setNotificationsOpen(false)
                    }}
                    disabled={!enabled || streaming}
                    aria-expanded={toolsMenuOpen}
                    className={`h-8 px-3 rounded-full border text-[12px] font-medium inline-flex items-center gap-1.5 transition disabled:opacity-40 ${
                      toolsMenuOpen || toolScope !== 'all' || taskHint !== 'auto'
                        ? 'bg-[#20202d] border-white/[0.16] text-white'
                        : 'bg-white/[0.06] hover:bg-white/[0.11] border-white/[0.06] text-white/80'
                    }`}
                  >
                    <Layers size={13} className="text-white/60" />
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
                    <ChevronDown size={12} className="text-white/50" />
                  </button>

                  {toolsMenuOpen && (
                    <div className="absolute left-0 bottom-10 w-64 rounded-xl border border-border bg-card p-3 shadow-xl z-30 flex flex-col gap-2.5">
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
                              className={`px-2.5 py-1.5 rounded-lg text-[12px] text-left transition-colors ${
                                toolScope === item.id
                                  ? 'bg-primary text-primary-foreground font-medium'
                                  : 'bg-secondary text-secondary-foreground hover:bg-[#2a2a2d]'
                              }`}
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
                          className={`px-2.5 py-1 rounded-md text-[11.5px] font-medium border transition-colors ${
                            voiceMode
                              ? 'bg-[#f5a623]/15 text-[#f5a623] border-[#f5a623]/30'
                              : 'bg-secondary text-muted-foreground border-border'
                          }`}
                        >
                          Voice {voiceMode ? 'on' : 'off'}
                        </button>
                      </div>
                    </div>
                  )}
                </div>

                {/* Paperclip File/Image Attach Button */}
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={!enabled || streaming}
                  title="Attach image or file (or paste Ctrl+V)"
                  aria-label="Attach image or file"
                  className="size-8 rounded-lg bg-secondary hover:bg-[#2a2a2d] border border-border text-muted-foreground hover:text-foreground flex items-center justify-center transition-colors disabled:opacity-40"
                >
                  <Paperclip size={15} strokeWidth={1.5} />
                </button>

                {/* Voice Dictation & Live Voice Controls */}
                {voiceAvailable && (
                  <>
                    <button
                      type="button"
                      disabled={!enabled || streaming || liveMode}
                      onClick={() => void startCapture('dictation')}
                      aria-label="Start microphone recording"
                      title="Dictate into prompt (Whistle)"
                      className="size-8 rounded-lg bg-secondary hover:bg-[#2a2a2d] border border-border text-muted-foreground hover:text-foreground flex items-center justify-center transition-colors disabled:opacity-35"
                    >
                      <Mic size={15} strokeWidth={1.5} />
                    </button>
                    <button
                      type="button"
                      disabled={!enabled}
                      onClick={() => void toggleLiveConversation()}
                      aria-pressed={liveMode}
                      aria-label={liveMode ? 'End live voice conversation' : 'Start live voice conversation'}
                      title={liveMode ? 'End live voice conversation' : 'Live Voice Conversation (Hands-Free)'}
                      className={`h-8 px-2.5 rounded-lg text-[12px] font-medium border flex items-center gap-1.5 transition-colors disabled:opacity-35 ${
                        liveMode
                          ? 'bg-[#f5a623]/15 text-[#f5a623] border-[#f5a623]/35'
                          : 'bg-secondary border-border hover:bg-[#2a2a2d] text-secondary-foreground'
                      }`}
                    >
                      <AudioLines size={14} strokeWidth={1.5} />
                      <span className="hidden sm:inline">{liveMode ? 'Live' : 'Voice'}</span>
                    </button>
                  </>
                )}
              </div>

              <div className="flex items-center gap-1.5">
                {streaming ? (
                  <button
                    type="button"
                    onClick={onStop}
                    className="size-8 rounded-lg bg-primary hover:bg-white text-primary-foreground flex items-center justify-center transition-colors"
                    title="Stop response and speech"
                    aria-label="Stop response and speech"
                  >
                    <Square size={12} fill="currentColor" />
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => void send(text)}
                    disabled={!enabled || (!text.trim() && attachments.length === 0)}
                    aria-label="Send"
                    title="Send message"
                    className="size-8 rounded-lg bg-primary hover:bg-white text-primary-foreground flex items-center justify-center transition-colors disabled:bg-secondary disabled:text-muted-foreground"
                  >
                    <Send size={14} strokeWidth={1.5} />
                  </button>
                )}
              </div>
            </div>
          </>
        )}
      </div>
      </div>
    </section>
  )
})
