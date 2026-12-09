import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Activity, Cpu, Mic, Monitor, RefreshCw, Smartphone } from 'lucide-react'
import { LOCAL_FALLBACK_URL, isLoopbackUrl } from '../lib/backendFallback'
import { cn } from '../lib/utils'
import { apiClient } from '../services/apiClient'
import { Area, AreaChart } from './charts/area-chart'
import { Bar } from './charts/bar'
import { BarChart } from './charts/bar-chart'
import { BarXAxis } from './charts/bar-x-axis'
import { Grid } from './charts/grid'
import { Ring } from './charts/ring'
import { RingCenter } from './charts/ring-center'
import { RingChart } from './charts/ring-chart'
import { ChartTooltip } from './charts/tooltip/chart-tooltip'
import { XAxis } from './charts/x-axis'
import { Alert } from './ui/alert'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { Skeleton } from './ui/skeleton'

interface PerformancePanelProps {
  backendUrl: string
  authenticated: boolean
}

interface TelemetryPerformanceResponse {
  collected_at: string
  local_models: {
    total_inferences: number
    local_offload_pct: number
    p50_ttft_ms: number
    p95_ttft_ms: number
    mean_tokens_per_sec: number
    total_energy_joules: number
    avg_ipw_tokens_per_joule: number
    leaderboard: Array<{
      provider: string
      model: string
      is_local: boolean
      calls: number
      p50_ttft_ms: number
      mean_tokens_per_sec: number
      ipw_tokens_per_joule: number
    }>
    series: Array<{
      date: string
      label?: string
      ttft_ms: number
      tokens_per_sec: number
      ipw?: number
      watts?: number
    }>
  }
  orb: {
    samples: number
    orb_theme: string
    stt_engine: string
    tts_engine: string
    wake_engine: string
    always_on: boolean
    wake_latency_ms: number
    stt_latency_ms: number
    tts_latency_ms: number
    barge_in_ms: number
    total_roundtrip_ms: number
    stage_bars: Array<{ stage: string; latency_ms: number }>
  }
  desktop: {
    samples: number
    cpu_pct: number
    memory_mb: number
    system_memory_pct: number
    power_watts: number
    ws_clients: number
    series: Array<{
      date: string
      cpu_pct: number
      memory_mb: number
      power_watts: number
    }>
  }
  mobile: {
    samples: number
    paired_devices: number
    active_devices: number
    api_rtt_ms: number
    sync_latency_ms: number
    push_delivery_pct: number
    sync_health_pct: number
    rings: Array<{ label: string; value: number; maxValue: number; color?: string }>
    latency_bars: Array<{ metric: string; ms: number }>
  }
}

function ensureTimeSeriesPoints<T extends { date: string }>(rows: T[]): Array<Omit<T, 'date'> & { date: Date }> {
  const mapped = rows.map((row) => ({
    ...row,
    date: new Date(row.date),
  }))
  if (mapped.length === 0) {
    const now = Date.now()
    return [
      { date: new Date(now - 60_000) } as Omit<T, 'date'> & { date: Date },
      { date: new Date(now) } as Omit<T, 'date'> & { date: Date },
    ]
  }
  if (mapped.length === 1) {
    const first = mapped[0]
    const prev = { ...first, date: new Date(first.date.getTime() - 60_000) }
    return [prev, first]
  }
  return mapped
}

