import React, { useEffect, useRef, useState } from 'react'
import { Capacitor } from '@capacitor/core'
import { CapacitorUpdater } from '@capgo/capacitor-updater'
import { AudioLines, Bell, RefreshCw, Share2, User, WifiOff, X } from 'lucide-react'
import { apiClient } from './api/apiClient'
import { SessionProvider, useSession } from './api/session'
import type { MobileSubView, MobileTab } from './api/types'
import { ApprovalsSheet } from './components/ApprovalsSheet'
import { AuthScreen } from './components/AuthScreen'
import { BottomNav } from './components/BottomNav'
import { FingerprintLockGate } from './components/FingerprintLockGate'
import { SundayLogo } from './components/SundayLogo'
import { pushBackHandler } from './lib/backStack'
import { useKeyboardOpen } from './lib/useKeyboardOpen'
import {
  getPendingNativeIntent,
  isFingerprintLockEnabled,
  requestNotificationPermission,
  showLocalNotification,
  subscribeNativeIntents,
  triggerHaptic,
  type NativeSharePayload,
} from './lib/nativeBridge'
import { ChatScreen } from './screens/ChatScreen'
import { DevicesScreen } from './screens/DevicesScreen'
import { HomeScreen } from './screens/HomeScreen'
import { MemoryScreen } from './screens/MemoryScreen'
import { SettingsScreen } from './screens/SettingsScreen'
import { TasksScreen } from './screens/TasksScreen'
import { SundayStoreProvider, useSundayStore } from './state/store'

const NOTIFS_PREF_KEY = 'sunday_mobile_notifications_enabled'
const TAB_ORDER: MobileTab[] = ['home', 'tasks', 'sunday', 'devices', 'settings']

