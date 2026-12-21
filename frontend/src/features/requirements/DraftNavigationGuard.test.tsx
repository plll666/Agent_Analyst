import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, Link, RouterProvider } from 'react-router-dom'
import { expect, it, vi } from 'vitest'

import { DraftNavigationGuard } from './DraftNavigationGuard'

it('требует подтверждения ухода по ссылке и назад по истории', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  const router = createMemoryRouter(
    [
      { path: '/before', element: <p>Предыдущая страница</p> },
      {
        path: '/editor',
        element: (
          <>
            <DraftNavigationGuard dirty />
            <Link to="/after">Перейти</Link>
          </>
        ),
      },
      { path: '/after', element: <p>Следующая страница</p> },
    ],
    { initialEntries: ['/before', '/editor'], initialIndex: 1 },
  )
  render(<RouterProvider router={router} />)
  const user = userEvent.setup()
  await user.click(screen.getByRole('link', { name: 'Перейти' }))
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(router.state.location.pathname).toBe('/editor')
  await router.navigate(-1)
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2))
  expect(router.state.location.pathname).toBe('/editor')
  confirm.mockReturnValue(true)
  await user.click(screen.getByRole('link', { name: 'Перейти' }))
  expect(await screen.findByText('Следующая страница')).toBeInTheDocument()
  confirm.mockRestore()
})
