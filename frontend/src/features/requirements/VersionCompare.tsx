import type { Requirement } from '../../types/api'

type DiffLine = { kind: 'same' | 'added' | 'removed'; text: string }

function compare(before: string, after: string): DiffLine[] {
  const left = before.split('\n')
  const right = after.split('\n')
  if (left.length * right.length > 90000)
    return [{ kind: 'removed', text: 'Текст слишком большой для построчного сравнения' }]
  const table = Array.from({ length: left.length + 1 }, () => new Uint16Array(right.length + 1))
  for (let i = left.length - 1; i >= 0; i--) {
    for (let j = right.length - 1; j >= 0; j--) {
      table[i]![j] =
        left[i] === right[j]
          ? table[i + 1]![j + 1]! + 1
          : Math.max(table[i + 1]![j]!, table[i]![j + 1]!)
    }
  }
  const lines: DiffLine[] = []
  let i = 0
  let j = 0
  while (i < left.length || j < right.length) {
    if (i < left.length && j < right.length && left[i] === right[j]) {
      lines.push({ kind: 'same', text: left[i]! })
      i++
      j++
    } else if (j < right.length && (i === left.length || table[i]![j + 1]! >= table[i + 1]![j]!)) {
      lines.push({ kind: 'added', text: right[j]! })
      j++
    } else {
      lines.push({ kind: 'removed', text: left[i]! })
      i++
    }
  }
  return lines
}

export function VersionCompare({ older, current }: { older: Requirement; current: Requirement }) {
  const lines = compare(older.raw_text, current.raw_text)
  return (
    <section className="overflow-hidden rounded-card border border-line bg-surface/70 shadow-card">
      <div className="border-b border-line px-5 py-4">
        <h2 className="text-sm font-semibold">
          Сравнение версий {older.version} → {current.version}
        </h2>
        <p className="mt-1 text-xs text-subtle">
          Удалённые и добавленные строки по отношению к текущей версии
        </p>
      </div>
      <div className="max-h-80 overflow-auto bg-[#10151c] p-4 font-mono text-xs leading-6">
        {lines.map((line, index) => (
          <div
            key={index}
            className={
              line.kind === 'added'
                ? 'bg-success/10 text-[#9cc9a1]'
                : line.kind === 'removed'
                  ? 'bg-danger/10 text-[#e7a3a3]'
                  : 'text-[#8a98a7]'
            }
          >
            <span className="mr-3 inline-block w-3 select-none">
              {line.kind === 'added' ? '+' : line.kind === 'removed' ? '−' : ' '}
            </span>
            <span className="whitespace-pre-wrap break-words">{line.text || ' '}</span>
          </div>
        ))}
      </div>
    </section>
  )
}
