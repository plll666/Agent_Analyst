import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import type { KeyboardEvent } from 'react'

import { useRequirementDraft } from './useRequirementDraft'
import { DraftNavigationGuard } from './DraftNavigationGuard'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { Textarea } from '../../components/Textarea'
import { useToast } from '../../lib/toastContext'
import { cn } from '../../lib/cn'
import { toUserMessage } from '../../lib/errors'
import { ApiError } from '../../lib/errors'
import { queryKeys } from '../../lib/queryKeys'
import { validateRequirementText } from '../../lib/validators'
import type { Requirement } from '../../types/api'
import { useImportCapabilities, useImportRequirement, useSaveRequirement } from './useRequirements'
import { downloadRequirementSource, fetchRequirementImport } from './requirementsApi'

const PLACEHOLDER = `Опишите поведение модуля обычным языком.

Пример:
1. Заявка создаётся в статусе «Черновик».
2. Отправленный заявкой менеджер может согласовать её или отклонить.
3. После согласования заявка исполняется бухгалтерией.
4. Отклонённую заявку согласовать нельзя.`

export interface RequirementEditorProps {
  projectId: string
  requirement: Requirement | null
  currentRequirement: Requirement | null
  canEdit: boolean
  onGoToCurrent: () => void
  onSaved: (requirement: Requirement) => void
  onDirtyChange?: (dirty: boolean) => void
}

