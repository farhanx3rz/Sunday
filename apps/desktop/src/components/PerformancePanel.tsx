import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Activity, Cpu, Mic, Monitor, RefreshCw, Smartphone, Zap } from 'lucide-react'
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

const LOCAL_FALLBACK_URL = 'http://127.0.0.1:8000'

function isLoopbackUrl(url: string): boolean {
  return /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i.test(url.trim().replace(/\/+$/, ''))
}

export const PerformancePanel: React.FC<PerformancePanelProps> = ({ backendUrl, authenticated }) => {
  const [data, setData] = useState<TelemetryPerformanceResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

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
    <div className="space-y-5 animate-fade-in" data-testid="system-performance-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-white flex items-center gap-2">
            <Activity size={16} className="text-sky-400" />
            Unified Runtime Performance &amp; Energy Telemetry
          </h2>
          <p className="text-[12.5px] text-white/45 mt-0.5">
            Live Bklit UI telemetry across Local Models, Voice Orb, Desktop App, and Mobile Companion.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={!authenticated || loading}
          className="sunday-btn-secondary px-3 py-1.5 rounded-lg text-[12px] inline-flex items-center gap-1.5 disabled:opacity-40"
        >
          <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
          Refresh Metrics
        </button>
      </div>

      {errorMsg && (
        <div className="rounded-lg border border-rose-400/30 bg-rose-500/10 px-3.5 py-2 text-[12px] text-rose-200">
          {errorMsg}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* 1. Local Models Efficiency & IPW */}
        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-6 space-y-4" data-testid="perf-local-models-card">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Zap size={15} className="text-emerald-400" />
              <div>
                <h3 className="text-[14px] font-semibold text-white">Local Models &amp; IPW Efficiency</h3>
                <p className="text-[11.5px] text-white/45">TTFT (ms) vs throughput (tok/s) &amp; energy efficiency</p>
              </div>
            </div>
            <span className="text-[11px] font-mono text-emerald-300">
              {data ? `${data.local_models.local_offload_pct}% local offload` : 'Ready'}
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11.5px]">
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">P50 / P95 TTFT</div>
              <div className="font-mono text-white tabular-nums mt-0.5">
                {data && data.local_models.total_inferences > 0
                  ? `${data.local_models.p50_ttft_ms} / ${data.local_models.p95_ttft_ms} ms`
                  : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">Throughput</div>
              <div className="font-mono text-sky-300 tabular-nums mt-0.5">
                {data && data.local_models.total_inferences > 0
                  ? `${data.local_models.mean_tokens_per_sec} tok/s`
                  : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">Energy Used</div>
              <div className="font-mono text-amber-300 tabular-nums mt-0.5">
                {data && data.local_models.total_inferences > 0
                  ? `${data.local_models.total_energy_joules} J`
                  : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">Intel / Watt</div>
              <div className="font-mono text-emerald-300 tabular-nums mt-0.5">
                {data && data.local_models.total_inferences > 0
                  ? `${data.local_models.avg_ipw_tokens_per_joule} tok/J`
                  : '—'}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-white/[0.06] bg-black/30 p-3 min-h-[190px]">
            <AreaChart
              data={modelSeries}
              xDataKey="date"
              aspectRatio="2.4 / 1"
              margin={{ top: 18, right: 16, bottom: 32, left: 16 }}
            >
              <Grid horizontal />
              <Area dataKey="tokens_per_sec" fill="#4cc38a" stroke="#4cc38a" fillOpacity={0.35} />
              <Area dataKey="ttft_ms" fill="#38bdf8" stroke="#38bdf8" fillOpacity={0.2} />
              <XAxis />
              <ChartTooltip
                rows={(point) => [
                  { color: '#4cc38a', label: 'Throughput (tok/s)', value: Number(point.tokens_per_sec ?? 0) },
                  { color: '#38bdf8', label: 'TTFT (ms)', value: Number(point.ttft_ms ?? 0) },
                ]}
              />
            </AreaChart>
          </div>

          {data && data.local_models.leaderboard.length > 0 && (
            <div className="space-y-1">
              {data.local_models.leaderboard.slice(0, 4).map((row) => (
                <div
                  key={`${row.provider}:${row.model}`}
                  className="flex items-center justify-between gap-2 rounded border border-white/[0.05] bg-black/30 px-2.5 py-1.5 text-[11px] font-mono"
                >
                  <span className="text-white/85 truncate flex items-center gap-1.5">
                    <Cpu size={11} className={row.is_local ? 'text-emerald-400' : 'text-sky-400'} />
                    {row.provider}:{row.model}
                  </span>
                  <span className="text-white/60 shrink-0 tabular-nums">
                    {row.mean_tokens_per_sec} tok/s · {row.ipw_tokens_per_joule} tok/J
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* 2. Desktop App Host & Process Performance */}
        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-6 space-y-4" data-testid="perf-desktop-card">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Monitor size={15} className="text-sky-400" />
              <div>
                <h3 className="text-[14px] font-semibold text-white">Desktop App Performance</h3>
                <p className="text-[11.5px] text-white/45">Host CPU load (%), process RAM, and board power draw (W)</p>
              </div>
            </div>
            <span className="text-[11px] font-mono text-sky-300">
              {data ? `${data.desktop.ws_clients} WS live` : 'Host'}
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11.5px]">
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">CPU Usage</div>
              <div className="font-mono text-sky-300 tabular-nums mt-0.5">
                {data ? `${data.desktop.cpu_pct}%` : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">Process RAM</div>
              <div className="font-mono text-white tabular-nums mt-0.5">
                {data ? `${data.desktop.memory_mb} MB` : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">System Mem</div>
              <div className="font-mono text-white/80 tabular-nums mt-0.5">
                {data ? `${data.desktop.system_memory_pct}%` : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">Power Draw</div>
              <div className="font-mono text-amber-300 tabular-nums mt-0.5">
                {data ? `${data.desktop.power_watts} W` : '—'}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-white/[0.06] bg-black/30 p-3 min-h-[190px]">
            <AreaChart
              data={desktopSeries}
              xDataKey="date"
              aspectRatio="2.4 / 1"
              margin={{ top: 18, right: 16, bottom: 32, left: 16 }}
            >
              <Grid horizontal />
              <Area dataKey="cpu_pct" fill="#38bdf8" stroke="#38bdf8" fillOpacity={0.35} />
              <Area dataKey="power_watts" fill="#f5a623" stroke="#f5a623" fillOpacity={0.22} />
              <XAxis />
              <ChartTooltip
                rows={(point) => [
                  { color: '#38bdf8', label: 'CPU (%)', value: Number(point.cpu_pct ?? 0) },
                  { color: '#f5a623', label: 'Power (W)', value: Number(point.power_watts ?? 0) },
                ]}
              />
            </AreaChart>
          </div>
        </section>

        {/* 3. Voice Orb Pipeline Latency */}
        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-6 space-y-4" data-testid="perf-orb-card">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Mic size={15} className="text-[#f5a623]" />
              <div>
                <h3 className="text-[14px] font-semibold text-white">Voice Orb Pipeline Latency</h3>
                <p className="text-[11.5px] text-white/45">Wake detection, STT, LLM TTFT, TTS synthesis &amp; barge-in (ms)</p>
              </div>
            </div>
            <span className="text-[11px] font-mono text-amber-300">
              {data ? `${data.orb.orb_theme} · ${data.orb.stt_engine}` : 'sunday_orb'}
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11.5px]">
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">Wake Latency</div>
              <div className="font-mono text-white tabular-nums mt-0.5">
                {data ? `${data.orb.wake_latency_ms} ms` : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">STT</div>
              <div className="font-mono text-sky-300 tabular-nums mt-0.5">
                {data ? `${data.orb.stt_latency_ms} ms` : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">TTS ({data?.orb.tts_engine ?? 'kokoro'})</div>
              <div className="font-mono text-emerald-300 tabular-nums mt-0.5">
                {data ? `${data.orb.tts_latency_ms} ms` : '—'}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
              <div className="text-[10px] text-white/45">Roundtrip</div>
              <div className="font-mono text-amber-300 tabular-nums mt-0.5">
                {data ? `${data.orb.total_roundtrip_ms} ms` : '—'}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-white/[0.06] bg-black/30 p-3 min-h-[190px] flex items-center justify-center">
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
              <span className="text-[12px] text-white/45">No voice pipeline telemetry recorded yet.</span>
            )}
          </div>
        </section>

        {/* 4. Mobile App Companion & Sync Health */}
        <section className="obsidian-card rounded-2xl p-5 sm:p-6 lg:col-span-6 space-y-4" data-testid="perf-mobile-card">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Smartphone size={15} className="text-emerald-400" />
              <div>
                <h3 className="text-[14px] font-semibold text-white">Mobile App Sync &amp; Relay Health</h3>
                <p className="text-[11.5px] text-white/45">Paired devices, LAN/relay RTT, state sync &amp; push delivery</p>
              </div>
            </div>
            <span className="text-[11px] font-mono text-emerald-300">
              {data ? `${data.mobile.active_devices}/${data.mobile.paired_devices} devices active` : 'Mobile'}
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-center">
            <div className="sm:col-span-5 rounded-xl border border-white/[0.06] bg-black/30 p-3 flex flex-col items-center justify-center min-h-[210px]">
              {mobileRings.length > 0 ? (
                <>
                  <RingChart data={mobileRings} size={172} strokeWidth={11} ringGap={5} baseInnerRadius={40}>
                    {mobileRings.map((ring, idx) => (
                      <Ring key={ring.label} index={idx} color={ring.color} />
                    ))}
                    <RingCenter defaultLabel="Mobile" suffix="%" centerMode="average" />
                  </RingChart>
                  <div className="flex flex-wrap justify-center gap-x-3 gap-y-1 mt-2 text-[10.5px] text-white/65">
                    {mobileRings.map((r) => (
                      <span key={r.label} className="inline-flex items-center gap-1">
                        <span className="size-2 rounded-full" style={{ backgroundColor: r.color }} />
                        {r.label}: {r.value}%
                      </span>
                    ))}
                  </div>
                </>
              ) : (
                <span className="text-[12px] text-white/45">No mobile telemetry yet.</span>
              )}
            </div>

            <div className="sm:col-span-7 space-y-2.5">
              <div className="grid grid-cols-3 gap-2 text-[11px]">
                <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
                  <div className="text-[10px] text-white/45">API RTT</div>
                  <div className="font-mono text-sky-300 tabular-nums mt-0.5">
                    {data ? `${data.mobile.api_rtt_ms} ms` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
                  <div className="text-[10px] text-white/45">State Sync</div>
                  <div className="font-mono text-white tabular-nums mt-0.5">
                    {data ? `${data.mobile.sync_latency_ms} ms` : '—'}
                  </div>
                </div>
                <div className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2">
                  <div className="text-[10px] text-white/45">Push OK</div>
                  <div className="font-mono text-emerald-300 tabular-nums mt-0.5">
                    {data ? `${data.mobile.push_delivery_pct}%` : '—'}
                  </div>
                </div>
              </div>

              <div className="rounded-xl border border-white/[0.06] bg-black/30 p-3 min-h-[135px] flex items-center justify-center">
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
                  <span className="text-[12px] text-white/45">No latency samples yet.</span>
                )}
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  )
}
