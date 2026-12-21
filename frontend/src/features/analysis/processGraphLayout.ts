import type { ProcessGraph } from './processGraphTypes'

export interface GraphPoint {
  x: number
  y: number
}

export interface NodePosition extends GraphPoint {
  width: number
  height: number
}

export interface GraphLayout {
  width: number
  height: number
  nodes: Record<string, NodePosition>
  edges: Record<string, GraphPoint[][]>
  labels?: Record<string, NodePosition>
}

export type LayoutWorkerResult = { ok: true; layout: GraphLayout } | { ok: false; message: string }

export function layoutProcessGraph(
  graph: ProcessGraph,
  signal?: AbortSignal,
): Promise<GraphLayout> {
  if (signal?.aborted) return Promise.reject(new DOMException('Раскладка отменена', 'AbortError'))
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL('./processGraphLayout.worker.ts', import.meta.url), {
      type: 'module',
      name: 'process-graph-layout',
    })
    let finished = false
    const cleanup = () => {
      worker.onmessage = null
      worker.onerror = null
      worker.onmessageerror = null
      signal?.removeEventListener('abort', abort)
      worker.terminate()
    }
    const fail = (error: Error) => {
      if (finished) return
      finished = true
      cleanup()
      reject(error)
    }
    const abort = () => fail(new DOMException('Раскладка отменена', 'AbortError'))
    worker.onmessage = (event: MessageEvent<LayoutWorkerResult>) => {
      if (finished) return
      if (!event.data?.ok) {
        fail(new Error(event.data?.message ?? 'Не удалось разместить карту процесса'))
        return
      }
      finished = true
      cleanup()
      resolve(event.data.layout)
    }
    worker.onerror = (event) => {
      event.preventDefault()
      fail(new Error(event.message || 'Не удалось запустить раскладку карты'))
    }
    worker.onmessageerror = () => fail(new Error('Некорректный ответ раскладки карты'))
    signal?.addEventListener('abort', abort, { once: true })
    try {
      worker.postMessage(graph)
    } catch (error) {
      fail(error instanceof Error ? error : new Error('Не удалось передать карту на раскладку'))
    }
  })
}

export const graphPath = (points: GraphPoint[]): string =>
  points.map((point, index) => `${index === 0 ? 'M' : 'L'} ${point.x} ${point.y}`).join(' ')
