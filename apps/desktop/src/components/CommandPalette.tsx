import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Cloud,
  Command,
  Cpu,
  LayoutDashboard,
  ListChecks,
  Lock,
  LockOpen,
  Radar,
  Radio,
  RefreshCw,
  Search,
  Share2,
  ShieldCheck,
  Terminal,
  X,
} from 'lucide-react'
import { cn } from '../lib/utils'
import { Dialog, DialogContent, DialogTitle } from './ui/dialog'
import { Button } from './ui/button'
import { Kbd } from './ui/kbd'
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

  const actions = useMemo<CommandPaletteAction[]>(
    () => [
      {
        id: 'nav-dashboard',
        label: 'Go to Dashboard',
        hint: 'Overview, instrument stage & assistant',
        group: 'Navigate',
        icon: <LayoutDashboard size={16} strokeWidth={1.5} />,
        onRun: () => onNavigate('dashboard'),
      },
      {
        id: 'nav-tasks',
        label: 'Go to Tasks & Orchestrator',
        hint: 'Queue, live activity & execution stages',
        group: 'Navigate',
        icon: <ListChecks size={16} strokeWidth={1.5} />,
        onRun: () => onNavigate('tasks'),
      },
      {
        id: 'nav-memory',
        label: 'Go to Memory',
        hint: 'Knowledge graph, distribution & memory blocks',
        group: 'Navigate',
        icon: <Share2 size={16} strokeWidth={1.5} />,
        onRun: () => onNavigate('memory'),
      },
      {
        id: 'nav-models',
        label: 'Go to Models & Routing',
        hint: 'Gateway preview, local/cloud catalog & health',
        group: 'Navigate',
        icon: <Cpu size={16} strokeWidth={1.5} />,
        onRun: () => onNavigate('models'),
      },
      {
        id: 'nav-orb',
        label: 'Go to Orb Settings',
        hint: 'Wake word, Hold-to-Talk, speed pipeline & shortcuts',
        group: 'Navigate',
        icon: <Radio size={16} strokeWidth={1.5} />,
        onRun: () => onNavigate('orb'),
      },
      {
        id: 'nav-security',
        label: 'Go to System & Security',
        hint: 'Offline lock, paired devices & telemetry',
        group: 'Navigate',
        icon: <ShieldCheck size={16} strokeWidth={1.5} />,
        onRun: () => onNavigate('security'),
      },
      {
        id: 'act-command',
        label: 'Issue New Orchestrator Task',
        hint: 'Jump to command input',
        group: 'Actions',
        icon: <Terminal size={16} strokeWidth={1.5} />,
        onRun: onFocusCommand,
      },
      {
        id: 'act-health',
        label: 'Refresh Model & Runtime Health',
        hint: 'Check Ollama & local model endpoints',
        group: 'Actions',
        icon: <RefreshCw size={16} strokeWidth={1.5} />,
        onRun: onRefreshHealth,
      },
      {
        id: 'act-online',
        label: 'Configure Online Providers',
        hint: 'Manage Grok, Gemini, DeepSeek, NVIDIA, or My GPU keys',
        group: 'Actions',
        icon: <Cloud size={16} strokeWidth={1.5} />,
        onRun: onOpenOnlineModal,
      },
      {
        id: 'sys-always-on',
        label: alwaysOn ? 'Turn Always-On Wake Mode Off' : 'Turn Always-On Wake Mode On',
        hint: 'Toggle hands-free wake word & orb',
        group: 'System',
        icon: <Radio size={16} strokeWidth={1.5} />,
        onRun: onToggleAlwaysOn,
      },
      {
        id: 'sys-lock',
        label: offlineLocked ? 'Unlock Offline Lock...' : 'Enable Offline Lock',
        hint: offlineLocked ? 'Re-enable external cloud requests' : 'Block all external cloud requests',
        group: 'System',
        icon: offlineLocked ? (
          <LockOpen size={16} strokeWidth={1.5} />
        ) : (
          <Lock size={16} strokeWidth={1.5} />
        ),
        onRun: onToggleOfflineLock,
      },
      {
        id: 'sys-viz',
        label:
          visualizerVersion === 'v2'
            ? 'Switch to Classic Visualizer (V1)'
            : 'Switch to Standard Visualizer (V2)',
        hint: `Currently using ${visualizerVersion.toUpperCase()}`,
        group: 'System',
        icon: <Command size={16} strokeWidth={1.5} />,
        onRun: onToggleVisualizerVersion,
      },
    ],
    [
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
    ],
  )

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

  const runAction = (action: CommandPaletteAction | undefined) => {
    if (!action) return
    onClose()
    action.onRun()
  }

  return (
    <Dialog open={open} onOpenChange={(next) => (!next ? onClose() : undefined)}>
      <DialogContent
        showClose={false}
        className="max-w-lg p-0 overflow-hidden"
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') {
            e.preventDefault()
            setSelectedIndex((i) => (filtered.length > 0 ? (i + 1) % filtered.length : 0))
          } else if (e.key === 'ArrowUp') {
            e.preventDefault()
            setSelectedIndex((i) =>
              filtered.length > 0 ? (i - 1 + filtered.length) % filtered.length : 0,
            )
          } else if (e.key === 'Enter') {
            e.preventDefault()
            runAction(filtered[selectedIndex])
          }
        }}
      >
        <DialogTitle className="sr-only">Global Command Palette</DialogTitle>
        <div className="flex items-center gap-2.5 px-4 h-12 border-b border-border bg-sidebar">
          <Search size={16} strokeWidth={1.5} className="text-muted-foreground shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value)
              setSelectedIndex(0)
            }}
            placeholder="Jump to screen, toggle mode, or run action"
            aria-label="Search commands"
            className="flex-1 bg-transparent text-[13.5px] text-foreground placeholder:text-muted-foreground outline-none"
          />
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={onClose}
            aria-label="Close command palette"
          >
            <X size={16} strokeWidth={1.5} />
          </Button>
        </div>

        <div className="max-h-80 overflow-y-auto p-1.5 flex flex-col gap-0.5">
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
                  className={cn(
                    'w-full flex items-center justify-between gap-3 px-3 py-2 rounded-lg text-left transition-colors duration-100 cursor-pointer',
                    active
                      ? 'bg-secondary text-foreground'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className={cn('shrink-0', active ? 'text-accent' : 'text-muted-foreground')}>
                      {item.icon}
                    </span>
                    <div className="min-w-0">
                      <div className="text-[13px] font-medium text-foreground truncate">
                        {item.label}
                      </div>
                      <div className="text-[12px] text-muted-foreground truncate">{item.hint}</div>
                    </div>
                  </div>
                  <span className="font-mono text-[11.5px] text-muted-foreground px-2 py-0.5 rounded bg-sidebar border border-border shrink-0">
                    {item.group}
                  </span>
                </button>
              )
            })
          )}
        </div>

        <div className="px-4 py-2 border-t border-border bg-sidebar flex items-center justify-between text-[12px] text-muted-foreground">
          <span className="flex items-center gap-2">
            <Kbd>↑↓</Kbd> Navigate
            <Kbd>Enter</Kbd> Run
          </span>
          <span className="flex items-center gap-1.5">
            <Kbd>Esc</Kbd> Close
          </span>
        </div>
      </DialogContent>
    </Dialog>
  )
}
