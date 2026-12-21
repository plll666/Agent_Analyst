import { act, renderHook } from '@testing-library/react'
import { beforeEach, expect, it } from 'vitest'

import type { Requirement } from '../../types/api'
import { useRequirementDraft } from './useRequirementDraft'

const requirement = { id: 'v1', raw_text: 'Исходный текст', is_current: true } as Requirement
beforeEach(() => sessionStorage.clear())

it('восстанавливает текст и его базу после повторного открытия и предупреждает о закрытии', () => {
  const first = renderHook(() => useRequirementDraft('draft', requirement, true))
  act(() => first.result.current.setDraft((draft) => ({ ...draft, text: 'Моя правка' })))
  const beforeUnload = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(beforeUnload)
  expect(beforeUnload.defaultPrevented).toBe(true)
  first.unmount()
  const second = renderHook(() =>
    useRequirementDraft('draft', { ...requirement, id: 'v2', raw_text: 'Правка коллеги' }, true),
  )
  expect(second.result.current.draft.text).toBe('Моя правка')
  expect(second.result.current.draft.baseId).toBe('v1')
  act(() => second.result.current.reset({ ...requirement, id: 'v3', raw_text: 'Моя правка' }))
  expect(sessionStorage.getItem('draft')).toBeNull()
})

it('обновляет нетронутый редактор и игнорирует повреждённый черновик', () => {
  sessionStorage.setItem('draft', '{broken')
  const { result, rerender } = renderHook(
    ({ version }) => useRequirementDraft('draft', version, true),
    { initialProps: { version: requirement } },
  )
  expect(result.current.draft.text).toBe('Исходный текст')
  rerender({ version: { ...requirement, id: 'v2', raw_text: 'Правка коллеги' } })
  expect(result.current.draft.text).toBe('Правка коллеги')
  expect(result.current.draft.baseId).toBe('v2')
  expect(result.current.hasChanges).toBe(false)
})

it('сохраняет подтверждённый текст, пока обновление серверных props ещё не пришло', () => {
  const { result, rerender } = renderHook(
    ({ version }) => useRequirementDraft('draft', version, true),
    { initialProps: { version: requirement } },
  )
  act(() => result.current.reset({ ...requirement, id: 'v2', raw_text: 'Подтверждённый текст' }))
  expect(result.current.draft.text).toBe('Подтверждённый текст')
  rerender({ version: { ...requirement } })
  expect(result.current.draft.text).toBe('Подтверждённый текст')
  rerender({ version: { ...requirement, id: 'v2', raw_text: 'Подтверждённый текст' } })
  expect(result.current.draft.text).toBe('Подтверждённый текст')
  expect(result.current.hasChanges).toBe(false)
})
