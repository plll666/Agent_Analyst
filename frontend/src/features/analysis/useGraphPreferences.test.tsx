import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { DEFAULT_GRAPH_VIEW, useGraphPreferences } from './useGraphPreferences'

beforeEach(() => localStorage.clear())

describe('положение карты', () => {
  it('восстанавливает режим, масштаб, выбор узла и прокрутку после ухода со страницы', () => {
    const first = renderHook(() => useGraphPreferences('run-one'))
    act(() => {
      first.result.current.updateMeta({ mode: 'full', propertyId: 'property-one' })
      first.result.current.updateView('model-one/full', {
        scale: 1.4,
        nodeId: 'error',
        pathIndex: 2,
        step: 3,
        compact: false,
        expandedChains: ['chain:begin:end'],
        pathOnly: true,
        pathTargetId: 'error',
      })
      first.result.current.updateView('model-one/full', { scrollLeft: 212, scrollTop: 93 }, false)
      first.result.current.updateView('model-one/trace', { scale: 0.8, step: 4 })
    })
    first.unmount()
    const restored = renderHook(() => useGraphPreferences('run-one'))
    expect(restored.result.current.preferences.mode).toBe('full')
    expect(restored.result.current.preferences.propertyId).toBe('property-one')
    expect(restored.result.current.preferences.views['model-one/full']).toMatchObject({
      scale: 1.4,
      nodeId: 'error',
      pathIndex: 2,
      scrollLeft: 212,
      scrollTop: 93,
      compact: false,
      expandedChains: ['chain:begin:end'],
      pathOnly: true,
      pathTargetId: 'error',
    })
    expect(restored.result.current.preferences.views['model-one/trace']).toMatchObject({
      scale: 0.8,
      step: 4,
    })
    const other = renderHook(() => useGraphPreferences('run-two'))
    expect(other.result.current.preferences.views).toEqual({})
  })
  it('сохраняет текущий вид при закрытии вкладки', () => {
    const hook = renderHook(() => useGraphPreferences('pagehide'))
    act(() => {
      hook.result.current.updateView('view', { scale: 1.8, edgeId: 'transition' })
      window.dispatchEvent(new Event('pagehide'))
    })
    expect(JSON.parse(localStorage.getItem('pagehide')!).views.view).toMatchObject({
      scale: 1.8,
      edgeId: 'transition',
    })
  })
  it('проверяет сохранённые данные и переживает недоступное хранилище', () => {
    localStorage.setItem('broken', 'not-json')
    const hook = renderHook(() => useGraphPreferences('broken'))
    expect(hook.result.current.preferences.views).toEqual({})
    const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Full', 'QuotaExceededError')
    })
    act(() => hook.result.current.updateView('view', { scale: 1.6 }))
    expect(hook.result.current.preferences.views.view).toMatchObject({ scale: 1.6 })
    expect(() => hook.unmount()).not.toThrow()
    write.mockRestore()
    localStorage.setItem(
      'invalid',
      JSON.stringify({
        version: 1,
        mode: 'other',
        views: { view: { scale: -7, scrollLeft: -3, nodeId: 4, step: 1.5 } },
      }),
    )
    const validated = renderHook(() => useGraphPreferences('invalid'))
    expect(validated.result.current.preferences.views.view).toEqual({
      ...DEFAULT_GRAPH_VIEW,
      scale: 0.2,
      step: 1,
    })
  })
})
