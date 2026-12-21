import type { GraphEdge, ProcessGraph } from './processGraphTypes'

export interface GraphRoute {
  nodeIds: string[]
  edgeIds: string[]
}

export function pathsToOutcome(
  graph: ProcessGraph,
  target: string,
  limit = 8,
): {
  paths: GraphRoute[]
  hasMore: boolean
} {
  const ids = new Set(graph.nodes.map((node) => node.id))
  const outgoing = new Map<string, GraphEdge[]>()
  for (const edge of graph.edges) {
    if (ids.has(edge.source) && ids.has(edge.target)) {
      outgoing.set(edge.source, [...(outgoing.get(edge.source) ?? []), edge])
    }
  }
  const queue = graph.nodes.filter((node) => node.is_initial).map((node) => node.id)
  const distance = new Map(queue.map((id) => [id, 0]))
  const previous = new Map<string, GraphEdge[]>()
  for (let index = 0; index < queue.length; index++) {
    const id = queue[index]!
    for (const edge of outgoing.get(id) ?? []) {
      const next = distance.get(id)! + 1
      if (!distance.has(edge.target)) {
        distance.set(edge.target, next)
        queue.push(edge.target)
      }
      if (distance.get(edge.target) === next) {
        previous.set(edge.target, [...(previous.get(edge.target) ?? []), edge])
      }
    }
  }
  const paths: GraphRoute[] = []
  const stack: GraphRoute[] = distance.has(target) ? [{ nodeIds: [target], edgeIds: [] }] : []
  const maximum = Math.max(1, Math.min(32, limit))
  while (stack.length > 0 && paths.length <= maximum) {
    const path = stack.pop()!
    const id = path.nodeIds.at(-1)!
    if (distance.get(id) === 0) {
      paths.push({ nodeIds: [...path.nodeIds].reverse(), edgeIds: [...path.edgeIds].reverse() })
      continue
    }
    for (const edge of [...(previous.get(id) ?? [])].reverse()) {
      stack.push({ nodeIds: [...path.nodeIds, edge.source], edgeIds: [...path.edgeIds, edge.id] })
    }
  }
  return { paths: paths.slice(0, maximum), hasMore: paths.length > maximum }
}
