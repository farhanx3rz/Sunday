export const LOCAL_FALLBACK_URL = 'http://127.0.0.1:8000'

export function isLoopbackUrl(url: string): boolean {
  return /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(url.trim())
}
