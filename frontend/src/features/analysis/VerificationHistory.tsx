import { useRef } from 'react'
import { useGSAP } from '@gsap/react'
import gsap from 'gsap'

import { Button } from '../../components/Button'
import { cn } from '../../lib/cn'
import { formatDateTime, pluralizeRuns } from '../../lib/format'
import { ANIMATION, MOTION_MEDIA } from '../../lib/motion'
import type { Verification } from '../../types/api'
import { VerificationStatusBadge } from './VerificationStatusBadge'

export interface VerificationHistoryProps {
  hasMore?: boolean | undefined
  loadingMore?: boolean | undefined
  onLoadMore?: (() => void) | undefined
  verifications: Verification[]
  selectedId: string | null
  onSelect: (verification: Verification) => void
}

export function VerificationHistory({
  verifications,
  selectedId,
  onSelect,
  hasMore,
  loadingMore,
  onLoadMore,
}: VerificationHistoryProps) {
  const rootRef = useRef<HTMLUListElement>(null)
  useGSAP(
    () => {
      const root = rootRef.current

      if (root === null) {
        return
      }

      const media = gsap.matchMedia()

      media.add(MOTION_MEDIA, () => {
        const targets = Array.from(root.querySelectorAll('[data-run-item]'))

        if (targets.length === 0) {
          return
        }

        gsap.from(targets, {
          x: 12,
          opacity: 0,
          duration: ANIMATION.fast,
          ease: 'power3.out',
          stagger: ANIMATION.stagger,
        })
      })
    },
    { scope: rootRef, dependencies: [verifications.length] },
  )

  return (
    <section className="flex h-full w-full flex-col rounded-card border border-line bg-surface/70 shadow-card">
      <header className="flex items-center justify-between gap-2 border-b border-line px-4 py-3">
        <h2 className="text-sm font-semibold tracking-tight">Прогоны</h2>
        <span className="text-micro text-subtle">{pluralizeRuns(verifications.length)}</span>
      </header>

      <ul
        ref={rootRef}
        className="flex max-h-[26rem] min-h-0 flex-1 flex-col gap-1 overflow-y-auto p-2"
      >
        {verifications.map((verification, index) => {
          const isSelected = verification.id === selectedId

          return (
            <li key={verification.id}>
              <button
                type="button"
                data-run-item
                onClick={() => onSelect(verification)}
                aria-current={isSelected}
                className={cn(
                  'flex w-full flex-col gap-1.5 rounded-field border px-3 py-2.5 text-start transition-colors duration-200',
                  isSelected
                    ? 'border-bone/45 bg-bone-soft/40'
                    : 'border-transparent hover:border-line hover:bg-raised/70',
                )}
              >
                {verification.fix_proposal_id && <span className="eyebrow">Проверка правки</span>}
                <span className="flex items-center justify-between gap-2">
                  <VerificationStatusBadge
                    status={verification.status}
                    rootCause={verification.root_cause}
                  />
                  {verification.property_id !== null ? (
                    <span className="font-mono text-micro text-subtle">
                      {verification.property_id}
                    </span>
                  ) : null}
                </span>
                <span className="flex items-center justify-between gap-2 text-xs text-subtle">
                  <span>{formatDateTime(verification.created_at)}</span>
                  <span className="text-micro">итерация {verifications.length - index}</span>
                </span>
                {verification.created_by ? (
                  <span className="text-xs text-subtle">
                    {verification.created_by.display_name ?? verification.created_by.id.slice(0, 8)}
                  </span>
                ) : null}
              </button>
            </li>
          )
        })}
      </ul>
      {hasMore && (
        <Button
          className="m-3"
          variant="secondary"
          size="sm"
          loading={loadingMore ?? false}
          onClick={onLoadMore}
        >
          Ещё прогоны
        </Button>
      )}
    </section>
  )
}
