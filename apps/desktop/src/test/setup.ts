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
