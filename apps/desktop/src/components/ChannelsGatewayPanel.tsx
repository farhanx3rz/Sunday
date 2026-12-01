import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Check, MessageSquare, RefreshCw, Shield, X } from 'lucide-react'
import { apiClient } from '../services/apiClient'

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
  const [statusMsg, setStatusMsg] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    if (!authenticated) return
    setBusy(true)
    try {
      const [chRes, prRes] = await Promise.all([
        apiClient.request('/channels', { baseUrl: backendUrl, skipUnauthorizedHandler: true }),
        apiClient.request('/channels/pairings', { baseUrl: backendUrl, skipUnauthorizedHandler: true }),
      ])
      if (chRes.ok) {
        const d = (await chRes.json()) as { channels?: ChannelItem[] }
        setChannels(Array.isArray(d.channels) ? d.channels : [])
      }
      if (prRes.ok) {
        const d = (await prRes.json()) as { pairings?: PairingItem[] }
        setPairings(Array.isArray(d.pairings) ? d.pairings : [])
      }
    } catch {
      // ignore transient errors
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
      }
    } catch {
      setStatusMsg('Failed to update channel.')
    }
  }

  const handlePairingDecision = async (p: PairingItem, action: 'approve' | 'reject') => {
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
      }
    } catch {
      setStatusMsg('Pairing decision failed.')
    }
  }

  return (
    <section className="neural-panel p-5 space-y-4" data-testid="channels-gateway-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <MessageSquare size={15} className="text-sky-400" />
          <div>
            <h3 className="text-[13.5px] font-semibold text-white/95">
              24-Channel Messaging Gateway &amp; DM Pairing
            </h3>
            <p className="text-[11.5px] text-white/45">
              Fail-closed inbound adapters across messaging, team, social, and protocol networks.
            </p>
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          {['all', 'messaging', 'team', 'social', 'protocol'].map((cat) => (
            <button
              key={cat}
              type="button"
              onClick={() => setCategoryFilter(cat)}
              className={`px-2 py-1 rounded text-[11px] font-mono capitalize border transition ${
                categoryFilter === cat
                  ? 'border-sky-400/50 bg-sky-500/20 text-sky-200'
                  : 'border-white/10 bg-white/[0.02] text-white/60 hover:text-white'
              }`}
            >
              {cat}
            </button>
          ))}
          <button
            type="button"
            disabled={busy || !authenticated}
            onClick={() => void refresh()}
            className="sunday-btn-secondary px-2 py-1 rounded text-[11px] inline-flex items-center gap-1"
          >
            <RefreshCw size={11} className={busy ? 'animate-spin' : ''} />
            Sync
          </button>
        </div>
      </div>

      {statusMsg && <div className="text-[11.5px] font-mono text-emerald-300">{statusMsg}</div>}

      {pairings.length > 0 && (
        <div className="rounded-lg border border-amber-400/30 bg-amber-500/[0.06] p-3 space-y-2">
          <div className="flex items-center gap-1.5 text-[11.5px] font-semibold text-amber-200">
            <Shield size={13} />
            Pending DM Pairing Approvals ({pairings.length})
          </div>
          {pairings.map((p) => (
            <div
              key={`${p.channel_id}-${p.code}`}
              className="flex items-center justify-between gap-2 rounded bg-black/30 px-3 py-2 text-[11.5px] font-mono"
            >
              <div className="text-white/85">
                <span className="text-sky-300">{p.channel_id}</span> · sender{' '}
                <span className="text-white">{p.sender_id}</span> · code{' '}
                <span className="text-amber-300 font-bold">{p.code}</span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void handlePairingDecision(p, 'approve')}
                  className="px-2 py-0.5 rounded bg-emerald-500/20 border border-emerald-400/40 text-emerald-200 hover:bg-emerald-500/35 inline-flex items-center gap-1"
                >
                  <Check size={11} /> Approve
                </button>
                <button
                  type="button"
                  onClick={() => void handlePairingDecision(p, 'reject')}
                  className="px-2 py-0.5 rounded bg-rose-500/20 border border-rose-400/40 text-rose-200 hover:bg-rose-500/35 inline-flex items-center gap-1"
                >
                  <X size={11} /> Reject
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2">
        {filteredChannels.map((ch) => (
          <button
            key={ch.channel_id}
            type="button"
            disabled={!authenticated}
            onClick={() => void toggleChannel(ch)}
            className={`text-left rounded-lg border px-3 py-2 transition ${
              ch.enabled
                ? 'border-emerald-400/25 bg-emerald-500/[0.05] text-white'
                : 'border-white/[0.06] bg-white/[0.015] text-white/45'
            }`}
          >
            <div className="flex items-center justify-between gap-1">
              <span className="text-[12px] font-medium truncate">{ch.display_name}</span>
              <span
                className={`size-1.5 rounded-full shrink-0 ${
                  ch.enabled ? 'bg-emerald-400' : 'bg-white/25'
                }`}
              />
            </div>
            <div className="text-[10px] font-mono text-white/45 mt-0.5">
              {ch.category} · {ch.allowlisted_senders} paired
            </div>
          </button>
        ))}
      </div>
    </section>
  )
}
