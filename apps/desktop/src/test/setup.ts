import '@testing-library/jest-dom'

if (typeof window !== 'undefined') {
  if (!window.matchMedia) {
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      value: (query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: () => {},
        removeListener: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        dispatchEvent: () => false,
      }),
    })
  }

  if (typeof globalThis.ResizeObserver === 'undefined') {
    globalThis.ResizeObserver = class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }

  class MockWebSocket {
    static readonly CONNECTING = 0
    static readonly OPEN = 1
    static readonly CLOSING = 2
    static readonly CLOSED = 3

    readonly CONNECTING = 0
    readonly OPEN = 1
    readonly CLOSING = 2
    readonly CLOSED = 3

    url: string
    protocol = ''
    readyState = 0
    onopen: ((ev: Event) => void) | null = null
    onmessage: ((ev: MessageEvent) => void) | null = null
    onerror: ((ev: Event) => void) | null = null
    onclose: ((ev: CloseEvent) => void) | null = null

    constructor(url: string | URL, _protocols?: string | string[]) {
      this.url = String(url)
    }

    send(_data: string | ArrayBufferLike | Blob | ArrayBufferView): void {}
    addEventListener(): void {}
    removeEventListener(): void {}
    dispatchEvent(): boolean {
      return false
    }
    close(): void {
      this.readyState = 3
    }
  }

  Object.defineProperty(globalThis, 'WebSocket', {
    writable: true,
    configurable: true,
    value: MockWebSocket,
  })

  if (typeof HTMLCanvasElement !== 'undefined') {
    const noop = () => {}
    const createGrad = () => ({ addColorStop: noop })
    HTMLCanvasElement.prototype.getContext = function () {
      return {
        canvas: this,
        clearRect: noop,
        fillRect: noop,
        beginPath: noop,
        closePath: noop,
        moveTo: noop,
        lineTo: noop,
        bezierCurveTo: noop,
        quadraticCurveTo: noop,
        arc: noop,
        ellipse: noop,
        stroke: noop,
        fill: noop,
        save: noop,
        restore: noop,
        translate: noop,
        rotate: noop,
        scale: noop,
        setTransform: noop,
        drawImage: noop,
        createRadialGradient: createGrad,
        createLinearGradient: createGrad,
        globalCompositeOperation: 'source-over',
        globalAlpha: 1,
        strokeStyle: '',
        fillStyle: '',
        lineWidth: 1,
        lineCap: 'round',
        shadowBlur: 0,
        shadowColor: '',
      } as unknown as RenderingContext
    } as typeof HTMLCanvasElement.prototype.getContext
  }
}
