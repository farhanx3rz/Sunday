import React from 'react'
import { CheckCircle2, Clock, FileText, X, XCircle } from 'lucide-react'
import { cn } from '../lib/utils'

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
      ? 'border-positive/40 bg-positive/10 text-positive'
      : card.status === 'waiting_approval'
        ? 'border-accent/40 bg-accent/10 text-accent'
        : card.status === 'failed'
          ? 'border-destructive/40 bg-destructive/10 text-destructive'
          : 'border-online/40 bg-online/10 text-online'

  return (
    <div
      data-testid={`paper-card-${card.id}`}
      className="relative rounded-xl bg-card text-foreground border border-border shadow-lg p-3.5"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          {card.status === 'completed' ? (
            <CheckCircle2 className="w-4 h-4 text-positive shrink-0" strokeWidth={1.5} />
          ) : card.status === 'failed' ? (
            <XCircle className="w-4 h-4 text-destructive shrink-0" strokeWidth={1.5} />
          ) : card.status === 'waiting_approval' ? (
            <Clock className="w-4 h-4 text-accent shrink-0" strokeWidth={1.5} />
          ) : (
            <Clock className="w-4 h-4 text-online shrink-0" strokeWidth={1.5} />
          )}
          <h4 className="text-[12.5px] font-medium truncate">{card.title}</h4>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <span className={cn('text-[10px] font-mono font-medium tracking-wider px-1.5 py-0.5 border rounded', stampColor)}>
            {stampText}
          </span>
          <button
            type="button"
            aria-label="Dismiss card"
            onClick={() => onDismiss(card.id)}
            className="p-0.5 rounded hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
          >
            <X className="w-3.5 h-3.5" strokeWidth={1.5} />
          </button>
        </div>
      </div>

      {card.summary && <p className="mt-1.5 text-[12px] text-muted-foreground leading-snug">{card.summary}</p>}

      {card.steps && card.steps.length > 0 && (
        <ul className="mt-2 flex flex-col gap-1 text-[11.5px] text-muted-foreground border-t border-border pt-1.5">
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
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-secondary hover:bg-[#2a2a2d] border border-border text-[11px] font-mono text-foreground transition-colors cursor-pointer"
            >
              <FileText className="w-3 h-3 text-muted-foreground" strokeWidth={1.5} />
              <span className="truncate max-w-[140px]">{fp.split(/[\\/]/).pop()}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
