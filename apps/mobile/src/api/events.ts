import { getStoredToken, resolveWsUrl } from './apiClient'
import type { ConnectionState, WsEventEntry } from './types'

export interface EventClientOptions {
  onEvent: (event: WsEventEntry) => void
  onReconnect?: () => void
  onStateChange?: (state: ConnectionState) => void
  onUnauthorized?: () => void
  maxDedupeSize?: number
  minBackoffMs?: number
  maxBackoffMs?: number
  pingIntervalMs?: number
  pongTimeoutMs?: number
}

export class EventStreamClient {
  private ws: WebSocket | null = null
  private stopped = false
  private attempt = 0
  private reconnectTimer: number | null = null
  private pingTimer: number | null = null
  private pongTimer: number | null = null
  private seenKeys: string[] = []
  private seenSet = new Set<string>()
  private readonly maxDedupeSize: number
  private readonly minBackoffMs: number
  private readonly maxBackoffMs: number
  private readonly pingIntervalMs: number
  private readonly pongTimeoutMs: number
  private readonly opts: EventClientOptions

  constructor(opts: EventClientOptions) {
    this.opts = opts
    this.maxDedupeSize = opts.maxDedupeSize ?? 500
    this.minBackoffMs = opts.minBackoffMs ?? 1000
    this.maxBackoffMs = opts.maxBackoffMs ?? 30000
    this.pingIntervalMs = opts.pingIntervalMs ?? 4000
    this.pongTimeoutMs = opts.pongTimeoutMs ?? 3000
  }

  start(): void {
    this.stopped = false
    this.connect()
  }

  stop(): void {
    this.stopped = true
    this.clearTimers()
    if (this.ws) {
      try {
        this.ws.close(1000, 'client_stop')
      } catch {
        // ignore
      }
      this.ws = null
    }
    this.opts.onStateChange?.('disconnected')
  }

  private clearTimers(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.pingTimer !== null) {
      window.clearInterval(this.pingTimer)
      this.pingTimer = null
    }
    if (this.pongTimer !== null) {
      window.clearTimeout(this.pongTimer)
      this.pongTimer = null
    }
  }

  private recordDedupe(key: string): boolean {
    if (this.seenSet.has(key)) return false
    this.seenSet.add(key)
    this.seenKeys.push(key)
    if (this.seenKeys.length > this.maxDedupeSize) {
      const oldest = this.seenKeys.shift()
      if (oldest) this.seenSet.delete(oldest)
    }
    return true
  }

  private connect(): void {
    if (this.stopped) return
    const token = getStoredToken()
    if (!token) {
      this.opts.onStateChange?.('disconnected')
      return
    }

    this.opts.onStateChange?.(this.attempt > 0 ? 'reconnecting' : 'connecting')
    const url = resolveWsUrl()
    const ws = new WebSocket(url, [`bearer.${token}`])
    this.ws = ws

    ws.onopen = () => {
      if (this.stopped) {
        ws.close(1000, 'client_stop')
        return
      }
      this.attempt = 0
      this.opts.onStateChange?.('connected')
      this.opts.onReconnect?.()
      if (this.pingTimer !== null) window.clearInterval(this.pingTimer)
      this.pingTimer = window.setInterval(() => {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
          try {
            this.ws.send(JSON.stringify({ type: 'ping' }))
          } catch {
            return
          }
          if (this.pongTimer !== null) window.clearTimeout(this.pongTimer)
          this.pongTimer = window.setTimeout(() => {
            this.pongTimer = null
            if (this.ws && !this.stopped) {
              try {
                this.ws.close(4000, 'ping_timeout')
              } catch {
                // ignore
              }
            }
          }, this.pongTimeoutMs)
        }
      }, this.pingIntervalMs)
    }

    ws.onmessage = (msg) => {
      if (this.pongTimer !== null) {
        window.clearTimeout(this.pongTimer)
        this.pongTimer = null
      }
      try {
        const raw = JSON.parse(String(msg.data)) as {
          type?: string
          task_id?: string | null
          payload?: Record<string, unknown>
          timestamp?: string
        }
        if (!raw.type || raw.type === 'pong') return
        const taskId = raw.task_id ?? null
        const timestamp = raw.timestamp ?? new Date().toISOString()
        const key = `${raw.type}|${taskId ?? ''}|${timestamp}`
        if (!this.recordDedupe(key)) return
        this.opts.onEvent({
          id: key,
          type: raw.type,
          task_id: taskId,
          payload: raw.payload ?? {},
          timestamp,
        })
      } catch {
        // ignore non-JSON frames
      }
    }

    ws.onclose = (ev) => {
      if (this.pingTimer !== null) {
        window.clearInterval(this.pingTimer)
        this.pingTimer = null
      }
      if (this.pongTimer !== null) {
        window.clearTimeout(this.pongTimer)
        this.pongTimer = null
      }
      this.ws = null
      if (this.stopped) return

      if (ev.code === 1008) {
        this.stopped = true
        this.opts.onStateChange?.('unauthorized')
        this.opts.onUnauthorized?.()
        return
      }

      const delay = Math.min(this.maxBackoffMs, this.minBackoffMs * Math.pow(2, this.attempt))
      this.attempt += 1
      this.opts.onStateChange?.('reconnecting')
      this.reconnectTimer = window.setTimeout(() => {
        this.connect()
      }, delay)
    }

    ws.onerror = () => {
      // onclose handles backoff
    }
  }
}
