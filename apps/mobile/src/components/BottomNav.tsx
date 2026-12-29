import React from 'react'
import { LayoutGrid, Monitor, SlidersHorizontal, Terminal } from 'lucide-react'
import type { MobileTab } from '../api/types'
import { SundayLogo } from './SundayLogo'

interface BottomNavProps {
  activeTab: MobileTab
  onSelect: (tab: MobileTab) => void
  pendingApprovalsCount?: number
  hidden?: boolean
}

export const BottomNav: React.FC<BottomNavProps> = ({
  activeTab,
  onSelect,
  pendingApprovalsCount = 0,
  hidden = false,
}) => {
  const items: Array<{ id: MobileTab; label: string; icon?: React.ReactNode; isCenter?: boolean }> = [
    { id: 'home', label: 'Home', icon: <LayoutGrid size={17} strokeWidth={1.5} /> },
    { id: 'tasks', label: 'Tasks', icon: <Terminal size={17} strokeWidth={1.5} /> },
    { id: 'sunday', label: 'Sunday', isCenter: true },
    { id: 'devices', label: 'Devices', icon: <Monitor size={17} strokeWidth={1.5} /> },
    { id: 'settings', label: 'Settings', icon: <SlidersHorizontal size={17} strokeWidth={1.5} /> },
  ]

  return (
    <nav
      aria-label="Primary navigation"
      aria-hidden={hidden}
      className={`fixed bottom-0 inset-x-0 z-50 pb-safe-slim bg-[#0f0f10]/88 backdrop-blur-xl backdrop-saturate-150 border-t border-white/[0.08] shadow-[0_-6px_20px_rgba(0,0,0,0.4)] transition-[transform,opacity] duration-[180ms] ease-sunday ${
        hidden
          ? 'translate-y-full opacity-0 pointer-events-none'
          : 'translate-y-0 opacity-100'
      }`}
    >
      <div className="mx-auto max-w-md flex justify-around items-center h-[52px] px-2">
        {items.map((item) => {
          const isActive = activeTab === item.id

          if (item.isCenter) {
            return (
              <button
                key={item.id}
                type="button"
                tabIndex={hidden ? -1 : 0}
                aria-label={item.label}
                aria-current={isActive ? 'page' : undefined}
                onClick={() => onSelect(item.id)}
                className={`relative flex-1 min-h-[44px] min-w-[44px] flex flex-col items-center justify-center gap-0.5 sunday-press ${
                  isActive ? 'text-foreground font-medium' : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                <div
                  className={`size-7 rounded-lg flex items-center justify-center relative border transition-colors duration-150 ${
                    isActive ? 'bg-secondary border-accent/45' : 'bg-card border-border'
                  }`}
                >
                  <SundayLogo size={15} />
                  {isActive && <span className="absolute -top-0.5 -right-0.5 size-1.5 rounded-full bg-accent" />}
                </div>
                <span className={`font-mono text-[10px] leading-3 ${isActive ? 'text-foreground' : 'text-muted-foreground'}`}>
                  {item.label}
                </span>
              </button>
            )
          }

          return (
            <button
              key={item.id}
              type="button"
              tabIndex={hidden ? -1 : 0}
              aria-label={item.label}
              aria-current={isActive ? 'page' : undefined}
              onClick={() => onSelect(item.id)}
              className={`relative flex-1 min-h-[44px] min-w-[44px] flex flex-col items-center justify-center gap-0.5 sunday-press ${
                isActive ? 'text-foreground font-medium' : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              {item.icon}
              <span className="font-mono text-[10px] leading-3">{item.label}</span>
              <span
                aria-hidden="true"
                className={`w-3 h-[2px] rounded-full bg-accent transition-[transform,opacity] duration-[160ms] ease-sunday ${
                  isActive ? 'opacity-100 scale-x-100' : 'opacity-0 scale-x-50'
                }`}
              />
              {item.id === 'tasks' && pendingApprovalsCount > 0 && (
                <span
                  aria-label={`${pendingApprovalsCount} pending approvals`}
                  className="absolute top-1.5 right-[22%] size-2 rounded-full bg-accent"
                />
              )}
            </button>
          )
        })}
      </div>
    </nav>
  )
}
