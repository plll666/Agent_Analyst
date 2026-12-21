import { cn } from '../../lib/cn'
import { outcomeTransitions } from './processGraphDetails'
import type { GraphEdge, GraphNode, ProcessGraph, TraceStep } from './processGraphTypes'

export function ProcessNodeDetails({
  graph,
  node,
  edge,
  active,
}: {
  graph: ProcessGraph
  node: GraphNode | null
  edge: GraphEdge | null
  active: TraceStep | undefined
}) {
  const causes = node?.is_terminal ? outcomeTransitions(graph, node) : []
  const incoming = graph.edges.filter((item) => item.target === node?.id)
  const evidence = causes.length > 0 ? causes : incoming
  const index = graph.nodes.findIndex((item) => item.id === node?.id)
  return (
    <>
      {node?.is_terminal && (
        <section
          aria-label="Исход ветви"
          className="mt-4 rounded-field border border-line bg-surface px-4 py-4"
        >
          <h4
            className={cn(
              'text-sm font-semibold',
              node.outcome?.kind === 'error'
                ? 'text-danger'
                : node.outcome?.kind === 'success'
                  ? 'text-success'
                  : 'text-fg',
            )}
          >
            {node.outcome?.label ?? 'Конечное состояние'}
          </h4>
          <p className="mt-2 text-xs text-muted">
            {node.outcome?.reason ?? 'В этом состоянии нет доступных переходов модели.'}
          </p>
          <h5 className="mt-4 text-xs font-medium text-fg">
            {causes.length > 0 ? 'Переходы, задающие этот исход' : 'Переходы к конечному состоянию'}
          </h5>
          {evidence.length > 0
            ? evidence.map((item) => (
                <div key={item.id} className="mt-3 border-t border-line pt-3">
                  <p className="text-xs font-medium text-fg">{item.transition_name}</p>
                  {item.description && (
                    <p className="mt-2 text-xs text-muted">{item.description}</p>
                  )}
                  {item.source_reference && (
                    <blockquote className="mt-2 border-l-2 border-bone/50 pl-3 text-xs text-muted">
                      {item.source_reference}
                    </blockquote>
                  )}
                </div>
              ))
            : null}
          {(causes.length === 0 ||
            causes.every((item) => !item.description && !item.source_reference)) && (
            <p className="mt-3 text-xs text-subtle">
              В показанном фрагменте нет пояснения бизнес-причины исхода. Можно проверить значения
              состояния и доступные переходы.
            </p>
          )}
          {node.outcome?.kind === 'error' && (
            <p className="mt-3 text-xs text-subtle">
              Ошибка в процессе может быть предусмотренной ветвью. Результат проверки свойств
              показан отдельно.
            </p>
          )}
        </section>
      )}
      <div className="mt-4 grid gap-3 @lg:grid-cols-2">
        <div className="rounded-field border border-line bg-surface px-4 py-3">
          <p className="eyebrow">
            {node ? `Состояние S${index + 1}` : 'Состояние'}
            {active && node?.id === active.node_id ? ` · шаг ${active.number}` : ''} · значения
          </p>
          {node ? (
            <dl className="mt-2 space-y-1">
              {Object.entries(node.state).map(([name, value]) => (
                <div key={name} className="flex justify-between gap-3 text-xs">
                  <dt
                    className={cn(
                      'font-mono',
                      active?.node_id === node.id && active.changed_variables.includes(name)
                        ? 'text-bone'
                        : 'text-subtle',
                    )}
                  >
                    {name}
                  </dt>
                  <dd className="break-all font-mono text-fg">{String(value)}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="mt-2 text-xs text-subtle">Выберите состояние на карте</p>
          )}
        </div>
        <div className="rounded-field border border-line bg-surface px-4 py-3">
          <p className="eyebrow">Переход</p>
          <p className="mt-2 text-sm font-medium">
            {edge?.transition_name ??
              (node?.is_initial ? 'Начальное состояние' : 'Выберите стрелку перехода')}
          </p>
          {edge?.description && <p className="mt-2 text-xs text-muted">{edge.description}</p>}
          {edge?.condition && (
            <div className="mt-3">
              <p className="text-xs text-subtle">Условие модели</p>
              <p className="mt-1 break-words font-mono text-xs text-fg">{edge.condition}</p>
            </div>
          )}
          {edge?.source_reference && (
            <blockquote className="mt-3 border-l-2 border-bone/50 pl-3 text-xs text-muted">
              {edge.source_reference}
            </blockquote>
          )}
        </div>
      </div>
    </>
  )
}
