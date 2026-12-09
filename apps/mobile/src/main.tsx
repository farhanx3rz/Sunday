import React from 'react'
import ReactDOM from 'react-dom/client'
import { Capacitor } from '@capacitor/core'
import { CapacitorUpdater } from '@capgo/capacitor-updater'
import { clearSessionToken, getStoredBackendUrl, isSessionRemembered } from './api/apiClient'
import App from './App'
import './index.css'

// Unregister any stale PWA service worker inside native Capacitor WebView so OTA/reloads never serve stale chunks.
if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
  navigator.serviceWorker.getRegistrations().then((regs) => {
    regs.forEach((reg) => void reg.unregister())
  }).catch(() => {})
}

// Require password on every cold app startup unless "Remember my device" was explicitly enabled.
if (Capacitor.isNativePlatform() && !isSessionRemembered()) {
  clearSessionToken()
}

const APP_BUNDLE_VERSION = '1.0.1'

CapacitorUpdater.notifyAppReady().catch(() => {})

// Self-hosted OTA update check over GET (applies immediately when a new version is published).
if (Capacitor.isNativePlatform()) {
  void (async () => {
    try {
      const current = await CapacitorUpdater.current()
      const base = (getStoredBackendUrl() || '').replace(/\/+$/, '')
      if (!base) return
      const res = await fetch(`${base}/ota/version.json?t=${Date.now()}`, {
        cache: 'no-store',
      })
      if (!res.ok) return
      const manifest = (await res.json()) as { version?: string; url?: string; checksum?: string }
      if (!manifest?.version || !manifest?.url || !manifest?.checksum) return
      const isOta = Boolean(current?.bundle?.id && current.bundle.id !== 'builtin')
      const curVersion = isOta ? (current?.bundle?.version || APP_BUNDLE_VERSION) : APP_BUNDLE_VERSION
      if (curVersion === manifest.version) return
      const bundle = await CapacitorUpdater.download({
        url: manifest.url,
        version: manifest.version,
        checksum: manifest.checksum,
      })
      if (bundle?.id) {
        await CapacitorUpdater.set(bundle)
      }
    } catch {
      // Ignore offline/network errors during OTA check
    }
  })()
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
