import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Maximize2, Monitor, Play, RefreshCw, RotateCw, Square } from 'lucide-react'
import { getStoredToken } from '../credentialService'
import { apiClient } from '../services/apiClient'
import type { PairedDevice } from '../types'
import { Button } from './ui/button'

interface RemoteStreamPanelProps {
  authenticated: boolean
  backendUrl: string
  pairedDevices: PairedDevice[]
  onRefreshDevices: () => Promise<void>
}

export const RemoteStreamPanel: React.FC<RemoteStreamPanelProps> = ({
  authenticated,
  backendUrl,
  pairedDevices,
  onRefreshDevices,
}) => {
  const onlineDevices = useMemo(
    () => pairedDevices.filter((d) => d.online && !d.revoked),
    [pairedDevices],
  )
  const [selectedDeviceId, setSelectedDeviceId] = useState<string>('')
  const [streaming, setStreaming] = useState(false)
  const [viewOrientation, setViewOrientation] = useState<'horizontal' | 'vertical'>('horizontal')
  const [token, setToken] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const iframeRef = useRef<HTMLIFrameElement | null>(null)

  useEffect(() => {
    if (!selectedDeviceId && onlineDevices.length > 0) {
      setSelectedDeviceId(onlineDevices[0].id)
    }
  }, [onlineDevices, selectedDeviceId])

  useEffect(() => {
    let active = true
    void getStoredToken().then((t) => {
      if (active) setToken(t)
    })
    return () => {
      active = false
    }
  }, [authenticated])

  const sendViewerConfig = () => {
    const win = iframeRef.current?.contentWindow
    if (!win || !selectedDeviceId || !token) return
    const cleanBase = backendUrl.replace(/\/+$/, '')
    win.postMessage(
      {
        type: 'sunday.stream.config',
        apiBase: `${cleanBase}/devices/${selectedDeviceId}/stream`,
        token,
      },
      '*',
    )
  }

  useEffect(() => {
    if (!streaming) return
    const onMessage = (event: MessageEvent) => {
      if (event.data?.type === 'sunday.stream.ready') {
        sendViewerConfig()
      } else if (event.data?.type === 'sunday.stream.toggleOrientation') {
        setViewOrientation((prev) => (prev === 'horizontal' ? 'vertical' : 'horizontal'))
      }
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [streaming, selectedDeviceId, token, backendUrl])

  const handleStop = async () => {
    if (!selectedDeviceId) {
      setStreaming(false)
      return
    }
    setBusy(true)
    setError(null)
    try {
      await apiClient.request(`/devices/${selectedDeviceId}/stream/stop`, {
        method: 'POST',
        baseUrl: backendUrl,
        token,
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to stop stream')
    } finally {
      setStreaming(false)
      setBusy(false)
    }
  }

  const handleFullscreen = () => {
    const el = iframeRef.current
    if (el && el.requestFullscreen) {
      void el.requestFullscreen().catch(() => {})
    }
  }

  return (
    <div className="flex flex-col gap-4 h-full min-h-[560px]">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card/60 px-4 py-3">
        <div className="flex items-center gap-3">
          <Monitor size={18} className="text-primary" />
          <div>
            <h2 className="text-sm font-semibold text-foreground">Live Remote Desktop (120fps WebRTC)</h2>
            <p className="text-xs text-muted-foreground">
              Signaled over Sunday&apos;s outbound device WebSocket · zero exposed ports
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <select
            value={selectedDeviceId}
            onChange={(e) => {
              setSelectedDeviceId(e.target.value)
              setStreaming(false)
            }}
            disabled={onlineDevices.length === 0 || streaming}
            className="h-9 rounded-lg border border-border bg-background px-3 text-xs text-foreground"
          >
            {onlineDevices.length === 0 ? (
              <option value="">No online PC workers</option>
            ) : (
              onlineDevices.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.id.slice(0, 8)})
                </option>
              ))
            )}
          </select>

          <Button
            variant="outline"
            size="sm"
            onClick={() => void onRefreshDevices()}
            disabled={busy}
            title="Refresh devices"
          >
            <RefreshCw size={14} />
          </Button>

          {!streaming ? (
            <Button
              size="sm"
              disabled={!authenticated || !selectedDeviceId || !token || busy}
              onClick={() => {
                setError(null)
                setStreaming(true)
              }}
            >
              <Play size={14} className="mr-1.5" /> Connect (120fps)
            </Button>
          ) : (
            <>
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  setViewOrientation((prev) => (prev === 'horizontal' ? 'vertical' : 'horizontal'))
                }
                title="Switch between Horizontal and Vertical view"
              >
                <RotateCw size={14} className="mr-1.5" />
                {viewOrientation === 'horizontal' ? 'Vertical' : 'Horizontal'}
              </Button>
              <Button variant="outline" size="sm" onClick={handleFullscreen} title="Fullscreen">
                <Maximize2 size={14} />
              </Button>
              <Button variant="destructive" size="sm" disabled={busy} onClick={() => void handleStop()}>
                <Square size={14} className="mr-1.5" /> Stop
              </Button>
            </>
          )}
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {error}
        </div>
      )}

      {streaming && selectedDeviceId ? (
        <div
          className={
            viewOrientation === 'vertical'
              ? 'relative mx-auto w-[420px] max-w-full aspect-[9/16] min-h-[640px] rounded-xl overflow-hidden border border-border bg-black'
              : 'relative flex-1 min-h-[520px] rounded-xl overflow-hidden border border-border bg-black'
          }
        >
          <iframe
            ref={iframeRef}
            src="/stream-viewer/index.html?sunday=1"
            title="Sunday 120fps Remote Desktop"
            allow="clipboard-read; clipboard-write; fullscreen"
            className="w-full h-full min-h-[520px] border-0"
            onLoad={sendViewerConfig}
          />
        </div>
      ) : (
        <div className="flex-1 min-h-[420px] rounded-xl border border-dashed border-border bg-card/30 flex flex-col items-center justify-center text-center p-8 gap-2">
          <Monitor size={32} className="text-muted-foreground/60" />
          <p className="text-sm font-medium text-foreground">
            {onlineDevices.length > 0
              ? 'Select an online PC worker and click Connect (120fps)'
              : 'No online PC workers connected'}
          </p>
          <p className="text-xs text-muted-foreground max-w-md">
            Powered by SundayStream&apos;s hardware HEVC/H.264 engine with automatic OFFLINE LOCK termination.
          </p>
        </div>
      )}
    </div>
  )
}
