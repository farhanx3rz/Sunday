import * as React from 'react'
import { ArrowDown, Check, ChevronRight, Copy } from 'lucide-react'
import { cn } from '../../lib/utils'

interface MessageScrollerContextValue {
  viewportRef: React.RefObject<HTMLDivElement | null>
  isAtBottom: boolean
  scrollToBottom: (behavior?: ScrollBehavior) => void
  notifyContentChanged: () => void
}

const MessageScrollerContext = React.createContext<MessageScrollerContextValue | null>(null)

export const MessageScrollerProvider: React.FC<{
  autoScroll?: boolean
  children: React.ReactNode
}> = ({ autoScroll = true, children }) => {
  const viewportRef = React.useRef<HTMLDivElement | null>(null)
  const [isAtBottom, setIsAtBottom] = React.useState(true)
  const pinnedRef = React.useRef(autoScroll)

  const scrollToBottom = React.useCallback((behavior: ScrollBehavior = 'auto') => {
    const el = viewportRef.current
    if (!el) return
    pinnedRef.current = true
    setIsAtBottom(true)
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({ top: el.scrollHeight, behavior })
    } else {
      el.scrollTop = el.scrollHeight
    }
  }, [])

  const notifyContentChanged = React.useCallback(() => {
    if (!autoScroll || !pinnedRef.current) return
    const el = viewportRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [autoScroll])

  const value = React.useMemo(
    () => ({ viewportRef, isAtBottom, scrollToBottom, notifyContentChanged }),
    [isAtBottom, scrollToBottom, notifyContentChanged],
  )

  return (
    <MessageScrollerContext.Provider value={value}>
      <MessageScrollerTrackContext.Provider
        value={React.useMemo(
          () => ({
            onScroll: () => {
              const el = viewportRef.current
              if (!el) return
              const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
              const atBottom = distanceFromBottom <= 32
              pinnedRef.current = atBottom
              setIsAtBottom(atBottom)
            },
          }),
          [],
        )}
      >
        {children}
      </MessageScrollerTrackContext.Provider>
    </MessageScrollerContext.Provider>
  )
}

const MessageScrollerTrackContext = React.createContext<{ onScroll: () => void }>({
  onScroll: () => {},
})

export const MessageScroller: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('relative flex flex-col min-h-0 flex-1', className)} {...props} />

export const MessageScrollerViewport = React.forwardRef<
  HTMLDivElement,
  React.HTMLAttributes<HTMLDivElement>
>(({ className, onScroll, ...props }, ref) => {
  const ctx = React.useContext(MessageScrollerContext)
  const track = React.useContext(MessageScrollerTrackContext)

  const setRefs = React.useCallback(
    (node: HTMLDivElement | null) => {
      if (ctx) {
        ;(ctx.viewportRef as React.MutableRefObject<HTMLDivElement | null>).current = node
      }
      if (typeof ref === 'function') ref(node)
      else if (ref) ref.current = node
    },
    [ctx, ref],
  )

  return (
    <div
      ref={setRefs}
      onScroll={(e) => {
        track.onScroll()
        onScroll?.(e)
      }}
      className={cn('flex-1 overflow-y-auto overscroll-contain', className)}
      {...props}
    />
  )
})
MessageScrollerViewport.displayName = 'MessageScrollerViewport'

export const MessageScrollerContent: React.FC<
  React.HTMLAttributes<HTMLDivElement> & { watchKey?: unknown }
> = ({ className, watchKey, ...props }) => {
  const ctx = React.useContext(MessageScrollerContext)
  React.useEffect(() => {
    ctx?.notifyContentChanged()
  }, [ctx, watchKey])

  return <div className={cn('flex flex-col gap-4', className)} {...props} />
}

export const MessageScrollerItem: React.FC<
  React.HTMLAttributes<HTMLDivElement> & { messageId?: string; scrollAnchor?: boolean }
> = ({ className, messageId, scrollAnchor: _scrollAnchor, ...props }) => (
  <div data-message-id={messageId} className={cn('w-full', className)} {...props} />
)

