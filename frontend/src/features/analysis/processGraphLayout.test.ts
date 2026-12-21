import { describe, expect, it } from 'vitest'

import { branchGraph } from '../../test/processGraph'
import { graphPath } from './processGraphLayout'
import { presentProcessGraph } from './processGraphPresentation'
import { pathsToOutcome } from './processGraphPaths'
import { computeProcessGraphLayout as layoutProcessGraph } from './processGraphLayoutEngine'
import type { GraphPoint, NodePosition } from './processGraphLayout'
import type { ProcessGraph } from './processGraphTypes'

function crosses(a: GraphPoint, b: GraphPoint, box: NodePosition): boolean {
  if (Math.abs(a.x - b.x) < 0.01) {
    return (
      a.x > box.x + 0.1 &&
      a.x < box.x + box.width - 0.1 &&
      Math.max(a.y, b.y) > box.y + 0.1 &&
      Math.min(a.y, b.y) < box.y + box.height - 0.1
    )
  }
  return (
    a.y > box.y + 0.1 &&
    a.y < box.y + box.height - 0.1 &&
    Math.max(a.x, b.x) > box.x + 0.1 &&
    Math.min(a.x, b.x) < box.x + box.width - 0.1
  )
}

async function verifyRoutes(graph: ProcessGraph) {
  const result = await layoutProcessGraph(graph)
  for (const edge of graph.edges) {
    const routes = result.edges[edge.id]!
    expect(routes.length).toBeGreaterThan(0)
    for (const points of routes) {
      expect(graphPath(points)).toMatch(/^M /)
      for (let index = 0; index < points.length - 1; index++) {
        const a = points[index]!
        const b = points[index + 1]!
        expect(Math.abs(a.x - b.x) < 0.01 || Math.abs(a.y - b.y) < 0.01).toBe(true)
        for (const node of graph.nodes) {
          if (node.id === edge.source || node.id === edge.target) continue
          expect(crosses(a, b, result.nodes[node.id]!), `${edge.id} пересекает ${node.id}`).toBe(
            false,
          )
        }
      }
    }
  }
  return result
}

describe('маршруты карты процесса', () => {
  it('разделяет ветви ошибки и одобрения без стрелок через соседние узлы', async () => {
    const layout = await verifyRoutes(branchGraph)
    expect(layout.nodes['error']!.x).toBeGreaterThan(layout.nodes['send-error']!.x)
    expect(layout.nodes['approve']!.x).toBeGreaterThan(layout.nodes['send-approve']!.x)
    expect(layout.nodes['error']!.y).not.toBe(layout.nodes['approve']!.y)
  })

  it('обходит узлы при длинных переходах, циклах, петлях и параллельных стрелках', async () => {
    const extras = [
      ['Skip', 'start', 'error'],
      ['Return', 'approve', 'start'],
      ['Loop', 'check-error', 'check-error'],
      ['Parallel', 'start', 'check-error'],
    ].map(([id, source, target]) => ({
      id: id!,
      source: source!,
      target: target!,
      transition_name: id!,
      description: null,
      source_reference: null,
    }))
    await verifyRoutes({ ...branchGraph, edges: [...branchGraph.edges, ...extras] })
  })

  it('не зависит от сеточного порядка узлов и сохраняет отдельные компоненты', async () => {
    await verifyRoutes({
      ...branchGraph,
      nodes: [...branchGraph.nodes]
        .reverse()
        .concat({ id: 'isolated', state: {}, is_initial: false }),
    })
    expect(await layoutProcessGraph(branchGraph)).toEqual(await layoutProcessGraph(branchGraph))
  })
  it('резервирует место под подписи и направляет отдельный путь сверху вниз', async () => {
    const original = presentProcessGraph(branchGraph)
    const compact = await verifyRoutes(original)
    expect(Object.keys(compact.labels ?? {})).toHaveLength(2)
    for (const label of Object.values(compact.labels ?? {})) {
      for (const node of Object.values(compact.nodes)) {
        expect(
          label.x < node.x + node.width &&
            label.x + label.width > node.x &&
            label.y < node.y + node.height &&
            label.y + label.height > node.y,
        ).toBe(false)
      }
    }
    const route = pathsToOutcome(branchGraph, 'error').paths[0]!
    const path = presentProcessGraph(branchGraph, { path: route })
    const layout = await verifyRoutes(path)
    expect(Object.keys(layout.labels ?? {})).toHaveLength(route.edgeIds.length)
    for (let index = 1; index < path.nodes.length; index++)
      expect(layout.nodes[path.nodes[index]!.id]!.y).toBeGreaterThan(
        layout.nodes[path.nodes[index - 1]!.id]!.y,
      )
  })
})
