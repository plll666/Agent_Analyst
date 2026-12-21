import { useContext, useEffect } from 'react'
import { UNSAFE_DataRouterContext, useBlocker } from 'react-router-dom'

function NavigationGuard({ dirty }: { dirty: boolean }) {
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      dirty && currentLocation.pathname !== nextLocation.pathname,
  )
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    if (
      window.confirm(
        'Текст ещё не сохранён как версия. Покинуть редактор? Черновик останется в этой вкладке.',
      )
    )
      blocker.proceed()
    else blocker.reset()
  }, [blocker])
  return null
}

export function DraftNavigationGuard({ dirty }: { dirty: boolean }) {
  const router = useContext(UNSAFE_DataRouterContext)
  return router ? <NavigationGuard dirty={dirty} /> : null
}
