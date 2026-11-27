import { describe, it, expect, vi } from 'vitest'
import { render, fireEvent } from '@testing-library/react'
import React, { useRef } from 'react'
import {
  pulseElement,
  safeAnimate,
  safeTimeline,
  useAnimatedNumber,
  useSpringEntrance,
  useStaggerReveal,
} from '../lib/animeMotion'
import { CommandPalette } from '../components/CommandPalette'

function MotionHarness({ value }: { value: number }) {
  const boxRef = useRef<HTMLDivElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const animated = useAnimatedNumber(value, 300, 1)

  useSpringEntrance(boxRef, true)
  useStaggerReveal(listRef, '[data-item]', [value])

  return (
    <div ref={boxRef}>
      <span data-testid="animated-val">{animated}</span>
      <div ref={listRef}>
        <div data-item>One</div>
        <div data-item>Two</div>
      </div>
      <button type="button" onClick={(e) => pulseElement(e.currentTarget)}>
        Pulse
      </button>
    </div>
  )
}

describe('animeMotion primitives and animated surfaces', () => {
  it('safely executes motion hooks and settles animated numbers in jsdom', () => {
    const { getByTestId, getByText, rerender } = render(<MotionHarness value={12.5} />)
    expect(getByTestId('animated-val').textContent).toBe('12.5')

    rerender(<MotionHarness value={88.4} />)
    expect(getByTestId('animated-val').textContent).toBe('88.4')

    fireEvent.click(getByText('Pulse'))
    expect(safeAnimate(null as unknown as HTMLElement, { opacity: [0, 1] })).toBeNull()
    expect(safeTimeline()).toBeNull()
  })

  it('renders CommandPalette with Orb Settings navigation and anime motion refs cleanly', () => {
    const onNavigate = vi.fn()
    const onClose = vi.fn()
    const { getByText } = render(
      <CommandPalette
        open
        onClose={onClose}
        onNavigate={onNavigate}
        onFocusCommand={vi.fn()}
        onToggleAlwaysOn={vi.fn()}
        alwaysOn
        offlineLocked={false}
        onToggleOfflineLock={vi.fn()}
        onRefreshHealth={vi.fn()}
        onOpenOnlineModal={vi.fn()}
        visualizerVersion="v2"
        onToggleVisualizerVersion={vi.fn()}
      />,
    )

    fireEvent.click(getByText('Go to Orb Settings'))
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(onNavigate).toHaveBeenCalledWith('orb')
  })
})
