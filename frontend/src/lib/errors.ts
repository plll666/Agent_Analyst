import { API_ERROR_CODES } from '../types/api'

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly requestId: string | null
  readonly retryAfterSeconds: number | null

  constructor(
    status: number,
    code: string,
    message: string,
    requestId: string | null = null,
    retryAfterSeconds: number | null = null,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.requestId = requestId
    this.retryAfterSeconds = retryAfterSeconds
  }

  get isUnauthenticated(): boolean {
    return this.status === 401 || this.code === API_ERROR_CODES.unauthenticated
  }

  get isNotFound(): boolean {
    return this.status === 404 || this.code === API_ERROR_CODES.notFound
  }
}

export const NETWORK_ERROR_MESSAGE =
  'Сервер недоступен. Проверьте, что API запущен, и повторите попытку.'

export const toUserMessage = (error: unknown): string => {
  if (error instanceof ApiError) {
    return `${error.message}${error.retryAfterSeconds === null ? '' : ` Повторите через ${error.retryAfterSeconds} с.`}${error.requestId === null ? '' : ` Номер обращения: ${error.requestId}`}`
  }

  if (error instanceof Error) {
    if (error.name === 'AbortError') {
      return 'Запрос отменён'
    }

    return NETWORK_ERROR_MESSAGE
  }

  return 'Что-то пошло не так. Попробуйте ещё раз.'
}
