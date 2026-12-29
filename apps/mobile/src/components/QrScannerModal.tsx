import React, { useEffect, useRef, useState } from 'react'
import { Camera, QrCode, X } from 'lucide-react'
import { pushBackHandler } from '../lib/backStack'
import { requestCameraPermission } from '../lib/nativeBridge'
import { parsePairingPayload, type PairingPayload } from '../lib/qrCode'
import { Portal } from './ui/portal'

interface QrScannerModalProps {
  onClose: () => void
  onPaired: (payload: PairingPayload) => void
}

interface DetectedBarcode {
  rawValue?: string
}

interface BarcodeDetectorLike {
  detect(source: HTMLVideoElement): Promise<DetectedBarcode[]>
}

export const QrScannerModal: React.FC<QrScannerModalProps> = ({ onClose, onPaired }) => {
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const [manualInput, setManualInput] = useState('')
  const [cameraActive, setCameraActive] = useState(false)
  const [statusMsg, setStatusMsg] = useState<string>('Point camera at the Sunday Desktop Quick PIN QR code.')
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const removeBack = pushBackHandler(() => {
      onClose()
      return true
    })
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      removeBack()
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [onClose])

  useEffect(() => {
    let cancelled = false
    let timer: number | null = null

    const stopCamera = () => {
      if (timer !== null) {
        window.clearInterval(timer)
        timer = null
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop())
        streamRef.current = null
      }
    }

    const startScanner = async () => {
      const granted = await requestCameraPermission()
      if (!granted || cancelled) {
        setStatusMsg('Camera permission denied. Paste the pairing link below.')
        return
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        setStatusMsg('Camera preview unavailable. Paste the pairing link below.')
        return
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: 'environment' },
        })
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop())
          return
        }
        streamRef.current = stream
        setCameraActive(true)
        if (videoRef.current) {
          videoRef.current.srcObject = stream
          await videoRef.current.play().catch(() => undefined)
        }

        const BarcodeDetectorCtor = (
          window as unknown as {
            BarcodeDetector?: new (opts: { formats: string[] }) => BarcodeDetectorLike
          }
        ).BarcodeDetector

        if (BarcodeDetectorCtor) {
          const detector = new BarcodeDetectorCtor({ formats: ['qr_code'] })
          timer = window.setInterval(() => {
            if (cancelled || !videoRef.current || videoRef.current.readyState < 2) return
            void detector
              .detect(videoRef.current)
              .then((codes) => {
                for (const code of codes) {
                  if (!code.rawValue) continue
                  const parsed = parsePairingPayload(code.rawValue)
                  if (parsed) {
                    stopCamera()
                    onPaired(parsed)
                    break
                  }
                }
              })
              .catch(() => undefined)
          }, 350)
        } else {
          setStatusMsg('Automatic QR detection unavailable in this WebView. Paste the pairing link below.')
        }
      } catch {
        setStatusMsg('Unable to start camera. Paste the pairing link below.')
      }
    }

    void startScanner()
    return () => {
      cancelled = true
      stopCamera()
    }
  }, [onPaired])

  const handleManualPair = (e: React.FormEvent) => {
    e.preventDefault()
    const parsed = parsePairingPayload(manualInput)
    if (!parsed) {
      setError('Invalid pairing link. Expected sunday://pair?url=...&pin=... or JSON {"url","pin"}.')
      return
    }
    onPaired(parsed)
  }

  return (
    <Portal>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Scan QR Pairing Code"
        className="fixed inset-0 z-[80] bg-background/95 backdrop-blur-sm flex items-center justify-center p-4 pt-safe pb-safe"
      >
      <div className="w-full max-w-sm rounded-2xl border border-border bg-card p-5 space-y-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <QrCode size={18} className="text-[#87ceff]" />
            <h2 className="text-base font-medium text-foreground">Pair via QR Code</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close QR scanner"
            className="size-11 rounded-xl border border-border bg-background flex items-center justify-center text-muted-foreground hover:text-foreground sunday-press"
          >
            <X size={16} />
          </button>
        </div>

        <div className="relative aspect-square w-full overflow-hidden rounded-xl border border-border bg-black flex items-center justify-center">
          <video
            ref={videoRef}
            playsInline
            muted
            className={`w-full h-full object-cover ${cameraActive ? 'opacity-100' : 'opacity-0'}`}
          />
          {!cameraActive && (
            <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-muted-foreground px-4 text-center">
              <Camera size={28} strokeWidth={1.5} />
              <span className="text-xs">{statusMsg}</span>
            </div>
          )}
        </div>

        <p className="font-mono text-[11px] text-muted-foreground text-center">{statusMsg}</p>

        <form onSubmit={handleManualPair} className="space-y-2 pt-2 border-t border-border">
          <label className="block font-mono text-[10.5px] text-muted-foreground">
            Or paste Pairing Link / QR Payload
          </label>
          <div className="flex gap-2">
            <input
              type="text"
              value={manualInput}
              onChange={(e) => {
                setError(null)
                setManualInput(e.target.value)
              }}
              placeholder="sunday://pair?url=http://192.168.1.50:8000&pin=12345678"
              className="flex-1 min-w-0 min-h-[44px] rounded-xl border border-border bg-background px-3 text-[16px] text-foreground placeholder:text-muted-foreground focus:outline-none"
              autoCapitalize="none"
              autoCorrect="off"
            />
            <button
              type="submit"
              className="min-h-[44px] px-3.5 rounded-xl bg-foreground text-background text-xs font-medium shrink-0 sunday-press"
            >
              Pair Now
            </button>
          </div>
          {error && <div className="text-[11px] text-[#f5b8ba]">{error}</div>}
        </form>
      </div>
      </div>
    </Portal>
  )
}
