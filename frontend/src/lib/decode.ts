import {
  API_ERROR_CODES,
  MODEL_VALIDATION_STATUSES,
  MODEL_SOURCES,
  PROPERTY_TYPES,
  ROOT_CAUSES,
  VARIABLE_TYPES,
  VERIFICATION_STATUSES,
} from '../types/api'
import type {
  ApiErrorDetail,
  Artifact,
  ArtifactContent,
  AnalysisStage,
  BehavioralModel,
  Effect,
  Expression,
  Literal,
  LlmCapabilities,
  ModelProperty,
  ModelState,
  ModelTransition,
  ModelVariable,
  ModelVersion,
  ProfileSummary,
  Project,
  ProjectMember,
  RequirementFragment,
  RequirementImport,
  RequirementImportCapabilities,
  RelatedRequirement,
  Requirement,
  RootCause,
  User,
  Verification,
  VerificationCounterexample,
  VerificationStatistics,
  VerificationStep,
  VariableType,
  PropertyType,
  VerificationStatus,
} from '../types/api'

export type Decoder<T> = (value: unknown) => T

export class DecodeError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'DecodeError'
  }
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

const readString = (source: Record<string, unknown>, key: string): string => {
  const value = source[key]

  if (typeof value !== 'string') {
    throw new DecodeError(`Ожидалась строка в поле «${key}»`)
  }

  return value
}

const readNullableString = (source: Record<string, unknown>, key: string): string | null => {
  const value = source[key]

  if (value === null || value === undefined) {
    return null
  }

  if (typeof value !== 'string') {
    throw new DecodeError(`Ожидалась строка или null в поле «${key}»`)
  }

  return value
}

const readNumber = (source: Record<string, unknown>, key: string): number => {
  const value = source[key]

  if (typeof value !== 'number' || Number.isNaN(value)) {
    throw new DecodeError(`Ожидалось число в поле «${key}»`)
  }

  return value
}

const readBoolean = (source: Record<string, unknown>, key: string): boolean => {
  const value = source[key]

  if (typeof value !== 'boolean') {
    throw new DecodeError(`Ожидалось true или false в поле «${key}»`)
  }

  return value
}

const readArray = (source: Record<string, unknown>, key: string): unknown[] => {
  const value = source[key]

  if (!Array.isArray(value)) {
    throw new DecodeError(`Ожидался список в поле «${key}»`)
  }

  return value
}

const expectRecord = (value: unknown): Record<string, unknown> => {
  if (!isRecord(value)) {
    throw new DecodeError('Ожидался JSON-объект')
  }

  return value
}

const expectArray = (value: unknown, label: string): unknown[] => {
  if (!Array.isArray(value)) {
    throw new DecodeError(`Ожидался список в «${label}»`)
  }

  return value
}

const readStringArray = (value: unknown[], label: string): string[] =>
  value.map((item) => {
    if (typeof item !== 'string') {
      throw new DecodeError(`Ожидались строки в списке «${label}»`)
    }

    return item
  })

export const decodeUser: Decoder<User> = (value) => {
  const source = expectRecord(value)

  return {
    id: readString(source, 'id'),
    email: readString(source, 'email'),
    display_name: readNullableString(source, 'display_name'),
    created_at: readString(source, 'created_at'),
    last_login_at: readNullableString(source, 'last_login_at'),
  }
}

export const decodeProject: Decoder<Project> = (value) => {
  const source = expectRecord(value)
  const permissions = source['permissions']
  const features = source['feature_capabilities']
  const role = source['my_role']

  return {
    id: readString(source, 'id'),
    name: readString(source, 'name'),
    description: readNullableString(source, 'description'),
    created_at: readString(source, 'created_at'),
    updated_at: readString(source, 'updated_at'),
    owner_id: readNullableString(source, 'owner_id'),
    current_requirement_id: readNullableString(source, 'current_requirement_id'),
    ...(role === 'OWNER' || role === 'EDITOR' || role === 'VIEWER' ? { my_role: role } : {}),
    ...(isRecord(permissions)
      ? {
          permissions: {
            read: readBoolean(permissions, 'read'),
            edit_project: readBoolean(permissions, 'edit_project'),
            manage_members: readBoolean(permissions, 'manage_members'),
            edit_requirements: readBoolean(permissions, 'edit_requirements'),
            run_analysis: readBoolean(permissions, 'run_analysis'),
            cancel_analysis: readBoolean(permissions, 'cancel_analysis'),
            download_files: readBoolean(permissions, 'download_files'),
          },
        }
      : {}),
    ...(isRecord(features)
      ? {
          feature_capabilities: {
            process_graph: features['process_graph'] === true,
            fix_proposals: features['fix_proposals'] === true,
          },
        }
      : {}),
  }
}

