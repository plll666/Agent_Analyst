export class RequestIdentity {
  private pending = new Map<string, string>()

  key(payload: unknown): string {
    const signature = JSON.stringify(payload)
    const existing = this.pending.get(signature)
    if (existing) return existing
    const key = crypto.randomUUID()
    this.pending.set(signature, key)
    return key
  }

  complete(payload: unknown): void {
    this.pending.delete(JSON.stringify(payload))
  }
}
