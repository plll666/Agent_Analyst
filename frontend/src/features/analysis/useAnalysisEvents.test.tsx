import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { queryKeys } from '../../lib/queryKeys'
import type { AnalysisEvent, AnalysisEventPage, Verification } from '../../types/api'
import { fetchAnalysisEvents } from './analysisApi'
import { useAnalysisEvents } from './useAnalysisEvents'

vi.mock('./analysisApi', () => ({ fetchAnalysisEvents: vi.fn() }))

const event = (seq: number): AnalysisEvent => ({
  seq,
  verification_id: 'run',
  schema_version: 1,
  occurred_at: '2026-12-21T00:00:00Z',
  type: seq === 1201 ? 'run.finished' : 'stage.updated',
  data: {},
})

it('читает все страницы завершённого прогона и продолжает с последнего курсора', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(fetchAnalysisEvents).mockImplementation(async (_, __, cursor = 0) => {
    const end = Math.min(cursor + 500, 1201)
    return {
      items: Array.from({ length: end - cursor }, (_, i) => event(cursor + i + 1)),
      next_after_seq: end,
      has_more: end < 1201,
    }
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const run = { id: 'run', status: 'PROPERTY_HOLDS', execution_status: 'COMPLETED' } as Verification
  const { result } = renderHook(() => useAnalysisEvents('chat', run), { wrapper })
  await waitFor(() => expect(result.current.events).toHaveLength(1201))
  expect(result.current.events.at(-1)?.type).toBe('run.finished')
  expect(vi.mocked(fetchAnalysisEvents).mock.calls.map((call) => call[2])).toEqual([0, 500, 1000])
  await act(async () =>
    client.invalidateQueries({ queryKey: queryKeys.analysisEvents('chat', 'run') }),
  )
  expect(vi.mocked(fetchAnalysisEvents).mock.calls.at(-1)?.[2]).toBe(1201)
  expect(
    client.getQueryData<AnalysisEventPage>(queryKeys.analysisEvents('chat', 'run'))?.items,
  ).toHaveLength(1201)
})

describe('некорректный курсор', () => {
  it('останавливает догрузку вместо бесконечного цикла', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.mocked(fetchAnalysisEvents).mockResolvedValue({
      items: [],
      next_after_seq: 0,
      has_more: true,
    })
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    )
    const { result } = renderHook(
      () =>
        useAnalysisEvents('chat', {
          id: 'run',
          status: 'PROPERTY_HOLDS',
          execution_status: 'COMPLETED',
        } as Verification),
      { wrapper },
    )
    await waitFor(() => expect(result.current.isUnavailable).toBe(true))
  })
})