export const decodeProjectMember: Decoder<ProjectMember> = (value) => {
  const source = expectRecord(value)
  const role = readString(source, 'role')
  if (role !== 'OWNER' && role !== 'EDITOR' && role !== 'VIEWER') {
    throw new DecodeError('Неизвестная роль участника')
  }
  return {
    user_id: readString(source, 'user_id'),
    email: readString(source, 'email'),
    display_name: readNullableString(source, 'display_name'),
    role,
    joined_at: readNullableString(source, 'joined_at'),
  }
}

export const decodeRequirement: Decoder<Requirement> = (value) => {
  const source = expectRecord(value)

  return {
    id: readString(source, 'id'),
    project_id: readString(source, 'project_id'),
    version: readNumber(source, 'version'),
    raw_text: readString(source, 'raw_text'),
    is_current: readBoolean(source, 'is_current'),
    created_at: readString(source, 'created_at'),
    source_import_id: readNullableString(source, 'source_import_id'),
    source_modified: source['source_modified'] === true,
    ...(isRecord(source['created_by'])
      ? {
          created_by: {
            id: readString(source['created_by'], 'id'),
            display_name: readNullableString(source['created_by'], 'display_name'),
          },
        }
      : {}),
    parent_requirement_id: readNullableString(source, 'parent_requirement_id'),
    restored_from_id: readNullableString(source, 'restored_from_id'),
    ...(typeof source['origin'] === 'string'
      ? { origin: source['origin'] as NonNullable<Requirement['origin']> }
      : {}),
    ...(source['fragments'] === undefined
      ? {}
      : { fragments: readArray(source, 'fragments').map(decodeRequirementFragment) }),
  }
}

const decodeRequirementFragment = (value: unknown): RequirementFragment => {
  const source = expectRecord(value)
  const kind = readString(source, 'kind')
  if (kind !== 'paragraph' && kind !== 'table_cell') {
    throw new DecodeError(`Неизвестный тип фрагмента «${kind}»`)
  }
  return {
    id: readString(source, 'id'),
    kind,
    start: readNumber(source, 'start'),
    end: readNumber(source, 'end'),
    source_locator: readNullableString(source, 'source_locator'),
    page_number: typeof source['page_number'] === 'number' ? source['page_number'] : null,
  }
}

export const decodeRequirementImport: Decoder<RequirementImport> = (value) => {
  const source = expectRecord(value)
  const format = readString(source, 'format')
  if (format !== 'txt' && format !== 'docx' && format !== 'pdf') {
    throw new DecodeError(`Неизвестный формат требования «${format}»`)
  }
  return {
    id: readString(source, 'id'),
    project_id: readString(source, 'project_id'),
    filename: readString(source, 'filename'),
    format,
    size_bytes: readNumber(source, 'size_bytes'),
    sha256: readString(source, 'sha256'),
    raw_text: readString(source, 'raw_text'),
    fragments: readArray(source, 'fragments').map(decodeRequirementFragment),
    warnings: readArray(source, 'warnings').map((item) => {
      const warning = expectRecord(item)
      return {
        code: readString(warning, 'code'),
        message: readString(warning, 'message'),
        pages: Array.isArray(warning['pages'])
          ? warning['pages'].filter((page): page is number => typeof page === 'number')
          : [],
      }
    }),
    created_at: readString(source, 'created_at'),
    page_count: typeof source['page_count'] === 'number' ? source['page_count'] : null,
    ...(typeof source['extraction_version'] === 'string'
      ? { extraction_version: source['extraction_version'] }
      : {}),
  }
}

export const decodeImportCapabilities: Decoder<RequirementImportCapabilities> = (value) => {
  const source = expectRecord(value)
  const formats = readStringArray(readArray(source, 'formats'), 'formats').filter(
    (format): format is 'txt' | 'docx' | 'pdf' =>
      format === 'txt' || format === 'docx' || format === 'pdf',
  )
  const pdf = source['pdf']
  return {
    formats,
    max_file_bytes: readNumber(source, 'max_file_bytes'),
    max_text_chars: readNumber(source, 'max_text_chars'),
    txt_encoding: readString(source, 'txt_encoding'),
    ...(isRecord(pdf)
      ? {
          pdf: {
            text_layer_only: readBoolean(pdf, 'text_layer_only'),
            max_pages: readNumber(pdf, 'max_pages'),
            timeout_seconds: readNumber(pdf, 'timeout_seconds'),
          },
        }
      : {}),
  }
}