export const MessageScrollerButton: React.FC<
  React.ButtonHTMLAttributes<HTMLButtonElement>
> = ({ className, onClick, ...props }) => {
  const ctx = React.useContext(MessageScrollerContext)
  if (!ctx || ctx.isAtBottom) return null

  return (
    <button
      type="button"
      aria-label="Jump to latest messages"
      onClick={(e) => {
        ctx.scrollToBottom('smooth')
        onClick?.(e)
      }}
      className={cn(
        'absolute bottom-3 left-1/2 -translate-x-1/2 z-10 inline-flex items-center gap-1.5 h-8 px-3 rounded-full border border-white/[0.14] bg-secondary text-[12px] font-medium text-foreground hover:bg-[#2a2a2d] transition-[background-color,opacity,transform] duration-150 ease-sunday cursor-pointer',
        className,
      )}
      {...props}
    >
      <ArrowDown size={14} strokeWidth={1.5} />
      <span>Latest</span>
    </button>
  )
}

export const Message: React.FC<
  React.HTMLAttributes<HTMLDivElement> & { align?: 'start' | 'end'; variant?: 'user' | 'assistant' }
> = ({ className, align, variant, ...props }) => {
  const effAlign = align ?? (variant === 'user' ? 'end' : 'start')
  return (
    <div
      className={cn(
        'flex flex-col gap-1.5 w-full',
        effAlign === 'end' ? 'items-end' : 'items-start',
        className,
      )}
      {...props}
    />
  )
}

export const MessageContent: React.FC<
  React.HTMLAttributes<HTMLDivElement> & { align?: 'start' | 'end' }
> = ({ className, align = 'start', ...props }) => (
  <div
    className={cn(
      'flex flex-col gap-1.5 min-w-0',
      align === 'end' ? 'items-end max-w-[82%]' : 'items-start max-w-[92%]',
      className,
    )}
    {...props}
  />
)

export const MessageHeader: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => (
  <div
    className={cn('flex items-center gap-2 text-[12px] text-muted-foreground', className)}
    {...props}
  />
)

export const MessageFooter: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => (
  <div
    className={cn('flex items-center gap-2 text-[12px] text-muted-foreground', className)}
    {...props}
  />
)

export const Bubble: React.FC<
  React.HTMLAttributes<HTMLDivElement> & {
    variant?: 'default' | 'secondary' | 'muted' | 'outline' | 'user' | 'assistant'
    align?: 'start' | 'end'
  }
> = ({ className, variant = 'secondary', align = 'start', ...props }) => {
  const variantClass =
    variant === 'default' || variant === 'user'
      ? 'bg-secondary border-white/[0.12] text-foreground'
      : variant === 'muted'
        ? 'bg-sidebar border-border text-foreground'
        : variant === 'outline'
          ? 'bg-transparent border-border text-foreground'
          : 'bg-card border-border text-foreground'

  return (
    <div
      className={cn(
        'rounded-xl border px-4 py-3 text-[13.5px] leading-relaxed',
        align === 'end' ? 'rounded-br-sm' : '',
        variantClass,
        className,
      )}
      {...props}
    />
  )
}

export const BubbleContent: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('min-w-0 break-words', className)} {...props} />

export const AttachmentGroup: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('flex flex-wrap items-center gap-2', className)} {...props} />

export const Attachment: React.FC<
  React.HTMLAttributes<HTMLDivElement> & {
    state?: 'idle' | 'uploading' | 'processing' | 'error' | 'done'
  }
> = ({ className, state = 'done', ...props }) => (
  <div
    data-state={state}
    className={cn(
      'inline-flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-[12px]',
      state === 'error'
        ? 'border-destructive/35 bg-destructive/10 text-[#f28b8f]'
        : 'border-border bg-secondary text-foreground',
      className,
    )}
    {...props}
  />
)

export const AttachmentMedia: React.FC<
  React.HTMLAttributes<HTMLDivElement> & { variant?: 'icon' | 'image' }
