import React from 'react'

export interface PairingPayload {
  url: string
  pin: string
}

export function buildPairingUri(url: string, pin: string): string {
  const cleanUrl = url.trim().replace(/\/+$/, '')
  const cleanPin = pin.trim()
  const params = new URLSearchParams({ url: cleanUrl, pin: cleanPin })
  return `sunday://pair?${params.toString()}`
}

export function parsePairingPayload(raw: string): PairingPayload | null {
  const trimmed = (raw || '').trim()
  if (!trimmed) return null

  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed) as { url?: unknown; pin?: unknown }
      if (typeof parsed.url === 'string' && typeof parsed.pin === 'string') {
        const url = parsed.url.trim().replace(/\/+$/, '')
        const pin = parsed.pin.trim()
        if (url && pin) return { url, pin }
      }
    } catch {
      return null
    }
  }

  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol === 'sunday:' && parsed.hostname === 'pair') {
      const url = (parsed.searchParams.get('url') || '').trim().replace(/\/+$/, '')
      const pin = (parsed.searchParams.get('pin') || '').trim()
      if (url && pin) return { url, pin }
    }
  } catch {
    // not a valid URL
  }
  return null
}

// ---------------------------------------------------------------------------
// Minimal ISO/IEC 18004 QR Code Encoder (Byte Mode, ECC Level L, Versions 1-6)
// ---------------------------------------------------------------------------

// [version, size, totalDataCodewords, eccCodewordsPerBlock, numBlocks]
const VERSION_SPECS: ReadonlyArray<readonly [number, number, number, number, number]> = [
  [1, 21, 19, 7, 1],
  [2, 25, 34, 10, 1],
  [3, 29, 55, 15, 1],
  [4, 33, 80, 20, 1],
  [5, 37, 108, 26, 1],
  [6, 41, 136, 18, 2],
]

const ALIGNMENT_CENTERS: Record<number, number[]> = {
  1: [],
  2: [6, 18],
  3: [6, 22],
  4: [6, 26],
  5: [6, 30],
  6: [6, 34],
}

const GF_EXP = new Uint8Array(512)
const GF_LOG = new Uint8Array(256)
{
  let x = 1
  for (let i = 0; i < 255; i++) {
    GF_EXP[i] = x
    GF_LOG[x] = i
    x <<= 1
    if (x & 0x100) x ^= 0x11d
  }
  for (let i = 255; i < 512; i++) {
    GF_EXP[i] = GF_EXP[i - 255]
  }
}

function gfMul(a: number, b: number): number {
  if (a === 0 || b === 0) return 0
  return GF_EXP[GF_LOG[a] + GF_LOG[b]]
}

function rsGeneratorPoly(degree: number): Uint8Array {
  let poly = new Uint8Array([1])
  for (let i = 0; i < degree; i++) {
    const next = new Uint8Array(poly.length + 1)
    const root = GF_EXP[i]
    for (let j = 0; j < poly.length; j++) {
      next[j] ^= poly[j]
      next[j + 1] ^= gfMul(poly[j], root)
    }
    poly = next
  }
  return poly
}

function rsComputeEcc(data: Uint8Array, eccLen: number): Uint8Array {
  const gen = rsGeneratorPoly(eccLen)
  const buf = new Uint8Array(data.length + eccLen)
  buf.set(data, 0)
  for (let i = 0; i < data.length; i++) {
    const factor = buf[i]
    if (factor === 0) continue
    for (let j = 0; j < gen.length; j++) {
      buf[i + j] ^= gfMul(gen[j], factor)
    }
  }
  return buf.slice(data.length)
}

function computeFormatBits(mask: number): number {
  // ECC Level L = 01
  const data = (0b01 << 3) | (mask & 0b111)
  let rem = data << 10
  const poly = 0b10100110111
  for (let bit = 14; bit >= 10; bit--) {
    if ((rem >> bit) & 1) {
      rem ^= poly << (bit - 10)
    }
  }
  return ((data << 10) | rem) ^ 0b101010000010010
}

