import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { Textarea } from '../../components/Textarea'
import { RequestIdentity } from '../../lib/requestIdentity'
import { Button } from '../../components/Button'
import { apiRequest, HTTP_METHODS } from '../../lib/apiClient'
import { decodeCollection, decodeRequirement, decodeVerification } from '../../lib/decode'
import { toUserMessage } from '../../lib/errors'
import { queryKeys } from '../../lib/queryKeys'
import { VERIFICATION_STATUS_META } from './verificationStatus'
import { publishRequirement } from '../requirements/requirementCache'
import type { Requirement, Verification } from '../../types/api'

import { decodeProposal, type Proposal } from './fixProposalApi'

const statusLabels: Record<Proposal['status'], string> = {
  GENERATING: 'Готовим предложение',
  READY: 'Готово к проверке',
  GENERATION_FAILED: 'Не удалось подготовить',
  VALIDATING: 'Проверяем кандидата',
  VALIDATED: 'Проверка завершена',
  ACCEPTED: 'Принято',
  REJECTED: 'Отклонено',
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
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null)
  const revisionRequests = useRef(new RequestIdentity())
  const path = `/projects/${projectId}/fix-proposals`
  const list = useQuery({
    queryKey: ['fix-proposals', projectId, verification.id],
    queryFn: () =>
      apiRequest(
        `${path}?source_verification_id=${verification.id}`,
        decodeCollection(decodeProposal),
      ),
    refetchInterval: (query) => {
      if (query.state.error) return false
      if (!query.state.data?.length) return query.state.dataUpdateCount < 30 ? 2000 : false
      return query.state.data.some(
        (item) => item.status === 'GENERATING' || item.status === 'VALIDATING',
      )
        ? 2000
        : false
    },
    retry: false,
  })
  const proposal =
    list.data?.find((item) => item.id === selectedId) ??
    list.data?.find((item) => item.source_verification_id === verification.id) ??
    null
  const validation = useQuery({
    queryKey: ['proposal-validation', projectId, proposal?.validation_verification_id],
    queryFn: () =>
      apiRequest(
        `/projects/${projectId}/verifications/${proposal?.validation_verification_id}`,
        decodeVerification,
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
  const revise = useMutation({
    mutationFn: (payload: { id: string; candidate_text: string; base_candidate_sha256: string }) =>
      apiRequest(`${path}/${payload.id}/revisions`, decodeProposal, {
        method: HTTP_METHODS.post,
        body: {
          candidate_text: payload.candidate_text,
          base_candidate_sha256: payload.base_candidate_sha256,
        },
        idempotencyKey: revisionRequests.current.key(payload),
      }),
    onSuccess: (item, payload) => {
      revisionRequests.current.complete(payload)
      client.setQueryData<Proposal[]>(
        ['fix-proposals', projectId, verification.id],
        (items = []) => [item, ...items.filter((entry) => entry.id !== item.id)],
      )
      setSelectedId(item.id)
      setEditing(null)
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
    onSuccess: async (requirement) => {
      await publishRequirement(client, projectId, requirement)
      void client.invalidateQueries({ queryKey: queryKeys.verifications(projectId) })
      refresh()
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
    editing === null &&
    proposal?.can_accept === true &&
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
      {!proposal && !list.isError && (
        <p role="status" className="mt-4 text-sm text-muted">
          Агент подготовит точечную правку, если её можно предложить без дополнительного
          бизнес-решения.
        </p>
      )}
      {proposal && (
        <div className="mt-5 flex flex-col gap-4">
          {(list.data?.length ?? 0) > 1 && (
            <label className="text-xs text-muted">
              Версия предложения
              <select
                aria-label="Версия предложения"
                className="ms-3 rounded-field border border-line bg-surface p-2"
                value={proposal.id}
                disabled={editing !== null}
                onChange={(event) => setSelectedId(event.target.value)}
              >
                {list.data?.map((item, index) => (
                  <option key={item.id} value={item.id}>
                    {item.parent_proposal_id ? 'Ручная правка' : 'Предложение агента'} ·{' '}
                    {list.data.length - index}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="rounded-full border border-bone/30 px-2.5 py-1 font-mono text-xs text-bone">
              {statusLabels[proposal.status]}
            </span>
            <span className="text-xs text-subtle">Отдельный эксперимент</span>
          </div>
          {proposal.is_stale && proposal.status !== 'ACCEPTED' && (
            <p
              role="status"
              className="rounded-field border border-warning/30 p-3 text-sm text-muted"
            >
              Постановка уже изменилась. Для новой правки запустите анализ текущей версии.
            </p>
          )}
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
              <strong className="text-fg">
                {VERIFICATION_STATUS_META[validation.data.status].headline}
              </strong>
              .{' '}
              {proposal.intent_review?.explanation ?? 'Сохранение смысла свойства не подтверждено.'}
              {proposal.status === 'VALIDATED' && !proposal.can_accept && (
                <p className="mt-2 text-warning">
                  Принятие недоступно: успешность проверки и сохранение смысла должны быть
                  подтверждены одновременно.
                </p>
              )}
            </div>
          )}
          {canEdit &&
            !proposal.is_stale &&
            ['READY', 'VALIDATED'].includes(proposal.status) &&
            proposal.candidate_text !== null &&
            (editing?.id === proposal.id ? (
              <div className="space-y-3 rounded-field border border-line p-3">
                <label className="text-sm font-medium" htmlFor="candidate-editor">
                  Текст кандидата
                </label>
                <Textarea
                  id="candidate-editor"
                  rows={10}
                  value={editing.text}
                  disabled={revise.isPending}
                  onChange={(event) => setEditing({ id: proposal.id, text: event.target.value })}
                />
                <p className="text-xs text-muted">
                  Правка сохранится отдельным кандидатом. Перед принятием потребуется новая
                  проверка.
                </p>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    loading={revise.isPending}
                    disabled={
                      !editing.text.trim() ||
                      editing.text === proposal.candidate_text ||
                      !proposal.candidate_sha256
                    }
                    onClick={() => {
                      setError(null)
                      revise.mutate({
                        id: proposal.id,
                        candidate_text: editing.text,
                        base_candidate_sha256: proposal.candidate_sha256!,
                      })
                    }}
                  >
                    Сохранить кандидата
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={revise.isPending}
                    onClick={() => setEditing(null)}
                  >
                    Отмена
                  </Button>
                </div>
              </div>
            ) : (
              <Button
                className="self-start"
                size="sm"
                variant="secondary"
                onClick={() => setEditing({ id: proposal.id, text: proposal.candidate_text! })}
              >
                Редактировать предложение
              </Button>
            ))}
          <div className="flex flex-wrap gap-2">
            {canEdit &&
              !proposal.is_stale &&
              proposal.status === 'GENERATION_FAILED' &&
              !proposal.question && (
                <Button
                  size="sm"
                  variant="secondary"
                  loading={create.isPending}
                  onClick={() => {
                    setError(null)
                    create.mutate()
                  }}
                >
                  Повторить предложение
                </Button>
              )}
            {canEdit && editing === null && !proposal.is_stale && proposal.status === 'READY' && (
              <Button
                size="sm"
                onClick={() => validate.mutate(proposal.id)}
                loading={validate.isPending}
              >
                Проверить кандидата
              </Button>
            )}
            {canEdit &&
              editing === null &&
              !proposal.is_stale &&
              proposal.status === 'VALIDATED' && (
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
            {canEdit &&
              editing === null &&
              ['GENERATING', 'READY', 'GENERATION_FAILED', 'VALIDATED'].includes(
                proposal.status,
              ) && (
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
