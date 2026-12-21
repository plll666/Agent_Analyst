import type { ELK, ElkExtendedEdge, ElkNode } from 'elkjs/lib/elk-api'

import type { GraphLayout } from './processGraphLayout'
import type { ProcessGraph } from './processGraphTypes'
import { graphEdgeTitle, showEdgeLabel, wrapGraphText } from './processGraphPresentation'

let engine: Promise<ELK> | undefined

export async function computeProcessGraphLayout(graph: ProcessGraph): Promise<GraphLayout> {
  engine ??= import('elkjs/lib/elk.bundled.js')
    .then(({ default: ELK }) => new ELK())
    .catch((error: unknown) => {
      engine = undefined
      throw error
    })
  const elk = await engine
  const ids = new Set(graph.nodes.map((node) => node.id))
  const result = await elk.layout<ElkNode>({
    id: 'process',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': graph.direction ?? 'RIGHT',
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.edgeLabels.placement': 'CENTER',
      'elk.spacing.nodeNode': '48',
      'elk.spacing.edgeNode': '24',
      'elk.spacing.edgeEdge': '16',
      'elk.layered.spacing.nodeNodeBetweenLayers': graph.direction === 'DOWN' ? '36' : '88',
      'elk.layered.spacing.edgeNodeBetweenLayers': graph.direction === 'DOWN' ? '12' : '28',
      'elk.layered.spacing.edgeEdgeBetweenLayers': '16',
      'elk.padding': '[top=40,left=40,bottom=40,right=40]',
      'elk.randomSeed': '1',
    },
    children: graph.nodes.map((node) => ({
      id: node.id,
      width: node.collapsed ? 224 : 200,
      height: node.collapsed || node.is_terminal ? 104 : 92,
    })),
    edges: graph.edges
      .filter((edge) => ids.has(edge.source) && ids.has(edge.target))
      .map((edge): ElkExtendedEdge => ({
        id: edge.id,
        sources: [edge.source],
        targets: [edge.target],
        labels: showEdgeLabel(graph, edge)
          ? [
              {
                id: edge.id,
                text: graphEdgeTitle(edge),
                width: 188,
                height: wrapGraphText(graphEdgeTitle(edge)).length * 16 + 12,
              },
            ]
          : [],
      })),
  })
  return {
    width: Math.max(240, result.width ?? 240),
    height: Math.max(200, result.height ?? 200),
    nodes: Object.fromEntries(
      (result.children ?? []).map((node) => [
        node.id,
        { x: node.x ?? 0, y: node.y ?? 0, width: node.width ?? 200, height: node.height ?? 92 },
      ]),
    ),
    labels: Object.fromEntries(
      (result.edges ?? []).flatMap((edge) =>
        (edge.labels ?? []).map((label) => [
          edge.id,
          {
            x: label.x ?? 0,
            y: label.y ?? 0,
            width: label.width ?? 188,
            height: label.height ?? 44,
          },
        ]),
      ),
    ),
    edges: Object.fromEntries(
      (result.edges ?? []).map((edge) => [
        edge.id,
        (edge.sections ?? []).map((section) => [
          section.startPoint,
          ...(section.bendPoints ?? []),
          section.endPoint,
        ]),
      ]),
    ),
  }
}
