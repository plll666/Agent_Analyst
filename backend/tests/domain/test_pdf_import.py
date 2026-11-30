"""PDF extraction errors, limits and exact page offsets."""

import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.domain.importing import ImportFailure, rebuild_fragments
from app.services.pdf_import import extract_pdf, extract_pdf_isolated


def pdf_bytes(texts: list[str | None], password: str | None = None) -> bytes:
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=200, height=200)
        if text is not None:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page[NameObject("/Resources")] = DictionaryObject(
                {
                    NameObject("/Font"): DictionaryObject(
                        {NameObject("/F1"): writer._add_object(font)}
                    )
                }
            )
            content = DecodedStreamObject()
            content.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode())
            page[NameObject("/Contents")] = writer._add_object(content)
    if password:
        writer.encrypt(password)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_page_offsets_and_warnings() -> None:
    result = extract_pdf(pdf_bytes(["First", None, "Third"]), 200, 200000)
    assert result.page_count == 3
    assert result.raw_text == "First\n\nThird"
    assert [part.page_number for part in result.fragments] == [1, 3]
    for part in result.fragments:
        assert result.raw_text[part.start : part.end] in {"First", "Third"}
    assert next(w for w in result.warnings if w.code == "PAGE_WITHOUT_TEXT").pages == [2]
    assert all(
        f.page_number is None and f.source_locator is None for f in rebuild_fragments("Changed 😀")
    )


@pytest.mark.parametrize(
    ("data", "pages", "chars", "code"),
    [
        (b"Not a PDF", 200, 200000, "INVALID_DOCUMENT"),
        (b"%PDF-broken", 200, 200000, "INVALID_DOCUMENT"),
        (pdf_bytes([None]), 200, 200000, "EMPTY_DOCUMENT"),
        (pdf_bytes(["Secret"], "password"), 200, 200000, "PDF_ENCRYPTED"),
        (pdf_bytes(["A", "B"]), 1, 200000, "PDF_PAGE_LIMIT"),
        (pdf_bytes(["Too long"]), 200, 2, "TEXT_TOO_LARGE"),
    ],
)
def test_failures(data, pages, chars, code) -> None:
    with pytest.raises(ImportFailure) as caught:
        extract_pdf(data, pages, chars)
    assert caught.value.code == code


async def test_isolated_extraction() -> None:
    result = await extract_pdf_isolated(
        pdf_bytes(["Isolated"]), max_pages=200, max_chars=200000, timeout_seconds=10
    )
    assert result.raw_text == "Isolated"


def test_unicode_cmap_and_ocr() -> None:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes(["AB"])))
    writer = PdfWriter()
    writer.append(reader)
    cmap = DecodedStreamObject()
    cmap.set_data(
        b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapType 2 def 1 begincodespacerange <00> <FF> endcodespacerange 2 beginbfchar <41> <042F> <42> <D83DDE00> endbfchar endcmap end end"
    )
    font = writer.pages[0]["/Resources"]["/Font"]["/F1"]
    font[NameObject("/ToUnicode")] = writer._add_object(cmap)
    output = io.BytesIO()
    writer.write(output)
    result = extract_pdf(output.getvalue(), 200, 200000)
    assert result.raw_text == "Я😀"
    assert result.fragments[0].end == 2
    # A page with visible drawing but no text layer needs OCR.
    content = DecodedStreamObject()
    content.set_data(b"0 0 100 100 re f")
    writer.pages[0][NameObject("/Contents")] = writer._add_object(content)
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(ImportFailure) as caught:
        extract_pdf(output.getvalue(), 200, 200000)
    assert caught.value.code == "OCR_REQUIRED"


async def test_parser_timeout_kills_process(monkeypatch) -> None:
    import asyncio
    import sys

    original = asyncio.create_subprocess_exec
    processes = []

    async def slow_parser(*args, **kwargs):
        process = await original(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_parser)
    with pytest.raises(ImportFailure) as caught:
        await extract_pdf_isolated(b"data", max_pages=200, max_chars=100, timeout_seconds=0.1)
    assert caught.value.code == "IMPORT_TIMEOUT"
    assert processes[0].returncode is not None
