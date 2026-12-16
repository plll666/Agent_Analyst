export const queryKeys = {
  session: ['session'] as const,
  profileSummary: ['profile-summary'] as const,
  projects: ['projects'] as const,
  project: (projectId: string) => ['projects', projectId] as const,
  members: (projectId: string) => ['projects', projectId, 'members'] as const,
  importCapabilities: (projectId: string) =>
    ['projects', projectId, 'import-capabilities'] as const,
  artifacts: (projectId: string, verificationId: string) =>
    ['projects', projectId, 'verifications', verificationId, 'artifacts'] as const,
  artifactContent: (artifactId: string) => ['artifacts', artifactId, 'content'] as const,
  requirements: (projectId: string) => ['projects', projectId, 'requirements'] as const,
  models: (projectId: string) => ['projects', projectId, 'models'] as const,
  verifications: (projectId: string) => ['projects', projectId, 'verifications'] as const,
  analysisEvents: (projectId: string, verificationId: string) =>
    ['projects', projectId, 'verifications', verificationId, 'events'] as const,
  llmCapabilities: ['llm-capabilities'] as const,
}

export const sessionKey = queryKeys.session
