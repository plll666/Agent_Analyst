import { useMutation, useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query'

import type { CollectionPage } from '../../lib/pagination'
import { useToast } from '../../lib/toastContext'
import { queryKeys } from '../../lib/queryKeys'
import type { Requirement, RequirementPayload } from '../../types/api'
import {
  createRequirement,
  fetchImportCapabilities,
  fetchRequirementPage,
  importRequirementFile,
} from './requirementsApi'
import { usePagedCollection } from '../../lib/pagination'
import { publishRequirement } from './requirementCache'

export function useImportCapabilities(projectId: string) {
  return useQuery({
    queryKey: queryKeys.importCapabilities(projectId),
    queryFn: () => fetchImportCapabilities(projectId),
    enabled: projectId !== '',
    retry: false,
    staleTime: 300000,
  })
}

export function useRequirements(projectId: string) {
  return usePagedCollection({
    queryKey: queryKeys.requirements(projectId),
    queryFn: (cursor, signal) => fetchRequirementPage(projectId, cursor, signal),
    enabled: projectId !== '',
  })
}

export function useSaveRequirement(projectId: string) {
  const queryClient = useQueryClient()
  const { push } = useToast()

  return useMutation({
    mutationFn: (payload: RequirementPayload) => createRequirement(projectId, payload),
    onSuccess: async (requirement) => {
      const alreadyExists = (
        queryClient
          .getQueryData<InfiniteData<CollectionPage<Requirement>>>(
            queryKeys.requirements(projectId),
          )
          ?.pages.flatMap((page) => page.items) ?? []
      ).some((version) => version.id === requirement.id)
      await publishRequirement(queryClient, projectId, requirement)
      push({
        tone: 'success',
        title: alreadyExists ? 'Текст уже сохранён' : `Версия ${requirement.version} сохранена`,
        description: alreadyExists
          ? 'Новая версия не создавалась'
          : 'Прежний текст остался в истории',
      })
    },
  })
}

export function useImportRequirement(projectId: string) {
  return useMutation({ mutationFn: (file: File) => importRequirementFile(projectId, file) })
}
