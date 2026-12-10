import { useQuery } from '@tanstack/react-query'

import { apiRequest } from '../../lib/apiClient'
import { decodeCollection } from '../../lib/decode'
import { toUserMessage } from '../../lib/errors'
import { formatDuration } from '../../lib/format'
import type {
  Verification,
  VerificationCounterexample,
  VerificationStatistics,
} from '../../types/api'
import { CounterexampleSteps } from './CounterexampleSteps'

interface PropertyResult {
  id: string
  build_index: number
  model_version_id: string
  property_id: string
  description: string | null
  result: {
    status: string
    duration_ms: number | null
    statistics: VerificationStatistics | null
    counterexample: VerificationCounterexample | null
  }
}
interface Audit {
  build_index: number
  status: string
  coverage: { quote: string; transition_names: string[]; property_ids: string[] }[]
  findings: { kind: string; quote: string | null; message: string }[]
  assumptions: string[]
  limitations: string[]
}
interface Metric {
  call_id: string
  stage: string
  attempt: number
  model: string
  duration_ms: number | null
  outcome: string
  input_tokens: number | null
  output_tokens: number | null
  reasoning_tokens: number | null
}

const decodeRecord = <T,>(value: unknown): T => {
  if (!value || typeof value !== 'object') throw new Error('Некорректный отчёт')
  return value as T
}

