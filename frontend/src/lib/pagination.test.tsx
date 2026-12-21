import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { expect, it, vi } from 'vitest'

import { usePagedCollection } from './pagination'

it('загружает следующую страницу по запросу и обнаруживает изменения коллеги', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  let fresh = false
  const queryFn = vi.fn(async (cursor: string | null) =>
    cursor === null
      ? { items: [{ id: fresh ? 'new' : 'first' }], next_cursor: 'older' }
      : { items: [{ id: 'older' }], next_cursor: null },
  )
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  try {
    const { result } = renderHook(
      () => usePagedCollection({ queryKey: ['pages'], queryFn, enabled: true }),
      { wrapper },
    )
    await waitFor(() => expect(result.current.data).toEqual([{ id: 'first' }]))
    expect(queryFn).toHaveBeenCalledTimes(1)
    await act(async () => result.current.fetchNextPage())
    await waitFor(() => expect(result.current.data).toEqual([{ id: 'first' }, { id: 'older' }]))
    fresh = true
    await act(async () => vi.advanceTimersByTimeAsync(10000))
    await waitFor(() => expect(result.current.data?.[0]?.id).toBe('new'))
    expect(result.current.hasNextPage).toBe(false)
  } finally {
    client.clear()
    vi.useRealTimers()
  }
})