> = ({ className, ...props }) => (
  <div className={cn('flex items-center justify-center shrink-0', className)} {...props} />
)

export const AttachmentContent: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('flex flex-col min-w-0', className)} {...props} />

export const AttachmentTitle: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => <span className={cn('truncate max-w-[180px] text-foreground', className)} {...props} />

export const AttachmentDescription: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => (
  <span
    className={cn('font-mono text-[11px] text-muted-foreground tabular-nums', className)}
    {...props}
  />
)

export const AttachmentActions: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('flex items-center gap-1', className)} {...props} />

export const AttachmentAction: React.FC<React.ButtonHTMLAttributes<HTMLButtonElement>> = ({
  className,
  type = 'button',
  ...props
}) => (
  <button
    type={type}
    className={cn(
      'inline-flex size-6 items-center justify-center rounded-md text-muted-foreground hover:bg-white/[0.08] hover:text-foreground transition-colors cursor-pointer',
      className,
    )}
    {...props}
  />
)

export const Marker: React.FC<
  React.HTMLAttributes<HTMLDivElement> & { variant?: 'default' | 'separator' | 'border' }
> = ({ className, variant = 'separator', children, ...props }) => {
  if (variant === 'separator') {
    return (
      <div className={cn('flex items-center gap-3 py-1', className)} {...props}>
        <div className="h-px flex-1 bg-border" />
        <div className="flex items-center gap-1.5 text-[12px] text-muted-foreground">{children}</div>
        <div className="h-px flex-1 bg-border" />
      </div>
    )
  }
  return (
    <div
      className={cn(
        'flex items-center gap-2 py-1 text-[12px] text-muted-foreground',
        variant === 'border' && 'border-b border-border pb-2',
        className,
      )}
      {...props}
    >
      {children}
    </div>
  )
}

export const MarkerIcon: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => <span className={cn('inline-flex items-center text-muted-foreground', className)} {...props} />

export const MarkerContent: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => <span className={cn('text-[12px] text-muted-foreground', className)} {...props} />

export const Trace: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('flex flex-col gap-1.5', className)} {...props} />

export const TraceLine: React.FC<
  React.HTMLAttributes<HTMLDivElement> & { status?: 'running' | 'error' | 'pending' | 'done' }
> = ({ className, status, ...props }) => (
  <div
    data-status={status}
    className={cn(
      'flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12.5px] leading-snug',
      status === 'error' ? 'text-[#f28b8f]' : 'text-secondary-foreground',
      className,
    )}
    {...props}
  />
)

export const TraceIcon: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => (
  <span
    className={cn('inline-flex size-4 shrink-0 items-center justify-center text-muted-foreground', className)}
    {...props}
  />
)

export const TraceTitle: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => <span className={cn('font-medium text-foreground truncate', className)} {...props} />

export const TraceDescription: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => (
  <span
    className={cn('font-mono text-[11.5px] text-muted-foreground tabular-nums ml-auto shrink-0', className)}
    {...props}
  />
)

export const TraceCollapsible: React.FC<{
  defaultOpen?: boolean
  open?: boolean
  onOpenChange?: (open: boolean) => void
  className?: string
  children: React.ReactNode
}> = ({ defaultOpen = false, open: controlledOpen, onOpenChange, className, children }) => {
  const [uncontrolledOpen, setUncontrolledOpen] = React.useState(defaultOpen)
  const isOpen = controlledOpen ?? uncontrolledOpen
  const toggle = React.useCallback(() => {
    const next = !isOpen
    if (controlledOpen === undefined) setUncontrolledOpen(next)
    onOpenChange?.(next)
  }, [controlledOpen, isOpen, onOpenChange])

  return (
    <TraceCollapsibleContext.Provider value={{ isOpen, toggle }}>
      <div className={cn('rounded-lg border border-border bg-sidebar', className)}>{children}</div>
    </TraceCollapsibleContext.Provider>
  )
}

