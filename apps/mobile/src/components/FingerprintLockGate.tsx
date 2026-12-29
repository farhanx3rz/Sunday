import React, { useCallback, useEffect, useState } from 'react'
import { Fingerprint, LogOut, ShieldCheck } from 'lucide-react'
import { authenticateFingerprint, triggerHaptic } from '../lib/nativeBridge'
import { Portal } from './ui/portal'

interface FingerprintLockGateProps {
  onUnlocked: () => void
  onSignOut: () => void
}

export const FingerprintLockGate: React.FC<FingerprintLockGateProps> = ({
  onUnlocked,
  onSignOut,
}) => {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleUnlock = useCallback(async () => {
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      const res = await authenticateFingerprint('Touch the fingerprint sensor to unlock Sunday')
      if (res.ok) {
        triggerHaptic('success')
        onUnlocked()
      } else {
        triggerHaptic('error')
        setError(res.error || 'Fingerprint not recognized. Try again.')
      }
    } finally {
      setBusy(false)
    }
  }, [busy, onUnlocked])

  useEffect(() => {
    void handleUnlock()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <Portal>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Fingerprint App Lock"
        data-testid="fingerprint-lock-gate"
        className="fixed inset-0 z-[100] bg-background/95 backdrop-blur-md flex flex-col items-center justify-center px-6 pt-safe pb-safe"
      >
      <div className="w-full max-w-xs rounded-2xl border border-border bg-card p-6 flex flex-col items-center text-center gap-4">
        <div className="size-16 rounded-2xl border border-[#4cc38a]/35 bg-[#4cc38a]/12 flex items-center justify-center text-[#4cc38a]">
          <Fingerprint size={34} strokeWidth={1.5} />
        </div>

        <div className="space-y-1">
          <div className="inline-flex items-center gap-1.5 font-mono text-[10.5px] uppercase tracking-wider text-muted-foreground">
            <ShieldCheck size={12} className="text-[#4cc38a]" /> Fingerprint Lock Active
          </div>
          <h2 className="text-lg font-medium text-foreground">Sunday is Locked</h2>
          <p className="text-xs text-muted-foreground leading-relaxed">
            Verify your enrolled fingerprint to access Sunday Mobile.
          </p>
        </div>

        {error && (
          <div className="w-full rounded-lg border border-[#e5484d]/35 bg-[#e5484d]/10 px-3 py-2 text-xs text-[#f5b8ba]">
            {error}
          </div>
        )}

        <button
          type="button"
          disabled={busy}
          onClick={() => void handleUnlock()}
          className="w-full h-11 rounded-xl bg-foreground text-background font-medium text-sm flex items-center justify-center gap-2 disabled:opacity-50 sunday-press"
        >
          <Fingerprint size={17} />
          {busy ? 'Waiting for Fingerprint…' : 'Unlock with Fingerprint'}
        </button>

        <button
          type="button"
          onClick={onSignOut}
          className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground transition-colors py-1.5"
        >
          <LogOut size={13} /> Sign Out Instead
        </button>
      </div>
      </div>
    </Portal>
  )
}
