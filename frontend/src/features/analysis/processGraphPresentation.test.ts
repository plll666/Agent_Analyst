import { describe, expect, it } from 'vitest'

import { branchGraph } from '../../test/processGraph'
import { pathsToOutcome } from './processGraphPaths'
import {
  graphEdgeTitle,
  graphNodeTitle,
  presentProcessGraph,
  wrapGraphText,
} from './processGraphPresentation'
import type { ProcessGraph } from './processGraphTypes'

const connection = (id: string, source: string, target: string) => ({
  id,
  source,
  target,
  transition_name: id,
  description: null,
  source_reference: null,
})

describe('представление карты', () => {
  it('сворачивает только внутренние линейные шаги и раскрывает их без изменения модели', () => {
    const original = structuredClone(branchGraph)
    const compact = presentProcessGraph(branchGraph)
    const group = compact.nodes.find((node) => node.collapsed?.node_ids.includes('check-error'))!
    expect(group.collapsed?.node_ids).toEqual(['check-error', 'send-error'])
    expect(compact.nodes.map((node) => node.id)).toContain('start')
    expect(compact.nodes.find((node) => node.id === 'error')?.state_number).toBe(6)
    expect(compact.edges.find((edge) => edge.id === 'CheckError')?.target).toBe(group.id)
    expect(compact.edges.find((edge) => edge.id === 'FinishError')?.source).toBe(group.id)
    expect(compact.edges.some((edge) => edge.id === 'Reject')).toBe(false)
    const expanded = presentProcessGraph(branchGraph, { expanded: [group.id] })
    expect(expanded.nodes.some((node) => node.id === 'check-error')).toBe(true)
    expect(expanded.edges.find((edge) => edge.id === 'Reject')?.source_reference).toContain(
      'валидация неуспешна',
    )
    expect(branchGraph).toEqual(original)
  })

  it('не сворачивает усечённую карту, где могут отсутствовать переходы', () => {
    expect(presentProcessGraph({ ...branchGraph, truncated: true }).nodes).toHaveLength(
      branchGraph.nodes.length,
    )
  })

  it('оставляет развилки, слияния и параллельные переходы доступными', () => {
    const graph: ProcessGraph = {
      ...branchGraph,
      edges: [
        ...branchGraph.edges,
        connection('recover', 'send-error', 'send-approve'),
        connection('parallel', 'check-error', 'send-error'),
      ],
    }
    const compact = presentProcessGraph(graph)
    for (const id of ['check-error', 'send-error', 'send-approve'])
      expect(compact.nodes.some((node) => node.id === id)).toBe(true)
    expect(compact.edges).toHaveLength(graph.edges.length)
  })

  it('не теряет отдельный замкнутый цикл и петлю', () => {
    const graph: ProcessGraph = {
      nodes: ['a', 'b', 'c'].map((id) => ({ id, state: {}, is_initial: false })),
      edges: [connection('ab', 'a', 'b'), connection('ba', 'b', 'a'), connection('cc', 'c', 'c')],
    }
    const compact = presentProcessGraph(graph)
    expect(compact.nodes).toHaveLength(3)
    expect(compact.edges).toEqual(graph.edges)
  })

  it('в отдельном пути убирает другие ветви и сохраняет номера исходных состояний', () => {
    const path = pathsToOutcome(branchGraph, 'error').paths[0]!
    const graph = presentProcessGraph(branchGraph, { path })
    expect(graph.direction).toBe('DOWN')
    expect(graph.nodes.map((node) => node.id)).toEqual(path.nodeIds)
    expect(graph.edges.map((edge) => edge.id)).toEqual(path.edgeIds)
    expect(graph.nodes.at(-1)?.state_number).toBe(6)
    expect(graph.nodes.some((node) => node.collapsed)).toBe(false)
  })

  it('разворачивает повторные посещения в отдельные шаги, сохраняя исходные идентификаторы', () => {
    const graph: ProcessGraph = {
      nodes: ['a', 'b', 'done'].map((id) => ({
        id,
        state: {},
        is_initial: id === 'a',
        is_terminal: id === 'done',
      })),
      edges: [
        connection('ab', 'a', 'b'),
        connection('ba', 'b', 'a'),
        connection('ad', 'a', 'done'),
      ],
    }
    const path = presentProcessGraph(graph, {
      path: { nodeIds: ['a', 'b', 'a', 'done'], edgeIds: ['ab', 'ba', 'ad'] },
    })
    expect(path.nodes.map((node) => node.original_id)).toEqual(['a', 'b', 'a', 'done'])
    expect(new Set(path.nodes.map((node) => node.id)).size).toBe(4)
    expect(path.nodes.map((node) => node.step_number)).toEqual([1, 2, 3, 4])
    for (const [index, edge] of path.edges.entries()) {
      expect(edge.source).toBe(path.nodes[index]!.id)
      expect(edge.target).toBe(path.nodes[index + 1]!.id)
    }
  })
})

describe('читаемые подписи', () => {
  it('использует понятные названия известных этапов и сохраняет незнакомые значения', () => {
    expect(
      graphNodeTitle({ id: 'a', state: { stage: 'checking_loaded' }, is_initial: false }),
    ).toBe('Проверка загрузки')
    expect(
      graphNodeTitle({ id: 'b', state: { stage: 'domain_specific_phase' }, is_initial: false }),
    ).toBe('domain specific phase')
    expect(graphNodeTitle(branchGraph.nodes.at(-1)!)).toBe('Одобрено')
  })

  it('берёт описание из модели, затем условие и техническое название', () => {
    const base = { ...connection('CheckSomething', 'a', 'b'), condition: 'valid = true' }
    expect(graphEdgeTitle({ ...base, description: 'Валидация пройдена' })).toBe(
      'Валидация пройдена',
    )
    expect(graphEdgeTitle(base)).toBe('valid = true')
    expect(graphEdgeTitle({ ...base, condition: null })).toBe('Check Something')
  })

  it('переносит текст по словам и ограничивает длинные значения', () => {
    const lines = wrapGraphText('Проверка загруженного файла на соответствие бизнес-правилам', 21)
    expect(lines).toHaveLength(2)
    expect(lines.every((line) => line.length <= 21)).toBe(true)
    expect(lines.at(-1)).toMatch(/…$/)
    expect(wrapGraphText('x'.repeat(100), 21).every((line) => line.length <= 21)).toBe(true)
  })
})
