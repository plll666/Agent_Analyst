import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { Button } from '../../components/Button'
import { apiRequest, HTTP_METHODS } from '../../lib/apiClient'
import { decodeCollection, decodeRequirement, decodeVerification } from '../../lib/decode'
import { toUserMessage } from '../../lib/errors'
import { queryKeys } from '../../lib/queryKeys'
import type { Requirement, Verification } from '../../types/api'

interface Proposal {
  id: string
  source_verification_id: string
  source_requirement_id: string
  status:
    | 'GENERATING'
    | 'READY'
    | 'GENERATION_FAILED'
    | 'VALIDATING'
    | 'VALIDATED'
    | 'ACCEPTED'
    | 'REJECTED'
  edits: { original_text: string; replacement_text: string }[]
  explanation: string | null
  behavioral_change: string | null
  assumptions: string[]
  question: string | null
  validation_verification_id: string | null
  intent_review?: { status: 'PRESERVED' | 'CHANGED' | 'UNKNOWN'; explanation: string } | null
}

const statusLabels: Record<Proposal['status'], string> = {
  GENERATING: 'Готовим предложение',
  READY: 'Готово к проверке',
  GENERATION_FAILED: 'Не удалось подготовить',
  VALIDATING: 'Проверяем кандидата',
  VALIDATED: 'Проверка завершена',
  ACCEPTED: 'Принято',
  REJECTED: 'Отклонено',
}

const decodeProposal = (value: unknown): Proposal => {
  if (
    !value ||
    typeof value !== 'object' ||
    !('id' in value) ||
    !('status' in value) ||
    !('edits' in value)
  )
    throw new Error('Некорректное предложение')
  return value as Proposal
}

