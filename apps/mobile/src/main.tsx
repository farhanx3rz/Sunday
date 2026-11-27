import React from 'react'
import ReactDOM from 'react-dom/client'
import { Capacitor } from '@capacitor/core'
import { CapacitorUpdater } from '@capgo/capacitor-updater'
import { clearSessionToken, isSessionRemembered } from './api/apiClient'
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

CapacitorUpdater.notifyAppReady().catch(() => {})

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
