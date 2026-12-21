import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { branchGraph } from '../../test/processGraph'
import { layoutProcessGraph } from './processGraphLayout'
import type { GraphLayout, LayoutWorkerResult } from './processGraphLayout'

const layout: GraphLayout = { width: 888, height: 304, nodes: {}, edges: {} }

class FakeWorker {
  static instances: FakeWorker[] = []
  onmessage: ((event: MessageEvent<LayoutWorkerResult>) => void) | null = null
  onerror: ((event: ErrorEvent) => void) | null = null
  onmessageerror: ((event: MessageEvent) => void) | null = null
  postMessage = vi.fn()
  terminate = vi.fn()
  constructor(
    readonly url: URL,
    readonly options: WorkerOptions,
  ) {
    FakeWorker.instances.push(this)
  }
  respond(result: LayoutWorkerResult) {
    this.onmessage?.(new MessageEvent('message', { data: result }))
  }
}

beforeEach(() => {
  FakeWorker.instances = []
  vi.stubGlobal('Worker', FakeWorker)
})
afterEach(() => vi.unstubAllGlobals())

describe('фоновая раскладка', () => {
  it('передаёт граф модульному воркеру и освобождает его после ответа', async () => {
    const result = layoutProcessGraph(branchGraph)
    const worker = FakeWorker.instances[0]!
    expect(worker.url.pathname).toContain('processGraphLayout.worker.ts')
    expect(worker.options.type).toBe('module')
    expect(worker.postMessage).toHaveBeenCalledWith(branchGraph)
    worker.respond({ ok: true, layout })
    expect(await result).toEqual(layout)
    expect(worker.terminate).toHaveBeenCalledTimes(1)
    expect(worker.onmessage).toBeNull()
  })

  it('останавливает расчёт при отмене и игнорирует поздний ответ', async () => {
    const controller = new AbortController()
    const result = layoutProcessGraph(branchGraph, controller.signal)
    const worker = FakeWorker.instances[0]!
    const deliver = worker.onmessage!
    const rejected = expect(result).rejects.toHaveProperty('name', 'AbortError')
    controller.abort()
    deliver(new MessageEvent('message', { data: { ok: true, layout } }))
    await rejected
    expect(worker.terminate).toHaveBeenCalledTimes(1)
    await expect(layoutProcessGraph(branchGraph, controller.signal)).rejects.toHaveProperty(
      'name',
      'AbortError',
    )
    expect(FakeWorker.instances).toHaveLength(1)
  })

  it('после ошибки запускает повтор в новом воркере', async () => {
    const first = layoutProcessGraph(branchGraph)
    const rejected = expect(first).rejects.toThrow('Ошибка раскладки')
    FakeWorker.instances[0]!.respond({ ok: false, message: 'Ошибка раскладки' })
    await rejected
    const second = layoutProcessGraph(branchGraph)
    FakeWorker.instances[1]!.respond({ ok: true, layout })
    expect(await second).toEqual(layout)
    expect(FakeWorker.instances[0]!.terminate).toHaveBeenCalledOnce()
    expect(FakeWorker.instances[1]!.terminate).toHaveBeenCalledOnce()
  })

  it('при переключении модели отменяет старую задачу и сохраняет результат новой', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    )
    const hook = renderHook(
      ({ id }) =>
        useQuery({
          queryKey: ['layout', id],
          queryFn: ({ signal }) => layoutProcessGraph(branchGraph, signal),
        }),
      { wrapper, initialProps: { id: 'old-model' } },
    )
    await waitFor(() => expect(FakeWorker.instances).toHaveLength(1))
    const first = FakeWorker.instances[0]!
    const late = first.onmessage!
    hook.rerender({ id: 'new-model' })
    await waitFor(() => expect(FakeWorker.instances).toHaveLength(2))
    expect(first.terminate).toHaveBeenCalledOnce()
    await act(async () => {
      late(new MessageEvent('message', { data: { ok: true, layout: { ...layout, width: 1 } } }))
      FakeWorker.instances[1]!.respond({ ok: true, layout })
    })
    await waitFor(() => expect(hook.result.current.data).toEqual(layout))
    expect(client.getQueryData(['layout', 'old-model'])).toBeUndefined()
  })
})
