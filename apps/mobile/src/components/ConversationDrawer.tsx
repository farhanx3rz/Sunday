import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Check, Pencil, RefreshCw, Search, SquarePen, Trash2, X } from 'lucide-react'
import { parseUtcDate } from '../api/types'
import { pushBackHandler } from '../lib/backStack'
import { triggerHaptic } from '../lib/nativeBridge'
import { animateSpring } from '../lib/spring'
import { SundayLogo } from './SundayLogo'
import { BottomSheet } from './ui/bottom-sheet'
import { Portal } from './ui/portal'
import { Skeleton } from './ui/skeleton'

export interface ConversationSummary {
  id: string
  title: string
  created_at?: string | null
  updated_at?: string | null
}

function formatTime(iso: string): string {
  try {
    return parseUtcDate(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  } catch {
    return ''
  }
}

function groupConversationsByDate(
  list: ConversationSummary[],
): Array<{ label: string; items: ConversationSummary[] }> {
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const startOfYesterday = startOfToday - 86_400_000
  const startOfWeek = startOfToday - 7 * 86_400_000

  const buckets: Record<'Today' | 'Yesterday' | 'Previous 7 Days' | 'Older', ConversationSummary[]> = {
    Today: [],
    Yesterday: [],
    'Previous 7 Days': [],
    Older: [],
  }

  for (const conv of list) {
    const raw = conv.updated_at || conv.created_at
    const ts = raw ? parseUtcDate(raw).getTime() : NaN
    if (!Number.isFinite(ts) || ts >= startOfToday) {
      buckets.Today.push(conv)
    } else if (ts >= startOfYesterday) {
      buckets.Yesterday.push(conv)
    } else if (ts >= startOfWeek) {
      buckets['Previous 7 Days'].push(conv)
    } else {
      buckets.Older.push(conv)
    }
  }

  return (['Today', 'Yesterday', 'Previous 7 Days', 'Older'] as const)
    .filter((label) => buckets[label].length > 0)
    .map((label) => ({ label, items: buckets[label] }))
}

export interface ConversationDrawerProps {
  open: boolean
  onOpen: () => void
  onClose: () => void
  conversations: ConversationSummary[]
  activeConversationId?: string
  loading: boolean
  loadError: string | null
  onRetryLoad: () => void
  searchQuery: string
  onSearchChange: (q: string) => void
  onNewChat: () => void
  onSelectConversation: (conv: ConversationSummary) => void
  editingConvId: string | null
  editingConvTitle: string
  onStartRename: (conv: ConversationSummary) => void
  onEditingTitleChange: (val: string) => void
  onSaveRename: (convId: string) => void
  onCancelRename: () => void
  confirmDeleteConvId: string | null
  onToggleConfirmDelete: (convId: string | null) => void
  onDeleteConversation: (convId: string) => void
  actionBusyId: string | null
  actionError: string | null
}

const DEFAULT_DRAWER_WIDTH = 300
const LONG_PRESS_MS = 450

export const ConversationDrawer: React.FC<ConversationDrawerProps> = ({
  open,
  onOpen,
  onClose,
  conversations,
  activeConversationId,
  loading,
  loadError,
  onRetryLoad,
  searchQuery,
  onSearchChange,
  onNewChat,
  onSelectConversation,
  editingConvId,
  editingConvTitle,
  onStartRename,
  onEditingTitleChange,
  onSaveRename,
  onCancelRename,
  confirmDeleteConvId,
  onToggleConfirmDelete,
  onDeleteConversation,
  actionBusyId,
  actionError,
}) => {
  const [rendered, setRendered] = useState(open)
  const [draggingEdge, setDraggingEdge] = useState(false)
  const [pressingConvId, setPressingConvId] = useState<string | null>(null)
  const [actionMenuConv, setActionMenuConv] = useState<ConversationSummary | null>(null)
  const lastActionConvRef = useRef<ConversationSummary | null>(null)
  if (actionMenuConv) {
    lastActionConvRef.current = actionMenuConv
  }
  const activeActionConv = actionMenuConv ?? lastActionConvRef.current

  const panelRef = useRef<HTMLDivElement | null>(null)
  const backdropRef = useRef<HTMLDivElement | null>(null)
  const openRef = useRef(open)
  openRef.current = open

  const currentXRef = useRef<number>(open ? 0 : -DEFAULT_DRAWER_WIDTH)
  const springCancelRef = useRef<(() => void) | null>(null)
  const rafRef = useRef<number | null>(null)
  const reducedTimerRef = useRef<number | null>(null)
  const skipNextPropAnimRef = useRef(false)

  const longPressTimerRef = useRef<number | null>(null)
  const longPressStartRef = useRef<{ id: string; x: number; y: number } | null>(null)
  const longPressTriggeredRef = useRef<string | null>(null)

  const dragRef = useRef<{
    active: boolean
    mode: 'close' | 'open'
    pointerId: number
    startX: number
    startY: number
    startOffsetX: number
    locked: 'x' | 'y' | null
    width: number
    samples: Array<{ x: number; t: number }>
  } | null>(null)

  const prefersReducedMotion = () =>
    typeof window !== 'undefined' &&
    window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches

  const getPanelWidth = () =>
    panelRef.current?.getBoundingClientRect().width || DEFAULT_DRAWER_WIDTH

  const applyPosition = useCallback((x: number, width: number) => {
    currentXRef.current = x
    if (panelRef.current) {
      panelRef.current.style.transition = 'none'
      panelRef.current.style.transform = `translateX(${x}px)`
    }
    if (backdropRef.current) {
      const progress = Math.max(0, Math.min(1, (width + x) / width))
      backdropRef.current.style.transition = 'none'
      backdropRef.current.style.opacity = String(progress)
    }
  }, [])

  const stopSpring = useCallback(() => {
    springCancelRef.current?.()
    springCancelRef.current = null
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
    if (reducedTimerRef.current !== null) {
      window.clearTimeout(reducedTimerRef.current)
      reducedTimerRef.current = null
    }
  }, [])

  const clearLongPress = useCallback(() => {
    if (longPressTimerRef.current !== null) {
      window.clearTimeout(longPressTimerRef.current)
      longPressTimerRef.current = null
    }
    longPressStartRef.current = null
    setPressingConvId(null)
  }, [])

  const settleDrawer = useCallback(
    (targetOpen: boolean, velocityPxPerSec = 0) => {
      stopSpring()
      const width = getPanelWidth()
      const targetX = targetOpen ? 0 : -width
      const reduced = prefersReducedMotion()

      if (reduced) {
        applyPosition(targetOpen ? 0 : 0, width)
        if (backdropRef.current) {
          backdropRef.current.style.transition = 'opacity 150ms ease-out'
          backdropRef.current.style.opacity = targetOpen ? '1' : '0'
        }
        if (panelRef.current) {
          panelRef.current.style.transition = 'opacity 150ms ease-out'
          panelRef.current.style.opacity = targetOpen ? '1' : '0'
        }
        if (!targetOpen) {
          reducedTimerRef.current = window.setTimeout(() => {
            reducedTimerRef.current = null
            if (!openRef.current) setRendered(false)
          }, 150)
        }
        return
      }

      if (panelRef.current) panelRef.current.style.opacity = '1'
      const fromX = currentXRef.current
      springCancelRef.current = animateSpring({
        from: fromX,
        to: targetX,
        velocity: velocityPxPerSec,
        stiffness: 460,
        damping: 38,
        onUpdate: (val) => applyPosition(val, width),
        onComplete: () => {
          springCancelRef.current = null
          if (!targetOpen && !openRef.current) {
            setRendered(false)
          }
        },
      })
    },
    [applyPosition, stopSpring],
  )

  useEffect(() => {
    if (skipNextPropAnimRef.current) {
      skipNextPropAnimRef.current = false
      return
    }
    if (draggingEdge) return

    if (open) {
      setRendered(true)
      stopSpring()
      rafRef.current = window.requestAnimationFrame(() => {
        rafRef.current = null
        const width = getPanelWidth()
        if (currentXRef.current >= 0 || currentXRef.current < -width) {
          currentXRef.current = -width
        }
        applyPosition(currentXRef.current, width)
        settleDrawer(true, 0)
      })
    } else if (rendered) {
      setActionMenuConv(null)
      clearLongPress()
      settleDrawer(false, 0)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, draggingEdge])

  useEffect(() => {
    return () => {
      stopSpring()
      clearLongPress()
    }
  }, [stopSpring, clearLongPress])

  useEffect(() => {
    if (!open) return
    const removeBack = pushBackHandler(() => {
      if (actionMenuConv) {
        setActionMenuConv(null)
        return true
      }
      onClose()
      return true
    })
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (actionMenuConv) {
          e.preventDefault()
          setActionMenuConv(null)
          return
        }
        if (!editingConvId) {
          e.preventDefault()
          onClose()
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      removeBack()
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [open, actionMenuConv, editingConvId, onClose])

  const recordSample = (samples: Array<{ x: number; t: number }>, x: number) => {
    const now = performance.now()
    samples.push({ x, t: now })
    while (samples.length > 5 && now - samples[0].t > 90) {
      samples.shift()
    }
  }

  const computeVelocity = (samples: Array<{ x: number; t: number }>): number => {
    if (samples.length < 2) return 0
    const first = samples[0]
    const last = samples[samples.length - 1]
    const dt = (last.t - first.t) / 1000
    if (dt <= 0.001) return 0
    return (last.x - first.x) / dt
  }

  const handlePanelPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!open || dragRef.current?.active || actionMenuConv) return
    const target = e.target as HTMLElement | null
    if (target?.closest('input, textarea')) return
    stopSpring()
    const width = getPanelWidth()
    dragRef.current = {
      active: true,
      mode: 'close',
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      startOffsetX: currentXRef.current,
      locked: null,
      width,
      samples: [{ x: e.clientX, t: performance.now() }],
    }
  }

  const handlePanelPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || !d.active || d.mode !== 'close' || d.pointerId !== e.pointerId) return
    const dx = e.clientX - d.startX
    const dy = e.clientY - d.startY

    if (!d.locked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return
      if (Math.abs(dy) > Math.abs(dx) * 0.9) {
        d.locked = 'y'
        d.active = false
        return
      }
      d.locked = 'x'
      clearLongPress()
      try {
        panelRef.current?.setPointerCapture(e.pointerId)
      } catch {
        // ignore if unsupported in jsdom
      }
    }

    if (d.locked !== 'x') return
    recordSample(d.samples, e.clientX)
    const rawX = d.startOffsetX + dx
    const tx = rawX > 0 ? rawX * 0.14 : Math.max(-d.width, rawX)
    applyPosition(tx, d.width)
  }

  const handlePanelPointerEnd = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || d.mode !== 'close' || d.pointerId !== e.pointerId) return
    const wasHorizontal = d.locked === 'x'
    const velocity = computeVelocity(d.samples)
    const tx = currentXRef.current
    const width = d.width
    dragRef.current = null
    try {
      if (panelRef.current?.hasPointerCapture(e.pointerId)) {
        panelRef.current.releasePointerCapture(e.pointerId)
      }
    } catch {
      // ignore
    }

    if (!wasHorizontal) return

    if (tx <= -width * 0.35 || velocity < -380) {
      skipNextPropAnimRef.current = true
      settleDrawer(false, velocity)
      onClose()
    } else {
      settleDrawer(true, velocity)
    }
  }

  // Left-edge swipe-to-open handlers
  const handleEdgePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (open || dragRef.current?.active) return
    stopSpring()
    setRendered(true)
    setDraggingEdge(true)
    const width = getPanelWidth()
    currentXRef.current = -width
    dragRef.current = {
      active: true,
      mode: 'open',
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      startOffsetX: -width,
      locked: null,
      width,
      samples: [{ x: e.clientX, t: performance.now() }],
    }
    try {
      e.currentTarget.setPointerCapture(e.pointerId)
    } catch {
      // ignore
    }
  }

  const handleEdgePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || !d.active || d.mode !== 'open' || d.pointerId !== e.pointerId) return
    const dx = e.clientX - d.startX
    const dy = e.clientY - d.startY
    const width = getPanelWidth()
    d.width = width

    if (!d.locked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return
      if (dx <= 0 || Math.abs(dy) > Math.abs(dx) * 0.9) {
        d.locked = 'y'
        d.active = false
        setDraggingEdge(false)
        setRendered(false)
        return
      }
      d.locked = 'x'
    }

    if (d.locked !== 'x') return
    recordSample(d.samples, e.clientX)
    const tx = Math.min(0, -width + dx)
    applyPosition(tx, width)
  }

  const handleEdgePointerEnd = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || d.mode !== 'open' || d.pointerId !== e.pointerId) return
    const wasHorizontal = d.locked === 'x'
    const dx = e.clientX - d.startX
    const velocity = computeVelocity(d.samples)
    const width = d.width
    dragRef.current = null
    try {
      if (e.currentTarget.hasPointerCapture(e.pointerId)) {
        e.currentTarget.releasePointerCapture(e.pointerId)
      }
    } catch {
      // ignore
    }

    setDraggingEdge(false)

    if (wasHorizontal && (dx >= width * 0.32 || velocity > 380)) {
      skipNextPropAnimRef.current = true
      settleDrawer(true, velocity)
      onOpen()
    } else {
      settleDrawer(false, velocity)
    }
  }

  const startRowLongPress = (conv: ConversationSummary, e: React.PointerEvent) => {
    clearLongPress()
    longPressTriggeredRef.current = null
    longPressStartRef.current = { id: conv.id, x: e.clientX, y: e.clientY }
    setPressingConvId(conv.id)
    longPressTimerRef.current = window.setTimeout(() => {
      longPressTimerRef.current = null
      longPressStartRef.current = null
      longPressTriggeredRef.current = conv.id
      setPressingConvId(null)
      triggerHaptic('light')
      setActionMenuConv(conv)
    }, LONG_PRESS_MS)
  }

  const moveRowLongPress = (e: React.PointerEvent) => {
    const start = longPressStartRef.current
    if (!start) return
    if (Math.hypot(e.clientX - start.x, e.clientY - start.y) > 10) {
      clearLongPress()
    }
  }

  const filtered = conversations.filter((c) =>
    !searchQuery.trim()
      ? true
      : c.title.toLowerCase().includes(searchQuery.trim().toLowerCase()),
  )
  const groups = groupConversationsByDate(filtered)

  return (
    <>
      {/* Left-edge swipe-to-open strip when drawer is closed */}
      {!open && (
        <div
          aria-hidden="true"
          onPointerDown={handleEdgePointerDown}
          onPointerMove={handleEdgePointerMove}
          onPointerUp={handleEdgePointerEnd}
          onPointerCancel={handleEdgePointerEnd}
          style={{ touchAction: 'pan-y' }}
          className="fixed left-0 top-14 bottom-16 w-5 z-30"
        />
      )}

      {rendered && (
        <Portal>
          <div
            role="dialog"
            aria-modal={open || draggingEdge ? true : undefined}
            aria-hidden={!(open || draggingEdge) ? true : undefined}
            aria-label="Conversations"
            className={`fixed inset-0 z-[60] flex ${
              open || draggingEdge ? 'pointer-events-auto' : 'pointer-events-none'
            }`}
          >
            <div
              ref={panelRef}
              onPointerDown={handlePanelPointerDown}
              onPointerMove={handlePanelPointerMove}
              onPointerUp={handlePanelPointerEnd}
              onPointerCancel={handlePanelPointerEnd}
              className="relative h-[100dvh] w-[min(320px,84vw)] bg-sidebar border-r border-white/[0.08] px-3.5 pt-safe pb-safe flex flex-col shadow-2xl will-change-transform"
            >
              {/* Header */}
              <div className="flex items-center justify-between pt-2 pb-3">
                <div className="flex items-center gap-2.5 pl-1">
                  <SundayLogo size={18} />
                  <span className="text-[16px] font-medium tracking-[-0.015em] text-foreground">
                    Sunday
                  </span>
                </div>
                <button
                  type="button"
                  onClick={onClose}
                  aria-label="Close drawer"
                  className="size-11 rounded-xl hover:bg-secondary/70 flex items-center justify-center text-muted-foreground hover:text-foreground transition-colors sunday-press"
                >
                  <X size={19} strokeWidth={1.6} />
                </button>
              </div>

              {/* Search & New Chat */}
              <div className="space-y-2 pb-3 shrink-0">
                <div className="relative flex items-center">
                  <Search
                    size={15}
                    className="absolute left-3.5 text-muted-foreground pointer-events-none"
                  />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => onSearchChange(e.target.value)}
                    placeholder="Search chats…"
                    aria-label="Search conversations"
                    enterKeyHint="search"
                    className="w-full min-h-[44px] rounded-2xl border border-border bg-card pl-10 pr-11 text-[16px] text-foreground placeholder:text-muted-foreground focus:border-white/[0.25] focus:outline-none"
                  />
                  {searchQuery && (
                    <button
                      type="button"
                      onClick={() => onSearchChange('')}
                      aria-label="Clear search"
                      className="absolute right-0 size-11 flex items-center justify-center text-muted-foreground hover:text-foreground rounded-2xl sunday-press"
                    >
                      <X size={15} />
                    </button>
                  )}
                </div>

                <button
                  type="button"
                  onClick={onNewChat}
                  className="w-full min-h-[44px] px-3.5 rounded-2xl border border-border bg-card/80 hover:bg-secondary text-[14px] font-medium text-foreground flex items-center gap-2.5 transition-colors sunday-press"
                >
                  <SquarePen size={16} strokeWidth={1.6} className="text-muted-foreground" />
                  <span>New chat</span>
                </button>

                {actionError && (
                  <div
                    role="alert"
                    className="rounded-xl border border-destructive/35 bg-destructive/15 px-3 py-2 text-[11.5px] text-destructive-foreground"
                  >
                    {actionError}
                  </div>
                )}
              </div>

              {/* Date-grouped chat list */}
              <div
                style={{ touchAction: 'pan-y' }}
                className="flex-1 min-h-0 overflow-y-auto overscroll-contain py-1 space-y-4"
              >
                {loading && conversations.length === 0 ? (
                  <div className="space-y-2" aria-label="Loading conversations">
                    <Skeleton className="h-11 w-full rounded-xl" />
                    <Skeleton className="h-11 w-full rounded-xl" />
                    <Skeleton className="h-11 w-full rounded-xl" />
                    <Skeleton className="h-11 w-5/6 rounded-xl" />
                  </div>
                ) : loadError && conversations.length === 0 ? (
                  <div className="rounded-xl border border-destructive/35 bg-destructive/10 p-3 space-y-2.5 text-xs text-destructive-foreground">
                    <div>{loadError}</div>
                    <button
                      type="button"
                      onClick={onRetryLoad}
                      className="min-h-[44px] px-3.5 rounded-xl border border-destructive/40 bg-destructive/20 font-mono text-[11px] inline-flex items-center gap-1.5 sunday-press"
                    >
                      <RefreshCw size={12} /> Retry
                    </button>
                  </div>
                ) : conversations.length === 0 ? (
                  <div className="text-[13px] text-muted-foreground px-2 py-6 text-center">
                    No conversations yet.
                  </div>
                ) : groups.length === 0 ? (
                  <div className="text-[13px] text-muted-foreground px-2 py-6 text-center">
                    No matching conversations.
                  </div>
                ) : (
                  groups.map((group) => (
                    <div key={group.label} className="space-y-0.5">
                      <div className="px-2.5 pb-1 font-mono text-[10.5px] uppercase tracking-wider text-muted-foreground">
                        {group.label}
                      </div>
                      {group.items.map((c) => {
                        const isActive = c.id === activeConversationId
                        const isEditing = editingConvId === c.id
                        const isConfirmingDelete = confirmDeleteConvId === c.id
                        const isBusy = actionBusyId === c.id
                        const isPressing = pressingConvId === c.id
                        return (
                          <div
                            key={c.id}
                            className={`rounded-xl transition-colors ${
                              isActive
                                ? 'bg-secondary text-foreground'
                                : 'hover:bg-secondary/50 text-secondary-foreground'
                            }`}
                          >
                            {isEditing ? (
                              <div className="p-1.5 flex items-center gap-1">
                                <input
                                  type="text"
                                  value={editingConvTitle}
                                  onChange={(e) => onEditingTitleChange(e.target.value)}
                                  onKeyDown={(e) => {
                                    if (e.key === 'Enter') {
                                      e.preventDefault()
                                      onSaveRename(c.id)
                                    } else if (e.key === 'Escape') {
                                      e.stopPropagation()
                                      onCancelRename()
                                    }
                                  }}
                                  aria-label="Rename conversation title"
                                  autoFocus
                                  className="flex-1 min-w-0 min-h-[44px] rounded-xl border border-border bg-background px-2.5 text-[16px] text-foreground focus:border-white/[0.25] focus:outline-none"
                                />
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => onSaveRename(c.id)}
                                  aria-label="Save conversation title"
                                  className="size-11 rounded-xl bg-card border border-border text-positive hover:bg-secondary disabled:opacity-45 flex items-center justify-center shrink-0 sunday-press"
                                >
                                  <Check size={15} />
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={onCancelRename}
                                  aria-label="Cancel rename"
                                  className="size-11 rounded-xl bg-card border border-border text-muted-foreground hover:text-foreground hover:bg-secondary flex items-center justify-center shrink-0 sunday-press"
                                >
                                  <X size={15} />
                                </button>
                              </div>
                            ) : (
                              <div className="relative flex items-center">
                                <button
                                  type="button"
                                  onPointerDown={(e) => startRowLongPress(c, e)}
                                  onPointerMove={moveRowLongPress}
                                  onPointerUp={clearLongPress}
                                  onPointerCancel={clearLongPress}
                                  onContextMenu={(e) => {
                                    e.preventDefault()
                                    clearLongPress()
                                    triggerHaptic('light')
                                    setActionMenuConv(c)
                                  }}
                                  onClick={() => {
                                    if (longPressTriggeredRef.current === c.id) {
                                      longPressTriggeredRef.current = null
                                      return
                                    }
                                    onSelectConversation(c)
                                  }}
                                  className={`w-full min-h-[44px] px-2.5 py-2 rounded-xl flex items-center justify-between gap-2 text-left transition-[transform,background-color] duration-150 ${
                                    isPressing ? 'scale-[0.98] bg-secondary/80' : ''
                                  }`}
                                >
                                  <span className="text-[14px] font-medium truncate text-foreground">
                                    {c.title}
                                  </span>
                                  {c.updated_at && (
                                    <span className="font-mono text-[10.5px] text-muted-foreground shrink-0">
                                      {formatTime(c.updated_at)}
                                    </span>
                                  )}
                                </button>

                                {/* Accessible keyboard/screen-reader triggers */}
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => onStartRename(c)}
                                  aria-label={`Rename ${c.title}`}
                                  className="sr-only focus:not-sr-only focus:size-11 focus:rounded-xl focus:bg-secondary focus:text-foreground focus:flex focus:items-center focus:justify-center"
                                >
                                  Rename
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() =>
                                    onToggleConfirmDelete(isConfirmingDelete ? null : c.id)
                                  }
                                  aria-label={`Delete ${c.title}`}
                                  className="sr-only focus:not-sr-only focus:size-11 focus:rounded-xl focus:bg-destructive/20 focus:text-destructive-foreground focus:flex focus:items-center focus:justify-center"
                                >
                                  Delete
                                </button>
                              </div>
                            )}

                            {isConfirmingDelete && (
                              <div className="px-2.5 pb-2 pt-1.5 flex items-center justify-between gap-2 border-t border-border">
                                <span className="text-[11.5px] text-destructive-foreground">
                                  Delete chat?
                                </span>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => onDeleteConversation(c.id)}
                                    className="min-h-[44px] px-3.5 rounded-xl bg-destructive/25 border border-destructive/40 hover:bg-destructive/40 text-xs font-medium text-destructive-foreground disabled:opacity-45 sunday-press"
                                  >
                                    {isBusy ? 'Deleting…' : 'Delete'}
                                  </button>
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => onToggleConfirmDelete(null)}
                                    className="min-h-[44px] px-3.5 rounded-xl bg-secondary border border-border text-xs text-secondary-foreground hover:text-foreground sunday-press"
                                  >
                                    Cancel
                                  </button>
                                </div>
                              </div>
                            )}
                          </div>
                        )
                      })}
                    </div>
                  ))
                )}
              </div>

              {/* Long-press action sheet inside drawer */}
              <BottomSheet
                open={Boolean(actionMenuConv)}
                onClose={() => setActionMenuConv(null)}
                ariaLabel="Conversation actions"
                role="menu"
                portal={false}
                zIndexClass="z-20"
                panelClassName="px-3.5"
              >
                {activeActionConv && (
                  <div className="space-y-1.5">
                    <div className="px-2 pb-1.5 text-[12.5px] font-medium text-muted-foreground truncate">
                      {activeActionConv.title}
                    </div>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        const target = activeActionConv
                        setActionMenuConv(null)
                        onStartRename(target)
                      }}
                      className="w-full min-h-[44px] px-3.5 rounded-2xl hover:bg-secondary text-left text-[15px] text-foreground flex items-center gap-3 transition-colors sunday-press"
                    >
                      <Pencil size={16} className="text-muted-foreground" />
                      <span>Rename</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        const target = activeActionConv
                        setActionMenuConv(null)
                        onToggleConfirmDelete(target.id)
                      }}
                      className="w-full min-h-[44px] px-3.5 rounded-2xl hover:bg-destructive/15 text-left text-[15px] text-destructive-foreground flex items-center gap-3 transition-colors sunday-press"
                    >
                      <Trash2 size={16} className="text-destructive" />
                      <span>Delete</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => setActionMenuConv(null)}
                      className="w-full min-h-[44px] px-3.5 rounded-2xl bg-secondary/70 hover:bg-secondary text-center text-[14px] font-medium text-secondary-foreground transition-colors sunday-press"
                    >
                      Cancel
                    </button>
                  </div>
                )}
              </BottomSheet>
            </div>

            <div
              ref={backdropRef}
              onClick={onClose}
              className="flex-1 bg-black/65"
            />
          </div>
        </Portal>
      )}
    </>
  )
}
