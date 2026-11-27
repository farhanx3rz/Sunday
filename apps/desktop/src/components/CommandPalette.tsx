import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Command,
  Cpu,
  LayoutDashboard,
  ListChecks,
  Lock,
  LockOpen,
  Radio,
  RefreshCw,
  Search,
  Share2,
  ShieldCheck,
  Sparkles,
  Terminal,
  X,
} from 'lucide-react'
import { useSpringEntrance, useStaggerReveal } from '../lib/animeMotion'
import type { NavSection } from '../types'

export interface CommandPaletteAction {
  id: string
  label: string
  hint: string
  group: 'Navigate' | 'System' | 'Actions'
  icon: React.ReactNode
  onRun: () => void
}

interface CommandPaletteProps {
  open: boolean
  onClose: () => void
  onNavigate: (section: NavSection) => void
  onFocusCommand: () => void
  onToggleAlwaysOn: () => void
  alwaysOn: boolean
  offlineLocked: boolean
  onToggleOfflineLock: () => void
  onRefreshHealth: () => void
  onOpenOnlineModal: () => void
  visualizerVersion: 'v1' | 'v2'
  onToggleVisualizerVersion: () => void
}

export const CommandPalette: React.FC<CommandPaletteProps> = ({
  open,
  onClose,
  onNavigate,
  onFocusCommand,
  onToggleAlwaysOn,
  alwaysOn,
  offlineLocked,
  onToggleOfflineLock,
  onRefreshHealth,
  onOpenOnlineModal,
  visualizerVersion,
  onToggleVisualizerVersion,
}) => {
  const [query, setQuery] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)
  const listRef = useRef<HTMLDivElement>(null)

  useSpringEntrance(dialogRef, open, { fromScale: 0.95, fromY: -10, duration: 340, bounce: 0.2 })
  useStaggerReveal(listRef, '[data-palette-row]', [open], {
    fromY: 6,
    fromScale: 0.99,
    staggerMs: 16,
    duration: 240,
  })

  const actions = useMemo<CommandPaletteAction[]>(() => [
    {
      id: 'nav-dashboard',
      label: 'Go to Dashboard',
      hint: 'Overview, visualizer & assistant chat',
      group: 'Navigate',
      icon: <LayoutDashboard size={15} strokeWidth={1.5} />,
      onRun: () => onNavigate('dashboard'),
    },
    {
      id: 'nav-tasks',
      label: 'Go to Tasks & Orchestrator',
      hint: 'Queue, live activity & execution stages',
      group: 'Navigate',
      icon: <ListChecks size={15} strokeWidth={1.5} />,
      onRun: () => onNavigate('tasks'),
    },
    {
      id: 'nav-memory',
      label: 'Go to Memory Graph',
      hint: 'Interactive knowledge graph & Hermes blocks',
      group: 'Navigate',
      icon: <Share2 size={15} strokeWidth={1.5} />,
      onRun: () => onNavigate('memory'),
    },
    {
      id: 'nav-models',
      label: 'Go to Models & Routing',
      hint: 'Gateway preview, local/cloud catalog & health',
      group: 'Navigate',
      icon: <Cpu size={15} strokeWidth={1.5} />,
      onRun: () => onNavigate('models'),
    },
    {
      id: 'nav-orb',
      label: 'Go to Orb Settings',
      hint: 'Wake word, Hold-to-Talk, speed pipeline & shortcuts',
      group: 'Navigate',
      icon: <Radio size={15} strokeWidth={1.5} />,
      onRun: () => onNavigate('orb'),
    },
    {
      id: 'nav-security',
      label: 'Go to System & Security',
      hint: 'Offline lock, paired devices & diagnostics',
      group: 'Navigate',
      icon: <ShieldCheck size={15} strokeWidth={1.5} />,
      onRun: () => onNavigate('security'),
    },
    {
      id: 'act-command',
      label: 'Issue New Orchestrator Task',
      hint: 'Jump to command input',
      group: 'Actions',
      icon: <Terminal size={15} strokeWidth={1.5} />,
      onRun: onFocusCommand,
    },
    {
      id: 'act-health',
      label: 'Refresh Model & Runtime Health',
      hint: 'Check Ollama & Bonsai endpoints',
      group: 'Actions',
      icon: <RefreshCw size={15} strokeWidth={1.5} />,
      onRun: onRefreshHealth,
    },
    {
      id: 'act-online',
      label: 'Configure Online Providers',
      hint: 'Manage Grok, Gemini, or DeepSeek API keys',
      group: 'Actions',
      icon: <Sparkles size={15} strokeWidth={1.5} />,
      onRun: onOpenOnlineModal,
    },
    {
      id: 'sys-always-on',
      label: alwaysOn ? 'Turn Always-On Wake Mode OFF' : 'Turn Always-On Wake Mode ON',
      hint: 'Toggle hands-free wake word & orb',
      group: 'System',
      icon: <Radio size={15} strokeWidth={1.5} />,
      onRun: onToggleAlwaysOn,
    },
    {
      id: 'sys-lock',
      label: offlineLocked ? 'Unlock Offline Lock...' : 'Enable Offline Lock',
      hint: offlineLocked ? 'Re-enable external cloud egress' : 'Block all external cloud requests',
      group: 'System',
      icon: offlineLocked ? <LockOpen size={15} strokeWidth={1.5} /> : <Lock size={15} strokeWidth={1.5} />,
      onRun: onToggleOfflineLock,
    },
    {
      id: 'sys-viz',
      label: visualizerVersion === 'v2' ? 'Switch to Classic Visualizer (V1)' : 'Switch to Enhanced Visualizer (V2)',
      hint: `Currently using ${visualizerVersion.toUpperCase()}`,
      group: 'System',
      icon: <Command size={15} strokeWidth={1.5} />,
      onRun: onToggleVisualizerVersion,
    },
  ], [
    alwaysOn,
    offlineLocked,
    visualizerVersion,
    onNavigate,
    onFocusCommand,
    onRefreshHealth,
    onOpenOnlineModal,
    onToggleAlwaysOn,
    onToggleOfflineLock,
    onToggleVisualizerVersion,
  ])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return actions
    return actions.filter(
      (a) =>
        a.label.toLowerCase().includes(q) ||
        a.hint.toLowerCase().includes(q) ||
        a.group.toLowerCase().includes(q),
    )
  }, [actions, query])

  useEffect(() => {
    if (open) {
      setQuery('')
      setSelectedIndex(0)
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }, [open])

  useEffect(() => {
    if (selectedIndex >= filtered.length) {
      setSelectedIndex(Math.max(0, filtered.length - 1))
    }
  }, [filtered.length, selectedIndex])

  if (!open) return null

  const runAction = (action: CommandPaletteAction | undefined) => {
    if (!action) return
    onClose()
    action.onRun()
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center pt-[14vh] bg-black/70 backdrop-blur-sm p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="Global Command Palette"
    >
      <div
        ref={dialogRef}
        className="w-full max-w-lg rounded-xl border border-border bg-card shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.preventDefault()
            onClose()
          } else if (e.key === 'ArrowDown') {
            e.preventDefault()
            setSelectedIndex((i) => (filtered.length > 0 ? (i + 1) % filtered.length : 0))
          } else if (e.key === 'ArrowUp') {
            e.preventDefault()
            setSelectedIndex((i) => (filtered.length > 0 ? (i - 1 + filtered.length) % filtered.length : 0))
          } else if (e.key === 'Enter') {
            e.preventDefault()
            runAction(filtered[selectedIndex])
          }
        }}
      >
        <div className="flex items-center gap-2.5 px-4 h-12 border-b border-border bg-background/60">
          <Search size={15} strokeWidth={1.5} className="text-muted-foreground shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value)
              setSelectedIndex(0)
            }}
            placeholder="Jump to screen, toggle mode, or run action..."
            className="flex-1 bg-transparent text-[13.5px] text-foreground placeholder:text-muted-foreground outline-none"
          />
          <button
            type="button"
            onClick={onClose}
            aria-label="Close command palette"
            className="sunday-icon-btn !size-7"
          >
            <X size={14} strokeWidth={1.5} />
          </button>
        </div>

        <div ref={listRef} className="max-h-80 overflow-y-auto p-1.5 space-y-0.5">
          {filtered.length === 0 ? (
            <div className="py-8 px-4 text-center text-[13px] text-muted-foreground">
              No matching commands for &ldquo;{query}&rdquo;.
            </div>
          ) : (
            filtered.map((item, idx) => {
              const active = idx === selectedIndex
              return (
                <button
                  key={item.id}
                  data-palette-row
                  type="button"
                  onMouseEnter={() => setSelectedIndex(idx)}
                  onClick={() => runAction(item)}
                  className={`w-full flex items-center justify-between gap-3 px-3 py-2 rounded-lg text-left transition-colors cursor-pointer ${
                    active ? 'bg-secondary text-foreground' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className={active ? 'text-[#f5a623]' : 'text-muted-foreground'}>{item.icon}</span>
                    <div className="min-w-0">
                      <div className="text-[13px] font-medium text-foreground truncate">{item.label}</div>
                      <div className="text-[11.5px] text-muted-foreground truncate">{item.hint}</div>
                    </div>
                  </div>
                  <span className="text-[10.5px] font-mono text-muted-foreground/80 px-1.5 py-0.5 rounded bg-background/70 border border-border shrink-0">
                    {item.group}
                  </span>
                </button>
              )
            })
          )}
        </div>

        <div className="px-4 py-2 border-t border-border bg-sidebar flex items-center justify-between text-[11px] text-muted-foreground">
          <span>↑↓ Navigate · Enter Run</span>
          <span>Esc Close</span>
        </div>
      </div>
    </div>
  )
}
