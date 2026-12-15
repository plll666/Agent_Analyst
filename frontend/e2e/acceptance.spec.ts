import { Buffer } from 'node:buffer'
import { randomUUID } from 'node:crypto'

import { expect, test } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'

const original =
  'A manager can approve the request. A user can cancel the request before execution. An approved request can execute.'
const fixed =
  'Заявка после согласования может быть исполнена. Пользователь может отменить заявку до исполнения. При отмене согласование снимается. Отменённую заявку нельзя исполнить.'
const password = 'Acceptance-only-123'

async function register(request: APIRequestContext, name: string) {
  const email = `acceptance-${randomUUID()}@example.com`
  const response = await request.post('/api/auth/register', {
    data: { email, password, display_name: name },
  })
  expect(response.status()).toBe(201)
  return { email, user: (await response.json()) as { id: string } }
}

async function project(request: APIRequestContext, text = original) {
  const created = await request.post('/api/projects', {
    data: { name: `Приёмка ${randomUUID().slice(0, 6)}` },
  })
  expect(created.status()).toBe(201)
  const { id } = (await created.json()) as { id: string }
  const response = await request.post(`/api/projects/${id}/requirements`, {
    data: { raw_text: text, base_requirement_id: null },
  })
  expect(response.status()).toBe(201)
  return { id, requirement: (await response.json()) as { id: string } }
}

async function finished(request: APIRequestContext, id: string, count = 1) {
  await expect
    .poll(
      async () => {
        const response = await request.get(`/api/projects/${id}/verifications`)
        const { items } = (await response.json()) as { items: { status: string }[] }
        return items.length === count && items.every((item) => item.status !== 'PENDING')
      },
      { timeout: 90000 },
    )
    .toBe(true)
}

function pdf(text: string) {
  const stream = `BT /F1 10 Tf 40 760 Td (${text.replaceAll('(', '\\(').replaceAll(')', '\\)')}) Tj ET`
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1000 840] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    `<< /Length ${Buffer.byteLength(stream)} >>\nstream\n${stream}\nendstream`,
  ]
  let document = '%PDF-1.4\n'
  const offsets = [0]
  for (const [index, object] of objects.entries()) {
    offsets.push(Buffer.byteLength(document))
    document += `${index + 1} 0 obj\n${object}\nendobj\n`
  }
  const xref = Buffer.byteLength(document)
  document += `xref\n0 6\n0000000000 65535 f \n${offsets
    .slice(1)
    .map((offset) => `${offset.toString().padStart(10, '0')} 00000 n \n`)
    .join('')}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`
  return Buffer.from(document)
}

async function start(page: Page) {
  await page.getByRole('button', { name: 'Запустить анализ', exact: true }).last().click()
}

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (error) => {
    throw error
  })
  await register(page.request, 'Владелец')
})

