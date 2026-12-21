import { QueryClient, QueryClientProvider, type InfiniteData } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiRequest } from '../../lib/apiClient'
import type { CollectionPage } from '../../lib/pagination'
import { queryKeys } from '../../lib/queryKeys'
import type { Requirement, Verification } from '../../types/api'
import { FixProposalPanel } from './FixProposalPanel'
import type { Proposal } from './fixProposalApi'

vi.mock('../../lib/apiClient', () => ({ apiRequest: vi.fn(), HTTP_METHODS: { post: 'POST' } }))
const requirement: Requirement = {
  id: 'v1',
  project_id: 'chat',
  version: 1,
  raw_text: 'Исходный текст',
  is_current: true,
  created_at: '2026-12-20T00:00:00Z',
}
const verification = {
  id: 'source',
  status: 'PROPERTY_VIOLATED',
  requirement_id: 'v1',
} as Verification
const proposal: Proposal = {
  id: 'fix',
  candidate_sha256: 'sha256:' + 'a'.repeat(64),
  source_verification_id: 'source',
  source_requirement_id: 'v1',
  status: 'READY',
  edits: [{ original_text: 'Исходный текст', replacement_text: 'Исправленный текст' }],
  explanation: 'Отмена должна снимать согласование.',
  behavioral_change: 'Исполнение после отмены запрещено.',
  assumptions: [],
  question: null,
  validation_verification_id: null,
  candidate_text: 'Исправленный текст',
  property_id: 'P1',
  is_stale: false,
  can_accept: false,
  accepted_requirement_id: null,
}
function setup(item: Proposal | null, canEdit = true) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  })
  client.setQueryData(queryKeys.requirements('chat'), {
    pages: [{ items: [requirement], next_cursor: null }],
    pageParams: [null],
  })
  vi.mocked(apiRequest).mockImplementation(async (path) => {
    if (path.includes('/verifications') && !path.includes('/fix-proposals'))
      return { id: 'candidate', status: 'PROPERTY_HOLDS' }
    return item ? [item] : []
  })
  render(
    <QueryClientProvider client={client}>
      <FixProposalPanel
        projectId="chat"
        verification={verification}
        currentRequirement={requirement}
        canEdit={canEdit}
      />
    </QueryClientProvider>,
  )
  return client
}
beforeEach(() => vi.resetAllMocks())
describe('предложение исправления', () => {
  it('показывает автоматически появившуюся правку без обновления страницы', async () => {
    setup(null)
    expect(await screen.findByText(/Агент подготовит/)).toBeInTheDocument()
    vi.mocked(apiRequest).mockResolvedValue([proposal])
    expect(await screen.findByText('Исправленный текст', {}, { timeout: 3500 })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Проверить кандидата' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Принять новую версию' })).not.toBeInTheDocument()
  })
  it('принимает проверенную правку и сразу обновляет версии', async () => {
    const client = setup({
      ...proposal,
      status: 'VALIDATED',
      can_accept: true,
      validation_verification_id: 'candidate',
      intent_review: { status: 'PRESERVED', explanation: 'Запрет сохранён.' },
    })
    const button = await screen.findByRole('button', { name: 'Принять новую версию' })
    const saved: Requirement = {
      ...requirement,
      id: 'v2',
      version: 2,
      raw_text: 'Исправленный текст',
      origin: 'AGENT_FIX',
    }
    const request = vi.mocked(apiRequest).getMockImplementation()!
    vi.mocked(apiRequest).mockImplementation(async (...args) =>
      args[0].endsWith('/accept') ? saved : request(...args),
    )
    await userEvent.click(button)
    await waitFor(() =>
      expect(
        client.getQueryData<InfiniteData<CollectionPage<Requirement>>>(
          queryKeys.requirements('chat'),
        )?.pages[0]?.items[0]?.id,
      ).toBe('v2'),
    )
    expect(
      client
        .getQueryData<InfiniteData<CollectionPage<Requirement>>>(queryKeys.requirements('chat'))
        ?.pages.flatMap((page) => page.items)
        .find((item) => item.id === 'v1')?.is_current,
    ).toBe(false)
  })
  it('скрывает действия для устаревшей правки и наблюдателя', async () => {
    setup({ ...proposal, is_stale: true }, false)
    expect(await screen.findByText(/Постановка уже изменилась/)).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
  it('блокирует принятие при изменении смысла', async () => {
    setup({
      ...proposal,
      status: 'VALIDATED',
      can_accept: false,
      intent_review: { status: 'CHANGED', explanation: 'Правило ослаблено.' },
    })
    expect(await screen.findByText('Проверка завершена')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Принять новую версию' })).not.toBeInTheDocument()
  })
  it('после ручной правки открывает нового непроверенного кандидата', async () => {
    setup({
      ...proposal,
      status: 'VALIDATED',
      can_accept: true,
      validation_verification_id: 'candidate',
      intent_review: { status: 'PRESERVED', explanation: 'Проверено.' },
    })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Редактировать предложение' }))
    expect(screen.queryByRole('button', { name: 'Принять новую версию' })).not.toBeInTheDocument()
    const editor = screen.getByRole('textbox', { name: 'Текст кандидата' })
    await user.clear(editor)
    await user.type(editor, 'Ручной кандидат')
    const child = {
      ...proposal,
      id: 'revision',
      parent_proposal_id: 'fix',
      candidate_text: 'Ручной кандидат',
    }
    const original = vi.mocked(apiRequest).getMockImplementation()!
    vi.mocked(apiRequest).mockImplementation(async (...args) =>
      args[0].endsWith('/revisions')
        ? child
        : args[0].includes('source_verification_id=')
          ? [child, proposal]
          : original(...args),
    )
    await user.click(screen.getByRole('button', { name: 'Сохранить кандидата' }))
    expect(await screen.findByRole('button', { name: 'Проверить кандидата' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Принять новую версию' })).not.toBeInTheDocument()
    expect(apiRequest).toHaveBeenCalledWith(
      '/projects/chat/fix-proposals/fix/revisions',
      expect.any(Function),
      expect.objectContaining({
        body: {
          candidate_text: 'Ручной кандидат',
          base_candidate_sha256: 'sha256:' + 'a'.repeat(64),
        },
      }),
    )
  })
  it('прекращает опрос пустого списка предложений', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const client = setup(null)
    try {
      await act(async () => {
        for (let index = 0; index < 35; index++) await vi.advanceTimersByTimeAsync(2000)
      })
      const requests = vi.mocked(apiRequest).mock.calls.length
      expect(requests).toBeLessThanOrEqual(30)
      expect(requests).toBeGreaterThan(1)
      await act(async () => vi.advanceTimersByTimeAsync(120000))
      expect(apiRequest).toHaveBeenCalledTimes(requests)
    } finally {
      client.clear()
      vi.useRealTimers()
    }
  })
})
