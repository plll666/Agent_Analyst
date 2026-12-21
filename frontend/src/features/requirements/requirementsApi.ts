import { API_BASE_URL, apiRequest, apiUpload, HTTP_METHODS } from '../../lib/apiClient'
import {
  decodeCollection,
  decodeImportCapabilities,
  decodeRequirement,
  decodeRequirementImport,
} from '../../lib/decode'
import type {
  Requirement,
  RequirementImport,
  RequirementImportCapabilities,
  RequirementPayload,
} from '../../types/api'
import { fetchPage } from '../../lib/pagination'
import { ApiError } from '../../lib/errors'

const requirementsPath = (projectId: string): string => `/projects/${projectId}/requirements`

export const fetchRequirements = (projectId: string): Promise<Requirement[]> =>
  apiRequest(requirementsPath(projectId), decodeCollection(decodeRequirement))

export const fetchRequirementPage = (
  projectId: string,
  cursor: string | null,
  signal: AbortSignal,
) => fetchPage(requirementsPath(projectId), decodeRequirement, cursor, signal)

export const createRequirement = (
  projectId: string,
  payload: RequirementPayload,
): Promise<Requirement> =>
  apiRequest(requirementsPath(projectId), decodeRequirement, {
    method: HTTP_METHODS.post,
    body: payload,
  })

export const importRequirementFile = (projectId: string, file: File): Promise<RequirementImport> =>
  apiUpload(`/projects/${projectId}/requirement-imports`, file, decodeRequirementImport)

export const fetchImportCapabilities = (
  projectId: string,
): Promise<RequirementImportCapabilities> =>
  apiRequest(`/projects/${projectId}/requirement-imports/capabilities`, decodeImportCapabilities)

export const fetchRequirementImport = (
  projectId: string,
  importId: string,
): Promise<RequirementImport> =>
  apiRequest(`/projects/${projectId}/requirement-imports/${importId}`, decodeRequirementImport)

export async function downloadRequirementSource(
  projectId: string,
  importId: string,
  filename: string,
): Promise<void> {
  const response = await fetch(
    `${API_BASE_URL}/projects/${projectId}/requirement-imports/${importId}/file`,
    { credentials: 'include' },
  )
  if (!response.ok)
    throw new ApiError(response.status, 'DOWNLOAD_ERROR', 'Не удалось скачать исходный файл')
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const restoreRequirement = (
  projectId: string,
  versionId: string,
  baseRequirementId: string,
): Promise<Requirement> =>
  apiRequest(`${requirementsPath(projectId)}/${versionId}/restore`, decodeRequirement, {
    method: HTTP_METHODS.post,
    body: { base_requirement_id: baseRequirementId },
    idempotencyKey: crypto.randomUUID(),
  })