export const decodeArtifact: Decoder<Artifact> = (value) => {
  const source = expectRecord(value)
  const kind = readString(source, 'kind')
  const availability = readString(source, 'availability')
  if (kind !== 'tla_spec' && kind !== 'tlc_config' && kind !== 'tlc_output') {
    throw new DecodeError('Неизвестный вид артефакта')
  }
  if (!['AVAILABLE', 'MISSING', 'UNKNOWN'].includes(availability)) {
    throw new DecodeError('Неизвестная доступность артефакта')
  }
  return {
    id: readString(source, 'id'),
    verification_id: readString(source, 'verification_id'),
    model_version_id: readNullableString(source, 'model_version_id'),
    build_index: typeof source['build_index'] === 'number' ? source['build_index'] : null,
    property_id: readNullableString(source, 'property_id'),
    kind,
    filename: readString(source, 'filename'),
    content_type: readString(source, 'content_type'),
    size_bytes: readNumber(source, 'size_bytes'),
    sha256: readString(source, 'sha256'),
    created_at: readString(source, 'created_at'),
    availability: availability as Artifact['availability'],
  }
}

export const decodeArtifactContent: Decoder<ArtifactContent> = (value) => {
  const source = expectRecord(value)
  return {
    artifact_id: readString(source, 'artifact_id'),
    text: readString(source, 'text'),
    truncated: readBoolean(source, 'truncated'),
    preview_limit_bytes: readNumber(source, 'preview_limit_bytes'),
  }
}

const decodeLiteral = (value: unknown): Literal => {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') {
    return value
  }

  if (typeof value === 'number' && !Number.isNaN(value)) {
    return value
  }

  throw new DecodeError('Ожидалось строковое, числовое или булево значение')
}

const decodeLiteralArray = (value: unknown[]): Literal[] => value.map(decodeLiteral)

const decodeState = (value: unknown): ModelState => {
  const source = expectRecord(value)
  const state: ModelState = {}

  for (const [name, item] of Object.entries(source)) {
    state[name] = decodeLiteral(item)
  }

  return state
}

const decodeExpression = (value: unknown): Expression => {
  const source = expectRecord(value)

  if ('var' in source) {
    return { var: readString(source, 'var') }
  }

  if ('eq' in source) {
    const operands = readArray(source, 'eq')

    if (operands.length !== 2) {
      throw new DecodeError('В «eq» ожидались два операнда')
    }

    return { eq: [decodeExpression(operands[0]), decodeLiteral(operands[1])] }
  }

  if ('in' in source) {
    const operands = readArray(source, 'in')

    if (operands.length !== 2) {
      throw new DecodeError('В «in» ожидались операнд и список значений')
    }

    return {
      in: [decodeExpression(operands[0]), decodeLiteralArray(expectArray(operands[1], 'in'))],
    }
  }

  if ('and' in source) {
    return { and: readArray(source, 'and').map(decodeExpression) }
  }

  throw new DecodeError('Неизвестное выражение в модели')
}

const decodeOptionalExpression = (value: unknown): Expression | null =>
  value === null || value === undefined ? null : decodeExpression(value)

const decodeEffect = (value: unknown): Effect => {
  const source = expectRecord(value)
  const entries = Object.entries(source)
  const operator = entries.at(0)

  if (operator === undefined) {
    throw new DecodeError('Пустой эффект в модели')
  }

  return {
    operator: operator[0],
    arguments: decodeLiteralArray(
      operator[1] === undefined ? [] : expectArray(operator[1], operator[0]),
    ),
  }
}

const decodeVariable = (value: unknown): ModelVariable => {
  const source = expectRecord(value)
  const type = readString(source, 'type')

  if (!Object.values(VARIABLE_TYPES).includes(type as VariableType)) {
    throw new DecodeError(`Неизвестный тип переменной «${type}»`)
  }

  const min = source['min']
  const max = source['max']

  return {
    name: readString(source, 'name'),
    type: type as VariableType,
    values:
      source['values'] === undefined ? [] : readStringArray(readArray(source, 'values'), 'values'),
    min: typeof min === 'number' ? min : null,
    max: typeof max === 'number' ? max : null,
  }
}

