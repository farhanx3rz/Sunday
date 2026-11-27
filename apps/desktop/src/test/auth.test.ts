import { describe, it, expect } from 'vitest'
import { AuthPage } from '../AuthPage'

describe('AuthPage component export and structure', () => {
  it('AuthPage component is defined and callable', () => {
    expect(typeof AuthPage).toBe('function')
  })
})

