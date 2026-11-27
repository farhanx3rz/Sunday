import React from 'react'
import { LayoutGrid, Monitor, SlidersHorizontal, Terminal } from 'lucide-react'
import type { MobileTab, Mode } from '../api/types'
import { SundayLogo } from './SundayLogo'

interface BottomNavProps {
  activeTab: MobileTab
  onSelect: (tab: MobileTab) => void
  mode?: Mode
  pendingApprovalsCount?: number
}

export const BottomNav: React.FC<BottomNavProps> = ({
  activeTab,
  onSelect,
  mode: _mode = 'local',
  pendingApprovalsCount = 0,
}) => {
  const activeText = 'text-foreground'
  const pipColor = 'bg-[#f5a623]'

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
      className="fixed bottom-0 inset-x-0 z-50 pb-safe pointer-events-none"
    >
      <div className="pointer-events-auto mx-auto max-w-md px-3 pb-2.5">
        <div className="obsidian-dock flex justify-around items-center h-16 px-1.5 rounded-[22px]">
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
                className={`relative flex-1 min-h-[48px] min-w-[48px] flex flex-col items-center justify-center gap-0.5 sunday-press ${
                  isActive ? `${activeText} font-medium` : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                <div
                  className={`size-9 rounded-xl flex items-center justify-center relative border transition-[background-color,border-color] duration-150 ${
                    isActive
                      ? 'bg-secondary border-[rgba(237,237,237,0.22)]'
                      : 'bg-card border-border'
                  }`}
                >
                  <SundayLogo size={18} />
                  {isActive && <span className="absolute -top-0.5 -right-0.5 size-1.5 rounded-full bg-[#f5a623]" />}
                </div>
                <span className={`font-mono text-[10.5px] leading-3 ${isActive ? activeText : 'text-muted-foreground'}`}>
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
              className={`relative flex-1 min-h-[48px] min-w-[48px] flex flex-col items-center justify-center gap-1 sunday-press ${
                isActive ? `${activeText} font-medium` : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              {item.icon}
              <span className="font-mono text-[10.5px] leading-3">{item.label}</span>
              <span
                aria-hidden="true"
                className={`w-3 h-[2px] rounded-full ${pipColor} transition-opacity ${
                  isActive ? 'opacity-100' : 'opacity-0'
                }`}
              />
              {item.id === 'tasks' && pendingApprovalsCount > 0 && (
                <span
                  aria-label={`${pendingApprovalsCount} pending approvals`}
                  className="absolute top-1 right-3 min-w-[16px] h-[16px] px-1 rounded-md bg-[#f5a623] text-[#141415] font-mono text-[10px] font-semibold tabular-nums flex items-center justify-center"
                >
                  {pendingApprovalsCount}
                </span>
              )}
            </button>
          )
        })}
        </div>
      </div>
    </nav>
  )
}
