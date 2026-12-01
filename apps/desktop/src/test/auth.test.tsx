import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { AuthPage } from '../AuthPage'

// Mock Tauri invoke
const mockInvoke = vi.fn()
vi.mock('@tauri-apps/api/core', () => ({
  invoke: (...args: unknown[]) => mockInvoke(...args),
}))

describe('AuthPage User Interactions & State Machine', () => {
  const backendUrl = 'http://127.0.0.1:8000'

  beforeEach(() => {
    vi.clearAllMocks()
    mockInvoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'get_stored_token') return null
      if (cmd === 'store_token') return undefined
      return null
    })
    // Reset global fetch mock
    vi.stubGlobal('fetch', vi.fn())
  })

  it('renders password-only login screen by default with Advanced & Change Password toggles', () => {
    render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)

    expect(screen.getByText('SUNDAY')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Welcome back, Farhan.' })).toBeInTheDocument()
    expect(screen.getByText('Your intelligence. Your control.')).toBeInTheDocument()
    expect(screen.getByText('Connect to your Sunday backend')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Enter your Sunday password')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Change Password' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Advanced \(API Token \/ Device Pairing\)/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Rotate Token' })).not.toBeInTheDocument()
    expect(screen.getByText(/Sunday v0\.1\.0/)).toBeInTheDocument()
  })

  it('reveals Device Pairing and Rotate Token inside Advanced and returns to Password Login', () => {
    render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)

    fireEvent.click(screen.getByRole('button', { name: /Advanced \(API Token \/ Device Pairing\)/i }))
    expect(screen.getByRole('button', { name: /Device Pairing \(Get Token\)/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Rotate Token/i })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Device Pairing \(Get Token\)/i }))
    expect(screen.getByText('Step 1 — Generate code')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Paste or enter pairing code')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Back to Password Login/i }))
    expect(screen.getByPlaceholderText('Enter your Sunday password')).toBeInTheDocument()
  })

  it('toggles password masking on and off', () => {
    render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)
    const input = screen.getByPlaceholderText('Enter your Sunday password') as HTMLInputElement

    expect(input.type).toBe('password')

    fireEvent.click(screen.getByLabelText('Show password'))
    expect(input.type).toBe('text')

    fireEvent.click(screen.getByLabelText('Hide password'))
    expect(input.type).toBe('password')
  })

  it('validates and submits an existing token or password successfully', async () => {
    const onAuth = vi.fn()
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ valid: true, name: 'desktop' }), { status: 200 })
    )

    const { container } = render(<AuthPage backendUrl={backendUrl} onAuthenticated={onAuth} />)

    const input = screen.getByPlaceholderText('Enter your Sunday password')
    fireEvent.change(input, { target: { value: 'test-valid-secret-token' } })

    const connectSubmitBtn = container.querySelector('button[type="submit"]') as HTMLButtonElement
    expect(connectSubmitBtn).not.toBeDisabled()
    fireEvent.click(connectSubmitBtn)

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        `${backendUrl}/auth/validate`,
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ token: 'test-valid-secret-token' }),
        })
      )
      expect(mockInvoke).toHaveBeenCalledWith('store_token', {
        token: 'test-valid-secret-token',
        tokenName: 'desktop',
      })
      expect(onAuth).toHaveBeenCalledWith('test-valid-secret-token')
    })
  })

  it('displays user-friendly error message on invalid password or token', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Invalid or expired token' }), { status: 401 })
    )

    const { container } = render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)

    const input = screen.getByPlaceholderText('Enter your Sunday password')
    fireEvent.change(input, { target: { value: 'bad-token' } })
    const connectSubmitBtn = container.querySelector('button[type="submit"]') as HTMLButtonElement
    fireEvent.click(connectSubmitBtn)

    await waitFor(() => {
      expect(screen.getByText(/Invalid or expired token/i)).toBeInTheDocument()
    })
  })

  it('handles backend connection failure gracefully', async () => {
    vi.mocked(fetch).mockRejectedValueOnce(new Error('Network error'))

    const { container } = render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)

    const input = screen.getByPlaceholderText('Enter your Sunday password')
    fireEvent.change(input, { target: { value: 'some-token' } })
    const connectSubmitBtn = container.querySelector('button[type="submit"]') as HTMLButtonElement
    fireEvent.click(connectSubmitBtn)

    await waitFor(() => {
      expect(screen.getByText(/Cannot reach the Sunday backend/i)).toBeInTheDocument()
    })
  })

  it('opens and cancels the Rotate Token dialog from Advanced without modifying credentials', () => {
    render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)

    fireEvent.click(screen.getByRole('button', { name: /Advanced \(API Token \/ Device Pairing\)/i }))
    fireEvent.click(screen.getByRole('button', { name: /Rotate Token/i }))

    expect(screen.getByText('Rotate Token?')).toBeInTheDocument()
    expect(screen.getByText(/immediately revoke/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByText('Rotate Token?')).not.toBeInTheDocument()
  })

  it('generates pairing code in Device Pairing view', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          pairing_code: '4c7d9a1e8f2b3c4d5e6f0a1b2c3d4e5f6a7b8c9d',
          expires_in_seconds: 300,
        }),
        { status: 200 }
      )
    )

    render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)

    fireEvent.click(screen.getByRole('button', { name: /Advanced \(API Token \/ Device Pairing\)/i }))
    fireEvent.click(screen.getByRole('button', { name: /Device Pairing \(Get Token\)/i }))

    const genBtn = screen.getByRole('button', { name: /Generate Pairing Code/i })
    fireEvent.click(genBtn)

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        `${backendUrl}/auth/generate-pairing-code`,
        expect.objectContaining({ method: 'POST' })
      )
      expect(screen.getByText((content) => content.replace(/\s+/g, '') === '4c7d9a1e8f2b3c4d5e6f0a1b2c3d4e5f6a7b8c9d')).toBeInTheDocument()
    })
  })

  it('redeems pairing code and displays token reveal with copy and continue', async () => {
    const onAuth = vi.fn()
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          token: 'sunday_sec_freshly_provisioned_token_xyz',
          device_id: 'dev-1',
          device_name: 'Work Laptop',
        }),
        { status: 200 }
      )
    )

    render(<AuthPage backendUrl={backendUrl} onAuthenticated={onAuth} />)

    fireEvent.click(screen.getByRole('button', { name: /Advanced \(API Token \/ Device Pairing\)/i }))
    fireEvent.click(screen.getByRole('button', { name: /Device Pairing \(Get Token\)/i }))

    const codeInput = screen.getByPlaceholderText('Paste or enter pairing code')
    fireEvent.change(codeInput, { target: { value: '4c7d9a1e8f2b3c4d5e6f0a1b2c3d4e5f6a7b8c9d' } })

    const redeemBtn = screen.getByRole('button', { name: /Redeem & Connect/i })
    fireEvent.click(redeemBtn)

    await waitFor(() => {
      expect(screen.getByText('Device provisioned successfully')).toBeInTheDocument()
      expect(screen.getByText('Your new API token')).toBeInTheDocument()
      expect(screen.getByText(/This token will not be shown again/i)).toBeInTheDocument()
    })

    const continueBtn = screen.getByRole('button', { name: /Continue to Sunday/i })
    fireEvent.click(continueBtn)
    expect(onAuth).toHaveBeenCalledWith('sunday_sec_freshly_provisioned_token_xyz')
  })

  it('redeems pairing code with Set Sunday Password and confirms password setup', async () => {
    const onAuth = vi.fn()
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          token: 'sunday_sec_paired_with_pw',
          device_id: 'dev-pw-1',
          device_name: 'Sunday Desktop',
          password_configured: true,
        }),
        { status: 200 }
      )
    )

    render(<AuthPage backendUrl={backendUrl} onAuthenticated={onAuth} />)
    fireEvent.click(screen.getByRole('button', { name: /Advanced \(API Token \/ Device Pairing\)/i }))
    fireEvent.click(screen.getByRole('button', { name: /Device Pairing \(Get Token\)/i }))

    fireEvent.change(screen.getByPlaceholderText('Paste or enter pairing code'), {
      target: { value: 'pairing-code-12345' },
    })
    fireEvent.change(screen.getByPlaceholderText('Create Sunday password (min 4 chars)'), {
      target: { value: 'my-desktop-pass' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Redeem & Connect/i }))

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        `${backendUrl}/auth/redeem-pairing-code`,
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining('"password":"my-desktop-pass"'),
        })
      )
      expect(screen.getByText(/Sunday Password active/i)).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: /Continue to Sunday/i }))
    expect(onAuth).toHaveBeenCalledWith('sunday_sec_paired_with_pw')
  })

  it('connects with a Sunday Password on ConnectForm by storing the backend-issued session token', async () => {
    const onAuth = vi.fn()
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          valid: true,
          token: 'sunday_sec_issued_from_password',
          name: 'desktop',
          auth_method: 'password',
        }),
        { status: 200 }
      )
    )

    const { container } = render(<AuthPage backendUrl={backendUrl} onAuthenticated={onAuth} />)
    fireEvent.change(screen.getByPlaceholderText('Enter your Sunday password'), {
      target: { value: 'my-desktop-pass' },
    })
    const connectSubmitBtn = container.querySelector('button[type="submit"]') as HTMLButtonElement
    fireEvent.click(connectSubmitBtn)

    await waitFor(() => {
      expect(mockInvoke).toHaveBeenCalledWith('store_token', {
        token: 'sunday_sec_issued_from_password',
        tokenName: 'desktop',
      })
      expect(onAuth).toHaveBeenCalledWith('sunday_sec_issued_from_password')
    })
  })

  it('changes Sunday password inline on AuthPage via POST /auth/change-password', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          updated: true,
          password_configured: true,
          message: 'Sunday password changed successfully.',
        }),
        { status: 200 }
      )
    )

    render(<AuthPage backendUrl={backendUrl} onAuthenticated={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Change Password' }))

    fireEvent.change(screen.getByPlaceholderText('Current Password'), {
      target: { value: 'old-pass' },
    })
    fireEvent.change(screen.getByPlaceholderText('New Password (min 4 chars)'), {
      target: { value: 'new-pass-2026' },
    })
    fireEvent.change(screen.getByPlaceholderText('Confirm New Password'), {
      target: { value: 'new-pass-2026' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Update Password/i }))

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        `${backendUrl}/auth/change-password`,
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            current_password: 'old-pass',
            new_password: 'new-pass-2026',
          }),
        })
      )
      expect(screen.getByText('Sunday password changed successfully.')).toBeInTheDocument()
    })
  })
})