test('PDF → версия → реальный TLC → аудит, карта и скачивание TLA+', async ({ page }) => {
  const request = page.request
  const created = await request.post('/api/projects', {
    data: { name: 'PDF и формальная проверка' },
  })
  const { id } = (await created.json()) as { id: string }
  await page.goto(`/projects/${id}`)
  await page
    .locator('input[type=file]')
    .setInputFiles({ name: 'requirements.pdf', mimeType: 'application/pdf', buffer: pdf(original) })
  await expect(page.getByRole('textbox')).toHaveValue(/A manager can approve/)
  await expect(page.getByText(/requirements.pdf/)).toBeVisible()
  await page.getByRole('button', { name: 'Сохранить версию 1', exact: true }).click()
  await page.getByRole('link', { name: 'Анализ', exact: true }).click()
  await start(page)
  await finished(request, id)
  await expect(page.getByRole('heading', { name: 'Найдено нарушение', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Показать технические детали', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Аудит покрытия' })).toBeVisible()
  await expect(page.getByText('PASSED', { exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Текст артефакта' })).toContainText('MODULE')
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Скачать', exact: true }).click()
  expect((await download).suggestedFilename()).toMatch(/\.tla$/)
  await expect(page.getByLabel('Свойство карты')).toBeVisible()
  const map = page
    .locator('section')
    .filter({ has: page.getByRole('heading', { name: 'Карта процесса', exact: true }) })
  await map.getByLabel('Граф состояний').scrollIntoViewIfNeeded()
  const edge = await map
    .locator('g[data-graph-interactive] line[stroke="transparent"]')
    .first()
    .boundingBox()
  expect(edge).not.toBeNull()
  await page.mouse.click(edge!.x + edge!.width / 2, edge!.y + edge!.height / 2)
  await expect(map.locator('blockquote')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Вперёд', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: 'Вперёд', exact: true }).click()
  await page.screenshot({ path: '../.test-artifacts/defense-analysis.png', fullPage: true })
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Найдено нарушение', exact: true })).toBeVisible()
})

test('409 сохраняет черновик и показывает новую серверную версию', async ({ page }) => {
  const request = page.request
  const { id, requirement } = await project(request)
  await page.goto(`/projects/${id}`)
  const draft = `${original}\nЛокальная правка редактора.`
  await page.getByRole('textbox').fill(draft)
  const changed = await request.post(`/api/projects/${id}/requirements`, {
    data: { raw_text: fixed, base_requirement_id: requirement.id },
  })
  expect(changed.status()).toBe(201)
  await page.getByRole('button', { name: 'Сохранить как версию 2', exact: true }).click()
  await expect(page.getByRole('textbox')).toHaveValue(draft)
  await page.getByText('Показать новую серверную версию 2', { exact: true }).click()
  await expect(page.locator('pre')).toHaveText(fixed)
})

test('REUSED сохраняет прогон, пересчёт создаёт новый', async ({ page }) => {
  const request = page.request
  const { id } = await project(request, fixed)
  await page.goto(`/projects/${id}/analysis`)
  await start(page)
  await finished(request, id)
  await expect(
    page.getByRole('heading', { name: 'Нарушений не найдено', exact: true }),
  ).toBeVisible()
  await start(page)
  await expect(
    page.getByText('Показан сохранённый результат. Новый вызов LLM и TLC не выполнялся.'),
  ).toBeVisible()
  await finished(request, id, 1)
  await page.getByRole('button', { name: 'Пересчитать заново', exact: true }).click()
  await finished(request, id, 2)
})

test('потеря HTTP-ответа и повтор не создают второй принудительный прогон', async ({ page }) => {
  const request = page.request
  const { id } = await project(request, fixed)
  const keys: string[] = []
  let first = true
  await page.route(`**/api/projects/${id}/analyses`, async (route) => {
    keys.push(route.request().headers()['idempotency-key'] ?? '')
    const response = await route.fetch()
    if (first) {
      first = false
      await route.abort('failed')
    } else await route.fulfill({ response })
  })
  await page.goto(`/projects/${id}/analysis`)
  await page.getByRole('button', { name: 'Пересчитать заново', exact: true }).click()
  await expect(page.getByText('Анализ не запущен', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Пересчитать заново', exact: true }).click()
  await finished(request, id, 1)
  expect(keys).toHaveLength(2)
  expect(keys[0]).toBeTruthy()
  expect(keys[1]).toBe(keys[0])
})

test('командные роли и отзыв прав сохраняют несохранённый текст', async ({ page, browser }) => {
  const request = page.request
  const { id } = await project(request)
  const context = await browser.newContext({ baseURL: 'http://127.0.0.1:5184' })
  try {
    const editor = await register(context.request, 'Редактор')
    await page.goto(`/projects/${id}/members`)
    await page.getByLabel('Добавить участника', { exact: true }).fill(editor.email)
    await page.getByRole('button', { name: 'Добавить в проект', exact: true }).click()
    await expect(page.getByLabel(`Роль ${editor.email}`, { exact: true })).toHaveValue('EDITOR')
    const editing = await context.newPage()
    await editing.goto(`/projects/${id}`)
    const draft = `${original}\nНесохранённый текст команды.`
    await editing.getByRole('textbox').fill(draft)
    await page.getByLabel(`Роль ${editor.email}`, { exact: true }).selectOption('VIEWER')
    await expect(page.getByLabel(`Роль ${editor.email}`, { exact: true })).toHaveValue('VIEWER')
    await editing.getByRole('button', { name: 'Сохранить как версию 2', exact: true }).click()
    await expect(editing.getByRole('textbox')).toHaveValue(draft)
    await expect(editing.getByRole('textbox')).toHaveAttribute('readonly', '')
    const removed = await request.delete(`/api/projects/${id}/members/${editor.user.id}`)
    expect(removed.status()).toBe(204)
    expect((await context.request.get(`/api/projects/${id}`)).status()).toBe(403)
  } finally {
    await context.close()
  }
})
