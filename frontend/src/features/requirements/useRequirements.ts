import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { useToast } from '../../lib/toastContext'
import { queryKeys } from '../../lib/queryKeys'
import type { Requirement, RequirementPayload } from '../../types/api'
import {
  createRequirement,
  fetchImportCapabilities,
  fetchRequirements,
  importRequirementFile,
} from './requirementsApi'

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
  return useQuery({
    queryKey: queryKeys.requirements(projectId),
    queryFn: () => fetchRequirements(projectId),
    enabled: projectId !== '',
  })
}

export function useSaveRequirement(projectId: string) {
  const queryClient = useQueryClient()
  const { push } = useToast()

  return useMutation({
    mutationFn: (payload: RequirementPayload) => createRequirement(projectId, payload),
    onSuccess: (requirement) => {
      const alreadyExists = (
        queryClient.getQueryData<Requirement[]>(queryKeys.requirements(projectId)) ?? []
      ).some((version) => version.id === requirement.id)
      void queryClient.invalidateQueries({ queryKey: queryKeys.requirements(projectId) })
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
