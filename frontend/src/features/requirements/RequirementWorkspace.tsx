import { useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useGSAP } from '@gsap/react'
import gsap from 'gsap'

import { ANIMATION, MOTION_MEDIA } from '../../lib/motion'
import { useToast } from '../../lib/toastContext'
import { toUserMessage } from '../../lib/errors'
import { Button } from '../../components/Button'
import type { Project, Requirement } from '../../types/api'
import { RequirementEditor } from './RequirementEditor'
import { VersionHistory } from './VersionHistory'
import { VersionCompare } from './VersionCompare'
import { restoreRequirement } from './requirementsApi'
import { publishRequirement } from './requirementCache'

export interface RequirementWorkspaceProps {
  projectId: string
  versions: Requirement[]
  project: Project
  hasMore?: boolean | undefined
  loadingMore?: boolean | undefined
  onLoadMore?: (() => void) | undefined
}

export function RequirementWorkspace({
  projectId,
  versions,
  project,
  hasMore,
  loadingMore,
  onLoadMore,
}: RequirementWorkspaceProps) {
  const rootRef = useRef<HTMLDivElement>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  const client = useQueryClient()
  const { push } = useToast()
  const currentVersion = versions.find((version) => version.is_current) ?? null
  const restore = useMutation({
    mutationFn: (versionId: string) => restoreRequirement(projectId, versionId, currentVersion!.id),
    onSuccess: async (requirement) => {
      await publishRequirement(client, projectId, requirement)
      setSelectedId(null)
      push({
        tone: 'success',
        title:
          requirement.id === currentVersion?.id
            ? 'Этот текст уже текущий'
            : 'Создана новая версия из истории',
      })
    },
    onError: (error) =>
      push({ tone: 'danger', title: 'Не удалось восстановить', description: toUserMessage(error) }),
  })

  const selectedVersion =
    versions.find((version) => version.id === selectedId) ??
    currentVersion ??
    versions.at(0) ??
    null

  const hasHistory = versions.length > 0

  useGSAP(
    () => {
      const root = rootRef.current

      if (root === null) {
        return
      }

      const media = gsap.matchMedia()

      media.add(MOTION_MEDIA, () => {
        const targets = Array.from(root.querySelectorAll('[data-panel]'))

        if (targets.length === 0) {
          return
        }

        gsap.from(targets, {
          y: 18,
          opacity: 0,
          duration: ANIMATION.base,
          ease: 'power3.out',
          stagger: ANIMATION.stagger,
        })
      })
    },
    { scope: rootRef, dependencies: [versions.length], revertOnUpdate: true },
  )

  const selectVersion = (id: string | null) => {
    if (
      dirty &&
      !window.confirm('Открыть другую версию? Несохранённый черновик останется в этой вкладке.')
    )
      return
    setSelectedId(id)
    setDirty(false)
  }
  const handleSelect = (version: Requirement) =>
    selectVersion(version.is_current ? null : version.id)
  const handleGoToCurrent = () => selectVersion(null)
  const handleSaved = () => setSelectedId(null)

  return (
    <div
      ref={rootRef}
      className={
        hasHistory
          ? 'grid items-start gap-5 @4xl:grid-cols-[minmax(0,17rem)_minmax(0,1fr)] @6xl:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]'
          : 'flex flex-col gap-5'
      }
    >
      {hasHistory ? (
        <div data-panel="history">
          <VersionHistory
            versions={versions}
            selectedId={selectedVersion?.id ?? null}
            onSelect={handleSelect}
            hasMore={hasMore}
            loadingMore={loadingMore}
            onLoadMore={onLoadMore}
          />
        </div>
      ) : null}

      <div
        data-panel="editor"
        key={selectedId === null ? 'current' : (selectedVersion?.id ?? 'draft')}
        className="flex flex-col gap-4"
      >
        <RequirementEditor
          projectId={projectId}
          requirement={selectedVersion}
          currentRequirement={currentVersion}
          canEdit={project.permissions?.edit_requirements !== false}
          onGoToCurrent={handleGoToCurrent}
          onSaved={handleSaved}
          onDirtyChange={setDirty}
        />
        {selectedVersion && currentVersion && selectedVersion.id !== currentVersion.id ? (
          <>
            <VersionCompare older={selectedVersion} current={currentVersion} />
            {project.permissions?.edit_requirements !== false && (
              <Button
                variant="secondary"
                className="self-start"
                loading={restore.isPending}
                onClick={() => {
                  if (!dirty || window.confirm('Восстановить версию из истории?'))
                    restore.mutate(selectedVersion.id)
                }}
              >
                Создать новую версию из этого текста
              </Button>
            )}
          </>
        ) : null}
      </div>
    </div>
  )
}
