import type { Literal, ModelState } from '../../types/api'

export interface GraphOutcome {
  kind: 'success' | 'error' | 'neutral'
  label: string
  reason: string
  evidence: { variable: string; value: Literal }[]
}

export interface GraphNode {
  id: string
  state: ModelState
  original_id?: string
  step_number?: number
  state_number?: number
  collapsed?: { node_ids: string[]; edge_ids: string[]; label: string }
  is_initial: boolean
  is_terminal?: boolean
  outcome?: GraphOutcome | null
}

export interface GraphEdge {
  original_id?: string
  id: string
  source: string
  target: string
  condition?: string | null
  transition_name: string
  description: string | null
  source_reference: string | null
}

export interface ProcessGraph {
  direction?: 'RIGHT' | 'DOWN'
  nodes: GraphNode[]
  edges: GraphEdge[]
  truncated?: boolean
  truncation_reason?: string | null
}

export interface TraceStep {
  number: number
  node_id: string
  edge_id: string | null
  changed_variables: string[]
}

export interface TraceGraph extends ProcessGraph {
  trace_steps: TraceStep[]
}
