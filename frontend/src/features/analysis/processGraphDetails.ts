import type { GraphEdge, GraphNode, ProcessGraph } from './processGraphTypes'

export function outcomeTransitions(graph: ProcessGraph, node: GraphNode): GraphEdge[] {
  const causes = new Map<string, GraphEdge>()
  const nodes = new Map(graph.nodes.map((item) => [item.id, item]))
  const incoming = new Map<string, GraphEdge[]>()
  for (const edge of graph.edges) {
    incoming.set(edge.target, [...(incoming.get(edge.target) ?? []), edge])
  }
  for (const evidence of node.outcome?.evidence ?? []) {
    const queue = [node.id]
    const visited = new Set<string>()
    while (queue.length > 0) {
      const id = queue.shift()!
      if (visited.has(id)) continue
      visited.add(id)
      for (const edge of incoming.get(id) ?? []) {
        const previous = nodes.get(edge.source)
        if (!previous || previous.state[evidence.variable] === undefined) continue
        if (previous.state[evidence.variable] !== evidence.value) causes.set(edge.id, edge)
        else queue.push(previous.id)
      }
    }
  }
  return [...causes.values()]
}
