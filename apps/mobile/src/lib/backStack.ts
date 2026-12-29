type BackHandler = () => boolean

const stack: Array<{ id: number; fn: BackHandler }> = []
let nextId = 1

/**
 * Registers a LIFO back-navigation handler. Return `true` from `fn` to
 * indicate the back press was consumed (e.g. an overlay was closed).
 */
export function pushBackHandler(fn: BackHandler): () => void {
  const id = nextId++
  stack.push({ id, fn })
  return () => {
    const idx = stack.findIndex((item) => item.id === id)
    if (idx >= 0) {
      stack.splice(idx, 1)
    }
  }
}

export function handleBackNavigation(): boolean {
  for (let i = stack.length - 1; i >= 0; i -= 1) {
    try {
      if (stack[i].fn()) {
        return true
      }
    } catch {
      // continue down stack
    }
  }
  return false
}

declare global {
  interface Window {
    __sundayHandleBack?: () => boolean
  }
}

if (typeof window !== 'undefined') {
  window.__sundayHandleBack = handleBackNavigation
}