export function RequirementEditor({
  projectId,
  requirement,
  currentRequirement,
  canEdit,
  onGoToCurrent,
  onSaved,
  onDirtyChange,
}: RequirementEditorProps) {
  const saveMutation = useSaveRequirement(projectId)
  const importMutation = useImportRequirement(projectId)
  const capabilitiesQuery = useImportCapabilities(projectId)
  const storedSource = useQuery({
    queryKey: ['requirement-import', projectId, requirement?.source_import_id],
    queryFn: () => fetchRequirementImport(projectId, requirement!.source_import_id!),
    enabled: Boolean(requirement?.source_import_id),
    retry: false,
  })
  const { push } = useToast()
  const queryClient = useQueryClient()
  const textAreaRef = useRef<HTMLTextAreaElement>(null)
  const isDraft = requirement === null
  const isEditable = canEdit && (isDraft || requirement.is_current)
  const actor = queryClient.getQueryData<{ id: string }>(queryKeys.session)?.id ?? 'session'
  const { draft, setDraft, hasChanges, reset, storageFailed } = useRequirementDraft(
    `requirement-draft:${actor}:${projectId}`,
    requirement,
    isEditable,
  )
  const { text, sourceImportId, sourceFilename, importedText, importWarnings, pageCount } = draft
  const [saveConflict, setSaveConflict] = useState(false)
  const [isDragging, setIsDragging] = useState(false)
  const conflict = saveConflict || (hasChanges && draft.baseId !== (currentRequirement?.id ?? null))
  const formats = capabilitiesQuery.data?.formats ?? ['txt', 'docx']
  const maxBytes = capabilitiesQuery.data?.max_file_bytes ?? 10 * 1024 * 1024
  const trimmed = text.trim()
  const canSave =
    isEditable &&
    hasChanges &&
    !conflict &&
    trimmed !== '' &&
    !saveMutation.isPending &&
    !importMutation.isPending
  const nextVersion = (currentRequirement?.version ?? 0) + 1
  const words = trimmed === '' ? 0 : trimmed.split(/\s+/u).length

  useEffect(() => {
    onDirtyChange?.(hasChanges)
  }, [hasChanges, onDirtyChange])

  const handleSave = async () => {
    if (!canSave) return
    const error = validateRequirementText(trimmed)

    if (error !== null) {
      push({ tone: 'danger', title: 'Сохранение невозможно', description: error })
      return
    }

    try {
      const saved = await saveMutation.mutateAsync({
        raw_text: trimmed,
        base_requirement_id: draft.baseId,
        ...(sourceImportId === null ? {} : { source_import_id: sourceImportId }),
      })
      reset(saved)
      onSaved(saved)
      setSaveConflict(false)
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setSaveConflict(true)
        void queryClient.invalidateQueries({ queryKey: queryKeys.requirements(projectId) })
        push({
          tone: 'danger',
          title: 'Версия изменилась',
          description:
            'Ваш текст сохранён в редакторе. Сравните его с новой версией перед повторным сохранением.',
        })
        return
      }
      if (error instanceof ApiError && error.status === 403) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.project(projectId) })
      }
      push({ tone: 'danger', title: 'Не удалось сохранить', description: toUserMessage(error) })
    }
  }

  const handleImport = async (file: File | undefined) => {
    if (file === undefined || importMutation.isPending || saveMutation.isPending) return
    if (hasChanges && !window.confirm('Заменить введённый текст содержимым файла?')) return
    const extension = file.name.split('.').at(-1)?.toLowerCase()
    if (!formats.includes(extension as 'txt' | 'docx' | 'pdf')) {
      push({
        tone: 'danger',
        title: 'Формат не поддерживается',
        description: `Выберите файл ${formats.map((format) => format.toUpperCase()).join(', ')}`,
      })
      return
    }
    if (file.size > maxBytes) {
      push({
        tone: 'danger',
        title: 'Файл слишком большой',
        description: `Максимальный размер — ${Math.round(maxBytes / 1024 / 1024)} МБ`,
      })
      return
    }
    try {
      const imported = await importMutation.mutateAsync(file)
      setDraft((previous) => ({
        ...previous,
        text: imported.raw_text,
        sourceImportId: imported.id,
        sourceFilename: imported.filename,
        importedText: imported.raw_text,
        importWarnings: imported.warnings.map((warning) => warning.message),
        pageCount: imported.page_count ?? null,
      }))
      push({
        tone: 'success',
        title: 'Текст извлечён',
        description: 'Проверьте его и сохраните версию требования',
      })
    } catch (error) {
      push({
        tone: 'danger',
        title: 'Не удалось прочитать файл',
        description: toUserMessage(error),
      })
    }
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
      event.preventDefault()

      if (canSave) {
        void handleSave()
      }
    }
  }

  return (
    <section className="flex min-w-0 flex-col rounded-card border border-line bg-surface/70 shadow-card">
      <DraftNavigationGuard dirty={hasChanges} />
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3.5">
        <div className="flex items-center gap-3">
          <h2 className="text-sm font-semibold tracking-tight">Текст требования</h2>
          {isDraft || hasChanges ? (
            <Badge tone="bone">Черновик</Badge>
          ) : (
            <Badge tone="neutral">Версия {requirement.version}</Badge>
          )}
        </div>

        {requirement !== null && !requirement.is_current ? (
          <Button variant="subtle" size="sm" onClick={onGoToCurrent}>
            Вернуться к текущей версии
          </Button>
        ) : null}
      </header>

      {!isEditable ? (
        <p className="border-b border-line bg-raised/40 px-5 py-2.5 text-xs text-subtle">
          {canEdit
            ? 'Вы смотрите историческую версию. Правьте текущую — история остаётся неизменной.'
            : 'У вас доступ для просмотра. Изменять требования может редактор или владелец.'}
        </p>
      ) : null}

      {conflict ? (
        <div
          role="alert"
          className="border-b border-warning/30 bg-warning/10 px-5 py-3 text-sm text-fg"
        >
          <p>
            Кто-то сохранил новую версию. Ваш черновик остался в редакторе — сравните тексты и
            объедините изменения вручную.
          </p>
          {currentRequirement ? (
            <details className="mt-3 rounded-field border border-warning/30 bg-surface/60 p-3">
              <summary className="cursor-pointer text-xs font-medium">
                Показать новую серверную версию {currentRequirement.version}
              </summary>
              <pre className="mt-3 max-h-56 overflow-auto whitespace-pre-wrap font-mono text-xs text-muted">
                {currentRequirement.raw_text}
              </pre>
              <Button
                size="sm"
                variant="secondary"
                className="mt-3"
                onClick={() => {
                  if (
                    !window.confirm(
                      'Вы объединили свои изменения с новой серверной версией? После подтверждения можно сохранить результат.',
                    )
                  )
                    return
                  setDraft((previous) => ({
                    ...previous,
                    baseId: currentRequirement.id,
                    baseline: currentRequirement.raw_text,
                  }))
                  setSaveConflict(false)
                }}
              >
                Сохранять поверх этой версии
              </Button>
            </details>
          ) : null}
        </div>
      ) : null}

      <div className="flex flex-1 flex-col gap-4 p-5">
        {isEditable ? (
          <div
            className={cn(
              'flex flex-wrap items-center justify-between gap-3 rounded-field border border-line bg-raised/30 px-4 py-3 transition-colors duration-200',
              isDragging && 'border-bone bg-bone-soft/20',
            )}
            onDragOver={(event) => {
              event.preventDefault()
              setIsDragging(true)
            }}
            onDragLeave={(event) => {
              if (!event.currentTarget.contains(event.relatedTarget as Node)) setIsDragging(false)
            }}
            onDrop={(event) => {
              event.preventDefault()
              setIsDragging(false)
              void handleImport(event.dataTransfer.files[0])
            }}
          >
            <div>
              <p className="text-sm font-medium text-fg">Загрузить из файла</p>
              <p className="mt-1 text-xs text-subtle">
                {formats.map((format) => format.toUpperCase()).join(', ')} · до{' '}
                {Math.round(maxBytes / 1024 / 1024)} МБ. Перетащите файл сюда или выберите его.
              </p>
              {(sourceFilename ?? storedSource.data?.filename) !== undefined &&
              (sourceFilename ?? storedSource.data?.filename) !== null ? (
                <p className="mt-1 font-mono text-xs text-bone">
                  Предпросмотр: {sourceFilename ?? storedSource.data?.filename}
                  {(pageCount ?? storedSource.data?.page_count) == null
                    ? ''
                    : ` · ${pageCount ?? storedSource.data?.page_count} стр.`}
                </p>
              ) : null}
              {(sourceImportId ?? requirement?.source_import_id) &&
              (sourceFilename ?? storedSource.data?.filename) ? (
                <button
                  type="button"
                  className="mt-1 text-xs text-muted underline underline-offset-2 hover:text-fg"
                  onClick={() =>
                    void downloadRequirementSource(
                      projectId,
                      (sourceImportId ?? requirement?.source_import_id)!,
                      (sourceFilename ?? storedSource.data?.filename)!,
                    ).catch((error) =>
                      push({
                        tone: 'danger',
                        title: 'Ошибка скачивания',
                        description: toUserMessage(error),
                      }),
                    )
                  }
                >
                  Скачать исходный файл
                </button>
              ) : null}
            </div>
            <label className="inline-flex h-9 cursor-pointer items-center justify-center rounded-lg border border-line bg-surface px-3 text-xs font-medium text-muted transition-colors hover:border-line-strong hover:text-fg">
              {importMutation.isPending ? 'Читаем…' : 'Выбрать файл'}
              <input
                className="sr-only"
                type="file"
                accept={formats.map((format) => `.${format}`).join(',')}
                disabled={importMutation.isPending || saveMutation.isPending}
                onChange={(event) => {
                  void handleImport(event.currentTarget.files?.[0])
                  event.currentTarget.value = ''
                }}
              />
            </label>
          </div>
        ) : null}
        {(importWarnings.length > 0
          ? importWarnings
          : (storedSource.data?.warnings.map((warning) => warning.message) ?? [])
        ).map((warning) => (
          <p
            key={warning}
            role="status"
            className="rounded-field border border-warning/30 bg-raised/40 px-3 py-2 text-xs text-muted"
          >
            {warning}
          </p>
        ))}
        {formats.includes('pdf') ? (
          <p className="text-xs text-subtle">
            PDF с текстовым слоем поддерживается. Для скана сначала потребуется OCR. После ручной
            правки текста привязка цитат к страницам может измениться.
          </p>
        ) : null}
        <Textarea
          ref={textAreaRef}
          aria-label="Текст требования"
          value={text}
          rows={18}
          readOnly={!isEditable || importMutation.isPending || saveMutation.isPending}
          spellCheck={false}
          placeholder={PLACEHOLDER}
          onChange={(event) => setDraft((previous) => ({ ...previous, text: event.target.value }))}
          onKeyDown={handleKeyDown}
          className={cn(
            'min-h-[46dvh] font-mono text-mono-body leading-relaxed @lg:min-h-[58dvh]',
            !isEditable && 'opacity-70',
          )}
        />

        {saveMutation.error !== null ? (
          <p role="alert" className="text-sm text-danger">
            {toUserMessage(saveMutation.error)}
          </p>
        ) : null}
      </div>

      {hasChanges && (
        <p role="status" className="px-5 pb-3 text-xs text-muted">
          {storageFailed
            ? 'Не удалось сохранить черновик в браузере. Сохраните версию перед уходом.'
            : 'Черновик сохранён в этой вкладке. Чтобы добавить его в историю, сохраните версию.'}
        </p>
      )}
      <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-5 py-3.5">
        <div className="text-xs text-subtle">
          <span>{text.length} символов</span>
          <span className="px-2 text-line">·</span>
          <span>{words} слов</span>
          {sourceFilename !== null && importedText !== null && trimmed !== importedText.trim() ? (
            <span className="ms-3 text-bone">Текст изменён после извлечения</span>
          ) : null}
          {isEditable ? (
            <span className="ms-3 hidden @lg:inline">Ctrl/⌘ + Enter — сохранить</span>
          ) : null}
        </div>

        <Button
          onClick={() => void handleSave()}
          disabled={!canSave}
          loading={saveMutation.isPending}
        >
          {isDraft ? 'Сохранить версию 1' : `Сохранить как версию ${nextVersion}`}
        </Button>
      </footer>
    </section>
  )
}