const decodeTransition = (value: unknown): ModelTransition => {
  const source = expectRecord(value)

  return {
    name: readString(source, 'name'),
    guard: decodeOptionalExpression(source['guard']),
    effects: readArray(source, 'effects').map(decodeEffect),
    source_reference: readNullableString(source, 'source_reference'),
  }
}

const decodeProperty = (value: unknown): ModelProperty => {
  const source = expectRecord(value)
  const type = readString(source, 'type')

  if (!Object.values(PROPERTY_TYPES).includes(type as PropertyType)) {
    throw new DecodeError(`Неизвестный тип свойства «${type}»`)
  }

  return {
    id: readString(source, 'id'),
    type: type as PropertyType,
    expression: decodeOptionalExpression(source['expression']),
    description: readNullableString(source, 'description'),
  }
}

export const decodeBehavioralModel: Decoder<BehavioralModel> = (value) => {
  const source = expectRecord(value)

  return {
    variables: readArray(source, 'variables').map(decodeVariable),
    initial: decodeState(source['initial']),
    transitions: readArray(source, 'transitions').map(decodeTransition),
    properties: readArray(source, 'properties').map(decodeProperty),
  }
}

export const decodeModelVersion: Decoder<ModelVersion> = (value) => {
  const source = expectRecord(value)
  const source_ = readString(source, 'source')
  const validationStatus = readString(source, 'validation_status')

  if (!Object.values(MODEL_SOURCES).includes(source_ as ModelVersion['source'])) {
    throw new DecodeError(`Неизвестный источник модели «${source_}»`)
  }

  if (
    !Object.values(MODEL_VALIDATION_STATUSES).includes(
      validationStatus as ModelVersion['validation_status'],
    )
  ) {
    throw new DecodeError(`Неизвестный статус валидации «${validationStatus}»`)
  }

  const validationErrors = source['validation_errors']

  return {
    id: readString(source, 'id'),
    project_id: readString(source, 'project_id'),
    version: readNumber(source, 'version'),
    fix_proposal_id: readNullableString(source, 'fix_proposal_id'),
    requirement_id: readNullableString(source, 'requirement_id'),
    source: source_ as ModelVersion['source'],
    schema_hash: readString(source, 'schema_hash'),
    validation_status: validationStatus as ModelVersion['validation_status'],
    validation_errors:
      validationErrors === null || validationErrors === undefined
        ? []
        : readStringArray(
            Array.isArray(validationErrors) ? validationErrors : [],
            'validation_errors',
          ),
    document: decodeBehavioralModel(source['document']),
    created_at: readString(source, 'created_at'),
  }
}

const decodeVerificationStep = (value: unknown): VerificationStep => {
  const source = expectRecord(value)

  return {
    number: readNumber(source, 'number'),
    transition: readNullableString(source, 'transition'),
    state: decodeState(source['state']),
  }
}

const decodeCounterexample = (value: unknown): VerificationCounterexample => {
  const source = expectRecord(value)

  return { steps: readArray(source, 'steps').map(decodeVerificationStep) }
}

const decodeStatistics = (value: unknown): VerificationStatistics => {
  const source = expectRecord(value)

  return {
    states_generated: readNumber(source, 'states_generated'),
    distinct_states: readNumber(source, 'distinct_states'),
    depth: readNumber(source, 'depth'),
  }
}

const decodeRelatedRequirement = (value: unknown): RelatedRequirement => {
  const source = expectRecord(value)

  return {
    paragraph_ref: readNullableString(source, 'paragraph_ref'),
    quote: readNullableString(source, 'quote'),
    requirement_id: readNullableString(source, 'requirement_id'),
    start: typeof source['start'] === 'number' ? source['start'] : null,
    end: typeof source['end'] === 'number' ? source['end'] : null,
  }
}

