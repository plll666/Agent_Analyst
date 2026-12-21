import { useId } from 'react'
import { pluralize } from '../../lib/format'

import { graphPath } from './processGraphLayout'
import type { GraphLayout } from './processGraphLayout'
import type { GraphEdge, GraphNode, ProcessGraph } from './processGraphTypes'
import type { GraphRoute } from './processGraphPaths'
import { graphEdgeTitle, graphNodeTitle, wrapGraphText } from './processGraphPresentation'

const COLORS = {
  success: { fill: '#162d27', stroke: '#83cba0', text: '#a9e2bd' },
  error: { fill: '#342126', stroke: '#e29799', text: '#f0b3b5' },
  neutral: { fill: '#23303d', stroke: '#718394', text: '#d9e2e9' },
}

const shorten = (text: string, length: number) =>
  text.length > length ? `${text.slice(0, length - 1)}…` : text

const outcomeCaption = (node: GraphNode): string => {
  const evidence = node.outcome?.evidence.find(
    (item) => !['stage', 'state'].includes(item.variable),
  )
  const entry = evidence
    ? [evidence.variable, evidence.value]
    : Object.entries(node.state).find(
        ([name, value]) =>
          !['stage', 'state'].includes(name) && !['unknown', 'not_checked'].includes(String(value)),
      )
  return entry ? `${entry[0]} = ${entry[1]}` : graphNodeTitle(node)
}

