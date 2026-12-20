import React from 'react'
import { LayoutGrid, Monitor, SlidersHorizontal, Terminal } from 'lucide-react'
import type { MobileTab } from '../api/types'
import { SundayLogo } from './SundayLogo'

interface BottomNavProps {
  activeTab: MobileTab
  onSelect: (tab: MobileTab) => void
  pendingApprovalsCount?: number
}

export const BottomNav: React.FC<BottomNavProps> = ({
  activeTab,
  onSelect,
  pendingApprovalsCount = 0,
}) => {
  const items: Array<{ id: MobileTab; label: string; icon?: React.ReactNode; isCenter?: boolean }> = [
    { id: 'home', label: 'Home', icon: <LayoutGrid size={18} strokeWidth={1.5} /> },
    { id: 'tasks', label: 'Tasks', icon: <Terminal size={18} strokeWidth={1.5} /> },
    { id: 'sunday', label: 'Sunday', isCenter: true },
    { id: 'devices', label: 'Devices', icon: <Monitor size={18} strokeWidth={1.5} /> },
    { id: 'settings', label: 'Settings', icon: <SlidersHorizontal size={18} strokeWidth={1.5} /> },
  ]

  return (
    <nav
      aria-label="Primary navigation"
      className="fixed bottom-0 inset-x-0 z-50 pb-safe bg-[#0f0f10]/85 backdrop-blur-xl backdrop-saturate-150 border-t border-white/[0.1] shadow-[0_-8px_24px_rgba(0,0,0,0.45)]"
    >
      <div className="mx-auto max-w-md flex justify-around items-center h-16 px-2">
        {items.map((item) => {
          const isActive = activeTab === item.id

          if (item.isCenter) {
            return (
              <button
                key={item.id}
                type="button"
                aria-label={item.label}
                aria-current={isActive ? 'page' : undefined}
                onClick={() => onSelect(item.id)}
                className={`relative flex-1 min-h-[44px] min-w-[44px] flex flex-col items-center justify-center gap-0.5 sunday-press ${
                  isActive ? 'text-foreground font-medium' : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                <div
                  className={`size-9 rounded-xl flex items-center justify-center relative border transition-colors duration-150 ${
                    isActive ? 'bg-secondary border-accent/45' : 'bg-card border-border'
                  }`}
                >
                  <SundayLogo size={18} />
                  {isActive && <span className="absolute -top-0.5 -right-0.5 size-1.5 rounded-full bg-accent" />}
                </div>
                <span className={`font-mono text-[10.5px] leading-3 ${isActive ? 'text-foreground' : 'text-muted-foreground'}`}>
                  {item.label}
                </span>
              </button>
            )
          }

          return (
            <button
              key={item.id}
              type="button"
              aria-label={item.label}
              aria-current={isActive ? 'page' : undefined}
              onClick={() => onSelect(item.id)}
              className={`relative flex-1 min-h-[44px] min-w-[44px] flex flex-col items-center justify-center gap-1 sunday-press ${
                isActive ? 'text-foreground font-medium' : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              {item.icon}
              <span className="font-mono text-[10.5px] leading-3">{item.label}</span>
              <span
                aria-hidden="true"
                className={`w-3.5 h-[2px] rounded-full bg-accent transition-opacity ${
                  isActive ? 'opacity-100' : 'opacity-0'
                }`}
              />
              {item.id === 'tasks' && pendingApprovalsCount > 0 && (
                <span
                  aria-label={`${pendingApprovalsCount} pending approvals`}
                  className="absolute top-2 right-[22%] size-2 rounded-full bg-accent"
                />
              )}
            </button>
          )
        })}
      </div>
    </nav>
  )
}
