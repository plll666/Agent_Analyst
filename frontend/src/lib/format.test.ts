import { describe, expect, it } from 'vitest'

import {
  formatDuration,
  pluralize,
  pluralizeChats,
  pluralizeRequirements,
  pluralizeViolations,
} from './format'

describe('pluralize', () => {
  it('выбирает единственное число для 1', () => {
    expect(pluralize(1, 'чат', 'чата', 'чатов')).toBe('1 чат')
  })

  it('выбирает форму для 2-4', () => {
    expect(pluralize(2, 'чат', 'чата', 'чатов')).toBe('2 чата')
    expect(pluralize(4, 'чат', 'чата', 'чатов')).toBe('4 чата')
  })

  it('выбирает множественное число для 5 и 0', () => {
    expect(pluralize(5, 'чат', 'чата', 'чатов')).toBe('5 чатов')
    expect(pluralize(0, 'чат', 'чата', 'чатов')).toBe('0 чатов')
  })

  it('не склоняет числа, оканчивающиеся на 11-14', () => {
    expect(pluralize(11, 'чат', 'чата', 'чатов')).toBe('11 чатов')
    expect(pluralize(12, 'чат', 'чата', 'чатов')).toBe('12 чатов')
    expect(pluralize(14, 'чат', 'чата', 'чатов')).toBe('14 чатов')
  })

  it('учитывает последние две цифры при больших числах', () => {
    expect(pluralize(111, 'чат', 'чата', 'чатов')).toBe('111 чатов')
    expect(pluralize(121, 'чат', 'чата', 'чатов')).toBe('121 чат')
  })
})

describe('подписи счётчиков', () => {
  it('склоняет чаты', () => {
    expect(pluralizeChats(1)).toBe('1 чат')
    expect(pluralizeChats(3)).toBe('3 чата')
    expect(pluralizeChats(7)).toBe('7 чатов')
  })

  it('склоняет версии требований', () => {
    expect(pluralizeRequirements(1)).toBe('1 версия требования')
    expect(pluralizeRequirements(2)).toBe('2 версии требований')
    expect(pluralizeRequirements(5)).toBe('5 версий требований')
  })

  it('склоняет нарушения', () => {
    expect(pluralizeViolations(1)).toBe('1 нарушение')
    expect(pluralizeViolations(3)).toBe('3 нарушения')
    expect(pluralizeViolations(9)).toBe('9 нарушений')
  })
})

describe('formatDuration', () => {
  it('печатает миллисекунды как есть', () => {
    expect(formatDuration(812)).toBe('812 мс')
  })

  it('переводит секунды с запятой вместо точки', () => {
    expect(formatDuration(1500)).toBe('1,5 с')
    expect(formatDuration(640)).toBe('640 мс')
  })

  it('печатает ровно секунду', () => {
    expect(formatDuration(1000)).toBe('1,0 с')
  })
})
