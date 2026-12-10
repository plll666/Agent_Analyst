import { useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useGSAP } from '@gsap/react'
import gsap from 'gsap'

import { useDocumentTitle } from '../lib/useDocumentTitle'
import { Icon } from '../components/Icon'
import { Button } from '../components/Button'
import { EmptyState } from '../components/EmptyState'
import { Skeleton } from '../components/Skeleton'
import { ReasoningToggle } from '../features/analysis/ReasoningToggle'
import { VerificationDetails } from '../features/analysis/VerificationDetails'
import { AnalysisProgress } from '../features/analysis/AnalysisProgress'
import { VerificationHistory } from '../features/analysis/VerificationHistory'
import { VerificationOutcome } from '../features/analysis/VerificationOutcome'
import {
  useAnswerAnalysis,
  useCancelAnalysis,
  useLlmCapabilities,
  useModelVersions,
  useStartAnalysis,
  useVerifications,
} from '../features/analysis/useAnalysis'
import { useAnalysisEvents } from '../features/analysis/useAnalysisEvents'
import { ProjectHeader } from '../features/projects/ProjectHeader'
import { useProject } from '../features/projects/useProjects'
import { useRequirements } from '../features/requirements/useRequirements'
import { cn } from '../lib/cn'
import { toUserMessage } from '../lib/errors'
import { pluralizeVerifications } from '../lib/format'
import { ANIMATION, MOTION_MEDIA } from '../lib/motion'

const REDUCED_MOTION_MEDIA = '(prefers-reduced-motion: reduce)'

const DETAILS_BOTTOM_GAP_PX = 12
const STICKY_HEADER_EXTRA_PX = 16

const resolveDetailsAnchor = (block: HTMLElement): Element | null =>
  block.querySelector('[data-details-first-card]') ?? block.firstElementChild

const resolveRevealTarget = (anchor: Element): number => {
  const rect = anchor.getBoundingClientRect()
  const headerHeight = document.querySelector('header')?.offsetHeight ?? 0
  const offsetTop = headerHeight + STICKY_HEADER_EXTRA_PX
  const fitsInViewport = rect.height <= window.innerHeight - offsetTop
  const absolute = fitsInViewport
    ? window.scrollY + rect.bottom + DETAILS_BOTTOM_GAP_PX - window.innerHeight
    : window.scrollY + rect.top - offsetTop
  const maxScroll = document.documentElement.scrollHeight - window.innerHeight

  return Math.min(Math.max(absolute, 0), Math.max(maxScroll, 0))
}

