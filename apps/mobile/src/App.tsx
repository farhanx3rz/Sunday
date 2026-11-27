import React, { useEffect, useRef, useState } from 'react'
import { AudioLines, Bell, User } from 'lucide-react'
import { SessionProvider, useSession } from './api/session'
import type { MobileSubView, MobileTab } from './api/types'
import { ApprovalsSheet } from './components/ApprovalsSheet'
import { AuthScreen } from './components/AuthScreen'
import { BottomNav } from './components/BottomNav'
import { SundayLogo } from './components/SundayLogo'
import { ChatScreen } from './screens/ChatScreen'
import { DevicesScreen } from './screens/DevicesScreen'
import { HomeScreen } from './screens/HomeScreen'
import { MemoryScreen } from './screens/MemoryScreen'
import { SettingsScreen } from './screens/SettingsScreen'
import { TasksScreen } from './screens/TasksScreen'
import { SundayStoreProvider, useSundayStore } from './state/store'

export const MobileShell: React.FC = () => {
  const { authenticated, connectionState } = useSession()
  const { systemStatus, pendingApprovals, recentEvents } = useSundayStore()
  const [activeTab, setActiveTab] = useState<MobileTab>('home')
  const [subView, setSubView] = useState<MobileSubView>(null)
  const [notificationsEnabled, setNotificationsEnabled] = useState(false)
  const lastNotifiedEventRef = useRef<string | null>(null)

  useEffect(() => {
    if (!notificationsEnabled || recentEvents.length === 0) return
    const latest = recentEvents[0]
    if (latest.id === lastNotifiedEventRef.current) return
    lastNotifiedEventRef.current = latest.id
    if (
      typeof Notification !== 'undefined' &&
      Notification.permission === 'granted' &&
      ['task.completed', 'task.failed', 'task.approval_requested'].includes(latest.type)
    ) {
      new Notification('Sunday Update', {
        body: `${latest.type.replace('task.', 'Task ')} — open Sunday to view details.`,
      })
    }
  }, [recentEvents, notificationsEnabled])

  const handleToggleNotifications = async () => {
    if (notificationsEnabled) {
      setNotificationsEnabled(false)
      return
    }
    if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
      const perm = await Notification.requestPermission()
      if (perm === 'granted') setNotificationsEnabled(true)
    } else if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      setNotificationsEnabled(true)
    }
  }

  if (!authenticated) {
    return <AuthScreen />
  }

  const mode = systemStatus?.mode ?? 'local'
  const isOnline = mode === 'online'
  const statusDotClass =
    connectionState !== 'connected'
      ? 'bg-muted-foreground'
      : isOnline
        ? 'bg-sky-400'
        : 'bg-[#4cc38a]'

  const statusLabel =
    connectionState !== 'connected'
      ? connectionState.toUpperCase()
      : `${mode.toUpperCase()} · ${systemStatus?.active_provider || (mode === 'local' ? 'ollama' : 'Cloud')}`

  const selectTab = (tab: MobileTab) => {
    setSubView(null)
    setActiveTab(tab)
    if (typeof window !== 'undefined' && typeof window.scrollTo === 'function') {
      window.scrollTo(0, 0)
    }
  }

  const isChatVisible = subView === null && activeTab === 'sunday'

  return (
    <div
      className={`${
        isChatVisible ? 'fixed inset-0 h-[100dvh] overflow-hidden' : 'min-h-full overflow-x-hidden'
      } w-full max-w-full bg-background text-foreground flex flex-col`}
    >
      <header className="sticky top-0 w-full z-40 pt-safe bg-[#09090b]/80 backdrop-blur-xl border-b border-white/[0.08]">
        <div className="mx-auto max-w-md h-14 px-3.5 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 shrink-0">
            <div className="size-8 rounded-xl bg-white/[0.06] border border-white/[0.11] flex items-center justify-center shrink-0 shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]">
              <SundayLogo size={18} />
            </div>
            <span className="font-display text-[17px] text-foreground tracking-[-0.015em] font-semibold whitespace-nowrap">
              Sunday
            </span>
          </div>

          <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-white/[0.05] border border-white/[0.09] min-w-0 overflow-hidden">
            <span className={`size-1.5 rounded-full shrink-0 ${statusDotClass}`} />
            <span className="font-mono text-[10.5px] text-secondary-foreground truncate">
              {statusLabel}
            </span>
          </div>

          <div className="flex items-center gap-0.5 shrink-0">
            <button
              type="button"
              onClick={() => setSubView((v) => (v === 'approvals' ? null : 'approvals'))}
              aria-label="Notifications and approvals"
              className="size-10 flex items-center justify-center relative rounded-lg hover:bg-secondary text-secondary-foreground sunday-press"
            >
              <Bell size={18} strokeWidth={1.5} />
              {pendingApprovals.length > 0 && (
                <span className="absolute top-2 right-2 size-1.5 rounded-full bg-[#f5a623]" />
              )}
            </button>
            <button
              type="button"
              onClick={() => selectTab('sunday')}
              aria-label="Audio Routing"
              className="size-10 flex items-center justify-center rounded-lg hover:bg-secondary text-secondary-foreground sunday-press"
            >
              <AudioLines size={18} strokeWidth={1.5} />
            </button>
            <button
              type="button"
              onClick={() => selectTab('settings')}
              aria-label="Open settings"
              className="size-10 rounded-lg flex items-center justify-center bg-secondary border border-border text-foreground sunday-press"
            >
              <User size={16} strokeWidth={1.5} />
            </button>
          </div>
        </div>
      </header>

      <main
        className={
          isChatVisible
            ? 'flex-1 min-h-0 overflow-hidden mx-auto w-full max-w-md px-4 pt-2 pb-[calc(5.25rem+env(safe-area-inset-bottom,0px))] flex flex-col'
            : 'flex-1 overflow-x-hidden mx-auto w-full max-w-md px-4 pt-3 pb-24'
        }
      >
        <div
          hidden={!isChatVisible}
          aria-hidden={!isChatVisible}
          style={{ display: isChatVisible ? 'flex' : 'none' }}
          className={isChatVisible ? 'flex-1 min-h-0 flex flex-col sunday-screen-swap' : 'hidden'}
        >
          <ChatScreen />
        </div>
        {!isChatVisible && (
          <div key={subView ?? activeTab} className="sunday-screen-swap">
            {subView === 'approvals' ? (
              <ApprovalsSheet onClose={() => setSubView(null)} />
            ) : subView === 'memory' ? (
              <MemoryScreen onClose={() => setSubView(null)} />
            ) : activeTab === 'home' ? (
              <HomeScreen
                onNavigateTab={selectTab}
                onOpenSubView={setSubView}
                onNewTaskClick={() => selectTab('tasks')}
              />
            ) : activeTab === 'tasks' ? (
              <TasksScreen onOpenApprovals={() => setSubView('approvals')} />
            ) : activeTab === 'devices' ? (
              <DevicesScreen />
            ) : (
              <SettingsScreen
                notificationsEnabled={notificationsEnabled}
                onToggleNotifications={() => void handleToggleNotifications()}
                onOpenMemory={() => setSubView('memory')}
                onOpenApprovals={() => setSubView('approvals')}
              />
            )}
          </div>
        )}
      </main>

      <BottomNav
        activeTab={activeTab}
        onSelect={selectTab}
        mode={mode}
        pendingApprovalsCount={pendingApprovals.length}
      />
    </div>
  )
}

export function App() {
  return (
    <SessionProvider>
      <SundayStoreProvider>
        <MobileShell />
      </SundayStoreProvider>
    </SessionProvider>
  )
}

export default App
