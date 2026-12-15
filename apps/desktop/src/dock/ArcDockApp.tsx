import React, { useCallback, useEffect, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { isTauriEnvironment } from '../credentialService'
import { foleyAudio } from '../canvas/foleyAudio'
import { PaperCard, PaperCardData } from './PaperCard'

export const ArcDockApp: React.FC = () => {
  const [cards, setCards] = useState<PaperCardData[]>([])

  const syncVisibility = useCallback((nextCards: PaperCardData[]) => {
    if (!isTauriEnvironment()) return
    if (nextCards.length === 0) {
      void invoke('hide_dock_window').catch(() => {})
    } else {
      void invoke('show_dock_window').catch(() => {})
    }
  }, [])

  useEffect(() => {
    if (!isTauriEnvironment()) return
    const unlisteners: Array<() => void> = []

    void listen<{ task_id?: string; user_request?: string }>('sunday:task-handoff', (ev) => {
      const tid = ev.payload?.task_id
      if (!tid) return
      foleyAudio.play('card_pop')
      setCards((prev) => {
        if (prev.some((c) => c.id === tid)) return prev
        const next: PaperCardData[] = [
          {
            id: tid,
            title: ev.payload?.user_request || 'Background Job',
            status: 'running' as const,
            steps: ['Queued in Sunday Cognitive Core…'],
          },
          ...prev,
        ].slice(0, 6)
        syncVisibility(next)
        return next
      })
    }).then((fn) => unlisteners.push(fn))

    void listen<{ task_id?: string; status?: string; summary?: string }>('sunday:task-update', (ev) => {
      const tid = ev.payload?.task_id
      if (!tid) return
      setCards((prev) => {
        const next = prev.map((c) =>
          c.id === tid
            ? {
                ...c,
                status: (ev.payload?.status as PaperCardData['status']) || c.status,
                summary: ev.payload?.summary ?? c.summary,
              }
            : c,
        )
        if (ev.payload?.status === 'completed') foleyAudio.play('task_done')
        return next
      })
    }).then((fn) => unlisteners.push(fn))

    return () => {
      unlisteners.forEach((fn) => fn())
    }
  }, [syncVisibility])

  const handleDismiss = useCallback(
    (id: string) => {
      foleyAudio.play('paper_rustle')
      setCards((prev) => {
        const next = prev.filter((c) => c.id !== id)
        syncVisibility(next)
        return next
      })
    },
    [syncVisibility],
  )

  const handleOpenFile = useCallback((path: string) => {
    if (isTauriEnvironment()) {
      void invoke('open_path', { path }).catch(() => {})
    }
    window.dispatchEvent(new CustomEvent('sunday:open-file', { detail: { path } }))
  }, [])

  return (
    <div data-testid="arc-dock-container" className="w-full h-full p-2 flex flex-col gap-3 overflow-y-auto bg-transparent">
      {cards.map((card) => (
        <PaperCard key={card.id} card={card} onDismiss={handleDismiss} onOpenFile={handleOpenFile} />
      ))}
    </div>
  )
}
