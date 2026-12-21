import { computeProcessGraphLayout } from './processGraphLayoutEngine'
import type { LayoutWorkerResult } from './processGraphLayout'
import type { ProcessGraph } from './processGraphTypes'

const scope = self as unknown as {
  onmessage: ((event: MessageEvent<ProcessGraph>) => void) | null
  postMessage: (result: LayoutWorkerResult) => void
}

scope.onmessage = async (event) => {
  try {
    const layout = await computeProcessGraphLayout(event.data)
    scope.postMessage({ ok: true, layout })
  } catch (error) {
    scope.postMessage({
      ok: false,
      message: error instanceof Error ? error.message : 'Не удалось разместить карту процесса',
    })
  }
}
