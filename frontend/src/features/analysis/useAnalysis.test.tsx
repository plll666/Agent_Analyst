import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { queryKeys } from '../../lib/queryKeys'
import { ToastContext } from '../../lib/toastContext'
import type { Requirement, Verification } from '../../types/api'
import { fetchRequirements } from '../requirements/requirementsApi'
import { answerAnalysis } from './analysisApi'
import { useAnswerAnalysis } from './useAnalysis'

vi.mock('./analysisApi', () => ({ answerAnalysis: vi.fn() }))
vi.mock('../requirements/requirementsApi', () => ({ fetchRequirements: vi.fn() }))

describe('уточнение постановки', () => {
  it('обновляет историю версий, даже когда редактор не открыт', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const queryKey = queryKeys.requirements('chat')
    const saved = [{ id: 'new-version' }] as Requirement[]
    vi.mocked(fetchRequirements).mockResolvedValue(saved)
    await client.fetchQuery({ queryKey, queryFn: () => fetchRequirements('chat') })
    client.setQueryData(queryKey, [{ id: 'old-version' }])
    vi.mocked(answerAnalysis).mockResolvedValue({ id: 'run' } as Verification)
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>
        <ToastContext.Provider value={{ push: vi.fn() }}>{children}</ToastContext.Provider>
      </QueryClientProvider>
    )
    const { result } = renderHook(() => useAnswerAnalysis('chat'), { wrapper })
    await act(async () =>
      result.current.mutateAsync({
        verificationId: 'previous-run',
        answer: 'После ошибки завершаем процесс.',
        baseRequirementId: 'old-version',
      }),
    )
    expect(fetchRequirements).toHaveBeenCalledTimes(2)
    expect(client.getQueryData(queryKey)).toEqual(saved)
  })
})
