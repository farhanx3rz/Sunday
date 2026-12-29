import React from 'react'
import {
  ChevronLeft,
  ChevronRight,
  Cpu,
  LayoutDashboard,
  ListChecks,
  Monitor,
  Radar,
  Radio,
  Share2,
  ShieldCheck,
} from 'lucide-react'
import { cn } from '../lib/utils'
import { Button } from './ui/button'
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
  my_gpu: 'My GPU',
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

const NAV_ITEMS: Array<{
  id: NavSection
  label: string
  icon: React.FC<{ size?: number | string; strokeWidth?: number | string; className?: string }>
}> = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'tasks', label: 'Tasks', icon: ListChecks },
  { id: 'live', label: 'Live View', icon: Monitor },
  { id: 'memory', label: 'Memory Graph', icon: Share2 },
  { id: 'models', label: 'Models & Routing', icon: Cpu },
  { id: 'orb', label: 'Voice & Orb', icon: Radio },
  { id: 'security', label: 'System & Security', icon: ShieldCheck },
]

/** Sunday's mark: official app logo. */
export const SundayBrandMark: React.FC<{ size?: number; tone?: 'local' | 'online' | 'neutral' }> = ({
  size = 28,
}) => (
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

const DESKTOP_APP_VERSION = typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '1.1.0'

export const Sidebar: React.FC<SidebarProps> = React.memo(
  ({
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
    const statusLabel = !connected
      ? 'Backend offline'
      : offlineLock === 'locked' && intelligenceMode === 'online'
        ? 'Online Core Powered Down'
        : offlineLock === 'locked'
          ? 'Offline lock'
          : runningTasks > 0
            ? 'Executing'
            : intelligenceMode === 'online'
              ? 'Online active'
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
      ? 'bg-destructive'
      : offlineLock === 'locked' && intelligenceMode === 'online'
        ? 'bg-online/50'
        : offlineLock === 'locked'
          ? 'bg-accent'
          : runningTasks > 0
            ? intelligenceMode === 'online'
              ? 'bg-online'
              : 'bg-accent'
            : intelligenceMode === 'online'
              ? 'bg-online'
              : 'bg-positive'

    return (
      <aside
        className={cn(
          'bg-sidebar border-r border-border flex flex-col justify-between shrink-0 transition-[width] duration-200 ease-sunday self-stretch sticky top-0 h-screen',
          collapsed ? 'w-16' : 'w-[244px]',
        )}
        aria-label="Primary Navigation"
      >
        <div className="flex flex-col">
          <div
            className={cn(
              'h-14 border-b border-border flex items-center',
              collapsed ? 'justify-center px-2' : 'justify-between px-4',
            )}
          >
            <div className="flex items-center gap-2.5 min-w-0">
              <SundayBrandMark size={24} tone={intelligenceMode} />
              {!collapsed && (
                <span className="text-[15px] font-medium text-foreground truncate">Sunday</span>
              )}
            </div>
            {!collapsed && (
              <Button
                variant="ghost"
                size="icon"
                onClick={onToggleCollapse}
                aria-label="Collapse sidebar"
                title="Collapse sidebar"
              >
                <ChevronLeft size={16} strokeWidth={1.5} />
              </Button>
            )}
          </div>

          {collapsed && (
            <div className="flex justify-center py-2 border-b border-border">
              <Button
                variant="ghost"
                size="icon"
                onClick={onToggleCollapse}
                aria-label="Expand sidebar"
                title="Expand sidebar"
              >
                <ChevronRight size={16} strokeWidth={1.5} />
              </Button>
            </div>
          )}

          <nav
            className={cn('pt-3 flex flex-col gap-1', collapsed ? 'px-2' : 'px-3')}
            aria-label="Dashboard sections"
          >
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
                  className={cn(
                    'relative w-full h-9 flex items-center gap-2.5 rounded-lg text-[13.5px] font-medium transition-[background-color,color,border-color,transform] duration-150 ease-sunday cursor-pointer active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                    collapsed ? 'justify-center px-0' : 'px-3',
                    active
                      ? 'bg-secondary text-foreground border border-white/[0.1]'
                      : 'border border-transparent text-muted-foreground hover:text-foreground hover:bg-secondary/50',
                  )}
                >
                  {active && !collapsed && (
                    <span
                      className={cn(
                        'absolute left-0 top-1/2 h-4 w-[2px] -translate-y-1/2 rounded-r',
                        intelligenceMode === 'online' ? 'bg-online' : 'bg-accent',
                      )}
                      aria-hidden="true"
                    />
                  )}
                  <Icon
                    size={16}
                    strokeWidth={1.5}
                    className={cn(
                      'shrink-0',
                      active
                        ? intelligenceMode === 'online'
                          ? 'text-online'
                          : 'text-accent'
                        : 'text-muted-foreground',
                    )}
                  />
                  {!collapsed && <span className="truncate flex-1 text-left">{item.label}</span>}
                  {!collapsed && item.id === 'tasks' && runningTasks > 0 && (
                    <span className="font-mono text-[11.5px] text-accent tabular-nums">
                      {runningTasks}
                    </span>
                  )}
                </button>
              )
            })}
          </nav>
        </div>

        <div className={cn('border-t border-border', collapsed ? 'p-3 flex justify-center' : 'p-3')}>
          {collapsed ? (
            <span
              className={cn('size-2 rounded-full', dotClass)}
              title={`${statusLabel} · ${statusSub}`}
            />
          ) : (
            <div className="flex items-start gap-2.5 rounded-lg bg-card border border-border p-3">
              <span className={cn('mt-1.5 size-1.5 shrink-0 rounded-full', dotClass)} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center justify-between gap-1.5">
                  <span className="text-[12.5px] font-medium text-foreground truncate">{statusLabel}</span>
                  <span className="font-mono text-[10px] text-muted-foreground shrink-0">
                    v{DESKTOP_APP_VERSION}
                  </span>
                </div>
                <div className="text-[12px] text-muted-foreground truncate mt-0.5">{statusSub}</div>
              </div>
            </div>
          )}
        </div>
      </aside>
    )
  },
)