export function AnalysisPage() {
  const { projectId = '' } = useParams()
  const projectQuery = useProject(projectId)
  const modelsQuery = useModelVersions(projectId)
  const requirementsQuery = useRequirements(projectId)
  const verificationsQuery = useVerifications(projectId)
  const startMutation = useStartAnalysis(projectId)
  const answerMutation = useAnswerAnalysis(projectId)
  const cancelMutation = useCancelAnalysis(projectId)
  const capabilitiesQuery = useLlmCapabilities()

  const rootRef = useRef<HTMLDivElement>(null)
  const heroRef = useRef<HTMLDivElement>(null)
  const detailsRef = useRef<HTMLDivElement>(null)

  const [selectedModelId, setSelectedModelId] = useState<string | null>(null)
  const [selectedVerificationId, setSelectedVerificationId] = useState<string | null>(null)
  const [isDetailsOpen, setIsDetailsOpen] = useState(false)
  const [isDetailsMounted, setIsDetailsMounted] = useState(false)
  const [reasoning, setReasoning] = useState<boolean | null>(null)
  const [reusedVerificationId, setReusedVerificationId] = useState<string | null>(null)

  const project = projectQuery.data ?? null

  useDocumentTitle(project === null ? 'Анализ' : `${project.name} · Анализ`)
  const models = modelsQuery.data ?? []
  const verifications = verificationsQuery.data ?? []

  const currentModel = models.at(0) ?? null
  const requirements = requirementsQuery.data ?? []
  const currentRequirement = requirements.find((requirement) => requirement.is_current) ?? null
  const canAnalyze = currentRequirement !== null && project?.permissions?.run_analysis !== false
  const isStarting = startMutation.isPending
  const reasoningCapability = capabilitiesQuery.data?.reasoning
  const reasoningChoice =
    capabilitiesQuery.isSuccess &&
    reasoningCapability?.available !== false &&
    !reasoningCapability?.always_on &&
    reasoningCapability?.state !== 'UNCONFIGURED'
  const selectedVerification =
    verifications.find((verification) => verification.id === selectedVerificationId) ??
    verifications.at(0) ??
    null
  const selectedRequirement = selectedVerification?.requirement_id
    ? (requirements.find((requirement) => requirement.id === selectedVerification.requirement_id) ??
      null)
    : currentRequirement
  const verificationModel =
    models.find((model) => model.id === selectedVerification?.model_version_id) ?? null
  const viewedModel =
    selectedModelId === null
      ? verificationModel
      : (models.find((model) => model.id === selectedModelId) ?? null)
  const analysisEvents = useAnalysisEvents(projectId, selectedVerification)

  const isLoading =
    projectQuery.isPending ||
    modelsQuery.isPending ||
    requirementsQuery.isPending ||
    verificationsQuery.isPending
  const failure =
    projectQuery.error ?? modelsQuery.error ?? requirementsQuery.error ?? verificationsQuery.error
  const isFailing =
    projectQuery.isError ||
    modelsQuery.isError ||
    requirementsQuery.isError ||
    verificationsQuery.isError

  useGSAP(
    () => {
      const root = rootRef.current

      if (root === null) {
        return
      }

      const media = gsap.matchMedia()

      media.add(MOTION_MEDIA, () => {
        gsap.from(Array.from(root.querySelectorAll<HTMLElement>('[data-panel]')), {
          y: 18,
          opacity: 0,
          duration: ANIMATION.base,
          ease: 'power3.out',
          stagger: ANIMATION.stagger,
        })
      })
    },
    { scope: rootRef, dependencies: [isLoading] },
  )

  useGSAP(
    () => {
      const element = detailsRef.current

      if (element === null) {
        return
      }

      const anchor = resolveDetailsAnchor(element)
      const targetScroll = anchor === null ? null : resolveRevealTarget(anchor)

      const revealDetails = (behavior: ScrollBehavior): void => {
        if (targetScroll !== null) {
          window.scrollTo({ top: targetScroll, behavior })
        }
      }

      const media = gsap.matchMedia()

      media.add(MOTION_MEDIA, () => {
        if (isDetailsOpen) {
          const columnWidth = heroRef.current?.getBoundingClientRect().width ?? element.offsetWidth
          const fullWidth = element.parentElement?.clientWidth ?? columnWidth

          gsap
            .timeline()
            .fromTo(
              element,
              { width: columnWidth, height: 0, opacity: 0, y: 12 },
              { width: fullWidth, opacity: 1, y: 0, duration: ANIMATION.slow, ease: 'power3.out' },
              0,
            )
            .fromTo(
              element,
              { height: 0 },
              { height: 'auto', duration: ANIMATION.base, ease: 'power3.out' },
              0,
            )
            .eventCallback('onComplete', () => {
              gsap.set(element, { clearProps: 'width,height' })
              revealDetails('smooth')
            })
          return
        }

        gsap.to(element, {
          height: 0,
          opacity: 0,
          duration: ANIMATION.fast,
          ease: 'power2.inOut',
          onComplete: () => {
            setIsDetailsMounted(false)
          },
        })
      })

      media.add(REDUCED_MOTION_MEDIA, () => {
        if (isDetailsOpen) {
          revealDetails('auto')
          return
        }

        setIsDetailsMounted(false)
      })

      return () => {
        gsap.set(element, { clearProps: 'all' })
      }
    },
    { dependencies: [isDetailsOpen], scope: rootRef },
  )

  const handleToggleDetails = () => {
    if (isDetailsOpen) {
      setIsDetailsOpen(false)
      return
    }

    setIsDetailsMounted(true)
    setIsDetailsOpen(true)
  }

  const handleStartAnalysis = () => {
    if (currentRequirement === null) {
      return
    }

    startMutation.mutate(
      { requirementId: currentRequirement.id, reasoning: reasoningChoice ? reasoning : null },
      {
        onSuccess: ({ verification, mode }) => {
          setSelectedVerificationId(verification.id)
          setReusedVerificationId(mode === 'REUSED' ? verification.id : null)
        },
      },
    )
  }

  const handleRecompute = () => {
    if (currentRequirement === null) return
    startMutation.mutate(
      {
        requirementId: currentRequirement.id,
        reasoning: reasoningChoice ? reasoning : null,
        forceRecompute: true,
      },
      {
        onSuccess: ({ verification }) => {
          setSelectedVerificationId(verification.id)
          setReusedVerificationId(null)
        },
      },
    )
  }

  const handleAnswer = async (verificationId: string, answer: string) => {
    const next = await answerMutation.mutateAsync({
      verificationId,
      answer,
      baseRequirementId: currentRequirement?.id ?? null,
    })
    setSelectedVerificationId(next.id)
  }

  if (isLoading) {
    return (
      <div ref={rootRef} className="flex flex-1 flex-col gap-6 lg:gap-8">
        <div className="flex flex-col gap-3">
          <Skeleton className="h-3 w-24" />
          <Skeleton className="h-8 w-72 max-w-full" />
          <Skeleton className="h-4 w-full max-w-xl" />
        </div>
        <Skeleton className="min-h-96 flex-1 rounded-card" />
      </div>
    )
  }

  if (isFailing) {
    return (
      <div ref={rootRef} className="flex flex-1 flex-col gap-6 lg:gap-8">
        <EmptyState
          icon={<Icon name="alert" className="size-5" />}
          title="Анализ недоступен"
          description={toUserMessage(failure)}
          className="flex-1"
          action={
            <Link to="/projects">
              <Button variant="secondary">Вернуться к проектам</Button>
            </Link>
          }
        />
      </div>
    )
  }

  if (project === null) {
    return (
      <div ref={rootRef} className="flex flex-1 flex-col gap-6 lg:gap-8">
        <EmptyState
          icon={<Icon name="alert" className="size-5" />}
          title="Проект не найден"
          description="Возможно, он удалён или принадлежит другому пользователю"
          className="flex-1"
          action={
            <Link to="/projects">
              <Button variant="secondary">Вернуться к проектам</Button>
            </Link>
          }
        />
      </div>
    )
  }

  return (
    <div ref={rootRef} className="flex flex-1 flex-col gap-6 lg:gap-8">
      <ProjectHeader
        project={project}
        tab="analysis"
        eyebrow={pluralizeVerifications(verifications.length)}
      />

      <div className="grid flex-1 items-stretch gap-5 @4xl:grid-cols-[minmax(0,1fr)_minmax(0,19rem)]">
        <div className="order-1 min-w-0">
          <div ref={heroRef} className="h-full">
            {selectedVerification === null ? (
              <EmptyState
                icon={<Icon name="clock" className="size-5" />}
                title="Анализ ещё не запускался"
                description={
                  canAnalyze
                    ? 'Запустите анализ — агент построит модель, проверит её и объяснит результат. Всё идёт в фоне, страницу обновлять не нужно.'
                    : currentRequirement === null
                      ? 'Сначала сохраните текст требования: агенту не из чего построить модель.'
                      : 'У вас доступ для просмотра. Запускать анализ может редактор или владелец.'
                }
                className="h-full min-h-72"
                action={
                  canAnalyze ? (
                    <div className="flex w-full max-w-sm flex-col items-stretch gap-3">
                      {reasoningChoice && (
                        <ReasoningToggle checked={reasoning ?? false} onChange={setReasoning} />
                      )}
                      <Button loading={isStarting} onClick={handleStartAnalysis} size="lg">
                        Запустить анализ
                      </Button>
                    </div>
                  ) : (
                    <Link to={`/projects/${project.id}`}>
                      <Button size="lg" variant="secondary">
                        Перейти к требованию
                      </Button>
                    </Link>
                  )
                }
              />
            ) : (
              <div className="flex h-full flex-col gap-4">
                {reusedVerificationId === selectedVerification.id ? (
                  <div
                    role="status"
                    className="rounded-field border border-success/25 bg-raised/30 px-4 py-3 text-xs text-success"
                  >
                    Показан сохранённый результат. Новый вызов LLM и TLC не выполнялся.
                  </div>
                ) : null}
                {selectedVerification.freshness?.requirement === 'PREVIOUS' ||
                selectedVerification.freshness?.configuration === 'DIFFERENT' ? (
                  <div
                    role="status"
                    className="rounded-field border border-warning/30 bg-raised/30 px-4 py-3 text-xs text-muted"
                  >
                    Это результат{' '}
                    {selectedVerification.freshness.requirement === 'PREVIOUS'
                      ? 'предыдущей версии требования'
                      : 'другой конфигурации анализа'}
                    . Текущий текст и настройки могли измениться.
                  </div>
                ) : null}
                {selectedVerification.status === 'PENDING' ||
                selectedVerification.execution_status === 'QUEUED' ||
                selectedVerification.execution_status === 'RUNNING' ||
                selectedVerification.execution_status === 'CANCELLING' ? (
                  <AnalysisProgress
                    verification={selectedVerification}
                    stages={analysisEvents.stages}
                    streamState={analysisEvents.streamState}
                    isCancelling={cancelMutation.isPending}
                    onCancel={() => {
                      if (project.permissions?.cancel_analysis !== false)
                        cancelMutation.mutate(selectedVerification.id)
                    }}
                  />
                ) : null}
                <VerificationOutcome
                  key={selectedVerification.id}
                  verification={selectedVerification}
                  requirementText={selectedRequirement?.raw_text ?? null}
                  isDetailsOpen={isDetailsOpen}
                  onToggleDetails={handleToggleDetails}
                  onAnswer={
                    project.permissions?.edit_requirements !== false &&
                    currentRequirement?.id === selectedVerification.requirement_id
                      ? (answer) => handleAnswer(selectedVerification.id, answer)
                      : undefined
                  }
                  isAnswering={answerMutation.isPending}
                />
              </div>
            )}
          </div>
        </div>

        <aside className="order-2 flex min-w-0 flex-col gap-4">
          <div
            data-panel
            className="flex flex-col gap-3 rounded-card border border-line bg-surface/70 p-5 shadow-card"
          >
            <h2 className="text-sm font-semibold tracking-tight">Запустить заново</h2>
            <p className="text-xs leading-relaxed text-muted">
              {currentRequirement === null
                ? 'Сначала сохраните текст требования — модель строится из него'
                : 'Каждый запуск — новая итерация: агент строит модель по текущему тексту требования и проверяет её движком'}
            </p>
            {reasoningChoice && (
              <ReasoningToggle
                checked={reasoning ?? false}
                onChange={setReasoning}
                disabled={isStarting}
              />
            )}
            {reasoningChoice && reasoning === null ? (
              <p className="text-xs text-subtle">
                Режим не выбран — будет применена настройка провайдера.
              </p>
            ) : null}
            {capabilitiesQuery.isPending ? (
              <p className="text-xs text-subtle">Проверяем поддержку рассуждений…</p>
            ) : capabilitiesQuery.isError ? (
              <button
                type="button"
                className="text-left text-xs text-warning underline underline-offset-2"
                onClick={() => void capabilitiesQuery.refetch()}
              >
                Не удалось проверить режим рассуждений. Повторить
              </button>
            ) : reasoningCapability?.always_on ? (
              <p className="text-xs text-subtle">Рассуждения всегда включены у этой модели.</p>
            ) : reasoningCapability?.available === false ? (
              <p className="text-xs text-subtle">
                Эта модель не поддерживает переключение рассуждений.
              </p>
            ) : reasoningCapability?.available === null ? (
              <p className="text-xs text-subtle">
                Поддержка режима не подтверждена. Фактический режим будет показан в деталях прогона.
              </p>
            ) : null}
            {canAnalyze ? (
              <div className="flex flex-col gap-2">
                <Button className="w-full" loading={isStarting} onClick={handleStartAnalysis}>
                  Запустить анализ
                </Button>
                <Button
                  className="w-full"
                  variant="secondary"
                  loading={isStarting}
                  onClick={handleRecompute}
                >
                  Пересчитать заново
                </Button>
              </div>
            ) : (
              <Link className="w-full" to={`/projects/${project.id}`}>
                <Button className="w-full" variant="secondary">
                  Перейти к требованию
                </Button>
              </Link>
            )}
          </div>

          <div data-panel className="flex min-h-0 flex-1">
            <VerificationHistory
              verifications={verifications}
              selectedId={selectedVerification?.id ?? null}
              onSelect={(verification) => setSelectedVerificationId(verification.id)}
            />
          </div>
        </aside>

        {isDetailsMounted && selectedVerification !== null ? (
          <div
            ref={detailsRef}
            className="order-3 min-w-0 overflow-hidden @4xl:col-span-2"
            data-details-block
          >
            {models.length > 1 ? (
              <div className="mb-4 flex flex-wrap items-center gap-2">
                <span className="eyebrow">Версия модели</span>
                {models.map((model) => (
                  <button
                    key={model.id}
                    type="button"
                    onClick={() => setSelectedModelId(model.id)}
                    className={cn(
                      'rounded-field border px-2.5 py-1 font-mono text-xs transition-colors duration-200',
                      model.id === viewedModel?.id
                        ? 'border-bone/45 bg-bone-soft/40 text-bone'
                        : 'border-line text-subtle hover:border-line-strong hover:text-fg',
                    )}
                  >
                    v{model.version}
                    {model.id === currentModel?.id ? ' · текущая' : ''}
                  </button>
                ))}
              </div>
            ) : null}

            <VerificationDetails
              verification={selectedVerification}
              modelVersion={viewedModel}
              stages={analysisEvents.stages}
              stagesLoading={analysisEvents.isLoading}
              stagesUnavailable={analysisEvents.isUnavailable}
              projectId={projectId}
              processGraphEnabled={project.feature_capabilities?.process_graph === true}
              fixProposalsEnabled={project.feature_capabilities?.fix_proposals === true}
              currentRequirement={currentRequirement}
              canEditRequirements={project.permissions?.edit_requirements !== false}
            />
          </div>
        ) : null}
      </div>
    </div>
  )
}
