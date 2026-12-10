import { apiRequest, HTTP_METHODS } from '../../lib/apiClient'
import { decodeCollection, decodeProjectMember, decodeVoid } from '../../lib/decode'
import type { ProjectMember } from '../../types/api'

const path = (projectId: string) => `/projects/${projectId}/members`

export const fetchMembers = (projectId: string): Promise<ProjectMember[]> =>
  apiRequest(path(projectId), decodeCollection(decodeProjectMember))

export const addMember = (
  projectId: string,
  email: string,
  role: 'EDITOR' | 'VIEWER',
): Promise<ProjectMember> =>
  apiRequest(path(projectId), decodeProjectMember, {
    method: HTTP_METHODS.post,
    body: { email, role },
  })

export const changeMemberRole = (
  projectId: string,
  userId: string,
  role: 'EDITOR' | 'VIEWER',
): Promise<ProjectMember> =>
  apiRequest(`${path(projectId)}/${userId}`, decodeProjectMember, {
    method: HTTP_METHODS.patch,
    body: { role },
  })

export const removeMember = (projectId: string, userId: string): Promise<void> =>
  apiRequest(`${path(projectId)}/${userId}`, decodeVoid, { method: HTTP_METHODS.delete })
