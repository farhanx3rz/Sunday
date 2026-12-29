import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../App'

describe('Portal overlays escape .sunday-screen-swap transform context', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
    window.localStorage.clear()
    Element.prototype.scrollIntoView = vi.fn()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('renders the Chat conversation drawer and Settings modal directly under document.body', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_portal_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), { status: 200 })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            offline_lock: 'unlocked',
            autonomy_mode: 'balanced',
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks') || url.endsWith('/devices')) {
        return new Response(JSON.stringify({ tasks: [], devices: [] }), { status: 200 })
      }
      if (url.includes('/conversations?')) {
        return new Response(JSON.stringify({ conversations: [] }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Sunday' })).toBeInTheDocument()
    })

    // 1. Open Chat -> open conversation drawer -> must be a direct child of document.body
    await user.click(screen.getByRole('button', { name: 'Sunday' }))
    await user.click(screen.getByRole('button', { name: 'Open conversations' }))

    const drawerDialog = await screen.findByRole('dialog', { name: 'Conversations' })
    expect(drawerDialog.parentElement).toBe(document.body)
    expect(drawerDialog.closest('.sunday-screen-swap')).toBeNull()

    await user.click(screen.getByRole('button', { name: 'Close drawer' }))

    // 2. Open Settings -> open Mode & Model Routing modal -> must be a direct child of document.body
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    await user.click(await screen.findByText('Mode & Model Routing'))

    const routingDialog = await screen.findByRole('dialog', { name: 'Mode & Model Routing' })
    expect(routingDialog.parentElement).toBe(document.body)
    expect(routingDialog.closest('.sunday-screen-swap')).toBeNull()

    await user.keyboard('{Escape}')
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Mode & Model Routing' })).not.toBeInTheDocument()
    })

    // 3. Re-open Settings modal and verify window.__sundayHandleBack closes top overlay -> tab -> root
    await user.click(await screen.findByText('Mode & Model Routing'))
    await screen.findByRole('dialog', { name: 'Mode & Model Routing' })

    expect(window.__sundayHandleBack?.()).toBe(true)
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Mode & Model Routing' })).not.toBeInTheDocument()
    })

    // Still on Settings tab -> back returns to Home tab
    expect(window.__sundayHandleBack?.()).toBe(true)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Home' })).toHaveAttribute('aria-current', 'page')
    })

    // At root Home -> back is not consumed (lets OS handle app exit)
    expect(window.__sundayHandleBack?.()).toBe(false)
  })
})
