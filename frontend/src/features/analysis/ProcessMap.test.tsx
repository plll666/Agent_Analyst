import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiRequest } from '../../lib/apiClient'
import { branchGraph } from '../../test/processGraph'
import { ProcessMap } from './ProcessMap'
import { ProcessNodeDetails } from './ProcessNodeDetails'
import { outcomeTransitions } from './processGraphDetails'

vi.mock('../../lib/apiClient', () => ({ apiRequest: vi.fn() }))

vi.mock('./processGraphLayout', async () => {
  const real = await vi.importActual<Record<string, unknown>>('./processGraphLayout')
  const engine = await import('./processGraphLayoutEngine')
  return { ...real, layoutProcessGraph: engine.computeProcessGraphLayout }
})

beforeEach(() => {
  vi.mocked(apiRequest).mockClear()
  localStorage.clear()
  vi.mocked(apiRequest).mockImplementation(async (path) =>
    path.includes('counterexample-graph') ? { nodes: [], edges: [], trace_steps: [] } : branchGraph,
  )
})

describe('исходы ветвей', () => {
  it('по нажатию на конечный узел показывает причину из нужной ветви', async () => {
    const user = userEvent.setup()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <ProcessMap
          projectId="chat"
          modelId="model"
          verificationId="run"
          propertyResultsEnabled={false}
        />
      </QueryClientProvider>,
    )
    await user.click(await screen.findByRole('button', { name: 'Показать всю карту' }))
    await user.click(
      await screen.findByRole('button', { name: 'Состояние S6: Ошибка' }, { timeout: 8000 }),
    )
    const error = screen.getByRole('region', { name: 'Исход ветви' })
    expect(within(error).getByText(/Файл не прошёл/)).toBeVisible()
    expect(within(error).getByText(/Если валидация неуспешна/)).toBeVisible()
    expect(within(error).getByText(/status = "Error"/)).toBeVisible()
    expect(within(error).queryByText(/Если валидация успешна/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Состояние S7: Одобрено' }))
    const approved = screen.getByRole('region', { name: 'Исход ветви' })
    expect(within(approved).getByText('Файл прошёл проверку.')).toBeVisible()
    expect(within(approved).queryByText(/Если валидация неуспешна/)).not.toBeInTheDocument()
  }, 15000)

  it('находит переход, задавший исход, до технического перехода завершения', () => {
    const terminal = branchGraph.nodes.find((node) => node.id === 'error')!
    expect(outcomeTransitions(branchGraph, terminal).map((edge) => edge.id)).toEqual(['Reject'])
  })

  it('показывает отсутствие причины, если она не сохранена в модели', () => {
    const terminal = {
      ...branchGraph.nodes.find((node) => node.id === 'error')!,
      outcome: {
        kind: 'neutral' as const,
        label: 'Завершено',
        reason: 'Исход не указан.',
        evidence: [],
      },
    }
    render(
      <ProcessNodeDetails
        graph={{ nodes: [terminal], edges: [] }}
        node={terminal}
        edge={null}
        active={undefined}
      />,
    )
    expect(screen.getByText(/нет пояснения бизнес-причины/)).toBeVisible()
    expect(screen.getByText('Исход не указан.')).toBeVisible()
  })
})

describe('сохранение вида и подсветка пути', () => {
  it('восстанавливает масштаб, прокрутку и исход после переключения режима и повторного открытия', async () => {
    const user = userEvent.setup()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const content = () => (
      <QueryClientProvider client={client}>
        <ProcessMap
          projectId="chat"
          modelId="model"
          verificationId="camera-run"
          propertyResultsEnabled={false}
        />
      </QueryClientProvider>
    )
    const mounted = render(content())
    await user.click(await screen.findByRole('button', { name: 'Показать всю карту' }))
    await user.click(
      await screen.findByRole('button', { name: 'Состояние S6: Ошибка' }, { timeout: 8000 }),
    )
    const root = screen.getByLabelText('Граф состояний')
    expect(root.querySelector('[data-graph-edge="CheckError"]')).toHaveAttribute(
      'data-on-path',
      'true',
    )
    expect(root.querySelector('[data-graph-node="approve"]')).toHaveAttribute('opacity', '0.25')
    await user.click(screen.getByRole('button', { name: 'Увеличить карту' }))
    await user.click(screen.getByRole('button', { name: 'Увеличить карту' }))
    fireEvent.scroll(root, { target: { scrollLeft: 122, scrollTop: 47 } })
    await user.click(screen.getByRole('button', { name: 'Трасса' }))
    await user.click(screen.getByRole('button', { name: 'Вся карта' }))
    expect(await screen.findByText('140%')).toBeVisible()
    await waitFor(() => expect(screen.getByLabelText('Граф состояний').scrollLeft).toBe(122))
    expect(screen.getByLabelText('Граф состояний').scrollTop).toBe(47)
    expect(screen.getByRole('region', { name: 'Исход ветви' })).toHaveTextContent('Ошибка')
    mounted.unmount()
    render(content())
    expect(await screen.findByText('140%')).toBeVisible()
    await waitFor(() => expect(screen.getByLabelText('Граф состояний').scrollLeft).toBe(122))
    expect(screen.getByRole('region', { name: 'Исход ветви' })).toHaveTextContent('Ошибка')
  }, 15000)

  it('разделяет положение и выбранные узлы разных моделей', async () => {
    const user = userEvent.setup()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const content = (modelId: string) => (
      <QueryClientProvider client={client}>
        <ProcessMap
          projectId="chat"
          modelId={modelId}
          verificationId="models-run"
          propertyResultsEnabled={false}
        />
      </QueryClientProvider>
    )
    const mounted = render(content('first'))
    await user.click(await screen.findByRole('button', { name: 'Показать всю карту' }))
    await user.click(
      await screen.findByRole('button', { name: 'Состояние S6: Ошибка' }, { timeout: 8000 }),
    )
    await user.click(screen.getByRole('button', { name: 'Увеличить карту' }))
    mounted.rerender(content('second'))
    await screen.findByText('100%')
    expect(screen.queryByRole('region', { name: 'Исход ветви' })).not.toBeInTheDocument()
    mounted.rerender(content('first'))
    expect(await screen.findByText('120%')).toBeVisible()
    expect(screen.getByRole('region', { name: 'Исход ветви' })).toHaveTextContent('Ошибка')
  }, 15000)

  it('переключает альтернативные пути и позволяет убрать подсветку', async () => {
    const user = userEvent.setup()
    const alternative = {
      ...branchGraph,
      edges: [
        ...branchGraph.edges,
        {
          id: 'Recover',
          source: 'send-error',
          target: 'approve',
          transition_name: 'Recover',
          description: null,
          source_reference: null,
        },
      ],
    }
    vi.mocked(apiRequest).mockImplementation(async (path) =>
      path.includes('counterexample-graph')
        ? { nodes: [], edges: [], trace_steps: [] }
        : alternative,
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <ProcessMap
          projectId="chat"
          modelId="model"
          verificationId="paths-run"
          propertyResultsEnabled={false}
        />
      </QueryClientProvider>,
    )
    await user.click(await screen.findByRole('button', { name: 'Показать всю карту' }))
    await user.click(
      await screen.findByRole('button', { name: 'Состояние S7: Одобрено' }, { timeout: 8000 }),
    )
    const path = screen.getByRole('combobox', { name: 'Путь к исходу' })
    const visible = () =>
      [
        ...screen
          .getByLabelText('Граф состояний')
          .querySelectorAll('[data-graph-edge][data-on-path="true"]'),
      ].map((node) => node.getAttribute('data-graph-edge'))
    const first = visible()
    expect(first).toHaveLength(3)
    await user.selectOptions(path, '1')
    expect(visible()).toEqual(['CheckApprove', 'FinishApprove'])
    expect(
      screen
        .getByLabelText('Граф состояний')
        .querySelector('[data-collapsed-count="2"][data-on-path="true"]'),
    ).toBeInTheDocument()
    expect(visible()).not.toEqual(first)
    await user.click(screen.getByRole('button', { name: 'Убрать подсветку' }))
    expect(visible()).toEqual([])
    expect(
      screen.getByLabelText('Граф состояний').querySelector('[data-graph-node="error"]'),
    ).toHaveAttribute('opacity', '1')
  }, 15000)
})

it('восстанавливает выбранную сборку после загрузки свойств, не показывая другую модель', async () => {
  const key = 'process-map:v1:local:chat:build-run'
  const viewKey = JSON.stringify(['older-model', 'older-result', 'full'])
  localStorage.setItem(
    key,
    JSON.stringify({
      version: 1,
      mode: 'full',
      propertyId: 'older-result',
      views: { [viewKey]: { scale: 1.6, nodeId: 'error', scrollLeft: 12 } },
    }),
  )
  let finishProperties!: (items: unknown) => void
  vi.mocked(apiRequest).mockImplementation(async (path) =>
    path.includes('property-results')
      ? new Promise((resolve) => {
          finishProperties = resolve
        })
      : branchGraph,
  )
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ProcessMap
        projectId="chat"
        modelId="current-model"
        verificationId="build-run"
        propertyResultsEnabled
      />
    </QueryClientProvider>,
  )
  await waitFor(() => expect(apiRequest).toHaveBeenCalled())
  expect(vi.mocked(apiRequest).mock.calls.some(([path]) => path.includes('/models/'))).toBe(false)
  await act(async () =>
    finishProperties([
      {
        id: 'older-result',
        property_id: 'P1',
        model_version_id: 'older-model',
        build_index: 0,
        result: { counterexample: null },
      },
      {
        id: 'current-result',
        property_id: 'P1',
        model_version_id: 'current-model',
        build_index: 1,
        result: { counterexample: null },
      },
    ]),
  )
  expect(await screen.findByText('160%', {}, { timeout: 8000 })).toBeVisible()
  expect(screen.getByRole('region', { name: 'Исход ветви' })).toHaveTextContent('Ошибка')
  expect(
    vi.mocked(apiRequest).mock.calls.some(([path]) => path.includes('/models/older-model/')),
  ).toBe(true)
  expect(
    vi.mocked(apiRequest).mock.calls.some(([path]) => path.includes('/models/current-model/')),
  ).toBe(false)
}, 15000)

