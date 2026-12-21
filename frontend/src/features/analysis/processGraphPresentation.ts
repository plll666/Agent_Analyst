import type { GraphRoute } from './processGraphPaths'
import type { GraphEdge, GraphNode, ProcessGraph } from './processGraphTypes'

const STATE_NAMES: Record<string, string> = {
  received: 'Получение',
  checking_loaded: 'Проверка загрузки',
  loading: 'Загрузка',
  validating: 'Валидация',
  sending_result: 'Отправка результата',
  start: 'Начало',
  created: 'Создано',
  checking: 'Проверка',
  processing: 'Обработка',
  pending: 'Ожидание',
  approved: 'Одобрено',
  rejected: 'Отклонено',
  error: 'Ошибка',
  failed: 'Ошибка',
  done: 'Завершено',
  finished: 'Завершено',
  completed: 'Завершено',
  cancelled: 'Отменено',
}

export function readableGraphText(text: string): string {
  return (
    STATE_NAMES[text.toLowerCase()] ?? text.replaceAll('_', ' ').replace(/([a-z])([A-Z])/g, '$1 $2')
  )
}

export function graphNodeTitle(node: GraphNode): string {
  if (node.collapsed) return node.collapsed.label
  if (node.is_terminal) return node.outcome?.label ?? 'Завершено'
  const value = node.state['status'] ?? node.state['stage'] ?? node.state['state']
  return value == null ? 'Состояние' : readableGraphText(String(value))
}

export function graphEdgeTitle(edge: GraphEdge): string {
  return (
    edge.description?.trim() || edge.condition?.trim() || readableGraphText(edge.transition_name)
  )
}

export function wrapGraphText(text: string, columns = 25, maximum = 2): string[] {
  const words = text.trim().split(/\s+/)
  const lines: string[] = []
  let line = ''
  for (const word of words) {
    if (line && line.length + word.length + 1 > columns) {
      lines.push(line)
      line = ''
    }
    if (word.length > columns) {
      if (line) lines.push(line)
      for (let offset = 0; offset < word.length; offset += columns) {
        const part = word.slice(offset, offset + columns)
        if (offset + columns < word.length) lines.push(part)
        else line = part
      }
    } else line = line ? `${line} ${word}` : word
  }
  if (line) lines.push(line)
  const visible = lines.slice(0, maximum)
  if (lines.length > maximum && visible.length)
    visible[visible.length - 1] = `${visible.at(-1)!.slice(0, columns - 1)}…`
  return visible
}

export function showEdgeLabel(graph: ProcessGraph, edge: GraphEdge): boolean {
  return (
    graph.direction === 'DOWN' ||
    graph.edges.filter((item) => item.source === edge.source).length > 1
  )
}

export function presentProcessGraph(
  source: ProcessGraph,
  {
    compact = true,
    expanded = [],
    path,
  }: { compact?: boolean; expanded?: string[]; path?: GraphRoute | undefined } = {},
): ProcessGraph {
  if (path) {
    const byId = new Map(
      source.nodes.map((node, index) => [node.id, { ...node, state_number: index + 1 }]),
    )
    const byEdge = new Map(source.edges.map((edge) => [edge.id, edge]))
    const repeated = new Set(path.nodeIds).size !== path.nodeIds.length
    const nodes = path.nodeIds.map((id, index) => ({
      ...byId.get(id)!,
      id: repeated ? `${id}:step:${index}` : id,
      original_id: id,
      step_number: index + 1,
    }))
    const edges = path.edgeIds.map((id, index) => ({
      ...byEdge.get(id)!,
      id: repeated ? `${id}:step:${index}` : id,
      original_id: id,
      source: nodes[index]!.id,
      target: nodes[index + 1]!.id,
    }))
    return { ...source, nodes, edges, direction: 'DOWN' }
  }
  const nodes = source.nodes.map((node, index) => ({ ...node, state_number: index + 1 }))
  const edges = source.edges
  const base: ProcessGraph = { ...source, nodes, edges, direction: 'RIGHT' }
  if (!compact || source.truncated) return base
  const incoming = new Map<string, GraphEdge[]>()
  const outgoing = new Map<string, GraphEdge[]>()
  const byId = new Map(nodes.map((node) => [node.id, node]))
  for (const edge of edges) {
    incoming.set(edge.target, [...(incoming.get(edge.target) ?? []), edge])
    outgoing.set(edge.source, [...(outgoing.get(edge.source) ?? []), edge])
  }
  const candidates = new Set(
    nodes
      .filter(
        (node) =>
          !node.is_initial &&
          !node.is_terminal &&
          incoming.get(node.id)?.length === 1 &&
          outgoing.get(node.id)?.length === 1,
      )
      .map((node) => node.id),
  )
  const replacements = new Map<string, GraphNode>()
  const seen = new Set<string>()
  for (const node of nodes) {
    if (!candidates.has(node.id) || seen.has(node.id)) continue
    const previous = incoming.get(node.id)![0]!.source
    if (candidates.has(previous)) continue
    const members: GraphNode[] = []
    const internal: string[] = []
    const visited = new Set<string>()
    let current: GraphNode | undefined = node
    while (current && candidates.has(current.id) && !visited.has(current.id)) {
      visited.add(current.id)
      seen.add(current.id)
      members.push(current)
      const next = outgoing.get(current.id)![0]!
      if (!candidates.has(next.target)) break
      internal.push(next.id)
      current = byId.get(next.target)
    }
    if (members.length < 2 || (current && visited.has(outgoing.get(current.id)![0]!.target)))
      continue
    const id = `chain:${members[0]!.id}:${members.at(-1)!.id}`
    if (expanded.includes(id)) continue
    const group: GraphNode = {
      id,
      state: {},
      is_initial: false,
      state_number: members[0]!.state_number!,
      collapsed: {
        node_ids: members.map((member) => member.id),
        edge_ids: internal,
        label: `${graphNodeTitle(members[0]!)} → ${graphNodeTitle(members.at(-1)!)}`,
      },
    }
    for (const member of members) replacements.set(member.id, group)
  }
  const visibleNodes = new Map<string, GraphNode>()
  for (const node of nodes) {
    const visible = replacements.get(node.id) ?? node
    visibleNodes.set(visible.id, visible)
  }
  return {
    ...base,
    nodes: [...visibleNodes.values()],
    edges: edges.flatMap((edge) => {
      const from = replacements.get(edge.source)?.id ?? edge.source
      const to = replacements.get(edge.target)?.id ?? edge.target
      return from === to && from !== edge.source ? [] : [{ ...edge, source: from, target: to }]
    }),
  }
}
