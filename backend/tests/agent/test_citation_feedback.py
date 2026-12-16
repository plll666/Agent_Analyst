from app.agent.citations import find_unique_span, is_quote, quote_issue


def test_case_mismatch_stays_invalid_and_suggests_the_original_fragment():
    source = "Если файл уже загружался — отправляем статус об успешной загрузке файла."
    quote = "Отправляем статус об успешной загрузке файла"
    issue = quote_issue(source, quote)
    assert issue is not None
    assert "отправляем статус об успешной загрузке файла" in issue
    assert not is_quote(source, quote)
    assert find_unique_span(source, quote) is None


def test_ambiguous_case_mismatch_does_not_choose_a_source_fragment():
    source = "отправляем статус об успехе. Затем отправляем статус об успехе."
    issue = quote_issue(source, "Отправляем статус об успехе")
    assert issue == "цитата не встречается в тексте требования"


def test_corrected_quote_has_exact_unicode_offsets():
    source = "😀 Затем отправляем статус об успешной\nзагрузке файла."
    quote = "отправляем статус об успешной загрузке файла"
    span = find_unique_span(source, quote)
    assert span is not None
    assert source[span[0] : span[1]] == "отправляем статус об успешной\nзагрузке файла"