it('раскрывает цепочку и показывает отдельный путь с возвратом к исходной камере', async () => {
  const user = userEvent.setup()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ProcessMap
        projectId="chat"
        modelId="model"
        verificationId="readable-run"
        propertyResultsEnabled={false}
      />
    </QueryClientProvider>,
  )
  await user.click(await screen.findByRole('button', { name: 'Показать всю карту' }))
  const root = await screen.findByLabelText('Граф состояний', {}, { timeout: 8000 })
  expect(root.querySelectorAll('[data-graph-node]')).toHaveLength(5)
  await user.click(screen.getAllByRole('button', { name: 'Развернуть 2 состояния' })[0]!)
  await waitFor(() =>
    expect(
      screen.getByLabelText('Граф состояний').querySelectorAll('[data-graph-node]'),
    ).toHaveLength(6),
  )
  await user.click(screen.getByRole('button', { name: 'Свернуть цепочки' }))
  await waitFor(() =>
    expect(
      screen.getByLabelText('Граф состояний').querySelectorAll('[data-graph-node]'),
    ).toHaveLength(5),
  )
  await user.click(screen.getByRole('button', { name: 'Увеличить карту' }))
  await user.click(screen.getByRole('button', { name: 'Состояние S6: Ошибка' }))
  await user.click(screen.getByRole('button', { name: 'Показать путь отдельно' }))
  await waitFor(() => {
    const path = screen.getByLabelText('Граф состояний')
    expect(path.querySelector('[data-graph-node="approve"]')).not.toBeInTheDocument()
    expect(path.querySelectorAll('[data-graph-node]')).toHaveLength(4)
    expect(path.querySelectorAll('[data-graph-label]')).toHaveLength(3)
  })
  await user.click(screen.getByRole('button', { name: 'Состояние S2: Проверка' }))
  expect(screen.getByRole('button', { name: 'Вернуться к карте' })).toBeVisible()
  expect(
    screen.getByLabelText('Граф состояний').querySelectorAll('[data-graph-node]'),
  ).toHaveLength(4)
  await user.click(screen.getByRole('button', { name: 'Вернуться к карте' }))
  expect(await screen.findByText('120%')).toBeVisible()
  expect(
    screen.getByLabelText('Граф состояний').querySelectorAll('[data-graph-node]'),
  ).toHaveLength(5)
}, 15000)
