import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { expect, it, vi } from 'vitest'

import type { Project, Requirement, Verification } from '../types/api'
import { AnalysisPage } from './AnalysisPage'

const state = vi.hoisted(() => ({ verifications: [] as Verification[] }))
const query = { isPending: false, isError: false, error: null }
const requirement = {
  id: 'requirement',
  project_id: 'chat',
  version: 1,
  raw_text: 'Текст постановки',
  is_current: true,
  created_at: '2026-12-21T10:00:00Z',
} satisfies Requirement

vi.mock('@gsap/react', () => ({ useGSAP: () => {} }))
vi.mock('../features/projects/useProjects', () => ({
  useProject: () => ({
    ...query,
    data: {
      id: 'chat',
      name: 'DAG',
      description: null,
      created_at: '',
      updated_at: '',
      feature_capabilities: { fix_proposals: true, process_graph: true },
    } satisfies Project,
  }),
}))
vi.mock('../features/projects/ProjectHeader', () => ({ ProjectHeader: () => <h1>DAG</h1> }))
vi.mock('../features/requirements/useRequirements', () => ({
  useRequirements: () => ({ ...query, data: [requirement] }),
}))
vi.mock('../features/analysis/useAnalysis', () => ({
  useModelVersions: () => ({ ...query, data: [] }),
  useVerifications: () => ({ ...query, data: state.verifications }),
  useStartAnalysis: () => ({ isPending: false, mutate: vi.fn() }),
  useAnswerAnalysis: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useCancelAnalysis: () => ({ isPending: false, mutate: vi.fn() }),
  useLlmCapabilities: () => ({
    ...query,
    isSuccess: true,
    data: { reasoning: { available: false } },
  }),
}))
vi.mock('../features/analysis/useAnalysisEvents', () => ({
  useAnalysisEvents: () => ({
    stages: [],
    streamState: 'offline',
    isLoading: false,
    isUnavailable: false,
  }),
}))
vi.mock('../features/analysis/FixProposalPanel', () => ({
  FixProposalPanel: () => <section aria-label="Предложение исправления">Правка агента</section>,
}))
vi.mock('../features/analysis/AnalysisProgress', () => ({
  AnalysisProgress: () => <p>Анализ выполняется</p>,
}))

const violation = (id: string): Verification => ({
  id,
  project_id: 'chat',
  model_version_id: null,
  requirement_id: requirement.id,
  property_id: 'P1',
  status: 'PROPERTY_VIOLATED',
  execution_status: 'COMPLETED',
  engine: 'TLC',
  engine_version: null,
  statistics: null,
  duration_ms: null,
  related_requirements: [],
  error_detail: null,
  hypothesis: null,
  question: null,
  root_cause: 'REQUIREMENT_ERROR',
  business_summary: 'Отменённая заявка исполнена.',
  created_at: '2026-12-21T10:00:00Z',
  counterexample: {
    steps: [{ number: 0, transition: null, state: { cancelled: true, executed: true } }],
  },
})

it('не дублирует результат при появлении правки, обновлении и выборе другого прогона', async () => {
  const warnings = vi.spyOn(console, 'error').mockImplementation(() => {})
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const first = violation('first')
  const second = violation('second')
  state.verifications = [
    { ...first, status: 'PENDING', execution_status: 'RUNNING', counterexample: null },
    second,
  ]
  const page = () => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/projects/chat/analysis']}>
        <Routes>
          <Route path="/projects/:projectId/analysis" element={<AnalysisPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
  try {
    const view = render(page())
    expect(screen.getAllByRole('region', { name: 'Результат анализа' })).toHaveLength(1)
    for (let update = 0; update < 5; update++) {
      state.verifications = [{ ...first, business_summary: `Обновление ${update}` }, second]
      await act(async () => view.rerender(page()))
      expect(screen.getAllByRole('region', { name: 'Результат анализа' })).toHaveLength(1)
      expect(screen.getAllByRole('region', { name: 'Предложение исправления' })).toHaveLength(1)
    }
    const user = userEvent.setup()
    for (const iteration of [1, 2, 1, 2]) {
      await user.click(screen.getByRole('button', { name: new RegExp(`итерация ${iteration}`) }))
      const result = screen.getAllByRole('region', { name: 'Результат анализа' })
      expect(result).toHaveLength(1)
      expect(
        within(result[0]!).getAllByRole('button', {
          name: 'Показать технические детали',
        }),
      ).toHaveLength(1)
      expect(screen.getAllByRole('region', { name: 'Предложение исправления' })).toHaveLength(1)
    }
    expect(warnings.mock.calls.filter((args) => String(args[0]).includes('same key'))).toHaveLength(
      0,
    )
  } finally {
    client.clear()
    warnings.mockRestore()
  }
})
