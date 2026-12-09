import React, { useCallback, useEffect, useState } from 'react'
import { AlertCircle, GitBranch, Play, Plus, RefreshCw, Square, Terminal, Trash2 } from 'lucide-react'
import { isLoopbackUrl, LOCAL_FALLBACK_URL } from '../lib/backendFallback'
import { apiClient } from '../services/apiClient'
import { Alert } from './ui/alert'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from './ui/alert-dialog'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { Empty } from './ui/empty'
import { Input } from './ui/input'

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
  const [confirmDeleteWs, setConfirmDeleteWs] = useState<WorkspaceData | null>(null)

  useEffect(() => {
    setEffectiveUrl(backendUrl)
  }, [backendUrl])

  const requestOrch = useCallback(
    async (
      path: string,
      init?: { method?: string; headers?: Record<string, string>; body?: string },
    ) => {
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
          setRepoPath((prev) =>
            prev.trim() === '.' || prev.trim() === '' ? d.default_repo_path! : prev,
          )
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
        const data = (await res.json()) as {
          errors?: Record<string, string>
          dispatched_pane_ids?: string[]
        }
        const errEntries = Object.entries(data.errors || {})
        if (
          errEntries.length > 0 &&
          (!data.dispatched_pane_ids || data.dispatched_pane_ids.length === 0)
        ) {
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
          {
            cli_id: 'antigravity',
            display_name: 'Antigravity CLI',
            executable: 'agy',
            installed: false,
          },
          {
            cli_id: 'sunday_native',
            display_name: 'Sunday Native Runner',
            executable: 'python',
            installed: true,
          },
        ]

  return (
    <>
      <AlertDialog
        open={Boolean(confirmDeleteWs)}
        onOpenChange={(open) => (!open ? setConfirmDeleteWs(null) : undefined)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete coding workspace?</AlertDialogTitle>
            <AlertDialogDescription>
              Remove workspace &ldquo;{confirmDeleteWs?.name}&rdquo; and clean up its pane
              sessions?
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <Button variant="secondary" onClick={() => setConfirmDeleteWs(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                const target = confirmDeleteWs
                setConfirmDeleteWs(null)
                if (target) void handleDeleteWorkspace(target.workspace_id)
              }}
            >
              Delete Workspace
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <Card className="lg:col-span-12" data-testid="coding-orchestrator-panel">
        <CardHeader className="border-b border-border pb-4 flex-row flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-2.5">
            <Terminal size={16} strokeWidth={1.5} className="text-accent mt-0.5 shrink-0" />
            <div>
              <CardTitle>Multi-Agent Coding CLI Orchestrator &amp; Worktrees</CardTitle>
              <CardDescription className="mt-0.5">
                Run Antigravity CLI, Claude Code, Codex, Gemini CLI, Aider, OpenCode, or Sunday
                Native panes side-by-side on isolated Git worktrees.
              </CardDescription>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {clis.map((c) => (
              <Badge
                key={c.cli_id}
                variant={c.installed ? 'positive' : 'outline'}
                title={
                  c.resolved_path ||
                  `${c.executable} (${c.installed ? 'installed' : 'not found on PATH'})`
                }
                className="font-mono text-[11px]"
              >
                {c.display_name}
              </Badge>
            ))}
            <Button
              variant="secondary"
              size="sm"
              disabled={!authenticated || busy}
              onClick={() => void refresh()}
            >
              <RefreshCw size={14} strokeWidth={1.5} className={busy ? 'animate-spin' : ''} />
              <span>Refresh</span>
            </Button>
          </div>
        </CardHeader>

        <CardContent className="pt-5 flex flex-col gap-4">
          <form onSubmit={handleCreateWorkspace} className="flex flex-col gap-3">
            <div className="grid grid-cols-1 md:grid-cols-12 gap-2.5 items-center">
              <Input
                value={wsName}
                onChange={(e) => setWsName(e.target.value)}
                placeholder="Workspace name"
                aria-label="Workspace name"
                className="md:col-span-3"
              />
              <Input
                value={repoPath}
                onChange={(e) => setRepoPath(e.target.value)}
                placeholder="Repo path"
                aria-label="Repository path"
                className="md:col-span-4 font-mono"
              />
              <select
                value={paneACli}
                onChange={(e) => setPaneACli(e.target.value)}
                aria-label="Pane A CLI"
                className="sunday-input h-9 md:col-span-2 rounded-lg px-2.5 text-[12.5px]"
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
                className="sunday-input h-9 md:col-span-2 rounded-lg px-2.5 text-[12.5px]"
              >
                {cliOptions.map((c) => (
                  <option key={`b-${c.cli_id}`} value={c.cli_id}>
                    B: {c.display_name} {c.installed ? '(ready)' : '(missing)'}
                  </option>
                ))}
              </select>
              <label className="md:col-span-1 inline-flex items-center gap-1.5 text-[12px] text-secondary-foreground cursor-pointer select-none justify-start md:justify-center">
                <input
                  type="checkbox"
                  checked={useWorktrees}
                  onChange={(e) => setUseWorktrees(e.target.checked)}
                  className="size-4 rounded border-border bg-sidebar accent-[#f5a623]"
                />
                <span>Worktree</span>
              </label>
            </div>
            <div className="flex justify-end">
              <Button type="submit" disabled={!authenticated || busy}>
                <Plus size={16} strokeWidth={1.5} />
                <span>Create Side-by-Side Workspace</span>
              </Button>
            </div>
          </form>

          {errorMsg && (
            <Alert variant="destructive" data-testid="coding-orchestrator-error">
              <AlertCircle size={16} strokeWidth={1.5} className="shrink-0 mt-0.5" />
              <span>{errorMsg}</span>
            </Alert>
          )}

          {statusMsg && (
            <div role="status" className="text-[12.5px] font-mono text-positive">
              {statusMsg}
            </div>
          )}

          {workspaces.length === 0 ? (
            <Empty
              icon={<Terminal size={18} strokeWidth={1.5} />}
              title="No coding workspaces"
              description="Create a side-by-side workspace above to run two CLI agents on isolated Git worktrees."
              className="py-8"
            />
          ) : (
            workspaces.map((ws) => {
              const wsBrief = briefsByWs[ws.workspace_id] || ''
              return (
                <div
                  key={ws.workspace_id}
                  className="rounded-xl border border-border bg-sidebar p-4 flex flex-col gap-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-[14px] font-medium text-foreground">{ws.name}</div>
                      <div className="text-[12px] font-mono text-muted-foreground truncate">
                        {ws.repo_path}
                      </div>
                    </div>
                    <form
                      onSubmit={(e) => {
                        e.preventDefault()
                        void handleDispatch(ws.workspace_id)
                      }}
                      className="flex flex-wrap items-center gap-2"
                    >
                      <Input
                        value={wsBrief}
                        onChange={(e) =>
                          setBriefsByWs((prev) => ({ ...prev, [ws.workspace_id]: e.target.value }))
                        }
                        placeholder="Brief to dispatch across panes…"
                        aria-label={`Brief for ${ws.name}`}
                        className="w-64 h-8 text-[12.5px]"
                      />
                      <Button
                        type="submit"
                        variant="secondary"
                        size="sm"
                        disabled={!authenticated || !wsBrief.trim() || busy}
                      >
                        <Play size={14} strokeWidth={1.5} />
                        <span>Dispatch All</span>
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        disabled={!authenticated || busy}
                        onClick={() => setConfirmDeleteWs(ws)}
                        aria-label={`Delete workspace ${ws.name}`}
                        title="Delete workspace"
                      >
                        <Trash2 size={16} strokeWidth={1.5} />
                      </Button>
                    </form>
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    {ws.panes.map((pane) => (
                      <div
                        key={pane.pane_id}
                        className="rounded-lg border border-border bg-card p-3 flex flex-col gap-2"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2 min-w-0">
                            <span className="text-[12.5px] font-medium text-foreground">
                              {pane.title}
                            </span>
                            <span className="text-[11.5px] font-mono text-online">
                              {pane.cli_id}
                            </span>
                            {pane.worktree && (
                              <span className="inline-flex items-center gap-1 text-[11px] font-mono text-positive truncate">
                                <GitBranch size={12} strokeWidth={1.5} />
                                {pane.worktree.branch_name}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-1.5">
                            <span className="text-[11.5px] font-mono text-muted-foreground">
                              {pane.status}
                            </span>
                            {pane.status === 'running' && (
                              <Button
                                size="icon-sm"
                                variant="destructive"
                                disabled={!authenticated || busy}
                                onClick={() => void handleStopPane(ws.workspace_id, pane.pane_id)}
                                aria-label={`Stop ${pane.title}`}
                                title="Stop pane"
                              >
                                <Square size={12} strokeWidth={1.5} />
                              </Button>
                            )}
                          </div>
                        </div>
                        <pre className="text-[11.5px] font-mono text-secondary-foreground bg-sidebar rounded-md border border-border p-2.5 max-h-36 overflow-auto whitespace-pre-wrap">
                          {pane.output_tail.length > 0
                            ? pane.output_tail.join('\n')
                            : 'Idle — awaiting dispatch brief.'}
                        </pre>
                      </div>
                    ))}
                  </div>
                </div>
              )
            })
          )}
        </CardContent>
      </Card>
    </>
  )
}
