import { useCallback, useEffect, useRef, useState } from 'react'

export interface GraphViewPreferences {
  scale: number | null
  scrollLeft: number
  scrollTop: number
  nodeId: string | null
  edgeId: string | null
  step: number
  pathIndex: number
  focusPath: boolean
  compact: boolean
  expandedChains: string[]
  pathOnly: boolean
  pathTargetId: string | null
}

interface GraphPreferences {
  version: 1
  mode: 'trace' | 'full'
  propertyId: string | null
  views: Record<string, GraphViewPreferences>
}

export const DEFAULT_GRAPH_VIEW: GraphViewPreferences = {
  scale: null,
  scrollLeft: 0,
  scrollTop: 0,
  nodeId: null,
  edgeId: null,
  step: 0,
  pathIndex: 0,
  focusPath: true,
  compact: true,
  expandedChains: [],
  pathOnly: false,
  pathTargetId: null,
}

const defaults = (): GraphPreferences => ({
  version: 1,
  mode: 'trace',
  propertyId: null,
  views: {},
})
const idOrNull = (value: unknown) =>
  typeof value === 'string' && value.length <= 512 ? value : null
const numberIn = (value: unknown, minimum: number, maximum: number, fallback: number) =>
  typeof value === 'number' && Number.isFinite(value)
    ? Math.max(minimum, Math.min(maximum, value))
    : fallback

function readPreferences(key: string): GraphPreferences {
  try {
    const raw = localStorage.getItem(key)
    if (!raw || raw.length > 200000) return defaults()
    const saved = JSON.parse(raw) as Partial<GraphPreferences>
    if (!saved || saved.version !== 1 || !saved.views || typeof saved.views !== 'object')
      return defaults()
    return {
      version: 1,
      mode: saved.mode === 'full' ? 'full' : 'trace',
      propertyId: idOrNull(saved.propertyId),
      views: Object.fromEntries(
        Object.entries(saved.views)
          .slice(-100)
          .flatMap(([id, data]) => {
            if (!data || typeof data !== 'object') return []
            return [
              [
                id,
                {
                  scale: data.scale == null ? null : numberIn(data.scale, 0.2, 2, 1),
                  scrollLeft: numberIn(data.scrollLeft, 0, 10000000, 0),
                  scrollTop: numberIn(data.scrollTop, 0, 10000000, 0),
                  nodeId: idOrNull(data.nodeId),
                  edgeId: idOrNull(data.edgeId),
                  step: Math.floor(numberIn(data.step, 0, 100000, 0)),
                  pathIndex: Math.floor(numberIn(data.pathIndex, 0, 31, 0)),
                  focusPath: data.focusPath !== false,
                  compact: data.compact !== false,
                  expandedChains: Array.isArray(data.expandedChains)
                    ? data.expandedChains
                        .filter((id): id is string => typeof id === 'string' && id.length <= 512)
                        .slice(0, 200)
                    : [],
                  pathOnly: data.pathOnly === true,
                  pathTargetId: idOrNull(data.pathTargetId),
                },
              ],
            ]
          }),
      ),
    }
  } catch {
    return defaults()
  }
}

export function useGraphPreferences(key: string) {
  const [preferences, setPreferences] = useState(() => readPreferences(key))
  const latest = useRef(preferences)
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null)
  const dirty = useRef(false)

  const flush = useCallback(() => {
    if (pending.current !== null) clearTimeout(pending.current)
    pending.current = null
    if (!dirty.current) return
    try {
      localStorage.setItem(key, JSON.stringify(latest.current))
    } catch {
      return
    } finally {
      dirty.current = false
    }
  }, [key])

  useEffect(() => {
    const save = () => flush()
    const hidden = () => {
      if (document.visibilityState === 'hidden') save()
    }
    window.addEventListener('pagehide', save)
    document.addEventListener('visibilitychange', hidden)
    return () => {
      window.removeEventListener('pagehide', save)
      document.removeEventListener('visibilitychange', hidden)
      save()
    }
  }, [flush])

  const commit = useCallback(
    (next: GraphPreferences, notify = true) => {
      latest.current = next
      dirty.current = true
      if (notify) setPreferences(next)
      pending.current ??= setTimeout(flush, 150)
    },
    [flush],
  )
  const updateMeta = useCallback(
    (patch: Partial<Pick<GraphPreferences, 'mode' | 'propertyId'>>) =>
      commit({ ...latest.current, ...patch }),
    [commit],
  )
  const updateView = useCallback(
    (
      viewKey: string,
      patch:
        | Partial<GraphViewPreferences>
        | ((view: GraphViewPreferences) => Partial<GraphViewPreferences>),
      notify = true,
    ) => {
      const current = latest.current.views[viewKey] ?? DEFAULT_GRAPH_VIEW
      const views = {
        ...latest.current.views,
        [viewKey]: { ...current, ...(typeof patch === 'function' ? patch(current) : patch) },
      }
      commit({ ...latest.current, views }, notify)
    },
    [commit],
  )
  return { preferences, updateMeta, updateView }
}