export const PerformancePanel: React.FC<PerformancePanelProps> = ({ backendUrl, authenticated }) => {
  const [data, setData] = useState<TelemetryPerformanceResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [modelMetric, setModelMetric] = useState<'tokens_per_sec' | 'ttft_ms'>('tokens_per_sec')
  const [desktopMetric, setDesktopMetric] = useState<'cpu_pct' | 'power_watts'>('cpu_pct')

  const refresh = useCallback(async () => {
    if (!authenticated) return
    setLoading(true)
    setErrorMsg(null)
    try {
      let res = await apiClient.request('/system/telemetry/performance', {
        baseUrl: backendUrl,
        skipUnauthorizedHandler: true,
      })
      if (!res.ok && !isLoopbackUrl(backendUrl) && (res.status === 404 || res.status === 401 || res.status >= 500)) {
        res = await apiClient.request('/system/telemetry/performance', {
          baseUrl: LOCAL_FALLBACK_URL,
          skipAuth: true,
          skipUnauthorizedHandler: true,
        })
      } else if (res.status === 401 && isLoopbackUrl(backendUrl)) {
        res = await apiClient.request('/system/telemetry/performance', {
          baseUrl: backendUrl,
          skipAuth: true,
          skipUnauthorizedHandler: true,
        })
      }
      if (!res.ok) {
        const body = await res.json().catch(() => ({}))
        setErrorMsg(body.detail || `Performance telemetry request failed (${res.status}).`)
        return
      }
      const json = (await res.json()) as TelemetryPerformanceResponse
      setData(json)
    } catch (err) {
      if (!isLoopbackUrl(backendUrl)) {
        try {
          const fallbackRes = await apiClient.request('/system/telemetry/performance', {
            baseUrl: LOCAL_FALLBACK_URL,
            skipAuth: true,
            skipUnauthorizedHandler: true,
          })
          if (fallbackRes.ok) {
            const json = (await fallbackRes.json()) as TelemetryPerformanceResponse
            setData(json)
            return
          }
        } catch {
          // fall through to error banner
        }
      }
      setErrorMsg(err instanceof Error ? err.message : 'Unable to fetch performance telemetry.')
    } finally {
      setLoading(false)
    }
  }, [authenticated, backendUrl])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const modelSeries = useMemo(
    () => ensureTimeSeriesPoints(data?.local_models.series ?? []),
    [data?.local_models.series],
  )
  const desktopSeries = useMemo(
    () => ensureTimeSeriesPoints(data?.desktop.series ?? []),
    [data?.desktop.series],
  )
  const orbBars = useMemo(
    () => data?.orb.stage_bars ?? [],
    [data?.orb.stage_bars],
  )
  const mobileRings = useMemo(
    () => data?.mobile.rings ?? [],
    [data?.mobile.rings],
  )
  const mobileBars = useMemo(
    () => data?.mobile.latency_bars ?? [],
    [data?.mobile.latency_bars],
  )

  return (
    <div className="flex flex-col gap-5 animate-fade-in" data-testid="system-performance-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-[16px] font-medium tracking-[-0.01em] text-foreground flex items-center gap-2">
            <Activity size={16} strokeWidth={1.5} className="text-accent" />
            Unified Runtime Performance &amp; Energy Telemetry
          </h2>
          <p className="text-[12.5px] text-muted-foreground mt-0.5">
            Live telemetry across Local Models, Voice Orb, Desktop App, and Mobile Companion.
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void refresh()}
          disabled={!authenticated || loading}
        >
          <RefreshCw size={13} strokeWidth={1.5} className={loading ? 'animate-spin' : ''} />
          Refresh Metrics
        </Button>
      </div>

      {errorMsg && (
        <Alert variant="destructive" className="text-[12px]">
          {errorMsg}
        </Alert>
      )}

      {loading && !data ? (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
          {[0, 1, 2, 3].map((idx) => (
            <Card key={idx} className="lg:col-span-6 p-6">
              <Skeleton className="h-5 w-48 mb-3" />
              <div className="grid grid-cols-4 gap-2 mb-4">
                <Skeleton className="h-12" />
                <Skeleton className="h-12" />
                <Skeleton className="h-12" />
                <Skeleton className="h-12" />
              </div>
              <Skeleton className="h-44 w-full" />
            </Card>
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
          {/* 1. Local Models Efficiency & IPW */}
          <Card className="lg:col-span-6 flex flex-col gap-4 p-5 sm:p-6" data-testid="perf-local-models-card">
            <CardHeader className="p-0 flex-row items-center justify-between gap-2 space-y-0">
              <div className="flex items-center gap-2.5">
                <Cpu size={16} strokeWidth={1.5} className="text-accent shrink-0" />
                <div>
                  <CardTitle className="text-[14px]">Local Models &amp; IPW Efficiency</CardTitle>
                  <CardDescription className="text-[12px]">
                    TTFT, throughput, and energy efficiency
                  </CardDescription>
                </div>
              </div>
              <Badge variant="accent" className="font-mono">
                {data ? `${data.local_models.local_offload_pct}% local offload` : 'Ready'}
              </Badge>
            </CardHeader>

            <CardContent className="p-0 flex flex-col gap-4">
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11.5px]">
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">P50 / P95 TTFT</div>
                  <div className="font-mono text-foreground tabular-nums mt-0.5">
                    {data && data.local_models.total_inferences > 0
                      ? `${data.local_models.p50_ttft_ms} / ${data.local_models.p95_ttft_ms} ms`
                      : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">Throughput</div>
                  <div className="font-mono text-accent tabular-nums mt-0.5">
                    {data && data.local_models.total_inferences > 0
                      ? `${data.local_models.mean_tokens_per_sec} tok/s`
                      : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">Energy Used</div>
                  <div className="font-mono text-foreground tabular-nums mt-0.5">
                    {data && data.local_models.total_inferences > 0
                      ? `${data.local_models.total_energy_joules} J`
                      : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">Intel / Watt</div>
                  <div className="font-mono text-positive tabular-nums mt-0.5">
                    {data && data.local_models.total_inferences > 0
                      ? `${data.local_models.avg_ipw_tokens_per_joule} tok/J`
                      : '—'}
                  </div>
                </div>
              </div>

              <div className="rounded-xl border border-border bg-background p-3 flex flex-col gap-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11.5px] font-medium text-muted-foreground">
                    {modelMetric === 'tokens_per_sec' ? 'Throughput (tok/s)' : 'Time to first token (ms)'}
                  </span>
                  <div role="group" aria-label="Local model series" className="inline-flex rounded-lg border border-border bg-sidebar p-0.5 text-[11px]">
                    <button
                      type="button"
                      aria-pressed={modelMetric === 'tokens_per_sec'}
                      onClick={() => setModelMetric('tokens_per_sec')}
                      className={cn(
                        'px-2 py-0.5 rounded-md transition-colors cursor-pointer',
                        modelMetric === 'tokens_per_sec'
                          ? 'bg-secondary text-foreground font-medium'
                          : 'text-muted-foreground hover:text-foreground',
                      )}
                    >
                      tok/s
                    </button>
                    <button
                      type="button"
                      aria-pressed={modelMetric === 'ttft_ms'}
                      onClick={() => setModelMetric('ttft_ms')}
                      className={cn(
                        'px-2 py-0.5 rounded-md transition-colors cursor-pointer',
                        modelMetric === 'ttft_ms'
                          ? 'bg-secondary text-foreground font-medium'
                          : 'text-muted-foreground hover:text-foreground',
                      )}
                    >
                      TTFT (ms)
                    </button>
                  </div>
                </div>
                <div className="min-h-[170px]">
                  <AreaChart
                    data={modelSeries}
                    xDataKey="date"
                    aspectRatio="2.4 / 1"
                    margin={{ top: 16, right: 16, bottom: 28, left: 16 }}
                  >
                    <Grid horizontal />
                    {modelMetric === 'tokens_per_sec' ? (
                      <Area dataKey="tokens_per_sec" fill="#f5a623" stroke="#f5a623" fillOpacity={0.22} />
                    ) : (
                      <Area dataKey="ttft_ms" fill="#ededed" stroke="#ededed" fillOpacity={0.16} />
                    )}
                    <XAxis />
                    <ChartTooltip
                      rows={(point) =>
                        modelMetric === 'tokens_per_sec'
                          ? [{ color: '#f5a623', label: 'Throughput (tok/s)', value: Number(point.tokens_per_sec ?? 0) }]
                          : [{ color: '#ededed', label: 'TTFT (ms)', value: Number(point.ttft_ms ?? 0) }]
                      }
                    />
                  </AreaChart>
                </div>
              </div>

              {data && data.local_models.leaderboard.length > 0 && (
                <div className="flex flex-col gap-1">
                  {data.local_models.leaderboard.slice(0, 4).map((row) => (
                    <div
                      key={`${row.provider}:${row.model}`}
                      className="flex items-center justify-between gap-2 rounded-lg border border-border bg-background px-2.5 py-1.5 text-[11.5px] font-mono"
                    >
                      <span className="text-foreground truncate flex items-center gap-1.5">
                        <Cpu size={12} strokeWidth={1.5} className={row.is_local ? 'text-accent' : 'text-online'} />
                        {row.provider}:{row.model}
                      </span>
                      <span className="text-muted-foreground shrink-0 tabular-nums">
                        {row.mean_tokens_per_sec} tok/s · {row.ipw_tokens_per_joule} tok/J
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          {/* 2. Desktop App Host & Process Performance */}
          <Card className="lg:col-span-6 flex flex-col gap-4 p-5 sm:p-6" data-testid="perf-desktop-card">
            <CardHeader className="p-0 flex-row items-center justify-between gap-2 space-y-0">
              <div className="flex items-center gap-2.5">
                <Monitor size={16} strokeWidth={1.5} className="text-foreground shrink-0" />
                <div>
                  <CardTitle className="text-[14px]">Desktop App Performance</CardTitle>
                  <CardDescription className="text-[12px]">
                    Host CPU load, process RAM, and board power draw
                  </CardDescription>
                </div>
              </div>
              <Badge variant="outline" className="font-mono">
                {data ? `${data.desktop.ws_clients} WS live` : 'Host'}
              </Badge>
            </CardHeader>

            <CardContent className="p-0 flex flex-col gap-4">
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11.5px]">
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">CPU Usage</div>
                  <div className="font-mono text-foreground tabular-nums mt-0.5">
                    {data ? `${data.desktop.cpu_pct}%` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">Process RAM</div>
                  <div className="font-mono text-foreground tabular-nums mt-0.5">
                    {data ? `${data.desktop.memory_mb} MB` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">System Mem</div>
                  <div className="font-mono text-secondary-foreground tabular-nums mt-0.5">
                    {data ? `${data.desktop.system_memory_pct}%` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">Power Draw</div>
                  <div className="font-mono text-accent tabular-nums mt-0.5">
                    {data ? `${data.desktop.power_watts} W` : '—'}
                  </div>
                </div>
              </div>

              <div className="rounded-xl border border-border bg-background p-3 flex flex-col gap-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11.5px] font-medium text-muted-foreground">
                    {desktopMetric === 'cpu_pct' ? 'Host CPU load (%)' : 'Board power draw (W)'}
                  </span>
                  <div role="group" aria-label="Desktop telemetry series" className="inline-flex rounded-lg border border-border bg-sidebar p-0.5 text-[11px]">
                    <button
                      type="button"
                      aria-pressed={desktopMetric === 'cpu_pct'}
                      onClick={() => setDesktopMetric('cpu_pct')}
                      className={cn(
                        'px-2 py-0.5 rounded-md transition-colors cursor-pointer',
                        desktopMetric === 'cpu_pct'
                          ? 'bg-secondary text-foreground font-medium'
                          : 'text-muted-foreground hover:text-foreground',
                      )}
                    >
                      CPU (%)
                    </button>
                    <button
                      type="button"
                      aria-pressed={desktopMetric === 'power_watts'}
                      onClick={() => setDesktopMetric('power_watts')}
                      className={cn(
                        'px-2 py-0.5 rounded-md transition-colors cursor-pointer',
                        desktopMetric === 'power_watts'
                          ? 'bg-secondary text-foreground font-medium'
                          : 'text-muted-foreground hover:text-foreground',
                      )}
                    >
                      Power (W)
                    </button>
                  </div>
                </div>
                <div className="min-h-[170px]">
                  <AreaChart
                    data={desktopSeries}
                    xDataKey="date"
                    aspectRatio="2.4 / 1"
                    margin={{ top: 16, right: 16, bottom: 28, left: 16 }}
                  >
                    <Grid horizontal />
                    {desktopMetric === 'cpu_pct' ? (
                      <Area dataKey="cpu_pct" fill="#ededed" stroke="#ededed" fillOpacity={0.18} />
                    ) : (
                      <Area dataKey="power_watts" fill="#f5a623" stroke="#f5a623" fillOpacity={0.22} />
                    )}
                    <XAxis />
                    <ChartTooltip
                      rows={(point) =>
                        desktopMetric === 'cpu_pct'
                          ? [{ color: '#ededed', label: 'CPU (%)', value: Number(point.cpu_pct ?? 0) }]
                          : [{ color: '#f5a623', label: 'Power (W)', value: Number(point.power_watts ?? 0) }]
                      }
                    />
                  </AreaChart>
                </div>
              </div>
            </CardContent>
          </Card>

          {/* 3. Voice Orb Pipeline Latency */}
          <Card className="lg:col-span-6 flex flex-col gap-4 p-5 sm:p-6" data-testid="perf-orb-card">
            <CardHeader className="p-0 flex-row items-center justify-between gap-2 space-y-0">
              <div className="flex items-center gap-2.5">
                <Mic size={16} strokeWidth={1.5} className="text-accent shrink-0" />
                <div>
                  <CardTitle className="text-[14px]">Voice Orb Pipeline Latency</CardTitle>
                  <CardDescription className="text-[12px]">
                    Wake detection, STT, TTS synthesis &amp; barge-in (ms)
                  </CardDescription>
                </div>
              </div>
              <Badge variant="outline" className="font-mono">
                {data ? `${data.orb.orb_theme} · ${data.orb.stt_engine}` : 'sunday_orb'}
              </Badge>
            </CardHeader>

            <CardContent className="p-0 flex flex-col gap-4">
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11.5px]">
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">Wake Latency</div>
                  <div className="font-mono text-foreground tabular-nums mt-0.5">
                    {data ? `${data.orb.wake_latency_ms} ms` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">STT</div>
                  <div className="font-mono text-foreground tabular-nums mt-0.5">
                    {data ? `${data.orb.stt_latency_ms} ms` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">TTS ({data?.orb.tts_engine ?? 'kokoro'})</div>
                  <div className="font-mono text-positive tabular-nums mt-0.5">
                    {data ? `${data.orb.tts_latency_ms} ms` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                  <div className="text-[11px] text-muted-foreground">Roundtrip</div>
                  <div className="font-mono text-accent tabular-nums mt-0.5">
                    {data ? `${data.orb.total_roundtrip_ms} ms` : '—'}
                  </div>
                </div>
              </div>

              <div className="rounded-xl border border-border bg-background p-3 min-h-[190px] flex items-center justify-center">
                {orbBars.length > 0 ? (
                  <div className="w-full">
                    <BarChart
                      data={orbBars}
                      xDataKey="stage"
                      aspectRatio="2.4 / 1"
                      margin={{ top: 18, right: 16, bottom: 34, left: 16 }}
                    >
                      <Grid horizontal />
                      <Bar dataKey="latency_ms" fill="#f5a623" lineCap="round" minBarHeight={6} />
                      <BarXAxis showAllLabels />
                      <ChartTooltip
                        rows={(point) => [{ color: '#f5a623', label: 'Latency (ms)', value: Number(point.latency_ms ?? 0) }]}
                      />
                    </BarChart>
                  </div>
                ) : (
                  <span className="text-[12px] text-muted-foreground">No voice pipeline telemetry recorded yet.</span>
                )}
              </div>
            </CardContent>
          </Card>

          {/* 4. Mobile App Companion & Sync Health */}
          <Card className="lg:col-span-6 flex flex-col gap-4 p-5 sm:p-6" data-testid="perf-mobile-card">
            <CardHeader className="p-0 flex-row items-center justify-between gap-2 space-y-0">
              <div className="flex items-center gap-2.5">
                <Smartphone size={16} strokeWidth={1.5} className="text-online shrink-0" />
                <div>
                  <CardTitle className="text-[14px]">Mobile App Sync &amp; Relay Health</CardTitle>
                  <CardDescription className="text-[12px]">
                    Paired devices, LAN/relay RTT, state sync &amp; push delivery
                  </CardDescription>
                </div>
              </div>
              <Badge variant="positive" className="font-mono">
                {data ? `${data.mobile.active_devices}/${data.mobile.paired_devices} devices active` : 'Mobile'}
              </Badge>
            </CardHeader>

            <CardContent className="p-0">
              <div className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-center">
                <div className="sm:col-span-5 rounded-xl border border-border bg-background p-3 flex flex-col items-center justify-center min-h-[210px]">
                  {mobileRings.length > 0 ? (
                    <>
                      <RingChart data={mobileRings} size={172} strokeWidth={11} ringGap={5} baseInnerRadius={40}>
                        {mobileRings.map((ring, idx) => (
                          <Ring key={ring.label} index={idx} color={ring.color} showGlow={false} />
                        ))}
                        <RingCenter defaultLabel="Mobile" suffix="%" centerMode="average" />
                      </RingChart>
                      <div className="flex flex-wrap justify-center gap-x-3 gap-y-1 mt-2 text-[11px] text-muted-foreground">
                        {mobileRings.map((r) => (
                          <span key={r.label} className="inline-flex items-center gap-1 tabular-nums">
                            <span className="size-2 rounded-full" style={{ backgroundColor: r.color || '#38bdf8' }} />
                            {r.label}: {r.value}%
                          </span>
                        ))}
                      </div>
                    </>
                  ) : (
                    <span className="text-[12px] text-muted-foreground">No mobile telemetry yet.</span>
                  )}
                </div>

                <div className="sm:col-span-7 flex flex-col gap-2.5">
                  <div className="grid grid-cols-3 gap-2 text-[11.5px]">
                    <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                      <div className="text-[11px] text-muted-foreground">API RTT</div>
                      <div className="font-mono text-online tabular-nums mt-0.5">
                        {data ? `${data.mobile.api_rtt_ms} ms` : '—'}
                      </div>
                    </div>
                    <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                      <div className="text-[11px] text-muted-foreground">State Sync</div>
                      <div className="font-mono text-foreground tabular-nums mt-0.5">
                        {data ? `${data.mobile.sync_latency_ms} ms` : '—'}
                      </div>
                    </div>
                    <div className="rounded-lg border border-border bg-background px-2.5 py-2">
                      <div className="text-[11px] text-muted-foreground">Push OK</div>
                      <div className="font-mono text-positive tabular-nums mt-0.5">
                        {data ? `${data.mobile.push_delivery_pct}%` : '—'}
                      </div>
                    </div>
                  </div>

                  <div className="rounded-xl border border-border bg-background p-3 min-h-[135px] flex items-center justify-center">
                    {mobileBars.length > 0 ? (
                      <div className="w-full">
                        <BarChart
                          data={mobileBars}
                          xDataKey="metric"
                          aspectRatio="2.4 / 1"
                          margin={{ top: 14, right: 12, bottom: 30, left: 12 }}
                        >
                          <Grid horizontal />
                          <Bar dataKey="ms" fill="#38bdf8" lineCap="round" minBarHeight={6} />
                          <BarXAxis showAllLabels />
                          <ChartTooltip
                            rows={(point) => [{ color: '#38bdf8', label: 'Latency (ms)', value: Number(point.ms ?? 0) }]}
                          />
                        </BarChart>
                      </div>
                    ) : (
                      <span className="text-[12px] text-muted-foreground">No latency samples yet.</span>
                    )}
                  </div>
                </div>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  )
}
