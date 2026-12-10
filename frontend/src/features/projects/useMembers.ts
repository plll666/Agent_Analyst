import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { queryKeys } from '../../lib/queryKeys'
import { addMember, changeMemberRole, fetchMembers, removeMember } from './membersApi'

export function useMembers(projectId: string) {
  return useQuery({
    queryKey: queryKeys.members(projectId),
    queryFn: () => fetchMembers(projectId),
    enabled: projectId !== '',
    retry: false,
  })
}

export function useMemberActions(projectId: string) {
  const client = useQueryClient()
  const refresh = () => {
    void client.invalidateQueries({ queryKey: queryKeys.members(projectId) })
    void client.invalidateQueries({ queryKey: queryKeys.projects })
  }
  return {
    add: useMutation({
      mutationFn: (payload: { email: string; role: 'EDITOR' | 'VIEWER' }) =>
        addMember(projectId, payload.email, payload.role),
      onSuccess: refresh,
    }),
    changeRole: useMutation({
      mutationFn: (payload: { userId: string; role: 'EDITOR' | 'VIEWER' }) =>
        changeMemberRole(projectId, payload.userId, payload.role),
      onSuccess: refresh,
    }),
    remove: useMutation({
      mutationFn: (userId: string) => removeMember(projectId, userId),
      onSuccess: refresh,
    }),
  }
}
