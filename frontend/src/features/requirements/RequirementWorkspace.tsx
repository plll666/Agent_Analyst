import { useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useGSAP } from '@gsap/react'
import gsap from 'gsap'

import { ANIMATION, MOTION_MEDIA } from '../../lib/motion'
import { queryKeys } from '../../lib/queryKeys'
import { useToast } from '../../lib/toastContext'
import { toUserMessage } from '../../lib/errors'
import { Button } from '../../components/Button'
import type { Project, Requirement } from '../../types/api'
import { RequirementEditor } from './RequirementEditor'
import { VersionHistory } from './VersionHistory'
import { VersionCompare } from './VersionCompare'
import { restoreRequirement } from './requirementsApi'

export interface RequirementWorkspaceProps {
  projectId: string
  versions: Requirement[]
  project: Project
}

export function RequirementWorkspace({ projectId, versions, project }: RequirementWorkspaceProps) {
  const rootRef = useRef<HTMLDivElement>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const client = useQueryClient()
  const { push } = useToast()
  const currentVersion = versions.find((version) => version.is_current) ?? null
  const restore = useMutation({
    mutationFn: (versionId: string) => restoreRequirement(projectId, versionId, currentVersion!.id),
    onSuccess: (requirement) => {
      setSelectedId(null)
      void client.invalidateQueries({ queryKey: queryKeys.requirements(projectId) })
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
    { scope: rootRef, dependencies: [versions.length] },
  )

  const handleSelect = (version: Requirement) => setSelectedId(version.id)
  const handleGoToCurrent = () => setSelectedId(null)

  const handleSaved = (requirement: Requirement) => setSelectedId(requirement.id)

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
          />
        </div>
      ) : null}

      <div data-panel="editor" key={selectedId ?? 'current'} className="flex flex-col gap-4">
        <RequirementEditor
          projectId={projectId}
          requirement={selectedVersion}
          currentRequirement={currentVersion}
          canEdit={project.permissions?.edit_requirements !== false}
          onGoToCurrent={handleGoToCurrent}
          onSaved={handleSaved}
        />
        {selectedVersion && currentVersion && selectedVersion.id !== currentVersion.id ? (
          <>
            <VersionCompare older={selectedVersion} current={currentVersion} />
            {project.permissions?.edit_requirements !== false && (
              <Button
                variant="secondary"
                className="self-start"
                loading={restore.isPending}
                onClick={() => restore.mutate(selectedVersion.id)}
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
