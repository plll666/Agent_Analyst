import { API_BASE_URL, apiRequest } from '../../lib/apiClient'
import { decodeArtifact, decodeArtifactContent, decodeCollection } from '../../lib/decode'
import { ApiError } from '../../lib/errors'
import type { Artifact, ArtifactContent } from '../../types/api'

const path = (projectId: string, verificationId: string) =>
  `/projects/${projectId}/verifications/${verificationId}/artifacts`

export const fetchArtifacts = (projectId: string, verificationId: string): Promise<Artifact[]> =>
  apiRequest(path(projectId, verificationId), decodeCollection(decodeArtifact))

export const fetchArtifactContent = (
  projectId: string,
  verificationId: string,
  artifactId: string,
): Promise<ArtifactContent> =>
  apiRequest(`${path(projectId, verificationId)}/${artifactId}/content`, decodeArtifactContent)

export async function downloadArtifact(
  projectId: string,
  verificationId: string,
  artifact: Artifact,
): Promise<void> {
  const response = await fetch(
    `${API_BASE_URL}${path(projectId, verificationId)}/${artifact.id}/file`,
    { credentials: 'include' },
  )
  if (!response.ok)
    throw new ApiError(
      response.status,
      'DOWNLOAD_ERROR',
      'Не удалось скачать файл. Попробуйте ещё раз.',
    )
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = artifact.filename
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
