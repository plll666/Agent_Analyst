import { describe, expect, it } from 'vitest'
import { branchGraph } from '../../test/processGraph'
import { pathsToOutcome } from './processGraphPaths'
import type { ProcessGraph } from './processGraphTypes'

function diamond(layers: number): ProcessGraph {
  const root = branchGraph.nodes[0]!
  const nodes = [root]
  const edges: ProcessGraph['edges'] = []
  let previous = [root.id]
  for (let layer = 0; layer < layers; layer++) {
    const next = [`left-${layer}`, `right-${layer}`]
    nodes.push(...next.map((id) => ({ id, state: {}, is_initial: false })))
    for (const source of previous)
      for (const target of next)
        edges.push({
          id: `${source}-${target}`,
          source,
          target,
          transition_name: '',
          description: null,
          source_reference: null,
        })
    previous = next
  }
  nodes.push({ id: 'end', state: {}, is_initial: false, is_terminal: true })
  for (const source of previous)
    edges.push({
      id: `${source}-end`,
      source,
      target: 'end',
      transition_name: '',
      description: null,
      source_reference: null,
    })
  return { nodes, edges }
}

describe('пути к исходу', () => {
  it('подсвечивает только выбранную ветвь от начального состояния', () => {
    expect(pathsToOutcome(branchGraph, 'error').paths).toEqual([
      {
        nodeIds: ['start', 'check-error', 'send-error', 'error'],
        edgeIds: ['CheckError', 'Reject', 'FinishError'],
      },
    ])
  })
  it('возвращает альтернативные кратчайшие пути без циклов', () => {
    const graph = diamond(1)
    graph.edges.push({
      id: 'return',
      source: 'left-0',
      target: 'start',
      transition_name: 'return',
      description: null,
      source_reference: null,
    })
    const result = pathsToOutcome(graph, 'end')
    expect(result.paths).toHaveLength(2)
    expect(result.hasMore).toBe(false)
    expect(
      result.paths.every(
        (path) => path.edgeIds.length === 2 && new Set(path.nodeIds).size === path.nodeIds.length,
      ),
    ).toBe(true)
  })
  it('ограничивает количество путей при множестве комбинаций', () => {
    const graph = diamond(20)
    const result = pathsToOutcome(graph, 'end')
    expect(result.paths).toHaveLength(8)
    expect(result.hasMore).toBe(true)
    expect(result.paths.every((path) => path.edgeIds.length === 21)).toBe(true)
  })
  it('не придумывает отсутствующий путь и поддерживает исход в начальном состоянии', () => {
    expect(pathsToOutcome(branchGraph, 'missing').paths).toEqual([])
    expect(
      pathsToOutcome(
        {
          nodes: branchGraph.nodes.map((node) => ({ ...node, is_initial: false })),
          edges: branchGraph.edges,
        },
        'error',
      ).paths,
    ).toEqual([])
    expect(pathsToOutcome(branchGraph, 'start').paths).toEqual([
      { nodeIds: ['start'], edgeIds: [] },
    ])
  })
})
