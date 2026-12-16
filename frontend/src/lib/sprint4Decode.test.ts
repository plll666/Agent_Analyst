import { describe, expect, it } from 'vitest'

import {
  DecodeError,
  decodeArtifact,
  decodeArtifactContent,
  decodeImportCapabilities,
  decodeProjectMember,
} from './decode'

describe('контракты спринта 4', () => {
  it('читает возможности PDF и серверные лимиты', () => {
    expect(
      decodeImportCapabilities({
        formats: ['txt', 'docx', 'pdf'],
        max_file_bytes: 10485760,
        max_text_chars: 200000,
        txt_encoding: 'utf-8',
        pdf: { text_layer_only: true, max_pages: 200, timeout_seconds: 30 },
      }),
    ).toMatchObject({
      formats: ['txt', 'docx', 'pdf'],
      pdf: { text_layer_only: true, max_pages: 200 },
    })
  })

  it('различает файл конкретного прогона и полный предпросмотр', () => {
    const artifact = decodeArtifact({
      id: 'a1',
      verification_id: 'v1',
      model_version_id: 'm1',
      build_index: 2,
      property_id: 'P1',
      kind: 'tla_spec',
      filename: 'P1.tla',
      content_type: 'text/plain',
      size_bytes: 300000,
      sha256: 'hash',
      created_at: '2026-12-01T00:00:00Z',
      availability: 'AVAILABLE',
    })
    const content = decodeArtifactContent({
      artifact_id: 'a1',
      text: '---- MODULE P1 ----',
      truncated: true,
      preview_limit_bytes: 262144,
    })
    expect(artifact).toMatchObject({
      verification_id: 'v1',
      model_version_id: 'm1',
      build_index: 2,
      property_id: 'P1',
    })
    expect(content.truncated).toBe(true)
    expect(() => decodeArtifact({ ...artifact, kind: 'other' })).toThrow(DecodeError)
  })

  it('отклоняет неизвестную роль участника', () => {
    const member = {
      user_id: 'u1',
      email: 'editor@example.com',
      display_name: null,
      role: 'EDITOR',
      joined_at: null,
    }
    expect(decodeProjectMember(member).role).toBe('EDITOR')
    expect(() => decodeProjectMember({ ...member, role: 'ADMIN' })).toThrow(DecodeError)
  })
})
