import React, { useEffect, useRef } from 'react'
import {
  ChevronLeft,
  ChevronRight,
  Cpu,
  LayoutDashboard,
  ListChecks,
  Radio,
  Share2,
  ShieldCheck,
} from 'lucide-react'
import { pulseElement, safeAnimate } from '../lib/animeMotion'
import { Spotlight, TextMorph, TextShimmer } from './motion-primitives'
import type { Mode, NavSection, OfflineLock } from '../types'

interface SidebarProps {
  activeSection: NavSection
  onSelectSection: (section: NavSection) => void
  collapsed: boolean
  onToggleCollapse: () => void
  connected: boolean
  authenticated: boolean
  intelligenceMode?: 'local' | 'online'
  activeProvider?: string | null
  mode: Mode | null
  offlineLock: OfflineLock | null
  runningTasks: number
}

const PROVIDER_DISPLAY: Record<string, string> = {
  grok: 'Grok xAI',
  xai: 'Grok xAI',
  deepseek: 'DeepSeek',
  gemini: 'Gemini',
  google: 'Gemini',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  openrouter: 'OpenRouter',
}

function formatProviderLabel(provider?: string | null): string {
  const clean = (provider || '').trim()
  if (!clean) return 'Grok xAI'
  const mapped = PROVIDER_DISPLAY[clean.toLowerCase()]
  if (mapped) return mapped
  return clean.charAt(0).toUpperCase() + clean.slice(1)
}

const NAV_ITEMS: Array<{ id: NavSection; label: string; icon: React.FC<{ size?: number; className?: string }> }> = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'tasks', label: 'Tasks', icon: ListChecks },
  { id: 'memory', label: 'Memory Graph', icon: Share2 },
  { id: 'models', label: 'Models & Routing', icon: Cpu },
  { id: 'orb', label: 'Orb Settings', icon: Radio },
  { id: 'security', label: 'System & Security', icon: ShieldCheck },
]

/** Sunday's mark: official app logo. */
export const SundayBrandMark: React.FC<{ size?: number }> = ({ size = 28 }) => (
  <img
    src="/logo.png"
    alt=""
    width={size}
    height={size}
    aria-hidden="true"
    style={{ width: size, height: size }}
    className="rounded-lg shrink-0 object-cover shadow-sm"
  />
)