export function FixProposalPanel({
  projectId,
  verification,
  currentRequirement,
  canEdit,
}: {
  projectId: string
  verification: Verification
  currentRequirement: Requirement | null
  canEdit: boolean
}) {
  const client = useQueryClient()
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const path = `/projects/${projectId}/fix-proposals`
  const list = useQuery({
    queryKey: ['fix-proposals', projectId],
    queryFn: () => apiRequest(path, decodeCollection(decodeProposal)),
    refetchInterval: (query) =>
      (query.state.data ?? []).some(
        (item) => item.status === 'GENERATING' || item.status === 'VALIDATING',
      )
        ? 2000
        : false,
    retry: false,
  })
  const proposal =
    list.data?.find((item) => item.id === selectedId) ??
    list.data?.find((item) => item.source_verification_id === verification.id) ??
    null
  const validation = useQuery({
    queryKey: ['proposal-validation', projectId, proposal?.validation_verification_id],
    queryFn: () =>
      apiRequest(`/projects/${projectId}/verifications`, decodeCollection(decodeVerification)).then(
        (items) => items.find((item) => item.id === proposal?.validation_verification_id) ?? null,
      ),
    enabled: proposal?.validation_verification_id != null,
    refetchInterval: proposal?.status === 'VALIDATING' ? 2000 : false,
    retry: false,
  })
  const refresh = () => void client.invalidateQueries({ queryKey: ['fix-proposals', projectId] })
  const create = useMutation({
    mutationFn: () =>
      apiRequest(
        `/projects/${projectId}/verifications/${verification.id}/fix-proposals`,
        decodeProposal,
        {
          method: HTTP_METHODS.post,
          body: { property_result_id: null },
          idempotencyKey: crypto.randomUUID(),
        },
      ),
    onSuccess: (item) => {
      setSelectedId(item.id)
      refresh()
    },
    onError: (failure) => setError(toUserMessage(failure)),
  })
  const validate = useMutation({
    mutationFn: (id: string) =>
      apiRequest(`${path}/${id}/validate`, decodeVerification, {
        method: HTTP_METHODS.post,
        body: { reasoning: null },
        idempotencyKey: crypto.randomUUID(),
      }),
    onSuccess: () => {
      refresh()
      void client.invalidateQueries({ queryKey: queryKeys.verifications(projectId) })
    },
    onError: (failure) => setError(toUserMessage(failure)),
  })
  const accept = useMutation({
    mutationFn: (id: string) =>
      apiRequest(`${path}/${id}/accept`, decodeRequirement, {
        method: HTTP_METHODS.post,
        body: { base_requirement_id: currentRequirement?.id },
        idempotencyKey: crypto.randomUUID(),
      }),
    onSuccess: () => {
      refresh()
      void client.invalidateQueries({ queryKey: queryKeys.requirements(projectId) })
    },
    onError: (failure) => setError(toUserMessage(failure)),
  })
  const reject = useMutation({
    mutationFn: (id: string) =>
      apiRequest(`${path}/${id}/reject`, decodeProposal, {
        method: HTTP_METHODS.post,
        body: {},
        idempotencyKey: crypto.randomUUID(),
      }),
    onSuccess: refresh,
    onError: (failure) => setError(toUserMessage(failure)),
  })
  const canAccept =
    proposal?.status === 'VALIDATED' &&
    validation.data?.status === 'PROPERTY_HOLDS' &&
    proposal.intent_review?.status === 'PRESERVED' &&
    currentRequirement?.id === proposal.source_requirement_id

  return (
    <section className="rounded-card border border-bone/25 bg-bone-soft/10 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="eyebrow">Проверяемое исправление</h3>
          <p className="mt-1 text-xs text-muted">
            Кандидат проверяется отдельно и не меняет текущий текст до вашего решения.
          </p>
        </div>
        {canEdit && !proposal && (
          <Button
            size="sm"
            onClick={() => {
              setError(null)
              create.mutate()
            }}
            loading={create.isPending}
          >
            Предложить исправление
          </Button>
        )}
      </div>
      {list.isError && <p className="mt-4 text-xs text-danger">{toUserMessage(list.error)}</p>}
      {proposal && (
        <div className="mt-5 flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="rounded-full border border-bone/30 px-2.5 py-1 font-mono text-xs text-bone">
              {statusLabels[proposal.status]}
            </span>
            <span className="text-xs text-subtle">Отдельный эксперимент</span>
          </div>
          {proposal.explanation && (
            <p className="text-sm leading-relaxed text-fg">{proposal.explanation}</p>
          )}
          {proposal.question && (
            <p className="rounded-field border border-warning/30 px-3 py-2 text-sm text-muted">
              {proposal.question}
            </p>
          )}
          {proposal.edits.map((edit, index) => (
            <div
              key={index}
              className="grid overflow-hidden rounded-field border border-line text-sm @lg:grid-cols-2"
            >
              <div className="bg-surface-danger/50 p-3">
                <p className="eyebrow">Исходный текст</p>
                <p className="mt-2 whitespace-pre-wrap text-muted">
                  {edit.original_text || 'Добавление нового правила'}
                </p>
              </div>
              <div className="bg-success/5 p-3">
                <p className="eyebrow">Предложение</p>
                <p className="mt-2 whitespace-pre-wrap text-fg">{edit.replacement_text}</p>
              </div>
            </div>
          ))}
          {proposal.behavioral_change && (
            <p className="text-xs text-muted">
              <strong className="text-fg">Изменение поведения:</strong> {proposal.behavioral_change}
            </p>
          )}
          {proposal.assumptions.length > 0 && (
            <p className="text-xs text-muted">
              <strong className="text-fg">Предположения:</strong> {proposal.assumptions.join('; ')}
            </p>
          )}
          {validation.data && (
            <div className="rounded-field border border-line p-3 text-xs text-muted">
              Результат проверки кандидата:{' '}
              <strong className="text-fg">{validation.data.status}</strong>.{' '}
              {proposal.intent_review?.explanation ?? 'Сохранение смысла свойства не подтверждено.'}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            {canEdit && proposal.status === 'READY' && (
              <Button
                size="sm"
                onClick={() => validate.mutate(proposal.id)}
                loading={validate.isPending}
              >
                Проверить кандидата
              </Button>
            )}
            {canEdit && proposal.status === 'VALIDATED' && (
              <Button
                size="sm"
                onClick={() => validate.mutate(proposal.id)}
                loading={validate.isPending}
                variant="secondary"
              >
                Проверить снова
              </Button>
            )}
            {canEdit && canAccept && (
              <Button
                size="sm"
                onClick={() => accept.mutate(proposal.id)}
                loading={accept.isPending}
              >
                Принять новую версию
              </Button>
            )}
            {canEdit && (proposal.status === 'READY' || proposal.status === 'VALIDATED') && (
              <Button
                size="sm"
                variant="subtle"
                onClick={() => reject.mutate(proposal.id)}
                loading={reject.isPending}
              >
                Отклонить
              </Button>
            )}
          </div>
          <p className="text-xs leading-relaxed text-subtle">
            Исчезновение контрпримера подтверждает только эту проверку модели. Итоговое решение о
            требовании остаётся за вами.
          </p>
        </div>
      )}
      {error && (
        <p role="alert" className="mt-4 text-xs text-danger">
          {error}
        </p>
      )}
    </section>
  )
}
