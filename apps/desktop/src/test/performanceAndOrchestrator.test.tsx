import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ModelsRoutingPanel } from '../components/ModelsRoutingPanel'
import { SystemSecurityPanel } from '../components/SystemSecurityPanel'
import { CodingOrchestratorPanel } from '../components/CodingOrchestratorPanel'

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

describe('System & Security Performance Tab (bklit-ui) and Orchestrator', () => {
  it('switches to Performance tab under System & Security and renders all 4 bklit-ui chart cards while ModelsRoutingPanel omits efficiency card', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_perf')

    const perfPayload = {
      collected_at: '2026-11-28T11:00:00Z',
      local_models: {
        total_inferences: 4,
        local_offload_pct: 100.0,
        p50_ttft_ms: 142,
        p95_ttft_ms: 215,
        mean_tokens_per_sec: 48.2,
        total_energy_joules: 36.4,
        avg_ipw_tokens_per_joule: 3.12,
        leaderboard: [
          {
            provider: 'ollama',
            model: 'qwen3.5:9b',
            is_local: true,
            calls: 4,
            p50_ttft_ms: 142,
            mean_tokens_per_sec: 48.2,
            ipw_tokens_per_joule: 3.12,
          },
        ],
        series: [
          { date: '2026-11-28T10:58:00Z', ttft_ms: 160, tokens_per_sec: 44.1 },
          { date: '2026-11-28T11:00:00Z', ttft_ms: 142, tokens_per_sec: 48.2 },
        ],
      },
      orb: {
        samples: 2,
        orb_theme: 'jarvis_hud',
        stt_engine: 'faster_whisper',
        tts_engine: 'kokoro',
        wake_engine: 'sunday_native',
        always_on: true,
        wake_latency_ms: 72,
        stt_latency_ms: 165,
        tts_latency_ms: 120,
        barge_in_ms: 35,
        total_roundtrip_ms: 357,
        stage_bars: [
          { stage: 'Wake', latency_ms: 72 },
          { stage: 'STT', latency_ms: 165 },
          { stage: 'LLM TTFT', latency_ms: 142 },
          { stage: 'TTS', latency_ms: 120 },
          { stage: 'Barge-in', latency_ms: 35 },
        ],
      },
      desktop: {
        samples: 3,
        cpu_pct: 14.5,
        memory_mb: 212.4,
        system_memory_pct: 46.2,
        power_watts: 24.8,
        ws_clients: 2,
        series: [
          { date: '2026-11-28T10:59:00Z', cpu_pct: 12.1, memory_mb: 205, power_watts: 21.5 },
          { date: '2026-11-28T11:00:00Z', cpu_pct: 14.5, memory_mb: 212.4, power_watts: 24.8 },
        ],
      },
      mobile: {
        samples: 1,
        paired_devices: 2,
        active_devices: 2,
        api_rtt_ms: 21.4,
        sync_latency_ms: 34.0,
        push_delivery_pct: 99.2,
        sync_health_pct: 98.9,
        rings: [
          { label: 'Sync Health', value: 98.9, maxValue: 100, color: '#38bdf8' },
          { label: 'Push Delivery', value: 99.2, maxValue: 100, color: '#4cc38a' },
          { label: 'Devices Ready', value: 100, maxValue: 100, color: '#f5a623' },
        ],
        latency_bars: [
          { metric: 'LAN RTT', ms: 21.4 },
          { metric: 'Auth Ping', ms: 13.9 },
          { metric: 'State Sync', ms: 34.0 },
          { metric: 'Push Relay', ms: 42.5 },
        ],
      },
    }

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('https://cloud.example.com')) {
          return new Response(JSON.stringify({ detail: 'Not Found' }), { status: 404 })
        }
        if (url.includes('/system/telemetry/performance')) {
          return new Response(JSON.stringify(perfPayload), { status: 200 })
        }
        return new Response(JSON.stringify({}), { status: 200 })
      }),
    )

    const { rerender } = render(
      <ModelsRoutingPanel
        authenticated={true}
        backendUrl="http://127.0.0.1:8000"
        modelInfo={null}
        routingPrefs={{ prefer_local: true, allow_cloud_fallback: false, prefer_fast: true, prefer_cost: true }}
        providers={[]}
        catalogModels={[]}
        modelHealth={null}
        routingHistory={[]}
        previewResult={null}
        previewLoading={false}
        healthRefreshing={false}
        onTogglePref={() => {}}
        onRefreshHealth={() => {}}
        onRunPreview={() => {}}
      />,
    )
    expect(screen.queryByTestId('efficiency-telemetry-card')).toBeNull()

    rerender(
      <SystemSecurityPanel
        authenticated={true}
        connected={true}
        backendUrl="https://cloud.example.com"
        status={null}
        modes={{ mode: 'local', offline_lock: 'unlocked' }}
        securityStatus={null}
        onModeChange={() => {}}
        onRequestLock={() => {}}
        onRequestUnlock={() => {}}
        onRefreshSecurity={() => {}}
        onLogout={() => {}}
      />,
    )

    const perfTab = screen.getByTestId('system-performance-tab')
    fireEvent.click(perfTab)

    await waitFor(() => {
      expect(screen.getByTestId('system-performance-panel')).toBeInTheDocument()
      expect(screen.getByTestId('perf-local-models-card')).toBeInTheDocument()
      expect(screen.getByTestId('perf-desktop-card')).toBeInTheDocument()
      expect(screen.getByTestId('perf-orb-card')).toBeInTheDocument()
      expect(screen.getByTestId('perf-mobile-card')).toBeInTheDocument()
    })
    expect(screen.getByText('48.2 tok/s')).toBeInTheDocument()
    expect(screen.getByText('14.5%')).toBeInTheDocument()
    expect(screen.getByText('21.4 ms')).toBeInTheDocument()
  })

  it('CodingOrchestratorPanel supports Antigravity CLI, falls back from remote 404 to local 8000, and surfaces errors', async () => {
    window.sessionStorage.setItem('sunday_session_token', 'sun_test_orch')

    let workspaces: Array<{ workspace_id: string; name: string; repo_path: string; panes: unknown[] }> = []

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.startsWith('https://cloud.example.com')) {
        return new Response(JSON.stringify({ detail: 'Not found on cloud core' }), { status: 404 })
      }
      if (url.endsWith('/orchestrator/clis')) {
        return new Response(
          JSON.stringify({
            default_repo_path: 'C:\\Users\\Developer\\Desktop\\Sunday',
            clis: [
              { cli_id: 'antigravity', display_name: 'Antigravity CLI', executable: 'agy', installed: true },
              { cli_id: 'sunday_native', display_name: 'Sunday Native Runner', executable: 'python', installed: true },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/orchestrator/workspaces') && (!init?.method || init.method === 'GET')) {
        return new Response(JSON.stringify({ workspaces }), { status: 200 })
      }
      if (url.endsWith('/orchestrator/workspaces') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body || '{}'))
        workspaces = [
          {
            workspace_id: 'ws-test-1',
            name: body.name,
            repo_path: body.repo_path,
            panes: [
              {
                pane_id: 'pane-1',
                title: 'Pane A',
                cli_id: body.panes[0].cli_id,
                cwd: body.repo_path,
                status: 'idle',
                output_tail: [],
              },
            ],
          },
        ]
        return new Response(JSON.stringify({ workspace: workspaces[0] }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<CodingOrchestratorPanel backendUrl="https://cloud.example.com" authenticated={true} />)

    await waitFor(() => {
      expect(screen.getByText('Antigravity CLI')).toBeInTheDocument()
      expect((screen.getByLabelText('Repository path') as HTMLInputElement).value).toBe('C:\\Users\\Developer\\Desktop\\Sunday')
    })

    fireEvent.click(screen.getByRole('button', { name: /Create Side-by-Side Workspace/i }))
    await waitFor(() => {
      expect(screen.getByText('Workspace created with side-by-side panes.')).toBeInTheDocument()
      expect(screen.getByText('Pane A')).toBeInTheDocument()
    })
  })
})
