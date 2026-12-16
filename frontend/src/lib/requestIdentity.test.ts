import { describe, expect, it } from 'vitest'

import { RequestIdentity } from './requestIdentity'

describe('повтор запуска после потери ответа', () => {
  it('сохраняет ключ операции до подтверждения и разделяет явные пересчёты', () => {
    const identity = new RequestIdentity()
    const payload = { requirementId: 'r1', reasoning: true, forceRecompute: true }
    const original = identity.key(payload)
    expect(identity.key({ ...payload })).toBe(original)
    expect(identity.key({ ...payload, requirementId: 'r2' })).not.toBe(original)
    identity.complete(payload)
    expect(identity.key(payload)).not.toBe(original)
  })
})
