import type { InfiniteData, QueryClient } from '@tanstack/react-query'

import { queryKeys } from '../../lib/queryKeys'
import type { CollectionPage } from '../../lib/pagination'
import type { Requirement } from '../../types/api'

type RequirementPages = InfiniteData<CollectionPage<Requirement>, string | null>

export async function publishRequirement(
  client: QueryClient,
  projectId: string,
  requirement: Requirement,
): Promise<void> {
  const queryKey = queryKeys.requirements(projectId)
  await client.cancelQueries({ queryKey })
  client.setQueryData<RequirementPages>(queryKey, (data) => {
    const pages = data?.pages ?? [{ items: [], next_cursor: null }]
    const latestVersion = Math.max(
      requirement.version,
      ...pages.flatMap((page) => page.items.map((item) => item.version)),
    )
    return {
      pageParams: data?.pageParams ?? [null],
      pages: pages.map((page, index) => ({
        ...page,
        items: [
          ...(index === 0 ? [requirement] : []),
          ...page.items.filter((item) => item.id !== requirement.id),
        ]
          .map((item) => ({ ...item, is_current: item.version === latestVersion }))
          .sort((left, right) => right.version - left.version),
      })),
    }
  })
  void client.invalidateQueries({ queryKey })
  void client.invalidateQueries({ queryKey: queryKeys.project(projectId), exact: true })
  void client.invalidateQueries({ queryKey: queryKeys.profileSummary })
}
