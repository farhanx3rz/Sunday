import React, { useCallback, useEffect, useState } from 'react'
import { AlertCircle, GitBranch, Play, Plus, RefreshCw, Square, Terminal, Trash2 } from 'lucide-react'
import { apiClient } from '../services/apiClient'

interface CLIProfile {
  cli_id: string
  display_name: string
  executable: string
  installed: boolean
  resolved_path?: string | null
}

interface PaneData {
  pane_id: string
  title: string
  cli_id: string
  cwd: string
  worktree?: { branch_name: string; worktree_path: string } | null
  status: string
  exit_code?: number | null
  output_tail: string[]
}

interface WorkspaceData {
  workspace_id: string
  name: string
  repo_path: string
  panes: PaneData[]
}

interface CodingOrchestratorPanelProps {
  backendUrl: string
  authenticated: boolean
}

const LOCAL_FALLBACK_URL = 'http://127.0.0.1:8000'

function isLoopbackUrl(url: string): boolean {
  return /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i.test(url.trim().replace(/\/+$/, ''))
}

async function parseErrorMessage(res: Response, fallback: string): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown; message?: unknown }
    if (typeof body?.detail === 'string' && body.detail.trim()) return body.detail
    if (typeof body?.message === 'string' && body.message.trim()) return body.message
  } catch {
    // ignore non-json
  }
  return `${fallback} (HTTP ${res.status})`
}