export const MobileShell: React.FC = () => {
  const { authenticated, hydrating, connectionState, logout } = useSession()
  const {
    systemStatus,
    devices,
    pendingApprovals,
    recentEvents,
    pendingOfflineMode,
    reconcile,
  } = useSundayStore()
  const [activeTab, setActiveTab] = useState<MobileTab>('home')
  const [subView, setSubView] = useState<MobileSubView>(null)
  const [tabDir, setTabDir] = useState<'left' | 'right' | 'up'>('up')
  const [notificationsEnabled, setNotificationsEnabled] = useState<boolean>(() => {
    try {
      return window.localStorage?.getItem(NOTIFS_PREF_KEY) === '1'
    } catch {
      return false
    }
  })
  const [fingerprintLocked, setFingerprintLocked] = useState<boolean>(() =>
    isFingerprintLockEnabled(),
  )
  const [sharedPayload, setSharedPayload] = useState<NativeSharePayload | null>(null)
  const [shareBusy, setShareBusy] = useState(false)
  const lastNotifiedEventRef = useRef<string | null>(null)
  const keyboardOpen = useKeyboardOpen()

  useEffect(() => {
    if (Capacitor.isNativePlatform()) {
      void CapacitorUpdater.notifyAppReady().catch(() => undefined)
    }
  }, [])

  useEffect(() => {
    if (!authenticated) {
      setFingerprintLocked(false)
      return
    }
    if (isFingerprintLockEnabled()) {
      setFingerprintLocked(true)
    }
    const onVisChange = () => {
      if (document.visibilityState === 'visible' && isFingerprintLockEnabled()) {
        setFingerprintLocked(true)
      }
    }
    document.addEventListener('visibilitychange', onVisChange)
    return () => document.removeEventListener('visibilitychange', onVisChange)
  }, [authenticated])

  useEffect(() => {
    const handleNative = (payload: { share?: NativeSharePayload; action?: string }) => {
      if (payload.share) {
        setSharedPayload(payload.share)
      }
      if (payload.action === 'voice') {
        setSubView(null)
        setActiveTab('sunday')
        window.dispatchEvent(new CustomEvent('sunday:open-voice'))
      } else if (payload.action === 'chat') {
        setSubView(null)
        setActiveTab('sunday')
      } else if (payload.action === 'approvals') {
        setSubView('approvals')
      } else if (payload.action === 'offline-lock') {
        setSubView(null)
        setActiveTab('settings')
      }
    }
    void getPendingNativeIntent().then((pending) => {
      if (pending) handleNative(pending)
    })
    return subscribeNativeIntents(handleNative)
  }, [])

  useEffect(() => {
    if (!notificationsEnabled || recentEvents.length === 0) return
    const latest = recentEvents[0]
    if (latest.id === lastNotifiedEventRef.current) return
    lastNotifiedEventRef.current = latest.id
    if (['task.completed', 'task.failed', 'task.approval_requested'].includes(latest.type)) {
      void showLocalNotification(
        'Sunday Update',
        `${latest.type.replace('task.', 'Task ')} — open Sunday to view details.`,
      )
    }
  }, [recentEvents, notificationsEnabled])

  const handleToggleNotifications = async () => {
    if (notificationsEnabled) {
      setNotificationsEnabled(false)
      try {
        window.localStorage?.removeItem(NOTIFS_PREF_KEY)
      } catch {
        // ignore
      }
      return
    }
    const granted = await requestNotificationPermission()
    if (granted) {
      setNotificationsEnabled(true)
      try {
        window.localStorage?.setItem(NOTIFS_PREF_KEY, '1')
      } catch {
        // ignore
      }
      const activeDev = devices.find((d) => !d.revoked)
      if (activeDev) {
        void apiClient
          .postJson(`/devices/${activeDev.id}/push-subscription`, {
            platform: 'android',
            endpoint_or_token: `local-android:${activeDev.id}`,
          })
          .catch(() => undefined)
      }
    }
  }

  const handleSendShareToChat = () => {
    if (!sharedPayload) return
    const text = [sharedPayload.subject, sharedPayload.text].filter(Boolean).join('\n')
    setSubView(null)
    setActiveTab('sunday')
    window.setTimeout(() => {
      window.dispatchEvent(
        new CustomEvent('sunday:shared-chat', {
          detail: {
            text,
            imageBase64: sharedPayload.imageBase64,
            mimeType: sharedPayload.mimeType,
          },
        }),
      )
    }, 50)
    setSharedPayload(null)
  }

  const handleSaveShareToMemory = async () => {
    if (!sharedPayload) return
    const content = [sharedPayload.subject, sharedPayload.text].filter(Boolean).join(' — ').trim()
    if (!content) {
      setSharedPayload(null)
      return
    }
    setShareBusy(true)
    try {
      await apiClient.postJson('/memory/items', { content, memory_type: 'semantic' })
      triggerHaptic('success')
      setSharedPayload(null)
    } finally {
      setShareBusy(false)
    }
  }

  const selectTab = (tab: MobileTab) => {
    const prevIdx = TAB_ORDER.indexOf(activeTab)
    const nextIdx = TAB_ORDER.indexOf(tab)
    if (subView !== null) {
      setTabDir('up')
    } else if (nextIdx > prevIdx) {
      setTabDir('right')
    } else if (nextIdx < prevIdx) {
      setTabDir('left')
    } else {
      setTabDir('up')
    }
    setSubView(null)
    setActiveTab(tab)
    if (typeof window !== 'undefined' && typeof window.scrollTo === 'function') {
      window.scrollTo(0, 0)
    }
  }

  useEffect(() => {
    if (!authenticated || (!sharedPayload && subView === null && activeTab === 'home')) return
    return pushBackHandler(() => {
      if (sharedPayload) {
        setSharedPayload(null)
        return true
      }
      if (subView !== null) {
        setSubView(null)
        return true
      }
      if (activeTab !== 'home') {
        setActiveTab('home')
        return true
      }
      return false
    })
  }, [authenticated, sharedPayload, subView, activeTab])

  if (hydrating) {
    return (
      <div className="min-h-full bg-background text-foreground flex items-center justify-center">
        <span className="font-mono text-xs text-muted-foreground">Restoring Sunday session…</span>
      </div>
    )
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
    connectionState === 'connected'
      ? `${mode.toUpperCase()} · ${systemStatus?.active_provider || (mode === 'local' ? 'ollama' : 'Cloud')}`
      : connectionState === 'reconnecting'
        ? 'Syncing'
        : connectionState === 'connecting'
          ? 'Connecting'
          : 'Offline'

  const isChatVisible = subView === null && activeTab === 'sunday'

  const screenAnimClass =
    tabDir === 'right'
      ? 'sunday-screen-swap sunday-tab-from-right'
      : tabDir === 'left'
        ? 'sunday-screen-swap sunday-tab-from-left'
        : 'sunday-screen-swap'

  return (
    <div
      className={`${
        isChatVisible ? 'fixed inset-0 h-[100dvh] overflow-hidden' : 'min-h-full overflow-x-hidden'
      } w-full max-w-full bg-background text-foreground flex flex-col`}
    >
      {!isChatVisible && (
        <header className="sticky top-0 w-full z-40 pt-safe bg-sidebar border-b border-border">
          <div className="mx-auto max-w-md h-14 px-3.5 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 shrink-0">
              <div className="size-8 rounded-xl bg-card border border-border flex items-center justify-center shrink-0">
                <SundayLogo size={20} />
              </div>
              <span className="text-[16px] text-foreground tracking-[-0.015em] font-medium whitespace-nowrap">
                Sunday
              </span>
            </div>

            <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-card border border-border min-w-0 overflow-hidden">
              <span className={`size-1.5 rounded-full shrink-0 ${statusDotClass}`} />
              <span className="font-mono text-[10.5px] text-secondary-foreground truncate">
                {statusLabel}
              </span>
            </div>

            <div className="flex items-center gap-1 shrink-0">
              <button
                type="button"
                onClick={() => setSubView((v) => (v === 'approvals' ? null : 'approvals'))}
                aria-label="Notifications and approvals"
                className="size-11 flex items-center justify-center relative rounded-lg hover:bg-secondary text-secondary-foreground sunday-press"
              >
                <Bell size={18} strokeWidth={1.5} />
                {pendingApprovals.length > 0 && (
                  <span className="absolute top-2.5 right-2.5 size-1.5 rounded-full bg-accent" />
                )}
              </button>
              <button
                type="button"
                onClick={() => {
                  selectTab('sunday')
                  window.dispatchEvent(new CustomEvent('sunday:open-voice'))
                }}
                aria-label="Open voice chat"
                className="size-11 flex items-center justify-center rounded-lg hover:bg-secondary text-secondary-foreground sunday-press"
              >
                <AudioLines size={18} strokeWidth={1.5} />
              </button>
              <button
                type="button"
                onClick={() => selectTab('settings')}
                aria-label="Open settings"
                className="size-11 rounded-lg flex items-center justify-center bg-secondary border border-border text-foreground sunday-press"
              >
                <User size={16} strokeWidth={1.5} />
              </button>
            </div>
          </div>
        </header>
      )}

      <main
        className={
          isChatVisible
            ? `flex-1 min-h-0 overflow-hidden mx-auto w-full max-w-md px-0 pt-0 ${
                keyboardOpen ? 'pb-1' : 'pb-[calc(3.75rem+env(safe-area-inset-bottom,0px))]'
              } flex flex-col`
            : `flex-1 overflow-x-hidden mx-auto w-full max-w-md px-4 pt-3 ${
                keyboardOpen ? 'pb-3' : 'pb-[calc(4.25rem+env(safe-area-inset-bottom,0px))]'
              }`
        }
      >
        {(connectionState === 'offline' ||
          connectionState === 'disconnected' ||
          connectionState === 'reconnecting') && (
          <div
            role="status"
            data-testid="offline-banner"
            className={`${
              isChatVisible ? 'mx-4 mt-2 ' : ''
            }mb-2.5 rounded-xl border border-[#f5a623]/35 bg-[#f5a623]/10 px-3 py-2 flex items-center justify-between gap-2 text-[11.5px]`}
          >
            <div className="flex items-center gap-2 min-w-0">
              <WifiOff size={14} className="text-[#f5a623] shrink-0" />
              <span className="text-foreground truncate">
                {connectionState === 'offline'
                  ? 'Device offline'
                  : connectionState === 'reconnecting'
                    ? 'Reconnecting to Sunday Core…'
                    : 'Sunday Core unreachable'}
                {pendingOfflineMode ? ` · Queued: ${pendingOfflineMode.toUpperCase()}` : ''}
              </span>
            </div>
            <button
              type="button"
              onClick={() => void reconcile()}
              className="min-h-[44px] px-3 rounded-xl border border-accent/40 bg-background/75 font-mono text-[11px] text-accent inline-flex items-center gap-1.5 shrink-0 sunday-press"
            >
              <RefreshCw size={12} /> Reconnect
            </button>
          </div>
        )}

        {sharedPayload && (
          <div
            role="dialog"
            aria-label="Shared to Sunday"
            className={`${
              isChatVisible ? 'mx-4 mt-2 ' : ''
            }mb-3 rounded-xl border border-online/35 bg-card p-3 space-y-2`}
          >
            <div className="flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-online">
                <Share2 size={14} /> Shared to Sunday
              </span>
              <button
                type="button"
                onClick={() => setSharedPayload(null)}
                aria-label="Dismiss shared item"
                className="size-11 rounded-xl flex items-center justify-center text-muted-foreground hover:text-foreground sunday-press"
              >
                <X size={16} />
              </button>
            </div>
            {(sharedPayload.subject || sharedPayload.text) && (
              <div className="text-xs text-foreground line-clamp-3">
                {sharedPayload.subject ? `${sharedPayload.subject}: ` : ''}
                {sharedPayload.text || ''}
              </div>
            )}
            <div className="flex gap-2">
              <button
                type="button"
                onClick={handleSendShareToChat}
                className="flex-1 min-h-[44px] rounded-xl bg-foreground text-background text-xs font-medium sunday-press"
              >
                Send to Chat
              </button>
              {sharedPayload.text && (
                <button
                  type="button"
                  disabled={shareBusy}
                  onClick={() => void handleSaveShareToMemory()}
                  className="flex-1 min-h-[44px] rounded-xl border border-border bg-secondary text-foreground text-xs font-medium disabled:opacity-50 sunday-press"
                >
                  {shareBusy ? 'Saving…' : 'Save to Memory'}
                </button>
              )}
            </div>
          </div>
        )}
        <div
          hidden={!isChatVisible}
          aria-hidden={!isChatVisible}
          style={{ display: isChatVisible ? 'flex' : 'none' }}
          className={isChatVisible ? `flex-1 min-h-0 flex flex-col ${screenAnimClass}` : 'hidden'}
        >
          <ChatScreen />
        </div>
        {!isChatVisible && (
          <div key={subView ?? activeTab} className={subView ? 'sunday-screen-swap' : screenAnimClass}>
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
        pendingApprovalsCount={pendingApprovals.length}
        hidden={keyboardOpen}
      />

      {fingerprintLocked && (
        <FingerprintLockGate
          onUnlocked={() => setFingerprintLocked(false)}
          onSignOut={() => {
            setFingerprintLocked(false)
            void logout()
          }}
        />
      )}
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
