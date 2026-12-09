import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Check, MessageSquare, RefreshCw, Shield, X } from 'lucide-react'
import { cn } from '../lib/utils'
import { apiClient } from '../services/apiClient'
import { Alert } from './ui/alert'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Empty } from './ui/empty'

interface ChannelItem {
  channel_id: string
  display_name: string
  category: string
  enabled: boolean
  allowlisted_senders: number
  pending_pairings: number
}

interface PairingItem {
  channel_id: string
  code: string
  sender_id: string
  chat_id: string
  expires_at: number
}

interface ChannelsGatewayPanelProps {
  backendUrl: string
  authenticated: boolean
}

export const ChannelsGatewayPanel: React.FC<ChannelsGatewayPanelProps> = ({
  backendUrl,
  authenticated,
}) => {
  const [channels, setChannels] = useState<ChannelItem[]>([])
  const [pairings, setPairings] = useState<PairingItem[]>([])
  const [categoryFilter, setCategoryFilter] = useState<string>('all')
  const [busy, setBusy] = useState(false)
  const [inFlightId, setInFlightId] = useState<string | null>(null)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    if (!authenticated) return
    setBusy(true)
    setErrorMsg(null)
    try {
      const [chRes, prRes] = await Promise.all([
        apiClient.request('/channels', { baseUrl: backendUrl, skipUnauthorizedHandler: true }),
        apiClient.request('/channels/pairings', { baseUrl: backendUrl, skipUnauthorizedHandler: true }),
      ])
      if (chRes.ok) {
        const d = (await chRes.json()) as { channels?: ChannelItem[] }
        setChannels(Array.isArray(d.channels) ? d.channels : [])
      } else {
        setErrorMsg(`Failed to load channels (HTTP ${chRes.status}).`)
      }
      if (prRes.ok) {
        const d = (await prRes.json()) as { pairings?: PairingItem[] }
        setPairings(Array.isArray(d.pairings) ? d.pairings : [])
      }
    } catch {
      setErrorMsg('Unable to reach messaging gateway.')
    } finally {
      setBusy(false)
    }
  }, [authenticated, backendUrl])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const filteredChannels = useMemo(() => {
    if (categoryFilter === 'all') return channels
    return channels.filter((c) => c.category === categoryFilter)
  }, [channels, categoryFilter])

  const toggleChannel = async (ch: ChannelItem) => {
    if (inFlightId) return
    setInFlightId(ch.channel_id)
    setErrorMsg(null)
    setStatusMsg(null)
    try {
      const res = await apiClient.request(`/channels/${ch.channel_id}/configure`, {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: !ch.enabled }),
      })
      if (res.ok) {
        setStatusMsg(`${ch.display_name} ${!ch.enabled ? 'enabled' : 'disabled'}.`)
        await refresh()
      } else {
        setErrorMsg(`Failed to update ${ch.display_name} (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMsg(`Failed to update ${ch.display_name}.`)
    } finally {
      setInFlightId(null)
    }
  }

  const handlePairingDecision = async (p: PairingItem, action: 'approve' | 'reject') => {
    const key = `${p.channel_id}-${p.code}`
    if (inFlightId) return
    setInFlightId(key)
    setErrorMsg(null)
    setStatusMsg(null)
    try {
      const res = await apiClient.request(`/channels/${p.channel_id}/pairings/${action}`, {
        baseUrl: backendUrl,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pairing_code: p.code }),
      })
      if (res.ok) {
        setStatusMsg(`Pairing ${p.code} (${p.channel_id}) ${action}d.`)
        await refresh()
      } else {
        setErrorMsg(`Pairing decision failed (HTTP ${res.status}).`)
      }
    } catch {
      setErrorMsg('Pairing decision failed.')
    } finally {
      setInFlightId(null)
    }
  }

  return (
    <Card className="p-5 flex flex-col gap-4" data-testid="channels-gateway-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <MessageSquare size={16} strokeWidth={1.5} className="text-online shrink-0" />
          <div>
            <h3 className="text-[14px] font-medium text-foreground">
              {channels.length > 0 ? `${channels.length}-Channel` : 'Messaging'} Gateway &amp; DM Pairing
            </h3>
            <p className="text-[12px] text-muted-foreground">
              Fail-closed inbound adapters across messaging, team, social, and protocol networks.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {['all', 'messaging', 'team', 'social', 'protocol'].map((cat) => (
            <button
              key={cat}
              type="button"
              aria-pressed={categoryFilter === cat}
              onClick={() => setCategoryFilter(cat)}
              className={cn(
                'px-2.5 py-1 rounded-md text-[11.5px] font-mono capitalize border transition-colors cursor-pointer',
                categoryFilter === cat
                  ? 'border-accent/45 bg-accent/15 text-accent font-medium'
                  : 'border-border bg-background text-muted-foreground hover:text-foreground',
              )}
            >
              {cat}
            </button>
          ))}
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || !authenticated}
            onClick={() => void refresh()}
          >
            <RefreshCw size={12} strokeWidth={1.5} className={busy ? 'animate-spin' : ''} />
            Sync
          </Button>
        </div>
      </div>

      {errorMsg && (
        <Alert variant="destructive" className="text-[12px]">
          {errorMsg}
        </Alert>
      )}
      {statusMsg && !errorMsg && (
        <div className="text-[12px] font-mono text-positive" role="status">
          {statusMsg}
        </div>
      )}

      {pairings.length > 0 && (
        <div className="rounded-lg border border-accent/35 bg-accent/[0.06] p-3 flex flex-col gap-2">
          <div className="flex items-center gap-1.5 text-[12px] font-medium text-accent">
            <Shield size={13} strokeWidth={1.5} />
            Pending DM Pairing Approvals ({pairings.length})
          </div>
          {pairings.map((p) => {
            const key = `${p.channel_id}-${p.code}`
            const isDeciding = inFlightId === key
            return (
              <div
                key={key}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-background px-3 py-2 text-[12px] font-mono"
              >
                <div className="text-foreground">
                  <span className="text-online">{p.channel_id}</span> · sender{' '}
                  <span className="text-foreground">{p.sender_id}</span> · code{' '}
                  <span className="text-accent font-semibold">{p.code}</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button
                    variant="positive"
                    size="sm"
                    disabled={Boolean(inFlightId)}
                    onClick={() => void handlePairingDecision(p, 'approve')}
                    className="h-7 px-2 text-[11.5px]"
                  >
                    <Check size={12} strokeWidth={1.5} />
                    {isDeciding ? 'Saving…' : 'Approve'}
                  </Button>
                  <Button
                    variant="destructive"
                    size="sm"
                    disabled={Boolean(inFlightId)}
                    onClick={() => void handlePairingDecision(p, 'reject')}
                    className="h-7 px-2 text-[11.5px]"
                  >
                    <X size={12} strokeWidth={1.5} /> Reject
                  </Button>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {filteredChannels.length === 0 ? (
        <Empty
          title="No matching channels"
          description={channels.length === 0 ? 'No gateway adapters reported by backend.' : 'No channels match this category filter.'}
          className="py-6"
        />
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2">
          {filteredChannels.map((ch) => (
            <button
              key={ch.channel_id}
              type="button"
              aria-pressed={ch.enabled}
              disabled={!authenticated || Boolean(inFlightId)}
              onClick={() => void toggleChannel(ch)}
              className={cn(
                'text-left rounded-lg border px-3 py-2.5 transition-colors cursor-pointer disabled:opacity-45',
                ch.enabled
                  ? 'border-positive/35 bg-positive/[0.06] text-foreground'
                  : 'border-border bg-background text-muted-foreground hover:text-foreground',
              )}
            >
              <div className="flex items-center justify-between gap-1.5">
                <span className="text-[12.5px] font-medium truncate">{ch.display_name}</span>
                <Badge variant={ch.enabled ? 'positive' : 'outline'} className="text-[10px] px-1.5 py-0 shrink-0">
                  {ch.enabled ? 'On' : 'Off'}
                </Badge>
              </div>
              <div className="text-[11px] font-mono text-muted-foreground mt-1 tabular-nums">
                {ch.category} · {ch.allowlisted_senders} paired
              </div>
            </button>
          ))}
        </div>
      )}
    </Card>
  )
}
