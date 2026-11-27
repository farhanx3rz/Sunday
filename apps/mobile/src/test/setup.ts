import '@testing-library/jest-dom/vitest'
import { afterEach, vi } from 'vitest'
import { cleanup } from '@testing-library/react'

if (typeof window !== 'undefined' && typeof window.localStorage?.getItem !== 'function') {
  const mem = new Map<string, string>()
  const memoryStorage: Storage = {
    get length() {
      return mem.size
    },
    clear() {
      mem.clear()
    },
    getItem(key: string) {
      return mem.has(key) ? mem.get(key)! : null
    },
    key(index: number) {
      return Array.from(mem.keys())[index] ?? null
    },
    removeItem(key: string) {
      mem.delete(key)
    },
    setItem(key: string, value: string) {
      mem.set(key, String(value))
    },
  }
  Object.defineProperty(window, 'localStorage', {
    value: memoryStorage,
    configurable: true,
  })
}

afterEach(() => {
  cleanup()
  window.sessionStorage?.clear?.()
  window.localStorage?.clear?.()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})