export const CodingOrchestratorPanel: React.FC<CodingOrchestratorPanelProps> = ({
  backendUrl,
  authenticated,
}) => {
  const [effectiveUrl, setEffectiveUrl] = useState(backendUrl)
  const [clis, setClis] = useState<CLIProfile[]>([])
  const [workspaces, setWorkspaces] = useState<WorkspaceData[]>([])
  const [repoPath, setRepoPath] = useState('.')
  const [wsName, setWsName] = useState('Parallel Sprint')
  const [paneACli, setPaneACli] = useState('antigravity')
  const [paneBCli, setPaneBCli] = useState('sunday_native')
  const [useWorktrees, setUseWorktrees] = useState(true)
  const [briefsByWs, setBriefsByWs] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  useEffect(() => {
    setEffectiveUrl(backendUrl)
  }, [backendUrl])

  const requestOrch = useCallback(
    async (path: string, init?: { method?: string; headers?: Record<string, string>; body?: string }) => {
      const targetUrl = effectiveUrl || backendUrl
      const useLoopbackDirect = isLoopbackUrl(targetUrl) && !isLoopbackUrl(backendUrl)
      try {
        const res = await apiClient.request(path, {
          baseUrl: targetUrl,
          skipAuth: useLoopbackDirect,
          skipUnauthorizedHandler: true,
          ...init,
        })
        if ((res.status === 404 || res.status === 401) && !isLoopbackUrl(targetUrl)) {
          const fallbackRes = await apiClient.request(path, {
            baseUrl: LOCAL_FALLBACK_URL,
            skipAuth: true,
            skipUnauthorizedHandler: true,
            ...init,
          })
          if (fallbackRes.ok || fallbackRes.status !== 404) {
            setEffectiveUrl(LOCAL_FALLBACK_URL)
            return fallbackRes
          }
        } else if (res.status === 401 && isLoopbackUrl(targetUrl)) {
          return await apiClient.request(path, {
            baseUrl: targetUrl,
            skipAuth: true,
            skipUnauthorizedHandler: true,
            ...init,
          })
        }
        return res
      } catch (err) {
        if (!isLoopbackUrl(targetUrl)) {
          const fallbackRes = await apiClient.request(path, {
            baseUrl: LOCAL_FALLBACK_URL,
            skipAuth: true,
            skipUnauthorizedHandler: true,
            ...init,
          })
          setEffectiveUrl(LOCAL_FALLBACK_URL)
          return fallbackRes
        }
        throw err
      }
    },
    [backendUrl, effectiveUrl],
  )

  const refresh = useCallback(async () => {
    if (!authenticated) return
    setBusy(true)
    try {
      const [cliRes, wsRes] = await Promise.all([
        requestOrch('/orchestrator/clis'),
        requestOrch('/orchestrator/workspaces'),
      ])
      if (cliRes.ok) {
        const d = (await cliRes.json()) as { clis?: CLIProfile[]; default_repo_path?: string }
        const list = Array.isArray(d.clis) ? d.clis : []
        setClis(list)
        if (d.default_repo_path) {
          setRepoPath((prev) => (prev.trim() === '.' || prev.trim() === '' ? d.default_repo_path! : prev))
        }
        if (list.length > 0) {
          const agy = list.find((c) => c.cli_id === 'antigravity')
          setPaneACli((prev) => {
            if (prev !== 'antigravity') return prev
            return agy?.installed ? 'antigravity' : 'sunday_native'
          })
        }
        setErrorMsg(null)
      } else {
        setErrorMsg(await parseErrorMessage(cliRes, 'Could not load Coding CLI Orchestrator'))
      }
      if (wsRes.ok) {
        const d = (await wsRes.json()) as { workspaces?: WorkspaceData[] }
        setWorkspaces(Array.isArray(d.workspaces) ? d.workspaces : [])
      } else if (cliRes.ok) {
        setErrorMsg(await parseErrorMessage(wsRes, 'Could not list coding workspaces'))
      }
    } catch (err) {
      setErrorMsg(
        err instanceof Error
          ? `Local orchestrator unreachable (${err.message}). Ensure Sunday local backend is running on port 8000.`
          : 'Local orchestrator unreachable.',
      )
    } finally {
      setBusy(false)
    }
  }, [authenticated, requestOrch])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const hasRunningPane = workspaces.some((ws) => ws.panes.some((p) => p.status === 'running'))

  useEffect(() => {
    if (!authenticated || !hasRunningPane) return
    const timer = window.setInterval(() => {
      void requestOrch('/orchestrator/workspaces')
        .then((r) => (r.ok ? r.json() : null))
        .then((d: { workspaces?: WorkspaceData[] } | null) => {
          if (d?.workspaces) setWorkspaces(d.workspaces)
        })
        .catch(() => {})
    }, 1500)
    return () => window.clearInterval(timer)
  }, [authenticated, hasRunningPane, requestOrch])

  const handleCreateWorkspace = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!authenticated || !repoPath.trim()) return
    setBusy(true)
    setErrorMsg(null)
    setStatusMsg(null)
    try {
      const res = await requestOrch('/orchestrator/workspaces', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: wsName.trim() || 'Workspace',
          repo_path: repoPath.trim(),
          use_worktrees: useWorktrees,
          panes: [
            { title: 'Pane A', cli_id: paneACli },
            { title: 'Pane B', cli_id: paneBCli },
          ],
        }),
      })
      if (res.ok) {
        setStatusMsg('Workspace created with side-by-side panes.')
        await refresh()
      } else {
        setErrorMsg(await parseErrorMessage(res, 'Failed to create workspace'))
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to create workspace.')
    } finally {
      setBusy(false)
    }
  }

  const handleDispatch = async (workspaceId: string) => {
    const clean = (briefsByWs[workspaceId] || '').trim()
    if (!authenticated || !clean) return
    setBusy(true)
    setErrorMsg(null)
    setStatusMsg(null)
    try {
      const res = await requestOrch(`/orchestrator/workspaces/${workspaceId}/dispatch`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          request_id: `req-${Date.now()}`,
          prompt: clean,
          wait: false,
        }),
      })
      if (res.ok) {
        const data = (await res.json()) as { errors?: Record<string, string>; dispatched_pane_ids?: string[] }
        const errEntries = Object.entries(data.errors || {})
        if (errEntries.length > 0 && (!data.dispatched_pane_ids || data.dispatched_pane_ids.length === 0)) {
          setErrorMsg(errEntries.map(([pid, msg]) => `${pid}: ${msg}`).join(' | '))
        } else {
          setStatusMsg('Brief dispatched to panes.')
        }
        await refresh()
      } else {
        setErrorMsg(await parseErrorMessage(res, 'Failed to dispatch brief'))
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to dispatch brief.')
    } finally {
      setBusy(false)
    }
  }

  const handleStopPane = async (workspaceId: string, paneId: string) => {
    try {
      const res = await requestOrch(`/orchestrator/workspaces/${workspaceId}/panes/${paneId}/stop`, {
        method: 'POST',
      })
      if (!res.ok) {
        setErrorMsg(await parseErrorMessage(res, 'Failed to stop pane'))
      }
      await refresh()
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to stop pane.')
    }
  }

  const handleDeleteWorkspace = async (workspaceId: string) => {
    try {
      const res = await requestOrch(`/orchestrator/workspaces/${workspaceId}`, {
        method: 'DELETE',
      })
      if (!res.ok) {
        setErrorMsg(await parseErrorMessage(res, 'Failed to delete workspace'))
      }
      await refresh()
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to delete workspace.')
    }
  }

  const cliOptions =
    clis.length > 0
      ? clis
      : [
          { cli_id: 'antigravity', display_name: 'Antigravity CLI', executable: 'agy', installed: false },
          { cli_id: 'sunday_native', display_name: 'Sunday Native Runner', executable: 'python', installed: true },
        ]

  return (
    <section
      className="lg:col-span-12 obsidian-card rounded-2xl p-5 space-y-4"
      data-testid="coding-orchestrator-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Terminal size={15} className="text-[#f5a623]" />
          <div>
            <h3 className="text-[14px] font-semibold text-white/95">
              Multi-Agent Coding CLI Orchestrator &amp; Worktrees
            </h3>
            <p className="text-[11.5px] text-white/45">
              Run Antigravity CLI, Claude Code, Codex, Gemini CLI, Aider, OpenCode, or Sunday Native panes side-by-side on isolated Git worktrees.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {clis.map((c) => (
            <span
              key={c.cli_id}
              title={c.resolved_path || `${c.executable} (${c.installed ? 'installed' : 'not found on PATH'})`}
              className={`px-2 py-0.5 rounded text-[10.5px] font-mono border ${
                c.installed
                  ? 'border-emerald-400/35 bg-emerald-500/15 text-emerald-200'
                  : 'border-white/10 bg-white/[0.02] text-white/40'
              }`}
            >
              {c.display_name}
            </span>
          ))}
          <button
            type="button"
            disabled={!authenticated || busy}
            onClick={() => void refresh()}
            className="sunday-btn-secondary px-2 py-1 rounded text-[11px] inline-flex items-center gap-1"
          >
            <RefreshCw size={11} className={busy ? 'animate-spin' : ''} />
            Refresh
          </button>
        </div>
      </div>

      <form onSubmit={handleCreateWorkspace} className="grid grid-cols-1 md:grid-cols-12 gap-2 items-center">
        <input
          value={wsName}
          onChange={(e) => setWsName(e.target.value)}
          placeholder="Workspace name"
          aria-label="Workspace name"
          className="md:col-span-2 rounded-lg border border-white/10 bg-black/40 px-3 py-1.5 text-[12px] text-white"
        />
        <input
          value={repoPath}
          onChange={(e) => setRepoPath(e.target.value)}
          placeholder="Repo path"
          aria-label="Repository path"
          className="md:col-span-3 rounded-lg border border-white/10 bg-black/40 px-3 py-1.5 text-[12px] font-mono text-white"
        />
        <select
          value={paneACli}
          onChange={(e) => setPaneACli(e.target.value)}
          aria-label="Pane A CLI"
          className="md:col-span-2 rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-[12px] text-white"
        >
          {cliOptions.map((c) => (
            <option key={`a-${c.cli_id}`} value={c.cli_id}>
              A: {c.display_name} {c.installed ? '(ready)' : '(missing)'}
            </option>
          ))}
        </select>
        <select
          value={paneBCli}
          onChange={(e) => setPaneBCli(e.target.value)}
          aria-label="Pane B CLI"
          className="md:col-span-2 rounded-lg border border-white/10 bg-black/40 px-2.5 py-1.5 text-[12px] text-white"
        >
          {cliOptions.map((c) => (
            <option key={`b-${c.cli_id}`} value={c.cli_id}>
              B: {c.display_name} {c.installed ? '(ready)' : '(missing)'}
            </option>
          ))}
        </select>
        <label className="md:col-span-1 inline-flex items-center gap-1.5 text-[11px] text-white/70 cursor-pointer select-none justify-center">
          <input
            type="checkbox"
            checked={useWorktrees}
            onChange={(e) => setUseWorktrees(e.target.checked)}
            className="rounded border-white/20 bg-black/40"
          />
          Worktree
        </label>
        <button
          type="submit"
          disabled={!authenticated || busy}
          className="md:col-span-2 sunday-btn-primary rounded-lg px-3 py-1.5 text-[12px] inline-flex items-center justify-center gap-1.5"
        >
          <Plus size={13} />
          Create Side-by-Side Workspace
        </button>
      </form>

      {errorMsg && (
        <div
          role="alert"
          data-testid="coding-orchestrator-error"
          className="flex items-center gap-2 rounded-lg border border-rose-400/35 bg-rose-500/10 px-3 py-2 text-[11.5px] text-rose-200"
        >
          <AlertCircle size={13} className="shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {statusMsg && <div className="text-[11.5px] font-mono text-emerald-300">{statusMsg}</div>}

      {workspaces.map((ws) => {
        const wsBrief = briefsByWs[ws.workspace_id] || ''
        return (
          <div key={ws.workspace_id} className="rounded-xl border border-white/10 bg-black/30 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-[13px] font-semibold text-white">{ws.name}</div>
                <div className="text-[11px] font-mono text-white/45">{ws.repo_path}</div>
              </div>
              <div className="flex items-center gap-2">
                <input
                  value={wsBrief}
                  onChange={(e) => setBriefsByWs((prev) => ({ ...prev, [ws.workspace_id]: e.target.value }))}
                  placeholder="Brief to dispatch across panes..."
                  aria-label={`Brief for ${ws.name}`}
                  className="rounded-lg border border-white/10 bg-black/50 px-3 py-1 text-[12px] text-white w-64"
                />
                <button
                  type="button"
                  disabled={!authenticated || !wsBrief.trim() || busy}
                  onClick={() => void handleDispatch(ws.workspace_id)}
                  className="px-3 py-1 rounded-lg bg-sky-500/20 border border-sky-400/40 text-sky-200 text-[11.5px] inline-flex items-center gap-1"
                >
                  <Play size={11} /> Dispatch All
                </button>
                <button
                  type="button"
                  onClick={() => void handleDeleteWorkspace(ws.workspace_id)}
                  className="p-1.5 rounded-lg border border-white/10 text-white/50 hover:text-rose-300"
                  title="Delete workspace"
                >
                  <Trash2 size={12} />
                </button>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {ws.panes.map((pane) => (
                <div key={pane.pane_id} className="rounded-lg border border-white/[0.08] bg-black/45 p-3 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="text-[12px] font-semibold text-white">{pane.title}</span>
                      <span className="text-[10.5px] font-mono text-sky-300">{pane.cli_id}</span>
                      {pane.worktree && (
                        <span className="inline-flex items-center gap-1 text-[10px] font-mono text-emerald-300 truncate">
                          <GitBranch size={10} /> {pane.worktree.branch_name}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5">
                      <span className="text-[10.5px] font-mono text-white/60">{pane.status}</span>
                      {pane.status === 'running' && (
                        <button
                          type="button"
                          onClick={() => void handleStopPane(ws.workspace_id, pane.pane_id)}
                          className="p-1 rounded bg-rose-500/20 text-rose-200"
                          title="Stop pane"
                        >
                          <Square size={10} />
                        </button>
                      )}
                    </div>
                  </div>
                  <pre className="text-[11px] font-mono text-white/70 bg-black/50 rounded p-2 max-h-36 overflow-auto whitespace-pre-wrap">
                    {pane.output_tail.length > 0 ? pane.output_tail.join('\n') : 'Idle — awaiting dispatch brief.'}
                  </pre>
                </div>
              ))}
            </div>
          </div>
        )
      })}
    </section>
  )
}