const TraceCollapsibleContext = React.createContext<{ isOpen: boolean; toggle: () => void }>({
  isOpen: false,
  toggle: () => {},
})

export const TraceCollapsibleTrigger: React.FC<React.ButtonHTMLAttributes<HTMLButtonElement>> = ({
  className,
  children,
  onClick,
  ...props
}) => {
  const { isOpen, toggle } = React.useContext(TraceCollapsibleContext)
  return (
    <button
      type="button"
      aria-expanded={isOpen}
      onClick={(e) => {
        toggle()
        onClick?.(e)
      }}
      className={cn(
        'w-full flex items-center justify-between gap-2 px-2.5 py-1.5 text-left hover:bg-secondary/60 rounded-lg transition-colors cursor-pointer',
        className,
      )}
      {...props}
    >
      <div className="flex-1 min-w-0">{children}</div>
      <ChevronRight
        size={14}
        strokeWidth={1.5}
        className={cn(
          'text-muted-foreground shrink-0 transition-transform duration-150 ease-sunday',
          isOpen && 'rotate-90',
        )}
      />
    </button>
  )
}

export const TraceCollapsibleContent: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  children,
  ...props
}) => {
  const { isOpen } = React.useContext(TraceCollapsibleContext)
  if (!isOpen) return null
  return (
    <div className={cn('border-t border-border px-3 py-2.5', className)} {...props}>
      {children}
    </div>
  )
}

export const CodeBlock: React.FC<
  React.HTMLAttributes<HTMLDivElement> & {
    variant?: 'default' | 'destructive'
    size?: 'default' | 'sm'
  }
> = ({ className, variant = 'default', ...props }) => (
  <div
    className={cn(
      'rounded-lg border overflow-hidden',
      variant === 'destructive'
        ? 'border-destructive/35 bg-destructive/[0.06]'
        : 'border-border bg-sidebar',
      className,
    )}
    {...props}
  />
)

export const CodeBlockHeader: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => (
  <div
    className={cn(
      'flex items-center justify-between gap-2 px-3 py-1.5 border-b border-border bg-card text-[12px] text-muted-foreground',
      className,
    )}
    {...props}
  />
)

export const CodeBlockTitle: React.FC<React.HTMLAttributes<HTMLSpanElement>> = ({
  className,
  ...props
}) => <span className={cn('font-mono text-[12px] text-muted-foreground', className)} {...props} />

export const CodeBlockActions: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('flex items-center gap-1', className)} {...props} />

export const CodeBlockCopyButton: React.FC<{
  value: string
  className?: string
  'aria-label'?: string
}> = ({ value, className, 'aria-label': ariaLabel = 'Copy code block' }) => {
  const [copied, setCopied] = React.useState(false)
  const timerRef = React.useRef<number | null>(null)

  React.useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
    }
  }, [])

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
      timerRef.current = window.setTimeout(() => setCopied(false), 1800)
    } catch {}
  }

  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      aria-label={ariaLabel}
      className={cn(
        'inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11.5px] text-muted-foreground hover:bg-secondary hover:text-foreground transition-colors cursor-pointer',
        className,
      )}
    >
      {copied ? (
        <Check size={13} strokeWidth={1.5} className="text-positive" />
      ) : (
        <Copy size={13} strokeWidth={1.5} />
      )}
      <span>{copied ? 'Copied' : 'Copy'}</span>
      <span className="sr-only" aria-live="polite">
        {copied ? 'Copied to clipboard' : ''}
      </span>
    </button>
  )
}

export const CodeBlockContent: React.FC<
  React.HTMLAttributes<HTMLPreElement> & { wrap?: boolean }
> = ({ className, wrap = false, children, ...props }) => (
  <pre
    className={cn(
      'p-3 font-mono text-[12.5px] leading-relaxed text-foreground overflow-x-auto',
      wrap ? 'whitespace-pre-wrap break-words' : 'whitespace-pre',
      className,
    )}
    {...props}
  >
    <code>{children}</code>
  </pre>
)
