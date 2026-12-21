import { useInfiniteQuery, type QueryKey } from '@tanstack/react-query'

import { apiRequest } from './apiClient'
import type { Decoder } from './decode'
import { decodeCollection, DecodeError } from './decode'

export interface CollectionPage<T> {
  items: T[]
  next_cursor: string | null
}

export function fetchPage<T>(
  path: string,
  decode: Decoder<T>,
  cursor: string | null,
  signal?: AbortSignal,
): Promise<CollectionPage<T>> {
  const params = new URLSearchParams({ limit: '30' })
  if (cursor !== null) params.set('before', cursor)
  return apiRequest(
    `${path}?${params}`,
    (value) => {
      const items = decodeCollection(decode)(value)
      const next = (value as Record<string, unknown>)['next_cursor'] ?? null
      if (next !== null && typeof next !== 'string') throw new DecodeError('Некорректный курсор')
      return { items, next_cursor: next }
    },
    signal ? { signal } : {},
  )
}

export function usePagedCollection<T extends { id: string }>({
  queryKey,
  queryFn,
  enabled,
  pollInterval = 10000,
}: {
  queryKey: QueryKey
  queryFn: (cursor: string | null, signal: AbortSignal) => Promise<CollectionPage<T>>
  enabled: boolean
  pollInterval?: number | ((items: T[]) => number)
}) {
  const query = useInfiniteQuery({
    queryKey,
    queryFn: ({ pageParam, signal }) => queryFn(pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    enabled,
    refetchInterval: (state) =>
      typeof pollInterval === 'number'
        ? pollInterval
        : pollInterval(state.state.data?.pages.flatMap((page) => page.items) ?? []),
  })
  const items = query.data?.pages.flatMap((page) => page.items)
  return {
    ...query,
    data:
      items === undefined ? undefined : [...new Map(items.map((item) => [item.id, item])).values()],
  }
}
