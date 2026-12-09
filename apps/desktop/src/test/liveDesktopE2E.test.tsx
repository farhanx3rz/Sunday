import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import App from '../App'

vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn().mockRejectedValue(new Error('Running live HTTP desktop E2E without Tauri IPC')),
  isTauri: () => false,
}))

const LIVE_TOKEN = process.env.SUNDAY_LIVE_E2E_TOKEN || ''

describe.skipIf(!LIVE_TOKEN)('Live Desktop App End-to-End Autonomous Execution', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
    if (typeof Element !== 'undefined' && !Element.prototype.scrollIntoView) {
      Element.prototype.scrollIntoView = () => {}
    }
    // Avoid Node 22 undici/jsdom cross-realm Event TypeError on /events WebSocket open while keeping real fetch() HTTP calls live
    class SafeWebSocket {
      static OPEN = 1
      static CLOSED = 3
      readyState = SafeWebSocket.OPEN
      onopen: ((ev: Event) => void) | null = null
      onmessage: ((ev: MessageEvent) => void) | null = null
      onerror: ((ev: Event) => void) | null = null
      onclose: ((ev: CloseEvent) => void) | null = null
      constructor(public url: string, public protocols?: string | string[]) {
        queueMicrotask(() => {
          this.onopen?.(new window.Event('open'))
        })
      }
      close() {
        this.readyState = SafeWebSocket.CLOSED
      }
      send() {}
    }
    vi.stubGlobal('WebSocket', SafeWebSocket)
  })

  it(
    'authenticates, inspects worker & Full Autonomy, executes autonomous file task, checks models, and toggles ENFORCED Offline Lock',
    async () => {
      render(<App />)

      // 1. Authenticate on AuthPage against live backend http://127.0.0.1:8000
      const tokenInput = await screen.findByPlaceholderText('Enter your API token', {}, { timeout: 10_000 })
      fireEvent.change(tokenInput, { target: { value: LIVE_TOKEN } })
      const loginForm = tokenInput.closest('form') as HTMLFormElement
      fireEvent.click(within(loginForm).getByRole('button', { name: /^Connect$/i }))

      // Wait for authenticated Primary Navigation sidebar to render after /auth/validate
      const sidebar = await screen.findByRole('complementary', { name: 'Primary Navigation' }, { timeout: 15_000 })
      fireEvent.click(within(sidebar).getByRole('button', { name: /System & Security/i }))

      await waitFor(
        () => {
          const devicesSection = screen.getByText('Paired PC Worker Devices').closest('section') as HTMLElement
          expect(devicesSection).toBeTruthy()
          expect(within(devicesSection).getByText('Sunday-Local-Worker')).toBeInTheDocument()
          expect(within(devicesSection).getByText('ONLINE')).toBeInTheDocument()
          expect(within(devicesSection).getByText(/home:\s*C:\\Users\\Developer/i)).toBeInTheDocument()
        },
        { timeout: 15_000 },
      )

      const fullAutonomyBtn = screen.getByRole('button', { name: /FULL AUTONOMY/i })
      fireEvent.click(fullAutonomyBtn)
      await waitFor(
        () => {
          expect(fullAutonomyBtn).toHaveAttribute('aria-pressed', 'true')
        },
        { timeout: 10_000 },
      )

      // 3. Navigate to Tasks and submit a live autonomous multi-step file creation + read-back task
      fireEvent.click(within(sidebar).getByRole('button', { name: /^Tasks$/i }))
      const cmdInput = await screen.findByPlaceholderText('Issue a command to Sunday...', {}, { timeout: 10_000 })
      const taskPrompt =
        'Create the file c:\\Users\\Developer\\Desktop\\Sunday\\.sunday_e2e_verify\\autonomous_check.txt ' +
        'containing exact text SUNDAY_E2E_AUTONOMOUS_VERIFIED_20261120 and then read it back to confirm its contents.'

      fireEvent.change(cmdInput, { target: { value: taskPrompt } })
      fireEvent.click(screen.getByRole('button', { name: /Execute/i }))

      // Confirm task was created and wait for live Ollama/CognitiveBrain + sunday-pc-worker execution to complete
      await waitFor(
        () => {
          expect(screen.getAllByText(taskPrompt).length).toBeGreaterThanOrEqual(1)
        },
        { timeout: 15_000 },
      )

      await waitFor(
        async () => {
          // App.tsx polls fetchTasks every 10s and listens over WS; assert completed status pill in Current Task header
          const currentCard = screen.getByText('Current Task & Command').closest('section')
          expect(currentCard).toBeTruthy()
          const completed = within(currentCard as HTMLElement).queryByText('completed')
          const failed = within(currentCard as HTMLElement).queryByText('failed')
          if (failed) {
            throw new Error(`Live autonomous task failed in Desktop UI: ${(currentCard as HTMLElement).textContent}`)
          }
          expect(completed).toBeTruthy()
        },
        { timeout: 120_000, interval: 1000 },
      )

      // 4. Navigate to Models & Routing and verify live local models appear
      fireEvent.click(within(sidebar).getByRole('button', { name: /Models & Routing/i }))
      await waitFor(
        () => {
          expect(screen.getAllByText(/qwen3\.5-9b:latest/i).length).toBeGreaterThanOrEqual(1)
          expect(screen.getAllByText(/SenseNova-Loop-9B/i).length).toBeGreaterThanOrEqual(1)
        },
        { timeout: 15_000 },
      )

      // 5. Return to System & Security, toggle Offline Lock to LOCKED -> verify ENFORCED -> Unlock cleanly
      fireEvent.click(within(sidebar).getByRole('button', { name: /System & Security/i }))
      fireEvent.click(screen.getByRole('button', { name: /Engage Lock/i }))

      await waitFor(
        () => {
          expect(screen.getByText(/LOCKED — CLOUD EGRESS PROHIBITED/i)).toBeInTheDocument()
          expect(screen.getByText(/Enforcement:\s*ENFORCED/i)).toBeInTheDocument()
        },
        { timeout: 15_000 },
      )

      const unlockButtons = screen.getAllByRole('button', { name: /Unlock\.\.\./i })
      fireEvent.click(unlockButtons[0])
      const confirmDisableBtn = await screen.findByRole('button', { name: /Confirm Disable/i }, { timeout: 5_000 })
      fireEvent.click(confirmDisableBtn)

      await waitFor(
        () => {
          const lockCard = screen.getByText(/OFFLINE LOCK & Network Policy/i).closest('section') as HTMLElement
          expect(within(lockCard).getByText('UNLOCKED')).toBeInTheDocument()
        },
        { timeout: 15_000 },
      )
    },
    180_000,
  )
})
