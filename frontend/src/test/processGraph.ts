import type { GraphEdge, GraphNode, ProcessGraph } from '../features/analysis/processGraphTypes'

const state = (id: string, status: string, terminal = false): GraphNode => ({
  id,
  state: { status },
  is_initial: id === 'start',
  is_terminal: terminal,
  outcome: terminal
    ? {
        kind: status === 'Error' ? 'error' : 'success',
        label: status === 'Error' ? 'Ошибка' : 'Одобрено',
        reason: `В конечном состоянии модели: status = "${status}".`,
        evidence: [{ variable: 'status', value: status }],
      }
    : null,
})
const edge = (
  id: string,
  source: string,
  target: string,
  description: string | null = null,
  source_reference: string | null = null,
): GraphEdge => ({
  id,
  source,
  target,
  transition_name: id,
  description,
  source_reference,
})

export const branchGraph: ProcessGraph = {
  nodes: [
    state('start', 'Start'),
    state('check-error', 'Checking'),
    state('check-approve', 'Checking'),
    state('send-error', 'Error'),
    state('send-approve', 'Approved'),
    state('error', 'Error', true),
    state('approve', 'Approved', true),
  ],
  edges: [
    edge('CheckError', 'start', 'check-error'),
    edge('CheckApprove', 'start', 'check-approve'),
    edge(
      'Reject',
      'check-error',
      'send-error',
      'Файл не прошёл проверку бизнес-правил.',
      'Если валидация неуспешна, отправляем сообщение об ошибке.',
    ),
    edge(
      'Approve',
      'check-approve',
      'send-approve',
      'Файл прошёл проверку.',
      'Если валидация успешна, отправляем статус об успешной загрузке.',
    ),
    edge('FinishError', 'send-error', 'error', 'Завершаем обработку после отправки сообщения.'),
    edge('FinishApprove', 'send-approve', 'approve', 'Завершаем обработку после отправки статуса.'),
  ],
}
