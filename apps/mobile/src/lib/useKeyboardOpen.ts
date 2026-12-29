import { useEffect, useRef, useState } from 'react'

function readViewportHeight(): number {
  if (typeof window === 'undefined') return 0
  const inner = window.innerHeight || 0
  const vv = window.visualViewport?.height
  return typeof vv === 'number' && vv > 0 ? Math.min(inner, vv) : inner
}

/**
 * Detects whether the mobile software keyboard is open using viewport
 * height shrinkage (>120px) across both resize-content and resize-visual modes.
 */
export function useKeyboardOpen(): boolean {
  const [keyboardOpen, setKeyboardOpen] = useState(false)
  const baselineHeightRef = useRef<number>(readViewportHeight())
  const lastWidthRef = useRef<number>(typeof window !== 'undefined' ? window.innerWidth : 0)

  useEffect(() => {
    if (typeof window === 'undefined') return

    const update = () => {
      const w = window.innerWidth || 0
      const currentH = readViewportHeight()

      if (Math.abs(w - lastWidthRef.current) > 40) {
        lastWidthRef.current = w
        baselineHeightRef.current = currentH
      } else if (currentH > baselineHeightRef.current) {
        baselineHeightRef.current = currentH
      }

      const vvDiff = window.visualViewport
        ? window.innerHeight - window.visualViewport.height
        : 0
      const isOpen =
        baselineHeightRef.current - currentH > 120 || vvDiff > 120
      setKeyboardOpen((prev) => (prev === isOpen ? prev : isOpen))
    }

    update()
    window.addEventListener('resize', update)
    window.addEventListener('focusin', update)
    window.addEventListener('focusout', update)
    const vv = window.visualViewport
    vv?.addEventListener('resize', update)

    return () => {
      window.removeEventListener('resize', update)
      window.removeEventListener('focusin', update)
      window.removeEventListener('focusout', update)
      vv?.removeEventListener('resize', update)
    }
  }, [])

  return keyboardOpen
}
