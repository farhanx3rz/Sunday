import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, Minus, ShieldAlert, ShieldCheck, TrendingDown, TrendingUp } from 'lucide-react'
import { getStoredToken } from '../credentialService'
import { cn } from '../lib/utils'
import type { AutonomyCategoryCard, AutonomyDashboardResponse, CalibrationReport } from '../types'
import { Alert } from './ui/alert'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Empty } from './ui/empty'
import { Skeleton } from './ui/skeleton'

interface Props {
  backendUrl: string
  authenticated: boolean
}

const LEVEL_STYLES: Record<number, string> = {
  0: 'border-destructive/35 bg-destructive/12 text-destructive',
  1: 'border-accent/35 bg-accent/12 text-accent',
  2: 'border-online/35 bg-online/12 text-online',
  3: 'border-positive/35 bg-positive/12 text-positive',
}

export function TrustLedgerPanel({ backendUrl, authenticated }: Props) {
  const [dashboard, setDashboard] = useState<AutonomyDashboardResponse | null>(null)
  const [calibration, setCalibration] = useState<CalibrationReport | null>(null)
  const [loading, setLoading] = useState(false)
  const [busyCat, setBusyCat] = useState<string | null>(null)
  const [killBusy, setKillBusy] = useState(false)
  const [statusMessage, setStatusMessage] = useState<string | null>(null)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    if (!authenticated || !backendUrl) return
    setLoading(true)
    setErrorMessage(null)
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
      } else if (autoRes && !autoRes.ok) {
        setErrorMessage(`Unable to load trust ledger (HTTP ${autoRes.status}).`)
      }
      if (calRes && calRes.ok) {
        const cdata = (await calRes.json().catch(() => null)) as CalibrationReport | null
        if (cdata && typeof cdata.brier_score === 'number') {
          setCalibration(cdata)
        }
      }
    } catch {
      setErrorMessage('Unable to load trust ledger.')
    } finally {
      setLoading(false)
    }
  }, [authenticated, backendUrl])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const handleDemote = async (card: AutonomyCategoryCard) => {
    if (busyCat) return
    setBusyCat(card.category)
    setStatusMessage(null)
    setErrorMessage(null)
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
      } else {
        setErrorMessage(`Unable to demote ${card.category} (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMessage(`Unable to demote ${card.category}.`)
    } finally {
      setBusyCat(null)
    }
  }

  const handleKillSwitch = async () => {
    if (killBusy) return
    setKillBusy(true)
    setStatusMessage(null)
    setErrorMessage(null)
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
      } else {
        setErrorMessage(`Kill switch request failed (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMessage('Kill switch request failed.')
    } finally {
      setKillBusy(false)
    }
  }

  if (!authenticated) {
    return null
  }

  if (loading && !dashboard) {
    return (
      <Card className="p-5 flex flex-col gap-3">
        <Skeleton className="h-5 w-64" />
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <Skeleton className="h-24" />
          <Skeleton className="h-24" />
        </div>
      </Card>
    )
  }

  if (!dashboard) {
    return (
      <Card className="p-5">
        <Empty
          title="Trust ledger unavailable"
          description={errorMessage || 'No autonomy trust cards returned by the backend yet.'}
          className="py-5"
        />
      </Card>
    )
  }

  const chainInfo = dashboard.verification || dashboard.chain
  const chainValid = chainInfo ? Boolean(chainInfo.valid) : null

  return (
    <Card data-testid="trust-ledger-panel" className="p-5 flex flex-col gap-3.5">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="flex items-center gap-2 text-[14px] font-medium text-foreground flex-wrap">
            <ShieldCheck className="w-4 h-4 text-positive shrink-0" strokeWidth={1.5} />
            <span>Earned Autonomy &amp; Trust Ledger</span>
            <Badge
              variant={chainValid === true ? 'positive' : chainValid === false ? 'destructive' : 'secondary'}
              className="font-mono text-[10.5px]"
            >
              {chainValid === true
                ? `HASH CHAIN VERIFIED (${chainInfo?.entries ?? 0})`
                : chainValid === false
                  ? 'CHAIN TAMPER DETECTED'
                  : 'CHAIN STATUS UNAVAILABLE'}
            </Badge>
          </div>
          <p className="text-[12px] text-muted-foreground mt-0.5">
            Fast-demote, slow-graduate trust tiers computed from cryptographically chained verified outcomes.
          </p>
        </div>

        <Button
          variant="destructive"
          size="sm"
          onClick={handleKillSwitch}
          disabled={killBusy}
        >
          {killBusy ? 'Demoting...' : 'Kill Switch (Demote All → L0)'}
        </Button>
      </div>

      {errorMessage && (
        <Alert variant="destructive" className="text-[12px]">
          {errorMessage}
        </Alert>
      )}
      {statusMessage && !errorMessage && (
        <Alert variant="online" className="text-[12px]">
          {statusMessage}
        </Alert>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
        {dashboard.cards.map((card) => {
          const levelStyle = LEVEL_STYLES[card.level] || LEVEL_STYLES[1]
          const pct = Math.round((card.score || 0) * 100)
          return (
            <div
              key={card.category}
              data-testid={`autonomy-card-${card.category}`}
              className="rounded-lg border border-border bg-background p-3.5 flex flex-col gap-2"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className={cn('px-2 py-0.5 rounded text-[11px] font-mono border', levelStyle)}>
                    {card.level_label || `L${card.level}`}
                  </span>
                  <span className="text-[13px] font-medium text-foreground">{card.category}</span>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => handleDemote(card)}
                  disabled={busyCat === card.category || card.level <= 0}
                  className="h-7 px-2.5 text-[11.5px]"
                >
                  {busyCat === card.category ? 'Demoting...' : 'Demote'}
                </Button>
              </div>

              <div className="flex items-center gap-3 text-[11.5px] text-muted-foreground tabular-nums">
                <span>Score: {pct}%</span>
                <span>Samples: {card.sample_size}</span>
                <span>Streak: {card.clean_streak}</span>
                <span className="inline-flex items-center gap-1 capitalize">
                  {card.trend === 'improving' ? (
                    <TrendingUp className="w-3 h-3 text-positive" strokeWidth={1.5} />
                  ) : card.trend === 'declining' ? (
                    <TrendingDown className="w-3 h-3 text-destructive" strokeWidth={1.5} />
                  ) : (
                    <Minus className="w-3 h-3 text-muted-foreground" strokeWidth={1.5} />
                  )}
                  {card.trend}
                </span>
              </div>

              <div className="text-[12px] text-muted-foreground">{card.recommendation}</div>

              {card.demotion_notice && (
                <div className="flex items-start gap-1.5 text-[11px] text-accent bg-accent/10 border border-accent/30 rounded-md px-2.5 py-1.5">
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" strokeWidth={1.5} />
                  <span>
                    Demoted L{card.demotion_notice.from_level} → L{card.demotion_notice.to_level}:{' '}
                    {card.demotion_notice.reason}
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
          className="rounded-lg border border-border bg-background px-3 py-2 flex items-center justify-between gap-3 flex-wrap text-[11.5px] text-muted-foreground"
        >
          <div className="flex items-center gap-2">
            {calibration.beats_baseline ? (
              <CheckCircle2 className="w-3.5 h-3.5 text-positive" strokeWidth={1.5} />
            ) : (
              <ShieldAlert className="w-3.5 h-3.5 text-accent" strokeWidth={1.5} />
            )}
            <span>
              Competence Self-Model: Brier <span className="font-mono text-foreground tabular-nums">{calibration.brier_score.toFixed(4)}</span> vs
              naive <span className="font-mono text-foreground tabular-nums">{calibration.naive_baseline_brier.toFixed(4)}</span> · ECE{' '}
              <span className="font-mono text-foreground tabular-nums">{calibration.ece.toFixed(4)}</span>
            </span>
          </div>
          <span className="tabular-nums">{calibration.sample_size} local calibration observations</span>
        </div>
      )}
    </Card>
  )
}
