import { QueryClient, QueryClientProvider, type InfiniteData } from '@tanstack/react-query'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { CollectionPage } from '../../lib/pagination'
import { queryKeys } from '../../lib/queryKeys'
import { ToastContext } from '../../lib/toastContext'
import type { Requirement } from '../../types/api'
import { RequirementWorkspace } from './RequirementWorkspace'
import { useRequirements } from './useRequirements'
import { publishRequirement } from './requirementCache'
import { createRequirement, fetchRequirementPage, restoreRequirement } from './requirementsApi'

vi.mock('@gsap/react', () => ({ useGSAP: () => {} }))
vi.mock('./requirementsApi', () => ({
  createRequirement: vi.fn(),
  fetchRequirementPage: vi.fn(),
  restoreRequirement: vi.fn(),
  fetchImportCapabilities: vi.fn().mockResolvedValue({
    formats: ['txt', 'docx', 'pdf'],
    max_file_bytes: 10485760,
  }),
  fetchRequirementImport: vi.fn(),
  importRequirementFile: vi.fn(),
  downloadRequirementSource: vi.fn(),
}))

const version = (number: number, current = true): Requirement => ({
  id: `v${number}`,
  project_id: 'chat',
  version: number,
  raw_text: `Текст версии ${number}`,
  is_current: current,
  created_at: '2026-12-19T10:00:00Z',
})

function Workspace() {
  const { data = [] } = useRequirements('chat')
  return (
    <RequirementWorkspace
      projectId="chat"
      versions={data}
      project={{
        id: 'chat',
        name: 'DAG',
        description: null,
        created_at: '',
        updated_at: '',
      }}
    />
  )
}

function setup(versions: Requirement[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  })
  client.setQueryData(queryKeys.requirements('chat'), {
    pages: [{ items: versions, next_cursor: null }],
    pageParams: [null],
  })
  let finishRefresh!: (items: Requirement[]) => void
  vi.mocked(fetchRequirementPage).mockImplementation(
    () =>
      new Promise((resolve) => {
        finishRefresh = (items) => resolve({ items, next_cursor: null })
      }),
  )
  render(
    <QueryClientProvider client={client}>
      <ToastContext.Provider value={{ push: vi.fn() }}>
        <Workspace />
      </ToastContext.Provider>
    </QueryClientProvider>,
  )
  return {
    client,
    refresh: async (items: Requirement[]) => {
      await act(async () => finishRefresh(items))
    },
  }
}

beforeEach(() => {
  sessionStorage.clear()
  vi.clearAllMocks()
})

describe('обновление истории без перезагрузки', () => {
  it('показывает первую и следующую сохранённые версии до завершения повторного GET', async () => {
    const user = userEvent.setup()
    const { refresh } = setup([])
    vi.mocked(createRequirement).mockResolvedValueOnce(version(1)).mockResolvedValueOnce(version(2))
    await user.type(screen.getByRole('textbox', { name: 'Текст требования' }), 'Текст версии 1')
    await user.click(screen.getByRole('button', { name: 'Сохранить версию 1' }))
    expect(await screen.findByRole('button', { name: /Версия 1.*Текущая/ })).toBeVisible()
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).toHaveValue('Текст версии 1')
    await refresh([version(1)])
    await user.clear(screen.getByRole('textbox', { name: 'Текст требования' }))
    await user.type(screen.getByRole('textbox', { name: 'Текст требования' }), 'Текст версии 2')
    await user.click(screen.getByRole('button', { name: 'Сохранить как версию 2' }))
    expect(await screen.findByRole('button', { name: /Версия 2.*Текущая/ })).toBeVisible()
    expect(screen.getByRole('button', { name: /Версия 1/ })).not.toHaveTextContent('Текущая')
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).toHaveValue('Текст версии 2')
    expect(screen.getByRole('button', { name: 'Сохранить как версию 3' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: /Версия 1/ }))
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).toHaveValue('Текст версии 1')
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).toHaveAttribute('readonly')
    await refresh([version(2), version(1, false)])
  })

  it('сразу открывает новую версию после восстановления исторического текста', async () => {
    const user = userEvent.setup()
    const restored = { ...version(3), raw_text: 'Текст версии 1' }
    const { refresh } = setup([version(2), version(1, false)])
    vi.mocked(restoreRequirement).mockResolvedValueOnce(restored)
    await user.click(screen.getByRole('button', { name: /Версия 1/ }))
    await user.click(screen.getByRole('button', { name: 'Создать новую версию из этого текста' }))
    expect(await screen.findByRole('button', { name: /Версия 3.*Текущая/ })).toBeVisible()
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).toHaveValue('Текст версии 1')
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).not.toHaveAttribute(
      'readonly',
    )
    expect(screen.getByRole('button', { name: 'Сохранить как версию 4' })).toBeDisabled()
    await refresh([restored, version(2, false), version(1, false)])
  })

  it('не дублирует версию и не делает старый ответ текущим', async () => {
    const { client, refresh } = setup([version(3), version(2, false)])
    await act(async () => publishRequirement(client, 'chat', version(2)))
    expect(screen.getByRole('button', { name: /Версия 3.*Текущая/ })).toBeVisible()
    expect(
      client
        .getQueryData<InfiniteData<CollectionPage<Requirement>>>(queryKeys.requirements('chat'))
        ?.pages.flatMap((page) => page.items.map((item) => item.id)),
    ).toEqual(['v3', 'v2'])
    expect(screen.getByRole('button', { name: /Версия 2/ })).not.toHaveTextContent('Текущая')
    await refresh([version(3), version(2, false)])
  })

  it('сохраняет базовую версию черновика при изменении серверной версии', async () => {
    const user = userEvent.setup()
    const { client } = setup([version(1)])
    const editor = screen.getByRole('textbox', { name: 'Текст требования' })
    await user.type(editor, ' моя правка')
    await act(async () =>
      client.setQueryData(queryKeys.requirements('chat'), {
        pages: [{ items: [version(2), version(1, false)], next_cursor: null }],
        pageParams: [null],
      }),
    )
    expect(editor).toHaveValue('Текст версии 1 моя правка')
    expect(await screen.findByRole('alert')).toHaveTextContent('Кто-то сохранил новую версию')
    expect(screen.getByRole('button', { name: 'Сохранить как версию 3' })).toBeDisabled()
    expect(createRequirement).not.toHaveBeenCalled()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await user.click(screen.getByText('Показать новую серверную версию 2'))
    await user.click(screen.getByRole('button', { name: 'Сохранять поверх этой версии' }))
    vi.mocked(createRequirement).mockResolvedValueOnce({
      ...version(3),
      raw_text: 'Текст версии 1 моя правка',
    })
    await user.click(screen.getByRole('button', { name: 'Сохранить как версию 3' }))
    expect(createRequirement).toHaveBeenCalledWith(
      'chat',
      expect.objectContaining({ base_requirement_id: 'v2' }),
    )
  })

  it('восстанавливает черновик после просмотра исторической версии', async () => {
    const user = userEvent.setup()
    setup([version(2), version(1, false)])
    await user.type(screen.getByRole('textbox', { name: 'Текст требования' }), ' черновик')
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    await user.click(screen.getByRole('button', { name: /Версия 1/ }))
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).toHaveValue(
      'Текст версии 2 черновик',
    )
    confirm.mockReturnValue(true)
    await user.click(screen.getByRole('button', { name: /Версия 1/ }))
    await user.click(screen.getByRole('button', { name: 'Вернуться к текущей версии' }))
    expect(screen.getByRole('textbox', { name: 'Текст требования' })).toHaveValue(
      'Текст версии 2 черновик',
    )
  })
})
