import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

import { Button } from '../../components/Button'
import { apiRequest } from '../../lib/apiClient'
import { cn } from '../../lib/cn'
import { decodeCollection, DecodeError } from '../../lib/decode'
import { toUserMessage } from '../../lib/errors'
import { queryKeys } from '../../lib/queryKeys'
import { ProcessGraphCanvas } from './ProcessGraphCanvas'
import { ProcessNodeDetails } from './ProcessNodeDetails'
import { layoutProcessGraph } from './processGraphLayout'
import type { ProcessGraph, TraceGraph, TraceStep } from './processGraphTypes'
import { pathsToOutcome } from './processGraphPaths'
import { presentProcessGraph } from './processGraphPresentation'
import { DEFAULT_GRAPH_VIEW, useGraphPreferences } from './useGraphPreferences'
import type { GraphRoute } from './processGraphPaths'
import type { GraphViewPreferences } from './useGraphPreferences'

const EMPTY_STEPS: TraceStep[] = []

interface PropertyChoice {
  id: string
  property_id: string
  model_version_id: string
  build_index: number
  result: { counterexample: unknown }
}

const decodeGraph = (value: unknown): ProcessGraph => {
  if (
    !value ||
    typeof value !== 'object' ||
    !('nodes' in value) ||
    !('edges' in value) ||
    !Array.isArray(value.nodes) ||
    !Array.isArray(value.edges)
  )
    throw new Error('Некорректная карта процесса')
  return value as ProcessGraph
}

const decodeTrace = (value: unknown): TraceGraph => {
  const graph = decodeGraph(value)
  if (
    !value ||
    typeof value !== 'object' ||
    !('trace_steps' in value) ||
    !Array.isArray(value.trace_steps)
  )
    throw new Error('Некорректная трасса')
  const trace = value as TraceGraph
  return {
    ...graph,
    trace_steps: trace.trace_steps.map((step) => ({
      ...step,
      changed_variables: Array.isArray(step.changed_variables)
        ? step.changed_variables
        : Object.keys(step.changed_variables ?? {}),
    })),
  }
}

interface ProcessMapProps {
  projectId: string
  modelId: string
  verificationId: string
  propertyResultsEnabled: boolean
}

export function ProcessMap(props: ProcessMapProps) {
  const client = useQueryClient()
  const userId = client.getQueryData<{ id: string } | null>(queryKeys.session)?.id ?? 'local'
  const storageKey = `process-map:v1:${userId}:${props.projectId}:${props.verificationId}`
  return <ProcessMapWorkspace key={storageKey} {...props} storageKey={storageKey} />
}