export function encodeQrMatrix(text: string): boolean[][] {
  const utf8 = new TextEncoder().encode(text)
  const spec = VERSION_SPECS.find((s) => utf8.length + 2 <= s[2]) ?? VERSION_SPECS[VERSION_SPECS.length - 1]
  const [version, size, totalDataCw, eccPerBlock, numBlocks] = spec
  const maxBytes = totalDataCw - 2
  const payload = utf8.slice(0, maxBytes)

  // Bit buffer: Mode (0100) + 8-bit length + bytes + terminator + padding
  const bits: number[] = []
  const pushBits = (val: number, count: number) => {
    for (let i = count - 1; i >= 0; i--) {
      bits.push((val >> i) & 1)
    }
  }
  pushBits(0b0100, 4)
  pushBits(payload.length, 8)
  for (const b of payload) pushBits(b, 8)
  const totalDataBits = totalDataCw * 8
  const termLen = Math.min(4, totalDataBits - bits.length)
  pushBits(0, termLen)
  while (bits.length % 8 !== 0) bits.push(0)

  const dataCw = new Uint8Array(totalDataCw)
  for (let i = 0; i < bits.length / 8; i++) {
    let byte = 0
    for (let b = 0; b < 8; b++) byte = (byte << 1) | bits[i * 8 + b]
    dataCw[i] = byte
  }
  let padToggle = 0
  for (let i = bits.length / 8; i < totalDataCw; i++) {
    dataCw[i] = padToggle % 2 === 0 ? 0xec : 0x11
    padToggle += 1
  }

  // Split blocks & interleave
  const blockLen = Math.floor(totalDataCw / numBlocks)
  const dataBlocks: Uint8Array[] = []
  const eccBlocks: Uint8Array[] = []
  for (let b = 0; b < numBlocks; b++) {
    const slice = dataCw.slice(b * blockLen, (b + 1) * blockLen)
    dataBlocks.push(slice)
    eccBlocks.push(rsComputeEcc(slice, eccPerBlock))
  }

  const stream: number[] = []
  for (let i = 0; i < blockLen; i++) {
    for (let b = 0; b < numBlocks; b++) stream.push(dataBlocks[b][i])
  }
  for (let i = 0; i < eccPerBlock; i++) {
    for (let b = 0; b < numBlocks; b++) stream.push(eccBlocks[b][i])
  }

  // Matrix setup
  const modules: boolean[][] = Array.from({ length: size }, () => Array(size).fill(false))
  const isFunc: boolean[][] = Array.from({ length: size }, () => Array(size).fill(false))

  const setFunc = (r: number, c: number, dark: boolean) => {
    if (r < 0 || r >= size || c < 0 || c >= size) return
    modules[r][c] = dark
    isFunc[r][c] = true
  }

  const drawFinder = (r0: number, c0: number) => {
    for (let dr = -1; dr <= 7; dr++) {
      for (let dc = -1; dc <= 7; dc++) {
        const r = r0 + dr
        const c = c0 + dc
        if (r < 0 || r >= size || c < 0 || c >= size) continue
        const inOuter = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6
        const onBorder = dr === 0 || dr === 6 || dc === 0 || dc === 6
        const inCore = dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4
        setFunc(r, c, inOuter && (onBorder || inCore))
      }
    }
  }

  drawFinder(0, 0)
  drawFinder(0, size - 7)
  drawFinder(size - 7, 0)

  // Timing patterns
  for (let i = 8; i < size - 8; i++) {
    setFunc(6, i, i % 2 === 0)
    setFunc(i, 6, i % 2 === 0)
  }

  // Alignment patterns
  const centers = ALIGNMENT_CENTERS[version] ?? []
  for (const r of centers) {
    for (const c of centers) {
      if (isFunc[r]?.[c]) continue
      for (let dr = -2; dr <= 2; dr++) {
        for (let dc = -2; dc <= 2; dc++) {
          const dark = Math.abs(dr) === 2 || Math.abs(dc) === 2 || (dr === 0 && dc === 0)
          setFunc(r + dr, c + dc, dark)
        }
      }
    }
  }

  // Dark module + reserve format info
  setFunc(size - 8, 8, true)
  for (let i = 0; i <= 8; i++) {
    if (i !== 6) {
      setFunc(8, i, false)
      setFunc(i, 8, false)
    }
  }
  for (let i = 0; i < 8; i++) {
    setFunc(8, size - 1 - i, false)
    if (i < 7) setFunc(size - 1 - i, 8, false)
  }

  // Place data bits in zig-zag
  const streamBits: number[] = []
  for (const byte of stream) {
    for (let b = 7; b >= 0; b--) streamBits.push((byte >> b) & 1)
  }

  let bitIdx = 0
  let upward = true
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5
    for (let step = 0; step < size; step++) {
      const r = upward ? size - 1 - step : step
      for (let offset = 0; offset < 2; offset++) {
        const c = right - offset
        if (!isFunc[r][c]) {
          const bit = bitIdx < streamBits.length ? streamBits[bitIdx++] : 0
          // Mask pattern 0: (r + c) % 2 === 0
          const maskBit = (r + c) % 2 === 0 ? 1 : 0
          modules[r][c] = (bit ^ maskBit) === 1
        }
      }
    }
    upward = !upward
  }

  // Write format bits for mask 0 (ISO/IEC 18004 Figure 25): MSB (bit 14) at (8,0) .. LSB (bit 0) at (0,8)
  const fmt = computeFormatBits(0)
  for (let i = 0; i <= 5; i++) setFunc(8, i, ((fmt >> (14 - i)) & 1) === 1)
  setFunc(8, 7, ((fmt >> 8) & 1) === 1)
  setFunc(8, 8, ((fmt >> 7) & 1) === 1)
  setFunc(7, 8, ((fmt >> 6) & 1) === 1)
  for (let i = 0; i <= 5; i++) setFunc(i, 8, ((fmt >> i) & 1) === 1)
  for (let i = 0; i < 8; i++) setFunc(8, size - 1 - i, ((fmt >> i) & 1) === 1)
  for (let i = 8; i < 15; i++) setFunc(size - 15 + i, 8, ((fmt >> i) & 1) === 1)
  setFunc(size - 8, 8, true)

  return modules
}

export const QrCodeSvg: React.FC<{ value: string; size?: number; label?: string }> = ({
  value,
  size = 160,
  label = 'Pairing QR Code',
}) => {
  const matrix = React.useMemo(() => encodeQrMatrix(value), [value])
  const count = matrix.length
  const quiet = 2
  const viewSize = count + quiet * 2

  const rects: React.ReactNode[] = []
  for (let r = 0; r < count; r++) {
    for (let c = 0; c < count; c++) {
      if (matrix[r][c]) {
        rects.push(
          React.createElement('rect', {
            key: `${r}-${c}`,
            x: c + quiet,
            y: r + quiet,
            width: 1,
            height: 1,
            fill: '#0f0f10',
          }),
        )
      }
    }
  }

  return React.createElement(
    'svg',
    {
      width: size,
      height: size,
      viewBox: `0 0 ${viewSize} ${viewSize}`,
      role: 'img',
      'aria-label': label,
      className: 'rounded-lg bg-white p-1.5',
    },
    React.createElement('rect', { x: 0, y: 0, width: viewSize, height: viewSize, fill: '#ffffff' }),
    ...rects,
  )
}
