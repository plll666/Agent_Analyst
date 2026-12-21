import { useEffect, useRef, useState } from 'react'

import type { Requirement } from '../../types/api'

interface Draft {
  text: string
  baseId: string | null
  baseline: string
  sourceImportId: string | null
  sourceFilename: string | null
  importedText: string | null
  importWarnings: string[]
  pageCount: number | null
}

const freshDraft = (requirement: Requirement | null): Draft => ({
  text: requirement?.raw_text ?? '',
  baseId: requirement?.id ?? null,
  baseline: requirement?.raw_text ?? '',
  sourceImportId: requirement?.source_import_id ?? null,
  sourceFilename: null,
  importedText: null,
  importWarnings: [],
  pageCount: null,
})

const changed = (draft: Draft) =>
  draft.text.trim() !== draft.baseline.trim() || draft.importedText !== null

function readDraft(key: string, requirement: Requirement | null): Draft {
  try {
    const stored = JSON.parse(sessionStorage.getItem(key) ?? 'null') as {
      draft?: Draft
      savedAt?: number
    } | null
    const draft = stored?.draft
    if (
      draft &&
      typeof stored.savedAt === 'number' &&
      Date.now() - stored.savedAt < 86400000 &&
      typeof draft.text === 'string' &&
      typeof draft.baseline === 'string' &&
      draft.text.length <= 200000 &&
      (draft.baseId === null || typeof draft.baseId === 'string') &&
      (draft.sourceImportId === null || typeof draft.sourceImportId === 'string') &&
      (draft.sourceFilename === null || typeof draft.sourceFilename === 'string') &&
      (draft.importedText === null || typeof draft.importedText === 'string') &&
      (draft.pageCount === null || Number.isInteger(draft.pageCount)) &&
      Array.isArray(draft.importWarnings) &&
      draft.importWarnings.every((warning) => typeof warning === 'string')
    )
      return draft
  } catch {
    return freshDraft(requirement)
  }
  return freshDraft(requirement)
}

export function useRequirementDraft(
  key: string,
  requirement: Requirement | null,
  editable: boolean,
) {
  const [draft, setDraft] = useState(() =>
    editable ? readDraft(key, requirement) : freshDraft(requirement),
  )
  const observedRequirement = useRef(requirement?.id ?? null)
  const hasChanges = editable && changed(draft)
  const [storageFailed, setStorageFailed] = useState(false)

  useEffect(() => {
    const sourceId = requirement?.id ?? null
    if (observedRequirement.current === sourceId) return
    observedRequirement.current = sourceId
    setDraft((previous) => (changed(previous) ? previous : freshDraft(requirement)))
  }, [requirement])

  useEffect(() => {
    if (!editable) return
    try {
      if (hasChanges) sessionStorage.setItem(key, JSON.stringify({ draft, savedAt: Date.now() }))
      else sessionStorage.removeItem(key)
      setStorageFailed(false)
    } catch {
      setStorageFailed(true)
    }
  }, [draft, editable, hasChanges, key])

  useEffect(() => {
    if (!hasChanges) return
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [hasChanges])

  return {
    draft,
    setDraft,
    hasChanges,
    storageFailed,
    reset: (saved: Requirement | null) => setDraft(freshDraft(saved)),
  }
}