const decodeStage = (value: unknown): AnalysisStage => {
  const source = expectRecord(value)
  const scope = readString(source, 'scope')
  const state = readString(source, 'state')
  if (scope !== 'agent' && scope !== 'core') throw new DecodeError('Неизвестная область этапа')
  if (!['RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'SKIPPED'].includes(state)) {
    throw new DecodeError(`Неизвестное состояние этапа «${state}»`)
  }
  return {
    stage_id: readString(source, 'stage_id'),
    parent_stage_id: readNullableString(source, 'parent_stage_id'),
    scope,
    name: readString(source, 'name'),
    state: state as AnalysisStage['state'],
    build_index: typeof source['build_index'] === 'number' ? source['build_index'] : null,
    attempt: readNumber(source, 'attempt'),
    property_id: readNullableString(source, 'property_id'),
    started_at: readNullableString(source, 'started_at'),
    finished_at: readNullableString(source, 'finished_at'),
    duration_ms: typeof source['duration_ms'] === 'number' ? source['duration_ms'] : null,
    reason_code: readNullableString(source, 'reason_code'),
    message: readNullableString(source, 'message'),
    statistics:
      source['statistics'] === null || source['statistics'] === undefined
        ? null
        : decodeStatistics(source['statistics']),
  }
}

export const decodeVerification: Decoder<Verification> = (value) => {
  const source = expectRecord(value)
  const status = readString(source, 'status')

  if (!Object.values(VERIFICATION_STATUSES).includes(status as VerificationStatus)) {
    throw new DecodeError(`Неизвестный статус проверки «${status}»`)
  }

  const statistics = source['statistics']
  const counterexample = source['counterexample']
  const relatedRequirements = source['related_requirements']
  const duration = source['duration_ms']
  const rootCause = source['root_cause']

  if (
    rootCause !== null &&
    rootCause !== undefined &&
    !Object.values(ROOT_CAUSES).includes(rootCause as RootCause)
  ) {
    throw new DecodeError(`Неизвестный класс причины «${String(rootCause)}»`)
  }

  const verification: Verification = {
    id: readString(source, 'id'),
    project_id: readString(source, 'project_id'),
    model_version_id: readNullableString(source, 'model_version_id'),
    requirement_id: readNullableString(source, 'requirement_id'),
    property_id: readNullableString(source, 'property_id'),
    fix_proposal_id: readNullableString(source, 'fix_proposal_id'),
    input_kind: source['input_kind'] === 'FIX_CANDIDATE' ? 'FIX_CANDIDATE' : 'REQUIREMENT',
    status: status as VerificationStatus,
    engine: readString(source, 'engine'),
    engine_version: readNullableString(source, 'engine_version'),
    statistics:
      statistics === null || statistics === undefined ? null : decodeStatistics(statistics),
    counterexample:
      counterexample === null || counterexample === undefined
        ? null
        : decodeCounterexample(counterexample),
    related_requirements:
      relatedRequirements === null || relatedRequirements === undefined
        ? []
        : (Array.isArray(relatedRequirements) ? relatedRequirements : []).map(
            decodeRelatedRequirement,
          ),
    duration_ms: typeof duration === 'number' ? duration : null,
    error_detail: readNullableString(source, 'error_detail'),
    business_summary:
      typeof source['business_summary'] === 'string' ? source['business_summary'] : '',
    hypothesis: readNullableString(source, 'hypothesis'),
    question: readNullableString(source, 'question'),
    root_cause: rootCause === null || rootCause === undefined ? null : (rootCause as RootCause),
    reasoning: typeof source['reasoning'] === 'boolean' ? source['reasoning'] : null,
    created_at: readString(source, 'created_at'),
    reason_code: readNullableString(source, 'reason_code'),
  }
  if (isRecord(source['freshness'])) {
    const freshness = source['freshness']
    const requirement = readString(freshness, 'requirement')
    const configuration = readString(freshness, 'configuration')
    if (
      ['CURRENT', 'PREVIOUS', 'UNKNOWN'].includes(requirement) &&
      ['MATCH', 'DIFFERENT', 'UNKNOWN'].includes(configuration)
    ) {
      verification.freshness = {
        requirement: requirement as NonNullable<Verification['freshness']>['requirement'],
        configuration: configuration as NonNullable<Verification['freshness']>['configuration'],
        current_requirement_id: readNullableString(freshness, 'current_requirement_id'),
      }
    }
  }
  if (isRecord(source['reasoning_info'])) {
    const info = source['reasoning_info']
    const mode = readString(info, 'effective_mode')
    const confirmation = readString(info, 'confirmation')
    if (
      ['ON', 'OFF', 'PROVIDER_DEFAULT'].includes(mode) &&
      ['CONFIRMED', 'UNKNOWN', 'NOT_APPLICABLE'].includes(confirmation)
    ) {
      verification.reasoning_info = {
        requested: typeof info['requested'] === 'boolean' ? info['requested'] : null,
        effective_mode: mode as NonNullable<Verification['reasoning_info']>['effective_mode'],
        capability_state: readString(info, 'capability_state'),
        confirmation: confirmation as NonNullable<Verification['reasoning_info']>['confirmation'],
        provider_parameters: isRecord(info['provider_parameters'])
          ? info['provider_parameters']
          : {},
      }
    }
  }
  if (isRecord(source['report_capabilities'])) {
    const report = source['report_capabilities']
    verification.report_capabilities = {
      property_results: report['property_results'] === true,
      coverage_audit: report['coverage_audit'] === true,
      llm_metrics: report['llm_metrics'] === true,
    }
  }
  if (isRecord(source['created_by'])) {
    verification.created_by = {
      id: readString(source['created_by'], 'id'),
      display_name: readNullableString(source['created_by'], 'display_name'),
    }
  }
  const activeStages = source['active_stages']
  if (activeStages !== undefined) {
    verification.active_stages = readArray(source, 'active_stages').map(decodeStage)
  }
  if (typeof source['execution_status'] === 'string') {
    const executionStatus = source['execution_status']
    if (
      ['QUEUED', 'RUNNING', 'CANCELLING', 'COMPLETED', 'FAILED', 'CANCELLED'].includes(
        executionStatus,
      )
    ) {
      verification.execution_status = executionStatus as NonNullable<
        Verification['execution_status']
      >
    } else {
      throw new DecodeError(`Неизвестное состояние прогона «${executionStatus}»`)
    }
  }
  if (typeof source['input_key'] === 'string') verification.input_key = source['input_key']
  verification.started_at = readNullableString(source, 'started_at')
  verification.finished_at = readNullableString(source, 'finished_at')
  if (typeof source['last_event_seq'] === 'number') {
    verification.last_event_seq = source['last_event_seq']
  }
  return verification
}

export const decodeLlmCapabilities: Decoder<LlmCapabilities> = (value) => {
  const source = expectRecord(value)
  const reasoning = expectRecord(source['reasoning'])
  const available = reasoning['available']

  return {
    model: readString(source, 'model'),
    ...(typeof source['config_id'] === 'string' ? { config_id: source['config_id'] } : {}),
    reasoning: {
      available: typeof available === 'boolean' ? available : null,
      always_on: reasoning['always_on'] === true,
      source: typeof reasoning['source'] === 'string' ? reasoning['source'] : 'unknown',
      detail: readNullableString(reasoning, 'detail'),
      ...(typeof reasoning['state'] === 'string'
        ? { state: reasoning['state'] as NonNullable<LlmCapabilities['reasoning']['state']> }
        : {}),
      checked_at: readNullableString(reasoning, 'checked_at'),
      retry_after_seconds:
        typeof reasoning['retry_after_seconds'] === 'number'
          ? reasoning['retry_after_seconds']
          : null,
    },
  }
}

export const decodeProfileSummary: Decoder<ProfileSummary> = (value) => {
  const source = expectRecord(value)

  return {
    user: decodeUser(source['user']),
    projects_count: readNumber(source, 'projects_count'),
    requirement_versions_count: readNumber(source, 'requirement_versions_count'),
    verification_count: readNumber(source, 'verification_count'),
    violation_count: readNumber(source, 'violation_count'),
    last_verification_at: readNullableString(source, 'last_verification_at'),
  }
}

export const decodeCollection =
  <T>(decodeItem: Decoder<T>): Decoder<T[]> =>
  (value) => {
    const source = expectRecord(value)
    const items = source['items']

    if (!Array.isArray(items)) {
      throw new DecodeError('Ожидался список в поле «items»')
    }

    return items.map(decodeItem)
  }

export const decodeVoid: Decoder<undefined> = () => undefined

export const decodeApiErrorDetail: Decoder<ApiErrorDetail> = (value) => {
  if (!isRecord(value)) {
    return {
      code: API_ERROR_CODES.validation,
      message: 'Сервер вернул некорректный ответ',
    }
  }

  const detail = value['detail']

  if (typeof detail === 'string') {
    return { code: API_ERROR_CODES.validation, message: detail }
  }

  if (isRecord(detail)) {
    const code = detail['code']
    const message = detail['message']

    return {
      code: typeof code === 'string' ? code : API_ERROR_CODES.validation,
      message: typeof message === 'string' ? message : 'Запрос завершился ошибкой',
    }
  }

  return { code: API_ERROR_CODES.validation, message: 'Запрос завершился ошибкой' }
}
