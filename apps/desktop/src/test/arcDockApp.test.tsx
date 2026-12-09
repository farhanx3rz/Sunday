import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { PaperCard } from '../dock/PaperCard'
import { ArcDockApp } from '../dock/ArcDockApp'

const mockInvoke = vi.fn().mockResolvedValue(undefined)
const eventHandlers = new Map<string, (ev: { payload: unknown }) => void>()

vi.mock('@tauri-apps/api/core', () => ({
  invoke: (...args: unknown[]) => mockInvoke(...args),
}))

vi.mock('@tauri-apps/api/event', () => ({
  listen: vi.fn(async (eventName: string, cb: (ev: { payload: unknown }) => void) => {
    eventHandlers.set(eventName, cb)
    return () => {
      eventHandlers.delete(eventName)
    }
  }),
}))

vi.mock('../credentialService', async () => {
  const actual = await vi.importActual<typeof import('../credentialService')>('../credentialService')
  return {
    ...actual,
    isTauriEnvironment: () => true,
  }
})

describe('PaperCard stamps and ArcDockApp handoff lifecycle', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    eventHandlers.clear()
  })

  it('renders WORKING, DONE, and NEEDS OK rubber stamps and forwards file clicks and dismiss', () => {
    const onDismiss = vi.fn()
    const onOpenFile = vi.fn()

    const { rerender, getByText, getByLabelText } = render(
      <PaperCard
        card={{
          id: 'c1',
          title: 'Organize Downloads',
          status: 'running',
          steps: ['Scanning directory'],
          files: ['C:/Users/Developer/Downloads/report.pdf'],
        }}
        onDismiss={onDismiss}
        onOpenFile={onOpenFile}
      />,
    )
    expect(getByText('WORKING')).toBeTruthy()

    rerender(
      <PaperCard
        card={{ id: 'c1', title: 'Organize Downloads', status: 'waiting_approval' }}
        onDismiss={onDismiss}
        onOpenFile={onOpenFile}
      />,
    )
    expect(getByText('NEEDS OK')).toBeTruthy()

    rerender(
      <PaperCard
        card={{
          id: 'c1',
          title: 'Organize Downloads',
          status: 'completed',
          files: ['C:/Users/Developer/Downloads/report.pdf'],
        }}
        onDismiss={onDismiss}
        onOpenFile={onOpenFile}
      />,
    )
    expect(getByText('DONE')).toBeTruthy()

    fireEvent.click(getByText('report.pdf'))
    expect(onOpenFile).toHaveBeenCalledWith('C:/Users/Developer/Downloads/report.pdf')

    fireEvent.click(getByLabelText('Dismiss card'))
    expect(onDismiss).toHaveBeenCalledWith('c1')
  })

  it('spawns PaperCard on sunday:task-handoff, updates status, and hides dock when dismissed', async () => {
    const { getByTestId, queryByTestId, getByText, getByLabelText } = render(<ArcDockApp />)
    expect(getByTestId('arc-dock-container')).toBeTruthy()

    await act(async () => {
      eventHandlers.get('sunday:task-handoff')?.({
        payload: { task_id: 'job-42', user_request: 'Send weekly email' },
      })
    })
    expect(getByTestId('paper-card-job-42')).toBeTruthy()
    expect(getByText('WORKING')).toBeTruthy()
    expect(mockInvoke).toHaveBeenCalledWith('show_dock_window')

    await act(async () => {
      eventHandlers.get('sunday:task-update')?.({
        payload: { task_id: 'job-42', status: 'completed', summary: 'Sent successfully.' },
      })
    })
    expect(getByText('DONE')).toBeTruthy()
    expect(getByText('Sent successfully.')).toBeTruthy()

    await act(async () => {
      fireEvent.click(getByLabelText('Dismiss card'))
    })
    expect(queryByTestId('paper-card-job-42')).toBeNull()
    expect(mockInvoke).toHaveBeenCalledWith('hide_dock_window')
  })
})
