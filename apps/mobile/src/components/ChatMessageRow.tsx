import { memo, useState } from 'react'
import {
  AlertTriangle,
  Check,
  Copy,
  FileText,
  Mic,
  Pencil,
  RotateCcw,
  Volume2,
} from 'lucide-react'
import type { ConversationAttachment } from '../api/sse'
import { parseUtcDate } from '../api/types'
import { triggerHaptic } from '../lib/nativeBridge'
import { MarkdownContent } from './MarkdownContent'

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
  statusText?: string
  emptyResponse?: boolean
  draft?: boolean
  errorDetail?: string
  attachments?: ConversationAttachment[]
  taskProgress?: ChatTaskProgress
}

function formatTime(iso: string): string {
  try {
    return parseUtcDate(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  } catch {
    return ''
  }
}

export interface ChatMessageRowProps {
  msg: ChatMessage
  isNew?: boolean
  streaming: boolean
  copiedId: string | null
  speakingId: string | null
  canRetryEmpty: boolean
  canRegenerate: boolean
  onRetryDraft: (msg: ChatMessage) => void
  onEditUserMessage: (msgId: string, nextContent: string) => void
  onRetryEmpty: (msgId: string) => void
  onRegenerate: (msgId: string) => void
  onCancelTask: (taskId: string) => void
  onCopy: (msgId: string, content: string) => void
  onToggleSpeak: (msgId: string, content: string) => void
  onInterruptSpeak: () => void
}

export const ChatMessageRow = memo(function ChatMessageRow({
  msg,
  isNew = false,
  streaming,
  copiedId,
  speakingId,
  canRetryEmpty,
  canRegenerate,
  onRetryDraft,
  onEditUserMessage,
  onRetryEmpty,
  onRegenerate,
  onCancelTask,
  onCopy,
  onToggleSpeak,
  onInterruptSpeak,
}: ChatMessageRowProps) {
  const [editing, setEditing] = useState(false)
  const [editText, setEditText] = useState(msg.content)

  const perfClass = msg.streaming ? '' : 'chat-message-item'

  if (msg.role === 'user') {
    return (
      <div className={`flex flex-col items-end w-full pl-8 ${isNew ? 'sunday-msg-rise' : ''} ${perfClass}`.trim()}>
        <div
          className={`max-w-[82%] rounded-[20px] rounded-br-[6px] border px-4 py-2.5 text-[16px] leading-[1.5] ${
            msg.draft
              ? 'border-accent/45 bg-accent/10 text-foreground'
              : 'border-white/[0.06] bg-secondary text-foreground'
          }`}
        >
          {editing ? (
            <div className="space-y-2 min-w-[220px]">
              <textarea
                value={editText}
                onChange={(e) => setEditText(e.target.value)}
                rows={3}
                aria-label="Edit message text"
                className="w-full rounded-xl border border-border bg-background px-3 py-2 text-[16px] leading-snug text-foreground focus:border-white/[0.25] focus:outline-none resize-none"
              />
              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setEditing(false)
                    setEditText(msg.content)
                  }}
                  className="min-h-[44px] px-3 rounded-xl border border-border bg-card text-xs font-medium text-muted-foreground hover:text-foreground sunday-press"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={!editText.trim()}
                  onClick={() => {
                    const clean = editText.trim()
                    if (!clean) return
                    setEditing(false)
                    onEditUserMessage(msg.id, clean)
                  }}
                  className="min-h-[44px] px-3.5 rounded-xl bg-primary text-primary-foreground text-xs font-medium disabled:opacity-40 sunday-press"
                >
                  Save &amp; Send
                </button>
              </div>
            </div>
          ) : (
            <div className="whitespace-pre-wrap break-words">{msg.content}</div>
          )}

          {msg.attachments && msg.attachments.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-2">
              {msg.attachments.map((a, idx) =>
                a.kind === 'image' && a.data_base64 ? (
                  <div
                    key={`${msg.id}-att-${idx}`}
                    className="relative rounded-xl overflow-hidden border border-border bg-background"
                  >
                    <img
                      src={`data:${a.mime_type || 'image/png'};base64,${a.data_base64}`}
                      alt={a.name}
                      width={56}
                      height={56}
                      className="size-14 object-cover block"
                    />
                  </div>
                ) : (
                  <span
                    key={`${msg.id}-att-${idx}`}
                    className="inline-flex items-center gap-1 rounded-lg border border-border bg-background px-2 py-1 font-mono text-[10.5px] text-muted-foreground"
                  >
                    <FileText size={11} className="shrink-0" />
                    <span className="truncate max-w-[140px]">{a.name}</span>
                  </span>
                ),
              )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-1.5 mt-0.5 pr-0.5 font-mono text-[10.5px] text-muted-foreground">
          {msg.draft ? (
            <>
              <AlertTriangle size={12} className="text-accent" />
              <span className="text-accent font-medium">Unsent draft</span>
              <button
                type="button"
                onClick={() => onRetryDraft(msg)}
                className="ml-1 inline-flex items-center gap-1 rounded-lg border border-accent/40 bg-accent/10 min-h-[44px] px-3 text-[11px] text-accent sunday-press"
              >
                <RotateCcw size={11} /> Retry
              </button>
            </>
          ) : (
            <>
              <span>{formatTime(msg.timestamp)}</span>
              {!streaming && !editing && (
                <button
                  type="button"
                  onClick={() => {
                    setEditText(msg.content)
                    setEditing(true)
                  }}
                  aria-label="Edit message"
                  className="inline-flex items-center gap-1 min-h-[44px] px-2.5 rounded-xl text-muted-foreground hover:text-foreground hover:bg-secondary/70 sunday-press"
                >
                  <Pencil size={12} />
                  <span>Edit</span>
                </button>
              )}
            </>
          )}
        </div>
        {msg.draft && msg.errorDetail && (
          <span className="text-[10.5px] text-accent px-1 mt-0.5">{msg.errorDetail}</span>
        )}
      </div>
    )
  }

  const isEmptyFailure =
    !msg.streaming && (Boolean(msg.emptyResponse) || (!msg.content.trim() && !msg.taskProgress))

  return (
    <div className={`flex flex-col items-start w-full ${perfClass}`.trim()}>
      {msg.taskProgress && (
        <div className="w-full rounded-xl border border-border bg-card p-3 mb-2.5 flex flex-col gap-1.5 text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[11px] text-accent">
              Task · {msg.taskProgress.status}
            </span>
            {msg.taskProgress.taskId &&
              ['running', 'queued', 'verifying'].includes(
                msg.taskProgress.status.toLowerCase(),
              ) && (
                <button
                  type="button"
                  onClick={() => onCancelTask(msg.taskProgress!.taskId)}
                  className="rounded-lg bg-destructive/20 border border-destructive/35 min-h-[44px] px-3 font-mono text-[10.5px] text-destructive-foreground sunday-press"
                >
                  Cancel
                </button>
              )}
          </div>
          {msg.taskProgress.steps.length > 0 && (
            <ul className="space-y-1 font-mono text-[11px] text-muted-foreground">
              {msg.taskProgress.steps.slice(-4).map((st, idx) => (
                <li key={idx} className="truncate">
                  › {st}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {msg.streaming && msg.content && msg.routeLabel && (
        <div className="font-mono text-[11px] text-muted-foreground mb-1">
          Running via {msg.routeLabel}
        </div>
      )}

      <div className="w-full text-foreground">
        {msg.content ? (
          <div className="sunday-stream-fade">
            <MarkdownContent content={msg.content} />
          </div>
        ) : msg.streaming ? (
          <div className="min-h-[28px] flex items-center gap-2.5 text-[14px] text-muted-foreground">
            <span
              aria-hidden="true"
              className="size-2.5 rounded-full bg-foreground/85 sunday-waiting-dot shrink-0"
            />
            <span>
              {msg.statusText
                ? msg.statusText
                : msg.routeLabel
                  ? `Running via ${msg.routeLabel}`
                  : 'Thinking…'}
            </span>
          </div>
        ) : !msg.taskProgress ? (
          <div className="rounded-2xl border border-destructive/35 bg-destructive/10 px-3.5 py-3 space-y-2 text-[13.5px] text-destructive-foreground">
            <div className="flex items-center gap-2 font-mono text-[11px]">
              <AlertTriangle size={14} className="text-destructive shrink-0" />
              <span>
                {msg.routeLabel
                  ? `No response from ${msg.routeLabel}`
                  : 'Response failed'}
              </span>
            </div>
            <div className="flex items-center justify-between gap-3">
              <span>{msg.errorDetail || 'No response returned by the model.'}</span>
              {canRetryEmpty && (
                <button
                  type="button"
                  disabled={streaming}
                  onClick={() => onRetryEmpty(msg.id)}
                  className="shrink-0 inline-flex items-center gap-1 rounded-xl border border-destructive/40 bg-destructive/25 min-h-[44px] px-3 font-mono text-[11px] text-destructive-foreground hover:bg-destructive/35 disabled:opacity-45 sunday-press"
                >
                  <RotateCcw size={12} /> Retry
                </button>
              )}
            </div>
          </div>
        ) : null}
      </div>

      {/* Quiet icon-only action row under completed replies (44px touch targets) */}
      {!msg.streaming && msg.content && !isEmptyFailure && (
        <div className="flex items-center gap-0.5 -ml-2.5 mt-1 text-muted-foreground">
          <button
            type="button"
            onClick={() => {
              triggerHaptic('light')
              onCopy(msg.id, msg.content)
            }}
            aria-label="Copy response"
            title="Copy"
            className="size-11 rounded-xl flex items-center justify-center hover:bg-secondary/70 hover:text-foreground transition-colors sunday-press"
          >
            {copiedId === msg.id ? (
              <Check size={16} className="text-positive" />
            ) : (
              <Copy size={16} strokeWidth={1.6} />
            )}
          </button>

          {canRegenerate && (
            <button
              type="button"
              disabled={streaming}
              onClick={() => onRegenerate(msg.id)}
              aria-label="Regenerate response"
              title="Retry"
              className="size-11 rounded-xl flex items-center justify-center hover:bg-secondary/70 hover:text-foreground transition-colors disabled:opacity-40 sunday-press"
            >
              <RotateCcw size={16} strokeWidth={1.6} />
            </button>
          )}

          <button
            type="button"
            onClick={() => onToggleSpeak(msg.id, msg.content)}
            aria-label={speakingId === msg.id ? 'Stop speaking' : 'Read aloud'}
            title={speakingId === msg.id ? 'Stop speaking' : 'Read aloud'}
            className={`size-11 rounded-xl flex items-center justify-center hover:bg-secondary/70 transition-colors sunday-press ${
              speakingId === msg.id ? 'text-accent' : 'hover:text-foreground'
            }`}
          >
            <Volume2 size={16} strokeWidth={1.6} />
          </button>

          {speakingId === msg.id && (
            <button
              type="button"
              onClick={onInterruptSpeak}
              aria-label="Interrupt and speak"
              className="ml-1 min-h-[44px] px-2.5 rounded-xl bg-destructive/15 border border-destructive/35 text-destructive-foreground transition-colors flex items-center gap-1.5 sunday-press"
            >
              <Mic size={14} />
              <span className="font-mono text-[11px]">Interrupt</span>
            </button>
          )}
        </div>
      )}
    </div>
  )
})
