import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { NeuralBrainVisualizer, type NeuralBrainVisualizerProps } from '../components/NeuralBrainVisualizer'
import { NeuralBrainVisualizerV2 } from '../components/NeuralBrainVisualizerV2'

function makeVisualizerProps(overrides: Partial<NeuralBrainVisualizerProps> = {}): NeuralBrainVisualizerProps {
  return {
    visualizer: 'IDLE',
    intelligenceMode: 'online',
    abliterated: false,
    connected: true,
    authenticated: true,
    status: {
      mode: 'online',
      offline_lock: 'unlocked',
      tasks: { total: 0, running: 0, by_status: {} },
    },
    modes: { mode: 'online', offline_lock: 'unlocked' },
    tasks: [],
    modelInfo: {
      eligible: true,
      provider: 'my_gpu',
      model: 'brutal-ai/qwen3.8-27b-abliterated:q4km',
      is_local: false,
      reason: 'cloud route',
    },
    providerConfig: {
      online_ready: true,
      active_provider: 'my_gpu',
      active_model: 'brutal-ai/qwen3.8-27b-abliterated:q4km',
      providers: [],
    },
    modelHealth: { healthy: true, providers: {} },
    routingPrefs: { prefer_local: false, allow_cloud_fallback: true, strict_privacy: false },
    securityStatus: {
      offline_lock: 'unlocked',
      enforcement_level: 'app_level',
      os_firewall_active: false,
      firewall_rules: [],
      blocked_egress_count: 0,
      blocked_requests: [],
      last_changed: null,
    },
    wsEventCount: 0,
    onNavigate: vi.fn(),
    onModeChange: vi.fn(),
    onRequestLockToggle: vi.fn(),
    onFocusCommand: vi.fn(),
    onScrollToActivity: vi.fn(),
    ...overrides,
  }
}

describe('Abliterated Visualizer State', () => {
  it('renders abliterated state and badge in NeuralBrainVisualizerV2 for online and auto modes', () => {
    const { container, rerender } = render(
      <NeuralBrainVisualizerV2 {...makeVisualizerProps({ abliterated: true, intelligenceMode: 'online' })} />,
    )

    const section = container.querySelector('section')
    expect(section).toHaveAttribute('data-abliterated', 'true')
    const pill = screen.getByTestId('visualizer-status-pill')
    expect(pill).toHaveClass('whitespace-nowrap')
    expect(pill.querySelectorAll('.rounded-full.border')).toHaveLength(0)
    expect(pill).toHaveTextContent('Abliterated')
    expect(pill).toHaveTextContent('My GPU')
    expect(pill).not.toHaveTextContent('Grok')

    rerender(
      <NeuralBrainVisualizerV2
        {...makeVisualizerProps({
          abliterated: true,
          intelligenceMode: 'auto',
          modes: { mode: 'auto', offline_lock: 'unlocked' },
          status: { mode: 'auto', offline_lock: 'unlocked', tasks: { total: 0, running: 0, by_status: {} } },
        })}
      />,
    )
    expect(section).toHaveAttribute('data-abliterated', 'true')
    expect(section).toHaveAttribute('data-intelligence-mode', 'auto')
    expect(screen.getByTestId('visualizer-status-pill')).toHaveTextContent('Abliterated')

    rerender(
      <NeuralBrainVisualizerV2
        {...makeVisualizerProps({
          abliterated: true,
          intelligenceMode: 'online',
          modes: { mode: 'online', offline_lock: 'locked' },
          status: { mode: 'online', offline_lock: 'locked', tasks: { total: 0, running: 0, by_status: {} } },
        })}
      />,
    )
    expect(screen.getByTestId('visualizer-status-pill')).not.toHaveTextContent('Abliterated')

    rerender(<NeuralBrainVisualizerV2 {...makeVisualizerProps({ abliterated: false, intelligenceMode: 'online' })} />)
    expect(section).toHaveAttribute('data-abliterated', 'false')
    expect(screen.getByTestId('visualizer-status-pill')).not.toHaveTextContent('Abliterated')
  })

  it('renders abliterated state and badge in NeuralBrainVisualizer V1', () => {
    const { container, rerender } = render(
      <NeuralBrainVisualizer {...makeVisualizerProps({ abliterated: true, intelligenceMode: 'online' })} />,
    )

    const section = container.querySelector('section')
    expect(section).toHaveAttribute('data-abliterated', 'true')
    const pill = screen.getByTestId('visualizer-status-pill')
    expect(pill).toHaveClass('whitespace-nowrap')
    expect(pill.querySelectorAll('.rounded-full.border')).toHaveLength(0)
    expect(pill).toHaveTextContent('Abliterated')
    expect(pill).toHaveTextContent('My GPU')
    expect(pill).not.toHaveTextContent('Grok')

    rerender(<NeuralBrainVisualizer {...makeVisualizerProps({ abliterated: false, intelligenceMode: 'online' })} />)
    expect(section).toHaveAttribute('data-abliterated', 'false')
    expect(screen.getByTestId('visualizer-status-pill')).not.toHaveTextContent('Abliterated')
  })
})