export const Sidebar: React.FC<SidebarProps> = React.memo(({
  activeSection,
  onSelectSection,
  collapsed,
  onToggleCollapse,
  connected,
  authenticated,
  intelligenceMode = 'local',
  activeProvider,
  mode,
  offlineLock,
  runningTasks,
}) => {
  const navRef = useRef<HTMLElement>(null)

  useEffect(() => {
    const indicator = navRef.current?.querySelector('[data-active-indicator]') as HTMLElement | null
    if (!indicator) return
    safeAnimate(indicator, {
      scaleY: [0.25, 1],
      opacity: [0, 1],
      duration: 360,
    })
  }, [activeSection, collapsed])
  const statusLabel = !connected
    ? 'Backend Offline'
    : offlineLock === 'locked' && intelligenceMode === 'online'
    ? 'Online Core Powered Down'
    : offlineLock === 'locked'
    ? 'Offline Lock'
    : runningTasks > 0
    ? 'Sunday Executing'
    : intelligenceMode === 'online'
    ? 'Online Core Active'
    : authenticated
    ? 'Sunday Active'
    : 'Auth Required'

  const statusSub = !connected
    ? 'Reconnecting to backend'
    : offlineLock === 'locked' && intelligenceMode === 'online'
    ? mode === 'auto'
      ? 'Auto mode · Offline Lock'
      : 'Online mode · Offline Lock'
    : offlineLock === 'locked'
    ? 'Cloud egress blocked'
    : runningTasks > 0
    ? `${runningTasks} active task${runningTasks > 1 ? 's' : ''}`
    : intelligenceMode === 'online'
    ? mode === 'auto'
      ? `Auto mode · Online (${formatProviderLabel(activeProvider)})`
      : `Online mode (${formatProviderLabel(activeProvider)})`
    : `${(mode || 'local').charAt(0).toUpperCase()}${(mode || 'local').slice(1)} mode`

  const dotClass = !connected
    ? 'bg-[#e5484d]'
    : offlineLock === 'locked' && intelligenceMode === 'online'
    ? 'bg-sky-400/50'
    : offlineLock === 'locked'
    ? 'bg-[#f5a623]'
    : runningTasks > 0
    ? intelligenceMode === 'online'
      ? 'bg-sky-400'
      : 'bg-[#f5a623]'
    : intelligenceMode === 'online'
    ? 'bg-sky-400'
    : 'bg-[#4cc38a]'

  return (
    <aside
      className={`obsidian-rail my-3 ml-3 rounded-2xl flex flex-col justify-between shrink-0 transition-[width] duration-200 ease-sunday self-start sticky top-3 min-h-[calc(100vh-1.5rem)] ${
        collapsed ? 'w-[70px]' : 'w-[244px]'
      }`}
      aria-label="Primary Navigation"
    >
      <div>
        <div className={`h-15 py-3.5 border-b border-white/[0.08] flex items-center ${collapsed ? 'justify-center px-2' : 'justify-between pl-4 pr-3'}`}>
          <div
            className="flex items-center gap-2.5 overflow-hidden cursor-pointer"
            onClick={(e) => pulseElement(e.currentTarget)}
          >
            <SundayBrandMark size={26} />
            {!collapsed && (
              <div className="flex items-center gap-2">
                <span className="text-[15px] font-semibold tracking-[-0.015em] text-foreground">Sunday</span>
                <span className="obsidian-badge border-[#f5a623]/30 bg-[#f5a623]/10">
                  <span className="kokonut-shimmer-text font-mono text-[9.5px] font-semibold uppercase tracking-[0.08em]">
                    Studio
                  </span>
                </span>
              </div>
            )}
          </div>
          {!collapsed && (
            <button
              type="button"
              onClick={onToggleCollapse}
              className="sunday-icon-btn"
              aria-label="Collapse sidebar"
              title="Collapse sidebar"
            >
              <ChevronLeft size={16} strokeWidth={1.5} />
            </button>
          )}
        </div>

        {collapsed && (
          <div className="flex justify-center py-2.5 border-b border-white/[0.06]">
            <button
              type="button"
              onClick={onToggleCollapse}
              className="sunday-icon-btn"
              aria-label="Expand sidebar"
              title="Expand sidebar"
            >
              <ChevronRight size={16} strokeWidth={1.5} />
            </button>
          </div>
        )}

        <nav ref={navRef} className={`${collapsed ? 'px-2' : 'px-3'} pt-3.5 flex flex-col gap-1.5`} aria-label="Dashboard sections">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon
            const active = activeSection === item.id
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelectSection(item.id)}
                title={collapsed ? item.label : undefined}
                aria-label={collapsed ? item.label : undefined}
                aria-current={active ? 'page' : undefined}
                className={`relative w-full h-10 flex items-center gap-2.5 rounded-xl text-[13.5px] font-medium transition-[background-color,color,border-color,transform] duration-150 ease-sunday cursor-pointer active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                  collapsed ? 'justify-center px-0' : 'px-3'
                } ${
                  active
                    ? 'bg-white/[0.085] text-foreground border border-white/[0.12] shadow-[inset_0_1px_0_rgba(255,255,255,0.1)]'
                    : 'border border-transparent text-muted-foreground hover:text-foreground hover:bg-white/[0.04]'
                }`}
              >
                {active && !collapsed && (
                  <span
                    data-active-indicator
                    className={`absolute left-1 top-1/2 h-4 w-[2.5px] -translate-y-1/2 rounded-full ${
                      intelligenceMode === 'online'
                        ? 'bg-sky-400 shadow-[0_0_8px_rgba(56,189,248,0.65)]'
                        : 'bg-[#f5a623] shadow-[0_0_8px_rgba(245,166,35,0.65)]'
                    }`}
                    aria-hidden="true"
                  />
                )}
                <Icon
                  size={16}
                  strokeWidth={1.5}
                  className={
                    active
                      ? intelligenceMode === 'online'
                        ? 'text-sky-400 shrink-0'
                        : 'text-[#f5a623] shrink-0'
                      : 'text-muted-foreground shrink-0'
                  }
                />
                {!collapsed && <span className="truncate flex-1 text-left">{item.label}</span>}
                {!collapsed && item.id === 'tasks' && runningTasks > 0 && (
                  <span className="px-1.5 py-0.5 rounded-md bg-[#f5a623]/15 border border-[#f5a623]/30 font-mono text-[10px] text-[#f5a623] tabular-nums">
                    {runningTasks}
                  </span>
                )}
              </button>
            )
          })}
        </nav>
      </div>

      <div className={collapsed ? 'p-3 flex justify-center border-t border-white/[0.07]' : 'p-3.5 border-t border-white/[0.07]'}>
        {collapsed ? (
          <span className={`size-2.5 rounded-full ${dotClass}`} title={`${statusLabel} · ${statusSub}`} />
        ) : (
          <div className="relative overflow-hidden flex items-start gap-2.5 rounded-xl bg-black/40 border border-white/[0.08] p-3 shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]">
            <Spotlight size={150} className="from-white/10 via-white/5 to-transparent" />
            <span className={`mt-[5px] size-2 shrink-0 rounded-full ${dotClass}`} />
            <div className="min-w-0">
              <div className="text-[12.5px] font-medium text-foreground">
                {runningTasks > 0 ? (
                  <TextShimmer as="span" duration={1.8} className="[--base-color:#f5a623] [--base-gradient-color:#ffffff]">
                    {statusLabel}
                  </TextShimmer>
                ) : (
                  <TextMorph as="span">{statusLabel}</TextMorph>
                )}
              </div>
              <div className="text-[11.5px] text-muted-foreground truncate mt-0.5">{statusSub}</div>
            </div>
          </div>
        )}
      </div>
    </aside>
  )
})
