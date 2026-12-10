import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'

import { Button } from '../components/Button'
import { EmptyState } from '../components/EmptyState'
import { Icon } from '../components/Icon'
import { Input } from '../components/Input'
import { Skeleton } from '../components/Skeleton'
import { ProjectHeader } from '../features/projects/ProjectHeader'
import { useMemberActions, useMembers } from '../features/projects/useMembers'
import { useProject } from '../features/projects/useProjects'
import { ApiError, toUserMessage } from '../lib/errors'
import { useDocumentTitle } from '../lib/useDocumentTitle'

const roleNames = { OWNER: 'Владелец', EDITOR: 'Редактор', VIEWER: 'Наблюдатель' }

export function ProjectMembersPage() {
  const { projectId = '' } = useParams()
  const projectQuery = useProject(projectId)
  const membersQuery = useMembers(projectId)
  const actions = useMemberActions(projectId)
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<'EDITOR' | 'VIEWER'>('EDITOR')
  const [actionError, setActionError] = useState<string | null>(null)
  const project = projectQuery.data ?? null
  const members = membersQuery.data ?? []
  const canManage = project?.permissions?.manage_members ?? project?.my_role === 'OWNER'

  useDocumentTitle(project ? `${project.name} · Команда` : 'Команда проекта')

  if (projectQuery.isPending || membersQuery.isPending) {
    return (
      <div className="flex flex-col gap-5">
        <Skeleton className="h-28 rounded-card" />
        <Skeleton className="h-96 rounded-card" />
      </div>
    )
  }

  if (project === null || projectQuery.isError || membersQuery.isError) {
    const unavailable = membersQuery.error instanceof ApiError && membersQuery.error.isNotFound
    return (
      <EmptyState
        icon={<Icon name="alert" className="size-5" />}
        title={unavailable ? 'Командный доступ пока не подключён' : 'Не удалось открыть команду'}
        description={
          unavailable
            ? 'Раздел появится после подключения командного API.'
            : toUserMessage(projectQuery.error ?? membersQuery.error)
        }
        action={
          <Link to={`/projects/${projectId}`}>
            <Button variant="secondary">К проекту</Button>
          </Link>
        }
      />
    )
  }

  const handleError = (error: unknown) => {
    setActionError(toUserMessage(error))
    if (error instanceof ApiError && error.status === 403) {
      void projectQuery.refetch()
      void membersQuery.refetch()
    }
  }

  return (
    <div className="flex flex-1 flex-col gap-6 lg:gap-8">
      <ProjectHeader project={project} tab="members" eyebrow={`${members.length} участников`} />
      <div className="grid items-start gap-5 @4xl:grid-cols-[minmax(0,1fr)_minmax(16rem,22rem)]">
        <section className="overflow-hidden rounded-card border border-line bg-surface/70 shadow-card">
          <div className="border-b border-line px-5 py-4">
            <h2 className="text-sm font-semibold">Участники</h2>
            <p className="mt-1 text-xs text-subtle">Доступ к требованиям и результатам проекта</p>
          </div>
          <ul className="divide-y divide-line">
            {members.map((member) => (
              <li
                key={member.user_id}
                className="flex flex-wrap items-center gap-3 px-5 py-4 transition-colors hover:bg-raised/30"
              >
                <div className="flex size-10 shrink-0 items-center justify-center rounded-full border border-bone/25 bg-bone-soft/30 font-semibold text-bone">
                  {(member.display_name || member.email).slice(0, 1).toUpperCase()}
                </div>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">
                    {member.display_name || member.email}
                  </p>
                  <p className="truncate text-xs text-subtle">{member.email}</p>
                </div>
                {canManage && member.role !== 'OWNER' ? (
                  <div className="flex items-center gap-2">
                    <select
                      aria-label={`Роль ${member.email}`}
                      value={member.role}
                      disabled={actions.changeRole.isPending}
                      onChange={(event) => {
                        setActionError(null)
                        actions.changeRole.mutate(
                          {
                            userId: member.user_id,
                            role: event.target.value as 'EDITOR' | 'VIEWER',
                          },
                          { onError: handleError },
                        )
                      }}
                      className="h-9 rounded-field border border-line bg-surface px-2 text-xs text-fg focus:border-bone focus:outline-none"
                    >
                      <option value="EDITOR">Редактор</option>
                      <option value="VIEWER">Наблюдатель</option>
                    </select>
                    <Button
                      size="sm"
                      variant="subtle"
                      onClick={() => {
                        setActionError(null)
                        actions.remove.mutate(member.user_id, { onError: handleError })
                      }}
                      disabled={actions.remove.isPending}
                    >
                      Удалить
                    </Button>
                  </div>
                ) : (
                  <span className="rounded-full border border-line px-2.5 py-1 text-xs text-muted">
                    {roleNames[member.role]}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </section>
        <aside className="rounded-card border border-line bg-raised/30 p-5">
          <p className="eyebrow">Ваша роль</p>
          <h2 className="mt-2 text-xl font-semibold">{roleNames[project.my_role ?? 'VIEWER']}</h2>
          <p className="mt-3 text-sm leading-relaxed text-muted">
            Редактор может менять требования и запускать анализ. Наблюдатель изучает результаты и
            скачивает доступные файлы.
          </p>
          {canManage ? (
            <form
              className="mt-6 flex flex-col gap-3 border-t border-line pt-5"
              onSubmit={(event) => {
                event.preventDefault()
                setActionError(null)
                actions.add.mutate(
                  { email: email.trim(), role },
                  { onSuccess: () => setEmail(''), onError: handleError },
                )
              }}
            >
              <label htmlFor="member-email" className="text-sm font-medium">
                Добавить участника
              </label>
              <Input
                id="member-email"
                type="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                placeholder="name@example.com"
                required
              />
              <select
                aria-label="Роль нового участника"
                value={role}
                onChange={(event) => setRole(event.target.value as 'EDITOR' | 'VIEWER')}
                className="h-11 rounded-field border border-line bg-surface px-3 text-sm text-fg focus:border-bone focus:outline-none"
              >
                <option value="EDITOR">Редактор</option>
                <option value="VIEWER">Наблюдатель</option>
              </select>
              <Button type="submit" loading={actions.add.isPending} disabled={!email.trim()}>
                Добавить в проект
              </Button>
            </form>
          ) : null}
          {actionError ? (
            <p role="alert" className="mt-3 text-xs text-danger">
              {actionError}
            </p>
          ) : null}
        </aside>
      </div>
    </div>
  )
}
