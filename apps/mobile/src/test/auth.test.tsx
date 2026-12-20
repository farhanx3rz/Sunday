import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../App'
import { apiClient, getStoredToken } from '../api/apiClient'

describe('Sunday Mobile Phase A — Auth, Token Rotation & Logout', () => {
  it('validates token against /auth/validate, stores in sessionStorage only, rotates, and revokes on logout', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(
          JSON.stringify({ valid: true, name: 'Sunday Mobile', scope: 'mobile' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/auth/rotate')) {
        const authHeader = (init?.headers as Record<string, string>)?.Authorization
        expect(authHeader).toBe('Bearer tok_initial_123')
        return new Response(
          JSON.stringify({ token: 'tok_rotated_456', name: 'Sunday Mobile', message: 'Rotated' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/auth/revoke')) {
        const authHeader = (init?.headers as Record<string, string>)?.Authorization
        expect(authHeader).toBe('Bearer tok_rotated_456')
        return new Response(JSON.stringify({ revoked: true, name: 'Sunday Mobile' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response(JSON.stringify({ detail: 'not found' }), { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    expect(screen.getByText('Connect to Sunday Core')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Advanced \(API Token\)/i }))
    await user.type(screen.getByPlaceholderText('Paste Sunday API token'), 'tok_initial_123')
    await user.click(screen.getByRole('button', { name: /^Connect$/i }))

    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })
    expect(getStoredToken()).toBe('tok_initial_123')
    expect(window.localStorage?.length ?? 0).toBe(0)

    // Navigate to Settings -> Rotate Token
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    await waitFor(() => {
      expect(screen.getByText('Sunday Mobile')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Rotate Token/i }))
    await waitFor(() => {
      expect(getStoredToken()).toBe('tok_rotated_456')
    })

    // Sign Out -> calls /auth/revoke and returns to AuthScreen
    await user.click(screen.getByRole('button', { name: /Sign Out/i }))
    await waitFor(() => {
      expect(screen.getByText('Connect to Sunday Core')).toBeInTheDocument()
    })
    expect(getStoredToken()).toBeNull()
  })

  it('clears session and shows expired message when API returns 401', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_stale_999')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response(JSON.stringify({ detail: 'Invalid or expired token' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })

    await act(async () => {
      await expect(apiClient.getJson('/system/status')).rejects.toThrow()
    })
    await waitFor(() => {
      expect(screen.getByText(/Session expired or token was revoked/i)).toBeInTheDocument()
    })
    expect(getStoredToken()).toBeNull()
  })

  it('logs in via Sunday password with Remember Phone, sets password & PIN, connects/removes provider key, and cleans up on Sign Out', async () => {
    let geminiConfigured = false

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/password-status')) {
        return new Response(
          JSON.stringify({
            password_configured: true,
            quick_pin_active: false,
            lan_urls: ['http://192.168.1.20:8000', 'http://10.0.2.2:8000'],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/auth/login')) {
        const body = JSON.parse(String(init?.body || '{}')) as { password?: string }
        expect(body.password).toBe('my-phone-pass')
        return new Response(
          JSON.stringify({
            valid: true,
            token: 'tok_pw_phone_1',
            name: 'Sunday Mobile',
            scope: 'mobile',
            auth_method: 'password',
            password_configured: true,
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/auth/validate')) {
        return new Response(
          JSON.stringify({ valid: true, name: 'Sunday Mobile', scope: 'mobile' }),
          { status: 200 },
        )
      }
      if (url.endsWith('/auth/password')) {
        return new Response(
          JSON.stringify({
            updated: true,
            password_configured: true,
            message: 'Sunday password updated.',
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/auth/quick-pin')) {
        return new Response(
          JSON.stringify({
            pin: '482910',
            expires_in_seconds: 300,
            lan_urls: ['http://192.168.1.20:8000'],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/auth/revoke')) {
        return new Response(JSON.stringify({ revoked: true, name: 'Sunday Mobile' }), {
          status: 200,
        })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'online',
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            active_provider: geminiConfigured ? 'gemini' : 'ollama',
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models')) {
        return new Response(JSON.stringify({ models: [] }), { status: 200 })
      }
      if (url.endsWith('/models/providers/config') && (!init?.method || init.method === 'GET')) {
        return new Response(
          JSON.stringify({
            providers: [
              {
                id: 'gemini',
                name: 'Google Gemini',
                configured: geminiConfigured,
                healthy: geminiConfigured,
                health_status: geminiConfigured ? 'available' : 'unconfigured',
                status_detail: geminiConfigured ? 'Connected' : 'Not configured',
                models: geminiConfigured ? ['gemini-2.5-flash'] : [],
                active_model: geminiConfigured ? 'gemini-2.5-flash' : null,
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/models/providers/config') && init?.method === 'POST') {
        geminiConfigured = true
        return new Response(JSON.stringify({ providers: [], online_ready: true }), { status: 200 })
      }
      if (url.endsWith('/models/providers/config/gemini') && init?.method === 'DELETE') {
        geminiConfigured = false
        return new Response(JSON.stringify({ providers: [], online_ready: false }), { status: 200 })
      }
      if (url.endsWith('/models/routing/preferences')) {
        return new Response(
          JSON.stringify({
            prefer_local: true,
            allow_cloud_fallback: true,
            enable_collaborative_stacking: true,
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/devices')) {
        return new Response(JSON.stringify({ devices: [] }), { status: 200 })
      }
      if (url.endsWith('/tasks')) {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    const { unmount } = render(<App />)

    await waitFor(() => {
      expect(screen.getByPlaceholderText('Enter your Sunday password')).toBeInTheDocument()
    })
    await user.type(
      screen.getByPlaceholderText('Enter your Sunday password'),
      'my-phone-pass',
    )
    await user.click(screen.getByLabelText(/Remember this phone across app restarts/i))
    await user.click(screen.getByRole('button', { name: /^Connect$/i }))

    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })
    expect(getStoredToken()).toBe('tok_pw_phone_1')
    expect(window.localStorage.getItem('sunday_mobile_remembered_session')).toContain(
      'tok_pw_phone_1',
    )

    // Simulated cold app restart: clear sessionStorage, token rehydrates from localStorage
    unmount()
    window.sessionStorage.clear()
    render(<App />)
    await waitFor(() => {
      expect(screen.getByTestId('core-sphere')).toBeInTheDocument()
    })

    // Navigate to Settings -> set password, generate 8-digit PIN, manage provider key
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    await user.type(
      screen.getByPlaceholderText('Set or change Sunday password (min 8 chars)'),
      'new-pass-99',
    )
    await user.click(screen.getByRole('button', { name: /Save Password/i }))
    await waitFor(() => {
      expect(screen.getByText('Sunday password updated.')).toBeInTheDocument()
    })

    await user.click(screen.getByRole('button', { name: /Generate 8-Digit PIN/i }))
    await waitFor(() => {
      expect(screen.getByText('482910')).toBeInTheDocument()
      expect(screen.getByRole('img', { name: 'Quick PIN QR Code' })).toBeInTheDocument()
    })

    // Open routing modal -> Online tab -> connect & remove Gemini key
    await user.click(screen.getByRole('button', { name: /Mode & Model Routing/i }))
    await user.type(screen.getByLabelText('Google Gemini API key'), 'AIza_test_key_123')
    await user.click(screen.getByRole('button', { name: /Connect Key/i }))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Remove Google Gemini API key/i })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Remove Google Gemini API key/i }))
    await waitFor(() => {
      expect(
        screen.queryByRole('button', { name: /Remove Google Gemini API key/i }),
      ).not.toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Close routing modal/i }))

    // Seed a chat cache entry and verify Sign Out clears both localStorage & chat state
    window.sessionStorage.setItem('sunday_mobile_chat_state_tok_pw_phone_1', '{"messages":[]}')
    await user.click(screen.getByRole('button', { name: /Sign Out/i }))
    await waitFor(() => {
      expect(screen.getByText('Connect to Sunday Core')).toBeInTheDocument()
    })
    expect(window.localStorage.getItem('sunday_mobile_remembered_session')).toBeNull()
    expect(window.sessionStorage.getItem('sunday_mobile_chat_state_tok_pw_phone_1')).toBeNull()
  })

  it('rotates paired PC worker credential from DevicesScreen', async () => {
    window.sessionStorage.setItem('sunday_mobile_token', 'tok_dev_1')
    window.sessionStorage.setItem('sunday_mobile_token_name', 'Mobile')

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/validate')) {
        return new Response(JSON.stringify({ valid: true, name: 'Mobile', scope: 'mobile' }), {
          status: 200,
        })
      }
      if (url.endsWith('/system/status')) {
        return new Response(
          JSON.stringify({
            mode: 'local',
            autonomy_mode: 'restricted',
            offline_lock: 'unlocked',
            tasks: { total: 0, running: 0, by_status: {} },
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/tasks')) {
        return new Response(JSON.stringify({ tasks: [] }), { status: 200 })
      }
      if (url.endsWith('/devices')) {
        return new Response(
          JSON.stringify({
            devices: [
              {
                id: 'dev-pc-1',
                name: 'Sunday-PC',
                revoked: false,
                online: true,
                capabilities: [],
              },
            ],
          }),
          { status: 200 },
        )
      }
      if (url.endsWith('/devices/dev-pc-1/rotate-credential') && init?.method === 'POST') {
        return new Response(
          JSON.stringify({
            device_id: 'dev-pc-1',
            credential: 'new-rotated-worker-secret-abc',
            credential_epoch: 2,
          }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Devices' })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: 'Devices' }))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Rotate Key/i })).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Rotate Key/i }))
    await waitFor(() => {
      expect(screen.getByText(/Epoch 2/i)).toBeInTheDocument()
      expect(screen.getByText(/new-rotated-worker-secret-abc/i)).toBeInTheDocument()
    })
  })

  it('changes Sunday password from AuthScreen via POST /auth/change-password', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.endsWith('/auth/password-status')) {
        return new Response(
          JSON.stringify({ password_configured: true, quick_pin_active: false, lan_urls: [] }),
          { status: 200 },
        )
      }
      if (url.endsWith('/auth/change-password') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body || '{}')) as {
          current_password?: string
          new_password?: string
        }
        expect(body).toEqual({ current_password: 'old-pw', new_password: 'new-pw-42' })
        return new Response(
          JSON.stringify({
            updated: true,
            password_configured: true,
            message: 'Sunday password changed successfully.',
          }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({}), { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const user = userEvent.setup()
    render(<App />)

    await user.click(screen.getByRole('button', { name: 'Change Password' }))
    await user.type(screen.getByPlaceholderText('Current Password'), 'old-pw')
    await user.type(screen.getByPlaceholderText('New Password (min 8 chars)'), 'new-pw-42')
    await user.click(screen.getByRole('button', { name: /Update Password/i }))

    await waitFor(() => {
      expect(screen.getByText('Sunday password changed successfully.')).toBeInTheDocument()
    })
  })

  it('times out unreachable login URL cleanly and re-enables Connect button with error', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(
      (_input: RequestInfo | URL, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            reject(new DOMException('The operation was aborted.', 'AbortError'))
          })
        }),
    )
    vi.stubGlobal('fetch', fetchMock)

    try {
      render(<App />)
      fireEvent.change(screen.getByPlaceholderText('http://127.0.0.1:8000'), {
        target: { value: 'http://192.168.1.250:8000' },
      })
      fireEvent.change(screen.getByPlaceholderText('Enter your Sunday password'), {
        target: { value: 'my-pass' },
      })
      fireEvent.click(screen.getByRole('button', { name: /^Connect$/i }))

      await act(async () => {
        await vi.advanceTimersByTimeAsync(6200)
      })

      expect(screen.getByText(/Connection timed out/i)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /^Connect$/i })).not.toBeDisabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('validates private LAN HTTP URLs, parses QR pairing payloads, and enforces fingerprint-only lock gate', async () => {
    const { isValidMobileBackendUrl } = await import('../api/apiClient')
    const { buildPairingUri, parsePairingPayload } = await import('../lib/qrCode')
    const { FingerprintLockGate } = await import('../components/FingerprintLockGate')

    expect(isValidMobileBackendUrl('http://192.168.1.50:8000')).toBe(true)
    expect(isValidMobileBackendUrl('http://10.0.0.12:8000')).toBe(true)
    expect(isValidMobileBackendUrl('http://172.16.4.2:8000')).toBe(true)
    expect(isValidMobileBackendUrl('https://sunday.example.com')).toBe(true)
    expect(isValidMobileBackendUrl('http://example.com')).toBe(false)

    const uri = buildPairingUri('http://192.168.1.50:8000', '12345678')
    expect(parsePairingPayload(uri)).toEqual({ url: 'http://192.168.1.50:8000', pin: '12345678' })

    const onUnlocked = vi.fn()
    const onSignOut = vi.fn()
    render(<FingerprintLockGate onUnlocked={onUnlocked} onSignOut={onSignOut} />)

    await waitFor(() => {
      expect(onUnlocked).toHaveBeenCalled()
    })
    expect(screen.queryByText(/face/i)).not.toBeInTheDocument()
    expect(screen.getByText(/Fingerprint Lock Active/i)).toBeInTheDocument()
  })
})
