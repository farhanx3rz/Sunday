import * as React from 'react'
import { createPortal } from 'react-dom'

export interface PortalProps {
  children: React.ReactNode
  container?: Element | null
}

/**
 * Renders children into `document.body` (or a custom container) so fixed
 * overlays escape ancestor `transform` / `filter` / `contain` stacking contexts.
 */
export const Portal: React.FC<PortalProps> = ({ children, container }) => {
  if (typeof document === 'undefined') {
    return null
  }
  return createPortal(children, container ?? document.body)
}
