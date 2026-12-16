"""Цитаты из текста требования, уникальные Unicode-смещения и привязка к страницам PDF.

Цитата — это дословный фрагмент исходного текста. Проверяется она при
построении модели, при аудите и при объяснении контрпримера. Для импортированных
документов (PDF/DOCX) цитата сопоставляется с точными Unicode code point
смещениями ``[start, end)`` по сохранённому тексту
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

MIN_QUOTE_LENGTH = 12
"""Минимальная длина нормализованной цитаты."""

MIN_QUOTE_WORDS = 2
"""Минимум слов в цитате: одно длинное слово не подтверждает правило."""


class SourceFragment(Protocol):
    """Фрагмент импортированного документа со смещениями и страницей."""

    @property
    def id(self) -> str:
        """Идентификатор фрагмента."""
        ...

    @property
    def start(self) -> int:
        """Начало фрагмента в Unicode-кодовых точках (включительно)."""
        ...

    @property
    def end(self) -> int:
        """Конец фрагмента в Unicode-кодовых точках (не включительно)."""
        ...

    @property
    def source_locator(self) -> str | None:
        """Локатор источника (например, ``page:2``)."""
        ...

    @property
    def page_number(self) -> int | None:
        """Номер страницы (с 1) либо ``None``."""
        ...


@dataclass(frozen=True, slots=True)
class CitationSpan:
    """Точная позиция цитаты и её подтверждённая привязка к странице источника."""

    quote: str
    start: int | None
    end: int | None
    page_number: int | None
    source_locator: str | None


def normalize(text: str) -> str:
    """Свести пробелы, чтобы цитата не ломалась на переносах строк и NBSP."""
    return " ".join(text.split())


def is_quote(requirement_text: str, quote: str) -> bool:
    """Подтверждает ли цитата фрагмент текста требования."""
    return quote_issue(requirement_text, quote) is None


def quote_issue(requirement_text: str, quote: str) -> str | None:
    """Объяснить, почему цитата не подтверждает текст, или вернуть ``None``."""
    fragment = normalize(quote)
    if len(fragment) < MIN_QUOTE_LENGTH:
        return f"цитата слишком короткая: минимум {MIN_QUOTE_LENGTH} символов"
    if len(fragment.split()) < MIN_QUOTE_WORDS and not _is_numbered_heading_quote(
        requirement_text, fragment
    ):
        return f"цитата должна содержать минимум {MIN_QUOTE_WORDS} слова"
    if not _contains_at_word_boundaries(normalize(requirement_text), fragment):
        left = r"(?<!\w)" if _is_word_char(fragment[0]) else ""
        right = r"(?!\w)" if _is_word_char(fragment[-1]) else ""
        body = r"\s+".join(re.escape(word) for word in fragment.split())
        matches = list(re.finditer(f"{left}{body}{right}", requirement_text, re.IGNORECASE))
        if len(matches) == 1:
            return (
                "цитата не встречается в тексте требования; "
                f"в исходном тексте: {matches[0].group()!r}. Сохрани исходный регистр букв"
            )
        return "цитата не встречается в тексте требования"
    return None


def _is_numbered_heading_quote(requirement_text: str, fragment: str) -> bool:
    """Разрешить точное название пункта, если оно стоит отдельно после номера."""
    for line in requirement_text.splitlines():
        parts = normalize(line).split(maxsplit=1)
        if len(parts) != 2:
            continue
        number = parts[0].rstrip(".)")
        if number.isdecimal() and parts[1] == fragment:
            return True
    return False


def find_unique_span(requirement_text: str, quote: str) -> tuple[int, int] | None:
    """Найти уникальные Unicode code point смещения ``[start, end)`` для цитаты.

    Если цитата не подтверждает текст, отсутствует или встречается два и более
    раз (неоднозначна), возвращает ``None`` — произвольное первое совпадение не
    подставляется (контракт §8.2).
    """
    if quote_issue(requirement_text, quote) is not None:
        return None
    words = normalize(quote).split()
    if not words:
        return None
    left_boundary = r"(?<!\w)" if _is_word_char(words[0][0]) else ""
    right_boundary = r"(?!\w)" if _is_word_char(words[-1][-1]) else ""
    body = r"\s+".join(re.escape(word) for word in words)
    pattern = re.compile(f"{left_boundary}{body}{right_boundary}")
    matches = [(match.start(), match.end()) for match in pattern.finditer(requirement_text)]
    if len(matches) != 1:
        return None
    return matches[0]


def resolve_citation(
    requirement_text: str,
    quote: str,
    *,
    fragments: Sequence[SourceFragment] = (),
    source_modified: bool = False,
) -> CitationSpan:
    """Сопоставить цитату со смещениями и достоверной страницей источника (AG-03.3).

    После ручного редактирования текста (``source_modified=True``) номер страницы
    и локатор не угадываются и всегда остаются ``None``.
    """
    cleaned = quote.strip()
    span = find_unique_span(requirement_text, quote)
    if span is None:
        return CitationSpan(
            quote=cleaned,
            start=None,
            end=None,
            page_number=None,
            source_locator=None,
        )
    start, end = span
    if source_modified or not fragments:
        return CitationSpan(
            quote=cleaned,
            start=start,
            end=end,
            page_number=None,
            source_locator=None,
        )

    overlapping = [frag for frag in fragments if frag.end > start and frag.start < end]
    if not overlapping:
        return CitationSpan(
            quote=cleaned,
            start=start,
            end=end,
            page_number=None,
            source_locator=None,
        )

    # Страница указывается только когда все перекрывающиеся фрагменты сходятся
    # на одном подтверждённом номере страницы и полностью покрывают диапазон.
    pages = {frag.page_number for frag in overlapping}
    if len(pages) != 1:
        return CitationSpan(
            quote=cleaned,
            start=start,
            end=end,
            page_number=None,
            source_locator=None,
        )
    page_number = next(iter(pages))
    if page_number is None:
        return CitationSpan(
            quote=cleaned,
            start=start,
            end=end,
            page_number=None,
            source_locator=None,
        )

    min_start = min(frag.start for frag in overlapping)
    max_end = max(frag.end for frag in overlapping)
    if min_start > start or max_end < end:
        return CitationSpan(
            quote=cleaned,
            start=start,
            end=end,
            page_number=None,
            source_locator=None,
        )

    locators = {frag.source_locator for frag in overlapping if frag.source_locator is not None}
    source_locator = next(iter(locators)) if len(locators) == 1 else f"page:{page_number}"
    return CitationSpan(
        quote=cleaned,
        start=start,
        end=end,
        page_number=page_number,
        source_locator=source_locator,
    )


def _contains_at_word_boundaries(text: str, fragment: str) -> bool:
    """Найти фрагмент, не разрывающий слово с той или иной стороны."""
    start = text.find(fragment)
    while start != -1:
        end = start + len(fragment)
        left_ok = not _is_word_char(fragment[0]) or start == 0 or not _is_word_char(text[start - 1])
        right_ok = (
            not _is_word_char(fragment[-1]) or end == len(text) or not _is_word_char(text[end])
        )
        if left_ok and right_ok:
            return True
        start = text.find(fragment, start + 1)
    return False


def _is_word_char(char: str) -> bool:
    """Считать буквы, цифры и подчёркивание частью слова."""
    return char.isalnum() or char == "_"
