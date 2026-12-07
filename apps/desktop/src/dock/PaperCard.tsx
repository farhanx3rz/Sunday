import React from 'react'
import { CheckCircle2, Clock, FileText, X } from 'lucide-react'

export interface PaperCardData {
  id: string
  title: string
  status: 'running' | 'completed' | 'failed' | 'waiting_approval'
  steps?: string[]
  files?: string[]
  summary?: string
}

interface PaperCardProps {
  card: PaperCardData
  onDismiss: (id: string) => void
  onOpenFile?: (path: string) => void
}

export const PaperCard: React.FC<PaperCardProps> = ({ card, onDismiss, onOpenFile }) => {
  const stampText =
    card.status === 'completed'
      ? 'DONE'
      : card.status === 'waiting_approval'
        ? 'NEEDS OK'
        : card.status === 'failed'
          ? 'FAILED'
          : 'WORKING'

  const stampColor =
    card.status === 'completed'
      ? 'border-emerald-700 text-emerald-800'
      : card.status === 'waiting_approval'
        ? 'border-amber-700 text-amber-800'
        : card.status === 'failed'
          ? 'border-rose-700 text-rose-800'
          : 'border-sky-700 text-sky-800'

  return (
    <div
      data-testid={`paper-card-${card.id}`}
      className="relative rounded-xl bg-[#FAF5EA] text-[#1C1E24] border-2 border-[#30333A] shadow-[0_8px_20px_rgba(0,0,0,0.28)] p-3.5"
    >
      {/* Masking tape strip */}
      <div className="absolute -top-2.5 left-1/2 -translate-x-1/2 w-16 h-4 bg-[#FFE27A]/80 border border-amber-900/20 rotate-[-1.5deg] rounded-sm" />

      <div className="flex items-start justify-between gap-2 pt-1">
        <div className="flex items-center gap-1.5 min-w-0">
          {card.status === 'completed' ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-700 shrink-0" />
          ) : (
            <Clock className="w-4 h-4 text-sky-700 shrink-0 animate-spin" />
          )}
          <h4 className="text-xs font-bold truncate">{card.title}</h4>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <span className={`text-[9px] font-extrabold tracking-wider px-1.5 py-0.5 border rounded rotate-[-3deg] ${stampColor}`}>
            {stampText}
          </span>
          <button
            type="button"
            aria-label="Dismiss card"
            onClick={() => onDismiss(card.id)}
            className="p-0.5 rounded hover:bg-black/10 text-slate-700"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {card.summary && <p className="mt-1.5 text-xs text-slate-700 leading-snug">{card.summary}</p>}

      {card.steps && card.steps.length > 0 && (
        <ul className="mt-2 space-y-1 text-[11px] text-slate-700 border-t border-slate-900/10 pt-1.5">
          {card.steps.slice(-3).map((st, idx) => (
            <li key={idx} className="truncate">
              • {st}
            </li>
          ))}
        </ul>
      )}

      {card.files && card.files.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {card.files.map((fp) => (
            <button
              key={fp}
              type="button"
              onClick={() => onOpenFile?.(fp)}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#30333A]/10 hover:bg-[#30333A]/20 text-[10px] font-semibold"
            >
              <FileText className="w-3 h-3" />
              <span className="truncate max-w-[140px]">{fp.split(/[\\/]/).pop()}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
