import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { Button } from '../../components/Button'
import { apiRequest } from '../../lib/apiClient'
import { cn } from '../../lib/cn'
import { decodeCollection, DecodeError } from '../../lib/decode'
import { toUserMessage } from '../../lib/errors'
import type { ModelState } from '../../types/api'

interface PropertyChoice {
  id: string
  property_id: string
  model_version_id: string
  build_index: number
  result: { counterexample: unknown }
}

interface GraphNode {
  id: string
  state: ModelState
  is_initial: boolean
}
interface GraphEdge {
  id: string
  source: string
  target: string
  transition_name: string
  description: string | null
  source_reference: string | null
}
interface TraceStep {
  number: number
  node_id: string
  edge_id: string | null
  changed_variables: string[]
}
interface ProcessGraph {
  nodes: GraphNode[]
  edges: GraphEdge[]
  truncated?: boolean
  truncation_reason?: string | null
}
interface TraceGraph {
  nodes: GraphNode[]
  edges: GraphEdge[]
  trace_steps: TraceStep[]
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

const position = (index: number, total: number) => {
  const columns = Math.min(6, Math.max(1, Math.ceil(Math.sqrt(total))))
  return { x: 84 + (index % columns) * 150, y: 66 + Math.floor(index / columns) * 128 }
}

export function ProcessMap({
  projectId,
  modelId,
  verificationId,
  propertyResultsEnabled,
}: {
  projectId: string
  modelId: string
  verificationId: string
  propertyResultsEnabled: boolean
}) {
  const [mode, setMode] = useState<'trace' | 'full'>('trace')
  const [selectedPropertyId, setSelectedPropertyId] = useState<string | null>(null)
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
  const reset = () => {
    setStep(0)
    setPlaying(false)
    setSelectedNodeId(null)
    setSelectedEdgeId(null)
  }
  const [step, setStep] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [scale, setScale] = useState(1)
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const trace = useQuery({
    queryKey: ['trace-graph', projectId, verificationId, selectedResultId],
    queryFn: () =>
      apiRequest(
        `/projects/${projectId}/verifications/${verificationId}/counterexample-graph${selectedResultId ? `?property_result_id=${encodeURIComponent(selectedResultId)}` : ''}`,
        decodeTrace,
      ),
    enabled: !propertyResultsEnabled || properties.isSuccess,
    retry: false,
  })
  const full = useQuery({
    queryKey: ['process-graph', projectId, selectedModelId],
    queryFn: () =>
      apiRequest(
        `/projects/${projectId}/models/${selectedModelId}/process-graph?max_nodes=200&max_edges=500`,
        decodeGraph,
      ),
    enabled: mode === 'full',
    retry: false,
  })
  const graph = mode === 'trace' ? trace.data : full.data
  const steps = trace.data?.trace_steps ?? []
  const active = steps[Math.min(step, steps.length - 1)]
  const selectedEdge =
    graph?.edges.find((edge) => edge.id === selectedEdgeId) ??
    graph?.edges.find((edge) => edge.id === active?.edge_id) ??
    null
  const activeNode =
    graph?.nodes.find((node) => node.id === selectedNodeId) ??
    trace.data?.nodes.find((node) => node.id === active?.node_id) ??
    null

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
  }, [playing, steps.length])

  const rows = Math.ceil(
    (graph?.nodes.length ?? 0) /
      Math.min(6, Math.max(1, Math.ceil(Math.sqrt(graph?.nodes.length ?? 1)))),
  )
  const width = Math.min(6, Math.max(1, Math.ceil(Math.sqrt(graph?.nodes.length ?? 1)))) * 150 + 20
  const height = Math.max(200, rows * 128 + 30)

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
            onClick={() => setMode('trace')}
          >
            Трасса
          </Button>
          <Button
            size="sm"
            variant={mode === 'full' ? 'primary' : 'secondary'}
            onClick={() => setMode('full')}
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
              setSelectedPropertyId(event.target.value)
              reset()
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
      {(mode === 'trace' ? trace : full).isPending ? (
        <p className="mt-5 text-sm text-subtle">Строим карту…</p>
      ) : (mode === 'trace' ? trace : full).isError ? (
        <div className="mt-5 flex items-center gap-3">
          <p className="text-sm text-danger">
            {toUserMessage((mode === 'trace' ? trace : full).error)}
          </p>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void (mode === 'trace' ? trace.refetch() : full.refetch())}
          >
            Повторить
          </Button>
        </div>
      ) : !graph?.nodes.length ? (
        <p className="mt-5 text-sm text-subtle">Для этого результата нет карты состояний.</p>
      ) : (
        <>
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1">
              <Button
                size="sm"
                variant="subtle"
                onClick={() => setScale((value) => Math.max(0.5, value - 0.2))}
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
            </div>
            {steps.length > 0 && (
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  variant="subtle"
                  onClick={() => setStep(Math.max(0, step - 1))}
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
                  onClick={() => setStep(Math.min(steps.length - 1, step + 1))}
                  disabled={step === steps.length - 1}
                >
                  Вперёд
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => setPlaying((value) => !value)}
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
          <div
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
            <svg
              width={width * scale}
              height={height * scale}
              viewBox={`0 0 ${width} ${height}`}
              role="img"
              aria-label="Состояния и переходы процесса"
            >
              <defs>
                <marker
                  id="process-arrow"
                  markerWidth="8"
                  markerHeight="8"
                  refX="6"
                  refY="4"
                  orient="auto"
                >
                  <path d="M0 0 L8 4 L0 8" fill="#718394" />
                </marker>
              </defs>
              {graph.edges.map((edge) => {
                const fromIndex = graph.nodes.findIndex((node) => node.id === edge.source)
                const toIndex = graph.nodes.findIndex((node) => node.id === edge.target)
                if (fromIndex < 0 || toIndex < 0) return null
                const from = position(fromIndex, graph.nodes.length)
                const to = position(toIndex, graph.nodes.length)
                const activeEdge = edge.id === active?.edge_id
                const stroke = activeEdge ? '#e9bf89' : '#718394'
                const distance = Math.hypot(to.x - from.x, to.y - from.y) || 1
                const dx = (to.x - from.x) / distance
                const dy = (to.y - from.y) / distance
                return (
                  <g
                    key={edge.id}
                    data-graph-interactive
                    onClick={() => setSelectedEdgeId(edge.id)}
                    className="cursor-pointer"
                  >
                    {edge.source === edge.target ? (
                      <path
                        className="transition-colors duration-300 motion-reduce:transition-none"
                        d={`M ${from.x - 20} ${from.y - 20} C ${from.x - 70} ${from.y - 80}, ${from.x + 70} ${from.y - 80}, ${from.x + 20} ${from.y - 20}`}
                        fill="none"
                        stroke={stroke}
                        strokeWidth={activeEdge ? 3 : 1.5}
                        markerEnd="url(#process-arrow)"
                      />
                    ) : (
                      <line
                        className="transition-colors duration-300 motion-reduce:transition-none"
                        x1={from.x + dx * 30}
                        y1={from.y + dy * 30}
                        x2={to.x - dx * 34}
                        y2={to.y - dy * 34}
                        stroke={stroke}
                        strokeWidth={activeEdge ? 3 : 1.5}
                        markerEnd="url(#process-arrow)"
                      />
                    )}
                    <line
                      x1={from.x}
                      y1={from.y}
                      x2={to.x}
                      y2={to.y}
                      stroke="transparent"
                      strokeWidth="18"
                    />
                  </g>
                )
              })}
              {graph.nodes.map((node, index) => {
                const pos = position(index, graph.nodes.length)
                const activeNode = node.id === (selectedNodeId ?? active?.node_id)
                return (
                  <g
                    key={node.id}
                    data-graph-interactive
                    className="cursor-pointer"
                    onClick={() => setSelectedNodeId(node.id)}
                  >
                    <circle
                      className="transition-colors duration-300 motion-reduce:transition-none"
                      cx={pos.x}
                      cy={pos.y}
                      r="29"
                      fill={activeNode ? '#e9bf89' : '#23303d'}
                      stroke={node.is_initial ? '#9cc9a1' : '#718394'}
                      strokeWidth={activeNode ? 3 : 1.5}
                    />
                    <text
                      x={pos.x}
                      y={pos.y + 4}
                      textAnchor="middle"
                      fill={activeNode ? '#10151c' : '#d9e2e9'}
                      fontSize="12"
                    >
                      S{index + 1}
                    </text>
                  </g>
                )
              })}
            </svg>
          </div>
          <div className="mt-4 grid gap-3 @lg:grid-cols-2">
            <div className="rounded-field border border-line bg-surface px-4 py-3">
              <p className="eyebrow">Шаг {active?.number ?? '—'} · значения</p>
              {activeNode ? (
                <dl className="mt-2 space-y-1">
                  {Object.entries(activeNode.state).map(([name, value]) => (
                    <div key={name} className="flex justify-between gap-3 text-xs">
                      <dt
                        className={cn(
                          'font-mono',
                          active?.changed_variables.includes(name) ? 'text-bone' : 'text-subtle',
                        )}
                      >
                        {name}
                      </dt>
                      <dd className="font-mono text-fg">{String(value)}</dd>
                    </div>
                  ))}
                </dl>
              ) : (
                <p className="mt-2 text-xs text-subtle">Выберите шаг трассы</p>
              )}
            </div>
            <div className="rounded-field border border-line bg-surface px-4 py-3">
              <p className="eyebrow">Переход</p>
              <p className="mt-2 text-sm font-medium">
                {selectedEdge?.transition_name ?? 'Начальное состояние'}
              </p>
              {selectedEdge?.description && (
                <p className="mt-2 text-xs text-muted">{selectedEdge.description}</p>
              )}
              {selectedEdge?.source_reference && (
                <blockquote className="mt-3 border-l-2 border-bone/50 pl-3 text-xs text-muted">
                  {selectedEdge.source_reference}
                </blockquote>
              )}
            </div>
          </div>
          {steps.length > 0 && (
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
