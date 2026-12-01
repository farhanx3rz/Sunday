import React, { useCallback, useEffect, useState } from 'react'
import { ShieldCheck, ShieldAlert, TrendingUp, TrendingDown, Minus, AlertTriangle, CheckCircle2 } from 'lucide-react'
import { getStoredToken } from '../credentialService'
import type { AutonomyCategoryCard, AutonomyDashboardResponse, CalibrationReport } from '../types'

interface Props {
  backendUrl: string
  authenticated: boolean
}

const LEVEL_STYLES: Record<number, { bg: string; border: string; text: string }> = {
  0: { bg: 'bg-red-500/15', border: 'border-red-500/35', text: 'text-red-300' },
  1: { bg: 'bg-amber-500/15', border: 'border-amber-500/35', text: 'text-amber-200' },
  2: { bg: 'bg-sky-500/15', border: 'border-sky-500/35', text: 'text-sky-200' },
  3: { bg: 'bg-emerald-500/15', border: 'border-emerald-500/35', text: 'text-emerald-200' },
}

export function TrustLedgerPanel({ backendUrl, authenticated }: Props) {
  const [dashboard, setDashboard] = useState<AutonomyDashboardResponse | null>(null)
  const [calibration, setCalibration] = useState<CalibrationReport | null>(null)
  const [busyCat, setBusyCat] = useState<string | null>(null)
  const [killBusy, setKillBusy] = useState(false)
  const [statusMessage, setStatusMessage] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    if (!authenticated || !backendUrl) return
    try {
      const token = await getStoredToken().catch(() => null)
      const reqInit: RequestInit = token
        ? { credentials: 'include', headers: { Authorization: `Bearer ${token}` } }
        : { credentials: 'include' }
      const [autoRes, calRes] = await Promise.all([
        fetch(`${backendUrl}/system/autonomy`, reqInit).catch(() => null),
        fetch(`${backendUrl}/system/calibration`, reqInit).catch(() => null),
      ])
      if (autoRes && autoRes.ok) {
        const data = (await autoRes.json().catch(() => null)) as AutonomyDashboardResponse | null
        if (data && Array.isArray(data.cards)) {
          setDashboard(data)
        }
      }
      if (calRes && calRes.ok) {
        const cdata = (await calRes.json().catch(() => null)) as CalibrationReport | null
        if (cdata && typeof cdata.brier_score === 'number') {
          setCalibration(cdata)
        }
      }
    } catch {
      // Keep fail-silent on transient network/mock errors in tests
    }
  }, [authenticated, backendUrl])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const handleDemote = async (card: AutonomyCategoryCard) => {
    if (busyCat) return
    setBusyCat(card.category)
    setStatusMessage(null)
    try {
      const token = await getStoredToken().catch(() => null)
      const headers: Record<string, string> = { 'Content-Type': 'application/json' }
      if (token) headers.Authorization = `Bearer ${token}`
      const res = await fetch(`${backendUrl}/system/autonomy/${encodeURIComponent(card.category)}/demote`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({ reason: 'user_dashboard_demote' }),
      })
      if (res.ok) {
        setStatusMessage(`Demoted ${card.category} one tier.`)
        await refresh()
      }
    } catch {
      setStatusMessage(`Unable to demote ${card.category}.`)
    } finally {
      setBusyCat(null)
    }
  }

  const handleKillSwitch = async () => {
    if (killBusy) return
    setKillBusy(true)
    setStatusMessage(null)
    try {
      const token = await getStoredToken().catch(() => null)
      const headers: Record<string, string> = { 'Content-Type': 'application/json' }
      if (token) headers.Authorization = `Bearer ${token}`
      const res = await fetch(`${backendUrl}/system/autonomy/kill-switch`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({ reason: 'user_trust_ledger_kill_switch' }),
      })
      if (res.ok) {
        setStatusMessage('All autonomy categories demoted to L0.')
        await refresh()
      }
    } catch {
      setStatusMessage('Kill switch request failed.')
    } finally {
      setKillBusy(false)
    }
  }

  if (!authenticated || !dashboard) {
    return null
  }

  const chainInfo = dashboard.verification || dashboard.chain
  const chainValid = chainInfo ? Boolean(chainInfo.valid) : true

  return (
    <section
      data-testid="trust-ledger-panel"
      className="rounded-xl border border-white/10 bg-black/25 p-4 space-y-3"
    >
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="flex items-center gap-2 text-sm font-semibold text-white">
            <ShieldCheck className="w-4 h-4 text-emerald-400" />
            <span>Earned Autonomy &amp; Trust Ledger</span>
            <span
              className={`text-[10.5px] px-2 py-0.5 rounded-full border font-mono ${
                chainValid
                  ? 'border-emerald-500/35 bg-emerald-500/15 text-emerald-200'
                  : 'border-red-500/40 bg-red-500/20 text-red-200'
              }`}
            >
              {chainValid ? `HASH CHAIN VERIFIED (${chainInfo?.entries ?? 0})` : 'CHAIN TAMPER DETECTED'}
            </span>
          </div>
          <p className="text-[11.5px] text-white/60 mt-0.5">
            Fast-demote, slow-graduate trust tiers computed from cryptographically chained verified outcomes.
          </p>
        </div>

        <button
          type="button"
          onClick={handleKillSwitch}
          disabled={killBusy}
          className="px-2.5 py-1.5 rounded-lg border border-red-500/40 bg-red-500/15 hover:bg-red-500/25 text-[11px] font-medium text-red-200 disabled:opacity-50"
        >
          {killBusy ? 'Demoting...' : 'Kill Switch (Demote All → L0)'}
        </button>
      </div>

      {statusMessage && (
        <div className="text-[11.5px] text-sky-200 bg-sky-500/10 border border-sky-500/30 rounded-lg px-2.5 py-1.5">
          {statusMessage}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
        {dashboard.cards.map((card) => {
          const style = LEVEL_STYLES[card.level] || LEVEL_STYLES[1]
          const pct = Math.round((card.score || 0) * 100)
          return (
            <div
              key={card.category}
              data-testid={`autonomy-card-${card.category}`}
              className="rounded-lg border border-white/10 bg-white/[0.03] p-3 space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className={`px-2 py-0.5 rounded text-[11px] font-mono border ${style.bg} ${style.border} ${style.text}`}>
                    {card.level_label || `L${card.level}`}
                  </span>
                  <span className="text-[12.5px] font-medium text-white">{card.category}</span>
                </div>
                <button
                  type="button"
                  onClick={() => handleDemote(card)}
                  disabled={busyCat === card.category || card.level <= 0}
                  className="px-2 py-1 rounded border border-white/15 bg-white/5 hover:bg-red-500/20 hover:border-red-500/40 text-[11px] text-white/80 disabled:opacity-40"
                >
                  {busyCat === card.category ? 'Demoting...' : 'Demote'}
                </button>
              </div>

              <div className="flex items-center gap-3 text-[11px] text-white/70">
                <span>Score: {pct}%</span>
                <span>Samples: {card.sample_size}</span>
                <span>Streak: {card.clean_streak}</span>
                <span className="inline-flex items-center gap-1 capitalize">
                  {card.trend === 'improving' ? (
                    <TrendingUp className="w-3 h-3 text-emerald-400" />
                  ) : card.trend === 'declining' ? (
                    <TrendingDown className="w-3 h-3 text-red-400" />
                  ) : (
                    <Minus className="w-3 h-3 text-white/40" />
                  )}
                  {card.trend}
                </span>
              </div>

              <div className="text-[11px] text-white/60">{card.recommendation}</div>

              {card.demotion_notice && (
                <div className="flex items-start gap-1.5 text-[10.5px] text-amber-200 bg-amber-500/10 border border-amber-500/30 rounded px-2 py-1">
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5 text-amber-300" />
                  <span>
                    Demoted L{card.demotion_notice.from_level} → L{card.demotion_notice.to_level}: {card.demotion_notice.reason}
                  </span>
                </div>
              )}
            </div>
          )
        })}
      </div>

      {calibration && calibration.sample_size > 0 && (
        <div
          data-testid="calibration-summary"
          className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-2 flex items-center justify-between gap-3 flex-wrap text-[11px] text-white/75"
        >
          <div className="flex items-center gap-2">
            {calibration.beats_baseline ? (
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" />
            ) : (
              <ShieldAlert className="w-3.5 h-3.5 text-amber-300" />
            )}
            <span>
              Competence Self-Model: Brier <span className="font-mono text-white">{calibration.brier_score.toFixed(4)}</span> vs
              naive <span className="font-mono text-white">{calibration.naive_baseline_brier.toFixed(4)}</span> · ECE{' '}
              <span className="font-mono text-white">{calibration.ece.toFixed(4)}</span>
            </span>
          </div>
          <span className="text-white/50">{calibration.sample_size} local calibration observations</span>
        </div>
      )}
    </section>
  )
}