export function ProcessGraphCanvas({
  graph,
  layout,
  scale,
  activeNodeId,
  activeEdgeId,
  selectedEdgeId,
  traceEndId,
  onNodeSelect,
  onEdgeSelect,
  focusedPath,
}: {
  graph: ProcessGraph
  layout: GraphLayout
  scale: number
  activeNodeId: string | undefined
  activeEdgeId: string | undefined
  selectedEdgeId: string | null
  traceEndId: string | undefined
  onNodeSelect: (node: GraphNode) => void
  onEdgeSelect: (edge: GraphEdge) => void
  focusedPath?: GraphRoute | undefined
}) {
  const markerId = useId().replaceAll(':', '')
  const pathNodes = new Set(focusedPath?.nodeIds)
  const pathEdges = new Set(focusedPath?.edgeIds)
  return (
    <svg
      width={layout.width * scale}
      height={layout.height * scale}
      viewBox={`0 0 ${layout.width} ${layout.height}`}
      role="group"
      aria-label="Состояния и переходы процесса"
    >
      <defs>
        {['#718394', '#e9bf89'].map((color, index) => (
          <marker
            key={color}
            id={`${markerId}-${index}`}
            markerWidth="8"
            markerHeight="8"
            refX="8"
            refY="4"
            orient="auto"
            markerUnits="userSpaceOnUse"
          >
            <path d="M0 0 L8 4 L0 8 Z" fill={color} />
          </marker>
        ))}
      </defs>
      {graph.edges.map((edge) => {
        const routes = layout.edges[edge.id] ?? []
        const onPath = pathEdges.has(edge.id)
        const highlighted = onPath || edge.id === activeEdgeId || edge.id === selectedEdgeId
        return (
          <g
            key={edge.id}
            data-graph-interactive
            data-graph-edge={edge.id}
            data-on-path={onPath}
            opacity={focusedPath && !onPath ? 0.18 : 1}
            role="button"
            tabIndex={0}
            aria-label={`Переход ${edge.transition_name}`}
            className="cursor-pointer outline-none transition-opacity duration-200 motion-reduce:transition-none focus:[&_.graph-edge-line]:stroke-[#e9bf89]"
            onClick={() => onEdgeSelect(edge)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault()
                onEdgeSelect(edge)
              }
            }}
          >
            <title>
              {[graphEdgeTitle(edge), edge.condition, edge.source_reference]
                .filter(Boolean)
                .join('\n')}
            </title>
            {routes.map((points, index) => (
              <g key={index}>
                <path
                  className="graph-edge-line transition-colors duration-200 motion-reduce:transition-none"
                  d={graphPath(points)}
                  fill="none"
                  stroke={highlighted ? '#e9bf89' : '#718394'}
                  strokeWidth={highlighted ? 2.5 : 1.5}
                  strokeLinejoin="round"
                  markerEnd={`url(#${markerId}-${highlighted ? 1 : 0})`}
                />
                <path d={graphPath(points)} fill="none" stroke="transparent" strokeWidth="18" />
              </g>
            ))}
            {layout.labels?.[edge.id] &&
              (() => {
                const label = layout.labels[edge.id]!
                return (
                  <g data-graph-label={edge.id}>
                    <rect
                      x={label.x}
                      y={label.y}
                      width={label.width}
                      height={label.height}
                      rx={6}
                      fill="#10151c"
                      stroke={highlighted ? '#e9bf89' : '#304050'}
                    />
                    <text
                      x={label.x + 8}
                      y={label.y + 19}
                      fill={highlighted ? '#e9bf89' : '#c4d0dc'}
                      fontSize={12}
                    >
                      {wrapGraphText(graphEdgeTitle(edge)).map((line, index) => (
                        <tspan key={index} x={label.x + 8} dy={index === 0 ? 0 : 16}>
                          {line}
                        </tspan>
                      ))}
                    </text>
                  </g>
                )
              })()}
          </g>
        )
      })}
      {graph.nodes.map((node, index) => {
        const pos = layout.nodes[node.id]
        if (!pos) return null
        const selected = node.id === activeNodeId
        const onPath = pathNodes.has(node.id)
        const terminal = node.is_terminal === true
        const colors = COLORS[terminal ? (node.outcome?.kind ?? 'neutral') : 'neutral']
        const label = graphNodeTitle(node)
        const number = node.state_number ?? index + 1
        return (
          <g
            key={node.id}
            data-graph-interactive
            data-graph-node={node.id}
            data-collapsed-count={node.collapsed?.node_ids.length}
            data-on-path={onPath}
            opacity={focusedPath && !onPath ? 0.25 : 1}
            role="button"
            tabIndex={0}
            aria-label={
              node.collapsed
                ? `Развернуть ${pluralize(node.collapsed.node_ids.length, 'состояние', 'состояния', 'состояний')}`
                : `Состояние S${number}${label ? `: ${label}` : ''}`
            }
            aria-pressed={selected}
            className="cursor-pointer outline-none transition-opacity duration-200 motion-reduce:transition-none focus:[&_.graph-node-shape]:stroke-[#e9bf89]"
            onClick={() => onNodeSelect(node)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault()
                onNodeSelect(node)
              }
            }}
          >
            <title>{`${label || `S${index + 1}`}\n${node.outcome?.reason ?? graphNodeTitle(node)}`}</title>
            <rect
              className="graph-node-shape transition-colors duration-200 motion-reduce:transition-none"
              x={pos.x}
              y={pos.y}
              width={pos.width}
              height={pos.height}
              rx={terminal ? 14 : 10}
              fill={colors.fill}
              stroke={selected || onPath ? '#e9bf89' : node.is_initial ? '#9cc9a1' : colors.stroke}
              strokeWidth={selected ? 3 : terminal || onPath ? 2 : 1.5}
            />
            <text x={pos.x + 14} y={pos.y + 19} fill="#a5b4c4" fontSize="10">
              {node.collapsed
                ? 'Цепочка · нажмите, чтобы раскрыть'
                : `S${number}${node.step_number ? ` · шаг ${node.step_number}` : node.is_initial ? ' · начало' : terminal ? ' · исход' : ''}`}
            </text>
            <text x={pos.x + 14} y={pos.y + 46} fill={colors.text} fontSize={14}>
              {wrapGraphText(label, node.collapsed ? 25 : 21).map((line, lineIndex) => (
                <tspan key={lineIndex} x={pos.x + 14} dy={lineIndex === 0 ? 0 : 18}>
                  {line}
                </tspan>
              ))}
            </text>
            {(terminal || node.collapsed || node.id === traceEndId) && (
              <text
                x={pos.x + 14}
                y={pos.y + (terminal || node.collapsed ? 86 : 79)}
                fill="#a5b4c4"
                fontSize="11"
              >
                {node.collapsed
                  ? `${pluralize(node.collapsed.node_ids.length, 'состояние', 'состояния', 'состояний')} · раскрыть →`
                  : terminal
                    ? shorten(outcomeCaption(node), 25)
                    : 'Конец трассы'}
              </text>
            )}
          </g>
        )
      })}
    </svg>
  )
}