export function ReportInsights({
  projectId,
  verification,
}: {
  projectId: string
  verification: Verification
}) {
  const base = `/projects/${projectId}/verifications/${verification.id}`
  const capabilities = verification.report_capabilities
  const properties = useQuery({
    queryKey: ['property-results', verification.id],
    queryFn: () =>
      apiRequest(
        `${base}/property-results`,
        decodeCollection((value) => decodeRecord<PropertyResult>(value)),
      ),
    enabled: capabilities?.property_results === true,
    retry: false,
  })
  const audits = useQuery({
    queryKey: ['audits', verification.id],
    queryFn: () =>
      apiRequest(
        `${base}/audits`,
        decodeCollection((value) => decodeRecord<Audit>(value)),
      ),
    enabled: capabilities?.coverage_audit === true,
    retry: false,
  })
  const metrics = useQuery({
    queryKey: ['llm-metrics', verification.id],
    queryFn: () =>
      apiRequest(
        `${base}/llm-metrics`,
        decodeCollection((value) => decodeRecord<Metric>(value)),
      ),
    enabled: capabilities?.llm_metrics === true,
    retry: false,
  })

  if (
    !capabilities?.property_results &&
    !capabilities?.coverage_audit &&
    !capabilities?.llm_metrics
  )
    return null

  return (
    <div className="grid gap-5">
      {capabilities.property_results && (
        <section className="rounded-card border border-line bg-raised/20 p-5">
          <h3 className="eyebrow">Свойства модели</h3>
          {properties.isPending ? (
            <p className="mt-3 text-xs text-subtle">Загружаем результаты…</p>
          ) : properties.isError ? (
            <p className="mt-3 text-xs text-danger">{toUserMessage(properties.error)}</p>
          ) : properties.data?.length ? (
            <div className="mt-4 space-y-3">
              {properties.data.map((item) => (
                <details
                  key={item.id}
                  className="group rounded-field border border-line bg-surface/60 p-3"
                >
                  <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 text-sm">
                    <span className="font-medium">
                      {item.property_id} · {item.description ?? 'Свойство'}
                    </span>
                    <span className="font-mono text-xs text-muted">
                      {item.result.status} ·{' '}
                      {item.result.duration_ms === null
                        ? '—'
                        : formatDuration(item.result.duration_ms)}{' '}
                      · сборка {item.build_index}
                    </span>
                  </summary>
                  {item.result.statistics && (
                    <p className="mt-3 text-xs text-subtle">
                      Сгенерировано состояний: {item.result.statistics.states_generated}; глубина:{' '}
                      {item.result.statistics.depth}
                    </p>
                  )}
                  {item.result.counterexample && (
                    <div className="mt-4">
                      <CounterexampleSteps counterexample={item.result.counterexample} />
                    </div>
                  )}
                </details>
              ))}
            </div>
          ) : (
            <p className="mt-3 text-xs text-subtle">Проверенные свойства пока не сохранены.</p>
          )}
        </section>
      )}
      {capabilities.coverage_audit && (
        <section className="rounded-card border border-line bg-raised/20 p-5">
          <h3 className="eyebrow">Аудит покрытия</h3>
          {audits.isPending ? (
            <p className="mt-3 text-xs text-subtle">Загружаем аудит…</p>
          ) : audits.isError ? (
            <p className="mt-3 text-xs text-danger">{toUserMessage(audits.error)}</p>
          ) : audits.data?.length ? (
            <div className="mt-4 space-y-4">
              {audits.data.map((audit) => (
                <div
                  key={audit.build_index}
                  className="rounded-field border border-line bg-surface/60 p-4"
                >
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-sm font-medium">Сборка {audit.build_index}</p>
                    <span className="font-mono text-xs text-muted">{audit.status}</span>
                  </div>
                  <div className="mt-3 space-y-2">
                    {audit.coverage.map((row, index) => (
                      <div
                        key={index}
                        className="grid gap-2 border-t border-line/60 pt-2 text-xs @lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]"
                      >
                        <blockquote className="text-fg">«{row.quote}»</blockquote>
                        <span className="text-muted">
                          Переходы: {row.transition_names.join(', ') || '—'} · свойства:{' '}
                          {row.property_ids.join(', ') || '—'}
                        </span>
                      </div>
                    ))}
                  </div>
                  {audit.findings.map((finding, index) => (
                    <p
                      key={index}
                      className="mt-2 rounded-field border border-warning/30 px-3 py-2 text-xs text-muted"
                    >
                      {finding.message}
                    </p>
                  ))}
                  {audit.assumptions.length > 0 && (
                    <p className="mt-3 text-xs text-muted">
                      Допущения: {audit.assumptions.join('; ')}
                    </p>
                  )}
                  {audit.limitations.length > 0 && (
                    <p className="mt-2 text-xs text-muted">
                      Ограничения: {audit.limitations.join('; ')}
                    </p>
                  )}
                </div>
              ))}
            </div>
          ) : (
            <p className="mt-3 text-xs text-subtle">Аудит пока не сохранён.</p>
          )}
          <p className="mt-3 text-xs text-subtle">
            Пустой список замечаний не доказывает полноту требований.
          </p>
        </section>
      )}
      {capabilities.llm_metrics && (
        <section className="rounded-card border border-line bg-raised/20 p-5">
          <h3 className="eyebrow">Вызовы модели</h3>
          {metrics.isPending ? (
            <p className="mt-3 text-xs text-subtle">Загружаем метрики…</p>
          ) : metrics.isError ? (
            <p className="mt-3 text-xs text-danger">{toUserMessage(metrics.error)}</p>
          ) : metrics.data?.length ? (
            <div className="mt-4 overflow-x-auto">
              <table className="w-full min-w-[38rem] text-left text-xs">
                <thead className="border-b border-line text-subtle">
                  <tr>
                    <th className="pb-2">Этап</th>
                    <th className="pb-2">Модель</th>
                    <th className="pb-2">Попытка</th>
                    <th className="pb-2">Итог</th>
                    <th className="pb-2">Время</th>
                    <th className="pb-2">Токены вход / выход</th>
                  </tr>
                </thead>
                <tbody>
                  {metrics.data.map((metric) => (
                    <tr key={metric.call_id} className="border-b border-line/50 text-muted">
                      <td className="py-2">{metric.stage}</td>
                      <td>{metric.model}</td>
                      <td>{metric.attempt}</td>
                      <td>{metric.outcome}</td>
                      <td>
                        {metric.duration_ms === null
                          ? 'нет данных'
                          : formatDuration(metric.duration_ms)}
                      </td>
                      <td>
                        {metric.input_tokens ?? 'нет данных'} /{' '}
                        {metric.output_tokens ?? 'нет данных'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="mt-3 text-xs text-subtle">Нет данных о вызовах.</p>
          )}
        </section>
      )}
    </div>
  )
}
