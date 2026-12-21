export interface Proposal {
  parent_proposal_id?: string | null
  candidate_sha256?: string | null
  candidate_text: string | null
  property_id: string
  is_stale: boolean
  can_accept: boolean
  accepted_requirement_id: string | null
  id: string
  source_verification_id: string
  source_requirement_id: string
  status:
    | 'GENERATING'
    | 'READY'
    | 'GENERATION_FAILED'
    | 'VALIDATING'
    | 'VALIDATED'
    | 'ACCEPTED'
    | 'REJECTED'
  edits: { original_text: string; replacement_text: string }[]
  explanation: string | null
  behavioral_change: string | null
  assumptions: string[]
  question: string | null
  validation_verification_id: string | null
  intent_review?: { status: 'PRESERVED' | 'CHANGED' | 'UNKNOWN'; explanation: string } | null
}

export const decodeProposal = (value: unknown): Proposal => {
  if (
    !value ||
    typeof value !== 'object' ||
    !('id' in value) ||
    !('status' in value) ||
    !('edits' in value)
  )
    throw new Error('Некорректное предложение')
  return value as Proposal
}