function ProcessMapWorkspace({
  projectId,
  modelId,
  verificationId,
  propertyResultsEnabled,
  storageKey,
}: ProcessMapProps & { storageKey: string }) {
  const { preferences, updateMeta, updateView } = useGraphPreferences(storageKey)
  const mode = preferences.mode
  const setMode = (mode: 'trace' | 'full') => updateMeta({ mode })
  const selectedPropertyId = preferences.propertyId
  const setSelectedPropertyId = (propertyId: string) => updateMeta({ propertyId })
  const viewport = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null)
  const properties = useQuery({
    queryKey: ['property-results', verificationId],
    queryFn: () =>
      apiRequest(
        `/projects/${projectId}/verifications/${verificationId}/property-results`,
        decodeCollection((value): PropertyChoice => {
          if (!value || typeof value !== 'object' || !('id' in value) || !('result' in value))
            throw new DecodeError('Некорректный результат свойства')
          return value as PropertyChoice
        }),
      ),
    enabled: propertyResultsEnabled,
    retry: false,
  })
  const selectedProperty =
    properties.data?.find((item) => item.id === selectedPropertyId) ??
    properties.data?.find(
      (item) => item.model_version_id === modelId && item.result.counterexample,
    ) ??
    properties.data?.find((item) => item.model_version_id === modelId) ??
    properties.data?.[0]
  const selectedModelId = selectedProperty?.model_version_id ?? modelId
  const selectedResultId = selectedProperty?.id
  const viewKey = JSON.stringify([selectedModelId, selectedResultId ?? null, mode])
  const view = preferences.views[viewKey] ?? DEFAULT_GRAPH_VIEW
  const patchView = (
    patch:
      | Partial<GraphViewPreferences>
      | ((current: GraphViewPreferences) => Partial<GraphViewPreferences>),
  ) => updateView(viewKey, patch)
  const [playing, setPlaying] = useState(false)
  const restored = useRef<{ key: string; element: HTMLDivElement } | null>(null)
  const setStep = useCallback(
    (next: number | ((step: number) => number)) =>
      updateView(viewKey, (current) => ({
        step: typeof next === 'function' ? next(current.step) : next,
      })),
    [updateView, viewKey],
  )
  const setSelectedNodeId = (nodeId: string | null) => patchView({ nodeId })
  const setSelectedEdgeId = (edgeId: string | null) => patchView({ edgeId })
  const reset = () => {
    setPlaying(false)
    patchView({
      step: 0,
      nodeId: null,
      edgeId: null,
      pathIndex: 0,
      focusPath: true,
      pathOnly: false,
      pathTargetId: null,
    })
  }
  const trace = useQuery({
    queryKey: ['trace-graph', 3, projectId, verificationId, selectedResultId],
    queryFn: () =>
      apiRequest(
        `/projects/${projectId}/verifications/${verificationId}/counterexample-graph${selectedResultId ? `?property_result_id=${encodeURIComponent(selectedResultId)}` : ''}`,
        decodeTrace,
      ),
    enabled: mode === 'trace' && (!propertyResultsEnabled || properties.isSuccess),
    retry: false,
  })
  const full = useQuery({
    queryKey: ['process-graph', 3, projectId, selectedModelId],
    queryFn: () =>
      apiRequest(
        `/projects/${projectId}/models/${selectedModelId}/process-graph?max_nodes=200&max_edges=500`,
        decodeGraph,
      ),
    enabled: mode === 'full' && (!propertyResultsEnabled || properties.isSuccess),
    retry: false,
  })
  const graphQuery = mode === 'trace' ? trace : full
  const metadataError = propertyResultsEnabled && properties.isError
  const graph = graphQuery.data
  const steps = trace.data?.trace_steps ?? EMPTY_STEPS
  const step = Math.min(view.step, Math.max(0, steps.length - 1))
  const selectedNodeId = graph?.nodes.some((node) => node.id === view.nodeId) ? view.nodeId : null
  const selectedEdgeId = graph?.edges.some((edge) => edge.id === view.edgeId) ? view.edgeId : null
  const active = mode === 'trace' ? steps[Math.min(step, steps.length - 1)] : undefined
  const incoming = graph?.edges.filter((edge) => edge.target === selectedNodeId) ?? []
  const selectedEdge =
    graph?.edges.find((edge) => edge.id === selectedEdgeId) ??
    (selectedNodeId
      ? incoming.length === 1
        ? incoming[0]
        : null
      : graph?.edges.find((edge) => edge.id === active?.edge_id)) ??
    null
  const activeNode =
    graph?.nodes.find((node) => node.id === selectedNodeId) ??
    graph?.nodes.find((node) => node.id === active?.node_id) ??
    null

  const outcomeNode = view.pathOnly
    ? (graph?.nodes.find((node) => node.id === view.pathTargetId && node.is_terminal) ?? activeNode)
    : activeNode
  const routes = useMemo(() => {
    if (!graph || !outcomeNode?.is_terminal) return { paths: [], hasMore: false }
    if (mode === 'trace') {
      const end = steps.findIndex((item) => item.node_id === outcomeNode.id)
      if (end < 0) return { paths: [], hasMore: false }
      const prefix = steps.slice(0, end + 1)
      const path: GraphRoute = {
        nodeIds: prefix.map((item) => item.node_id),
        edgeIds: prefix.flatMap((item) => (item.edge_id ? [item.edge_id] : [])),
      }
      return { paths: [path], hasMore: false }
    }
    return pathsToOutcome(graph, outcomeNode.id)
  }, [graph, outcomeNode, mode, steps])
  const pathIndex = Math.min(view.pathIndex, Math.max(0, routes.paths.length - 1))
  const route = routes.paths[pathIndex]
  const pathOnly = view.pathOnly && Boolean(route)
  const displayGraph = useMemo(
    () =>
      graph
        ? presentProcessGraph(graph, {
            compact: mode === 'full' && view.compact,
            expanded: view.expandedChains,
            path: pathOnly ? route : undefined,
          })
        : undefined,
    [graph, mode, view.compact, view.expandedChains, pathOnly, route],
  )
  const focusedPath = useMemo(() => {
    if ((!view.focusPath && !pathOnly) || !route || !displayGraph) return undefined
    const ids = new Set(route.nodeIds)
    return {
      nodeIds: displayGraph.nodes
        .filter(
          (node) =>
            ids.has(node.original_id ?? node.id) ||
            node.collapsed?.node_ids.some((id) => ids.has(id)),
        )
        .map((node) => node.id),
      edgeIds: displayGraph.edges
        .filter((edge) => route.edgeIds.includes(edge.original_id ?? edge.id))
        .map((edge) => edge.id),
    }
  }, [view.focusPath, pathOnly, route, displayGraph])
  const cameraKey = pathOnly
    ? JSON.stringify([viewKey, 'path', outcomeNode?.id, pathIndex])
    : view.compact && view.expandedChains.length > 0
      ? JSON.stringify([viewKey, 'expanded', view.expandedChains])
      : !view.compact
        ? JSON.stringify([viewKey, 'unfolded'])
        : viewKey
  const camera = preferences.views[cameraKey] ?? DEFAULT_GRAPH_VIEW
  const scale = camera.scale ?? 1
  const setScale = (next: number | ((scale: number) => number)) =>
    updateView(cameraKey, (current) => ({
      scale: typeof next === 'function' ? next(current.scale ?? 1) : next,
    }))

  const layout = useQuery({
    queryKey: ['process-layout', 3, displayGraph],
    queryFn: ({ signal }) => layoutProcessGraph(displayGraph!, signal),
    enabled: Boolean(displayGraph?.nodes.length),
    staleTime: Infinity,
    retry: false,
  })

  useEffect(() => {
    if (
      !playing ||
      steps.length < 2 ||
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    )
      return
    const timer = window.setInterval(
      () => setStep((current) => (current >= steps.length - 1 ? 0 : current + 1)),
      1100,
    )
    return () => window.clearInterval(timer)
  }, [playing, steps.length, setStep])

  const fit = () => {
    const available = viewport.current?.clientWidth ?? 0
    if (layout.data && available > 0) {
      setScale(
        Math.min(
          1,
          Math.max(0.2, Math.min((available - 24) / layout.data.width, 500 / layout.data.height)),
        ),
      )
    }
  }

  useLayoutEffect(() => {
    const element = viewport.current
    if (
      !layout.data ||
      !element ||
      (restored.current?.key === cameraKey && restored.current.element === element)
    )
      return
    if (camera.scale === null) {
      const available = element.clientWidth
      const scale =
        available > 0
          ? Math.min(
              1,
              Math.max(
                0.2,
                pathOnly
                  ? Math.max(0.8, (available - 24) / layout.data.width)
                  : Math.min((available - 24) / layout.data.width, 500 / layout.data.height),
              ),
            )
          : 1
      updateView(cameraKey, { scale })
      return
    }
    element.scrollLeft = camera.scrollLeft
    element.scrollTop = camera.scrollTop
    restored.current = { key: cameraKey, element }
  }, [
    layout.data,
    cameraKey,
    camera.scale,
    camera.scrollLeft,
    camera.scrollTop,
    pathOnly,
    updateView,
  ])

  return (
    <section className="rounded-card border border-line bg-raised/20 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="eyebrow">Карта процесса</h3>
          <p className="mt-1 text-xs text-subtle">Состояния и переходы выбранной модели</p>
        </div>
        <div className="flex gap-2">
          <Button
            size="sm"
            variant={mode === 'trace' ? 'primary' : 'secondary'}
            onClick={() => {
              setPlaying(false)
              setMode('trace')
            }}
          >
            Трасса
          </Button>
          <Button
            size="sm"
            variant={mode === 'full' ? 'primary' : 'secondary'}
            onClick={() => {
              setPlaying(false)
              setMode('full')
            }}
          >
            Вся карта
          </Button>
        </div>
      </div>
      {properties.data?.length ? (
        <label className="mt-4 flex flex-wrap items-center gap-3 text-xs text-subtle">
          Свойство и сборка
          <select
            aria-label="Свойство карты"
            className="rounded-field border border-line bg-surface px-3 py-2 text-fg"
            value={selectedResultId ?? ''}
            onChange={(event) => {
              setPlaying(false)
              setSelectedPropertyId(event.target.value)
            }}
          >
            {properties.data.map((item) => (
              <option key={item.id} value={item.id}>
                {item.property_id} · сборка {item.build_index}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {mode === 'full' && full.data?.truncated && (
        <p className="mt-4 rounded-field border border-warning/30 px-3 py-2 text-xs text-muted">
          Карта усечена по лимиту {full.data.truncation_reason ?? 'размера'}; это не меняет
          результат формальной проверки.
        </p>
      )}
      {graphQuery.isPending && !metadataError ? (
        <p className="mt-5 text-sm text-subtle">Строим карту…</p>
      ) : metadataError || graphQuery.isError ? (
        <div className="mt-5 flex items-center gap-3">
          <p className="text-sm text-danger">
            {toUserMessage(metadataError ? properties.error : graphQuery.error)}
          </p>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void (metadataError ? properties.refetch() : graphQuery.refetch())}
          >
            Повторить
          </Button>
        </div>
      ) : !graph?.nodes.length ? (
        <div className="mt-5 flex flex-wrap items-center gap-3">
          <p className="text-sm text-subtle">
            {mode === 'trace'
              ? 'Для этого результата нет трассы контрпримера.'
              : 'Для этого результата нет карты состояний.'}
          </p>
          {mode === 'trace' && (
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                setPlaying(false)
                setMode('full')
              }}
            >
              Показать всю карту
            </Button>
          )}
        </div>
      ) : layout.isPending ? (
        <p className="mt-5 text-sm text-subtle">Размещаем ветви и переходы…</p>
      ) : layout.isError || !layout.data ? (
        <div className="mt-5 flex items-center gap-3">
          <p className="text-sm text-danger">Не удалось разместить карту процесса.</p>
          <Button size="sm" variant="secondary" onClick={() => void layout.refetch()}>
            Повторить
          </Button>
        </div>
      ) : (
        <>
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1">
              <Button
                size="sm"
                variant="subtle"
                onClick={() => setScale((value) => Math.max(0.2, value - 0.2))}
                aria-label="Уменьшить карту"
              >
                −
              </Button>
              <span className="w-12 text-center font-mono text-xs text-subtle">
                {Math.round(scale * 100)}%
              </span>
              <Button
                size="sm"
                variant="subtle"
                onClick={() => setScale((value) => Math.min(2, value + 0.2))}
                aria-label="Увеличить карту"
              >
                +
              </Button>
              <Button size="sm" variant="subtle" onClick={fit}>
                Уместить
              </Button>
              {mode === 'full' && !pathOnly && (
                <Button
                  size="sm"
                  variant="subtle"
                  onClick={() =>
                    patchView({
                      compact: !view.compact || view.expandedChains.length > 0,
                      expandedChains: [],
                    })
                  }
                >
                  {view.compact && view.expandedChains.length === 0
                    ? 'Развернуть цепочки'
                    : 'Свернуть цепочки'}
                </Button>
              )}
            </div>
            {mode === 'trace' && steps.length > 0 && (
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  variant="subtle"
                  onClick={() => {
                    setPlaying(false)
                    setSelectedNodeId(null)
                    setSelectedEdgeId(null)
                    setStep(Math.max(0, step - 1))
                  }}
                  disabled={step === 0}
                >
                  Назад
                </Button>
                <span className="font-mono text-xs text-bone">
                  {step + 1} / {steps.length}
                </span>
                <Button
                  size="sm"
                  variant="subtle"
                  onClick={() => {
                    setPlaying(false)
                    setSelectedNodeId(null)
                    setSelectedEdgeId(null)
                    setStep(Math.min(steps.length - 1, step + 1))
                  }}
                  disabled={step === steps.length - 1}
                >
                  Вперёд
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setSelectedNodeId(null)
                    setSelectedEdgeId(null)
                    setPlaying((value) => !value)
                  }}
                  disabled={window.matchMedia('(prefers-reduced-motion: reduce)').matches}
                >
                  {playing ? 'Пауза' : 'Пуск'}
                </Button>
                <Button size="sm" variant="subtle" onClick={reset}>
                  Сброс
                </Button>
              </div>
            )}
          </div>
          {outcomeNode?.is_terminal && (
            <div className="mt-3 flex flex-wrap items-center gap-3 rounded-field border border-bone/25 bg-bone-soft/10 px-4 py-3">
              <p className="text-xs text-muted">
                {routes.paths.length === 0
                  ? 'Путь к исходу отсутствует в показанном фрагменте.'
                  : mode === 'trace'
                    ? 'Путь из сохранённой трассы'
                    : 'Кратчайший путь к исходу на этой карте'}
              </p>
              {routes.paths.length > 1 && (
                <label className="flex items-center gap-2 text-xs text-muted">
                  <span>Маршрут</span>
                  <select
                    aria-label="Путь к исходу"
                    className="rounded-field border border-line bg-surface px-2 py-1.5 text-fg"
                    value={pathIndex}
                    onChange={(event) =>
                      patchView({ pathIndex: Number(event.target.value), focusPath: true })
                    }
                  >
                    {routes.paths.map((path, index) => (
                      <option key={index} value={index}>
                        Путь {index + 1} из {routes.paths.length}
                        {routes.hasMore ? '+' : ''} · {path.edgeIds.length} переходов
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {routes.paths.length > 0 && (
                <Button
                  size="sm"
                  variant={pathOnly ? 'secondary' : 'primary'}
                  onClick={() => {
                    setPlaying(false)
                    patchView({ pathOnly: !pathOnly, pathTargetId: outcomeNode.id })
                  }}
                >
                  {pathOnly ? 'Вернуться к карте' : 'Показать путь отдельно'}
                </Button>
              )}
              {routes.paths.length > 0 && !pathOnly && (
                <Button
                  size="sm"
                  variant="subtle"
                  onClick={() => patchView({ focusPath: !view.focusPath })}
                >
                  {view.focusPath ? 'Убрать подсветку' : 'Подсветить путь'}
                </Button>
              )}
            </div>
          )}
          <div
            key={cameraKey}
            ref={viewport}
            onScroll={(event) => {
              if (
                restored.current?.key !== cameraKey ||
                restored.current.element !== event.currentTarget
              )
                return
              updateView(
                cameraKey,
                {
                  scrollLeft: event.currentTarget.scrollLeft,
                  scrollTop: event.currentTarget.scrollTop,
                },
                false,
              )
            }}
            className="mt-3 max-h-[34rem] touch-none overflow-auto rounded-field border border-line bg-[#10151c]"
            onPointerDown={(event) => {
              if ((event.target as Element).closest('[data-graph-interactive]')) return
              const el = event.currentTarget
              drag.current = {
                x: event.clientX,
                y: event.clientY,
                left: el.scrollLeft,
                top: el.scrollTop,
              }
              el.setPointerCapture(event.pointerId)
            }}
            onPointerMove={(event) => {
              const start = drag.current
              if (start) {
                event.currentTarget.scrollLeft = start.left + start.x - event.clientX
                event.currentTarget.scrollTop = start.top + start.y - event.clientY
              }
            }}
            onPointerUp={() => {
              drag.current = null
            }}
            onPointerCancel={() => {
              drag.current = null
            }}
            aria-label="Граф состояний"
          >
            <ProcessGraphCanvas
              graph={displayGraph!}
              layout={layout.data}
              scale={scale}
              activeNodeId={
                displayGraph?.nodes.find(
                  (node) =>
                    (node.step_number && !selectedNodeId
                      ? node.step_number === step + 1
                      : (node.original_id ?? node.id) === (selectedNodeId ?? active?.node_id)) ||
                    node.collapsed?.node_ids.includes(selectedNodeId ?? active?.node_id ?? ''),
                )?.id
              }
              activeEdgeId={
                displayGraph?.edges.find(
                  (edge) => (edge.original_id ?? edge.id) === active?.edge_id,
                )?.id
              }
              selectedEdgeId={
                displayGraph?.edges.find((edge) => (edge.original_id ?? edge.id) === selectedEdgeId)
                  ?.id ?? null
              }
              focusedPath={focusedPath}
              traceEndId={mode === 'trace' ? steps.at(-1)?.node_id : undefined}
              onNodeSelect={(node) => {
                setPlaying(false)
                if (node.collapsed) {
                  patchView({
                    expandedChains: [...view.expandedChains, node.id],
                    nodeId: node.collapsed.node_ids[0] ?? null,
                    edgeId: null,
                  })
                } else {
                  if (pathOnly && mode === 'trace' && node.step_number)
                    setStep(node.step_number - 1)
                  patchView({
                    nodeId: pathOnly && mode === 'trace' ? null : (node.original_id ?? node.id),
                    edgeId: null,
                    ...(pathOnly ? {} : { pathIndex: 0 }),
                    focusPath: true,
                  })
                }
              }}
              onEdgeSelect={(edge) => {
                setPlaying(false)
                const originalId = edge.original_id ?? edge.id
                const target = displayGraph?.nodes.find((node) => node.id === edge.target)
                if (pathOnly && mode === 'trace' && target?.step_number)
                  setStep(target.step_number - 1)
                patchView({
                  edgeId: originalId,
                  nodeId:
                    pathOnly && mode === 'trace'
                      ? null
                      : (graph.edges.find((item) => item.id === originalId)?.target ?? null),
                  ...(pathOnly ? {} : { pathIndex: 0 }),
                  focusPath: true,
                })
              }}
            />
          </div>
          <p className="mt-3 text-xs text-subtle">
            {pathOnly
              ? `Показан только выбранный путь: ${route?.nodeIds.length ?? 0} состояний. `
              : `На карте ${displayGraph?.nodes.length ?? 0} блоков из ${graph.nodes.length} состояний. Нажмите цепочку, чтобы раскрыть её. `}
            Метки на концах ветвей описывают исход процесса. Проверенные свойства показаны в отчёте.
          </p>
          <ProcessNodeDetails graph={graph} node={activeNode} edge={selectedEdge} active={active} />
          {mode === 'trace' && steps.length > 0 && (
            <div className="mt-4 flex flex-wrap gap-1" aria-label="Шаги трассы">
              {steps.map((item, index) => (
                <button
                  key={`${item.number}-${index}`}
                  type="button"
                  onClick={() => {
                    setStep(index)
                    setSelectedNodeId(null)
                    setSelectedEdgeId(null)
                  }}
                  className={cn(
                    'size-8 rounded-full border font-mono text-xs transition-colors',
                    index === step
                      ? 'border-bone bg-bone-soft/30 text-bone'
                      : 'border-line text-subtle hover:text-fg',
                  )}
                >
                  {item.number}
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  )
}
