import { decodeApiErrorDetail, DecodeError } from './decode'
import type { Decoder } from './decode'
import { ApiError } from './errors'

export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '/api'

export const HTTP_METHODS = {
  get: 'GET',
  post: 'POST',
  patch: 'PATCH',
  delete: 'DELETE',
} as const

export type HttpMethod = (typeof HTTP_METHODS)[keyof typeof HTTP_METHODS]

const UNAUTHENTICATED_SILENT_PATHS = new Set([
  '/auth/login',
  '/auth/register',
  '/auth/logout',
  '/auth/me',
])

export interface RequestOptions {
  method?: HttpMethod
  body?: unknown
  signal?: AbortSignal
  idempotencyKey?: string
}

type SessionExpiredHandler = () => void

let sessionExpiredHandler: SessionExpiredHandler | null = null

export const setSessionExpiredHandler = (handler: SessionExpiredHandler | null): void => {
  sessionExpiredHandler = handler
}

export const apiRequest = async <T>(
  path: string,
  decode: Decoder<T>,
  options: RequestOptions = {},
): Promise<T> => {
  const { method = HTTP_METHODS.get, body, signal, idempotencyKey } = options

  const init: RequestInit = { method, credentials: 'include' }
  const headers: Record<string, string> = {}

  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(body)
  }

  if (idempotencyKey !== undefined) headers['Idempotency-Key'] = idempotencyKey
  if (Object.keys(headers).length > 0) init.headers = headers

  if (signal !== undefined) {
    init.signal = signal
  }

  const response = await fetch(`${API_BASE_URL}${path}`, init)

  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null)
    const detail = decodeApiErrorDetail(payload)

    if (response.status === 401 && !UNAUTHENTICATED_SILENT_PATHS.has(path)) {
      sessionExpiredHandler?.()
    }

    const context =
      typeof payload === 'object' &&
      payload !== null &&
      'detail' in payload &&
      typeof payload.detail === 'object' &&
      payload.detail !== null &&
      'context' in payload.detail &&
      typeof payload.detail.context === 'object' &&
      payload.detail.context !== null
        ? (payload.detail.context as Record<string, unknown>)
        : null
    const retryAfter = response.headers.get('Retry-After')
    throw new ApiError(
      response.status,
      detail.code,
      detail.message,
      typeof context?.request_id === 'string'
        ? context.request_id
        : response.headers.get('X-Request-ID'),
      retryAfter !== null && Number.isFinite(Number(retryAfter)) ? Number(retryAfter) : null,
    )
  }

  if (response.status === 204) {
    return decode(undefined)
  }

  const payload: unknown = await response.json().catch(() => null)

  try {
    return decode(payload)
  } catch (error) {
    if (error instanceof DecodeError) {
      throw error
    }

    throw new DecodeError('Ответ сервера не соответствует контракту')
  }
}

export const apiUpload = async <T>(path: string, file: File, decode: Decoder<T>): Promise<T> => {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    method: HTTP_METHODS.post,
    credentials: 'include',
    body: (() => {
      const data = new FormData()
      data.append('file', file)
      return data
    })(),
  })

  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null)
    const detail = decodeApiErrorDetail(payload)
    if (response.status === 401) sessionExpiredHandler?.()
    const retryAfter = response.headers.get('Retry-After')
    throw new ApiError(
      response.status,
      detail.code,
      detail.message,
      response.headers.get('X-Request-ID'),
      retryAfter !== null && Number.isFinite(Number(retryAfter)) ? Number(retryAfter) : null,
    )
  }

  const payload: unknown = await response.json().catch(() => null)
  try {
    return decode(payload)
  } catch (error) {
    if (error instanceof DecodeError) throw error
    throw new DecodeError('Ответ сервера не соответствует контракту')
  }
}
