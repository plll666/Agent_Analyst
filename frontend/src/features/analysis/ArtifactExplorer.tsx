import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { Button } from '../../components/Button'
import { cn } from '../../lib/cn'
import { ApiError, toUserMessage } from '../../lib/errors'
import { queryKeys } from '../../lib/queryKeys'
import { useToast } from '../../lib/toastContext'
import type { Artifact, Verification } from '../../types/api'
import { downloadArtifact, fetchArtifactContent, fetchArtifacts } from './artifactsApi'

const labels: Record<Artifact['kind'], string> = {
  tla_spec: 'TLA+',
  tlc_config: 'Конфигурация',
  tlc_output: 'Вывод TLC',
}

function Code({ text, kind }: { text: string; kind: Artifact['kind'] }) {
  const lines = text.split('\n')
  return (
    <div
      className="max-h-[34rem] overflow-auto rounded-field border border-line bg-[#10151c] px-2 py-4 font-mono text-xs leading-6 text-[#d9e2e9]"
      role="region"
      aria-label="Текст артефакта"
    >
      <pre className="min-w-max">
        {lines.map((line, index) => {
          const tokens =
            kind === 'tla_spec'
              ? line.split(
                  /(\\\*.*|\b(?:MODULE|VARIABLES?|CONSTANTS?|ASSUME|THEOREM|EXTENDS|Init|Next|TRUE|FALSE|UNCHANGED|INVARIANT)\b|\b\d+\b)/g,
                )
              : [line]
          return (
            <span className="block" key={index}>
              <span className="mr-5 inline-block w-8 select-none text-right text-[#647487]">
                {index + 1}
              </span>
              {tokens.map((token, part) => (
                <span
                  key={part}
                  className={
                    token.startsWith('\\*')
                      ? 'text-[#82948e]'
                      : /^(MODULE|VARIABLES?|CONSTANTS?|ASSUME|THEOREM|EXTENDS|Init|Next|TRUE|FALSE|UNCHANGED|INVARIANT)$/.test(
                            token,
                          )
                        ? 'text-[#e9bf89]'
                        : /^\d+$/.test(token)
                          ? 'text-[#9cc9a1]'
                          : undefined
                  }
                >
                  {token}
                </span>
              ))}
            </span>
          )
        })}
      </pre>
    </div>
  )
}

export function ArtifactExplorer({
  projectId,
  verification,
}: {
  projectId: string
  verification: Verification
}) {
  const { push } = useToast()
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [copying, setCopying] = useState(false)
  const list = useQuery({
    queryKey: queryKeys.artifacts(projectId, verification.id),
    queryFn: () => fetchArtifacts(projectId, verification.id),
    retry: false,
  })
  const artifacts = list.data ?? []
  const selected =
    artifacts.find((artifact) => artifact.id === selectedId) ??
    artifacts.find((artifact) => artifact.kind === 'tla_spec' && artifact.model_version_id === verification.model_version_id && (verification.property_id === null || artifact.property_id === verification.property_id)) ??
    artifacts.find((artifact) => artifact.kind === 'tla_spec' && artifact.model_version_id === verification.model_version_id) ??
    artifacts.find((artifact) => artifact.kind === 'tla_spec') ??
    artifacts[0] ??
    null
  const content = useQuery({
    queryKey: queryKeys.artifactContent(selected?.id ?? ''),
    queryFn: () => fetchArtifactContent(projectId, verification.id, selected!.id),
    enabled: selected !== null && selected.availability !== 'MISSING',
    retry: false,
  })
  const unavailable = list.error instanceof ApiError && list.error.isNotFound

  return (
    <section className="flex flex-col gap-4 rounded-card border border-line bg-raised/20 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="eyebrow">Файлы проверки</h3>
          <p className="mt-1 text-xs text-subtle">Исходники и вывод именно этого прогона</p>
        </div>
        {selected && <span className="font-mono text-xs text-subtle">{selected.filename}</span>}
      </div>
      {list.isPending ? (
        <p className="text-sm text-subtle">Загружаем список файлов…</p>
      ) : list.isError ? (
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-sm text-subtle">
            {unavailable
              ? 'Артефакты появятся после подключения серверного API.'
              : toUserMessage(list.error)}
          </p>
          {!unavailable && (
            <Button size="sm" variant="secondary" onClick={() => void list.refetch()}>
              Повторить
            </Button>
          )}
        </div>
      ) : artifacts.length === 0 ? (
        <p className="text-sm text-subtle">
          Файлы ещё не созданы для этого прогона. Проверка могла остановиться до компиляции.
        </p>
      ) : (
        <>
          <div className="flex gap-2 overflow-x-auto pb-1" role="tablist" aria-label="Артефакты">
            {artifacts.map((artifact) => (
              <button
                key={artifact.id}
                type="button"
                role="tab"
                aria-selected={artifact.id === selected?.id}
                onClick={() => setSelectedId(artifact.id)}
                className={cn(
                  'shrink-0 rounded-field border px-3 py-2 text-xs transition-colors duration-200',
                  artifact.id === selected?.id
                    ? 'border-bone/50 bg-bone-soft/30 text-bone'
                    : 'border-line text-muted hover:border-line-strong hover:text-fg',
                )}
              >
                <span className="font-medium">{labels[artifact.kind]}</span>
                <span className="ms-2 opacity-70">
                  {artifact.property_id ?? 'общий'} · сборка {artifact.build_index ?? '—'}
                </span>
              </button>
            ))}
          </div>
          {selected?.availability === 'MISSING' ? (
            <p className="text-sm text-danger">Файл утрачен в хранилище.</p>
          ) : content.isPending ? (
            <p className="text-sm text-subtle">Открываем файл…</p>
          ) : content.isError ? (
            <div className="flex flex-wrap items-center gap-3">
              <p className="text-sm text-danger">
                {content.error instanceof ApiError && content.error.status === 410
                  ? 'Файл утрачен в хранилище.'
                  : toUserMessage(content.error)}
              </p>
              <Button size="sm" variant="secondary" onClick={() => void content.refetch()}>
                Повторить
              </Button>
            </div>
          ) : content.data && selected ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-subtle">
                  {selected.model_version_id
                    ? `Модель ${selected.model_version_id.slice(0, 8)}`
                    : 'Версия модели не установлена'}{' '}
                  · {Math.ceil(selected.size_bytes / 1024)} КБ
                </p>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={copying}
                    onClick={() => {
                      setCopying(true)
                      void navigator.clipboard
                        .writeText(content.data.text)
                        .then(() => push({ tone: 'success', title: 'Текст скопирован' }))
                        .catch(() => push({ tone: 'danger', title: 'Не удалось скопировать' }))
                        .finally(() => setCopying(false))
                    }}
                  >
                    Копировать
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() =>
                      void downloadArtifact(projectId, verification.id, selected).catch((error) =>
                        push({
                          tone: 'danger',
                          title: 'Ошибка скачивания',
                          description: toUserMessage(error),
                        }),
                      )
                    }
                  >
                    Скачать
                  </Button>
                </div>
              </div>
              {content.data.truncated && (
                <p className="rounded-field border border-warning/30 px-3 py-2 text-xs text-muted">
                  Показан фрагмент файла. Скачайте полный исходник.
                </p>
              )}
              <Code text={content.data.text} kind={selected.kind} />
            </>
          ) : null}
        </>
      )}
    </section>
  )
}
