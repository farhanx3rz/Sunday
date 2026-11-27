import { describe, it, expect, vi } from 'vitest'
import { render } from '@testing-library/react'
import React from 'react'
import {
  AnimatedBackground,
  BorderTrail,
  Magnetic,
  ScrollProgress,
  Spotlight,
  TextMorph,
  TextShimmer,
} from '../components/motion-primitives'

describe('ibelick/motion-primitives integration', () => {
  it('renders all 7 core motion-primitives without errors in jsdom', () => {
    const onValueChange = vi.fn()
    const { container, getByText } = render(
      <div>
        <ScrollProgress className="h-1" />
        <div className="relative overflow-hidden">
          <Spotlight size={160} />
          <BorderTrail size={48} />
          <TextShimmer as="span">Sunday · Thinking</TextShimmer>
          <TextMorph as="span">LOCAL</TextMorph>
          <Magnetic intensity={0.2}>
            <button type="button">Wake Orb</button>
          </Magnetic>
          <AnimatedBackground defaultValue="a" onValueChange={onValueChange}>
            <button data-id="a" type="button">
              Tab A
            </button>
            <button data-id="b" type="button">
              Tab B
            </button>
          </AnimatedBackground>
        </div>
      </div>,
    )

    expect(getByText('Sunday · Thinking')).toBeTruthy()
    expect(getByText('Wake Orb')).toBeTruthy()
    expect(container.querySelector('[aria-label="LOCAL"]')).toBeTruthy()
  })
})
