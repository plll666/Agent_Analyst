"""Bounded PDF text extraction in a disposable subprocess."""

import asyncio
import io
import json
import sys
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.domain.importing import ExtractedDocument, Fragment, ImportFailure, ImportWarning

EXTRACTION_VERSION = "pypdf-6.4.0-pages-v1"


def extract_pdf(data: bytes, max_pages: int, max_chars: int) -> ExtractedDocument:
    """Extract page text without silently truncating the document."""
    if not data.startswith(b"%PDF-"):
        raise ImportFailure("INVALID_DOCUMENT", "Файл не является PDF")
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise ImportFailure("PDF_ENCRYPTED", "Зашифрованный PDF не поддерживается")
        count = len(reader.pages)
        if count > max_pages:
            raise ImportFailure("PDF_PAGE_LIMIT", "Превышен лимит страниц PDF")
        chunks: list[str] = []
        fragments = []
        missing = []
        length = 0
        visual = False
        for number, page in enumerate(reader.pages, 1):
            content = page.get_contents()
            visual = visual or bool(content is not None and content.get_data().strip())
            text = (page.extract_text() or "").strip()
            if not text:
                missing.append(number)
                continue
            start = length + (2 if chunks else 0)
            length = start + len(text)
            if length > max_chars:
                raise ImportFailure("TEXT_TOO_LARGE", "Извлечённый текст превышает лимит")
            chunks.append(text)
            fragments.append(
                Fragment(
                    id=f"page-{number}-block-1",
                    kind="paragraph",
                    start=start,
                    end=length,
                    source_locator=f"page:{number}",
                    page_number=number,
                )
            )
        if not chunks:
            code = "OCR_REQUIRED" if visual else "EMPTY_DOCUMENT"
            raise ImportFailure(code, "В PDF нет извлекаемого текста")
        warnings = [
            ImportWarning(
                code="LAYOUT_MAY_BE_LOST", message="Структура таблиц и колонок может быть утрачена"
            )
        ]
        if missing:
            warnings.extend(
                [
                    ImportWarning(
                        code="PAGE_WITHOUT_TEXT",
                        message="Страницы без извлекаемого текста",
                        pages=missing,
                    ),
                    ImportWarning(
                        code="PARTIAL_TEXT_EXTRACTION",
                        message="Извлечён текст только части страниц",
                        pages=missing,
                    ),
                ]
            )
        return ExtractedDocument(
            raw_text="\n\n".join(chunks),
            fragments=tuple(fragments),
            warnings=tuple(warnings),
            page_count=count,
            extraction_version=EXTRACTION_VERSION,
        )
    except ImportFailure:
        raise
    except (
        PdfReadError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        RecursionError,
        OSError,
    ) as error:
        raise ImportFailure("INVALID_DOCUMENT", "Повреждённый PDF") from error


async def extract_pdf_isolated(
    data: bytes, *, max_pages: int, max_chars: int, timeout_seconds: int
) -> ExtractedDocument:
    """Kill parser process when its budget expires; keep blocking work off event loop."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.services.pdf_import",
        str(max_pages),
        str(max_chars),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        cwd=str(Path(__file__).parent.parent.parent),
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(data), timeout_seconds)
    except (TimeoutError, asyncio.CancelledError) as error:
        if process.returncode is None:
            process.kill()
        await process.wait()
        if isinstance(error, asyncio.CancelledError):
            raise
        raise ImportFailure("IMPORT_TIMEOUT", "Истёк бюджет обработки PDF") from error
    if process.returncode:
        raise ImportFailure("INVALID_DOCUMENT", "Не удалось обработать PDF")
    result = json.loads(output)
    if "error" in result:
        raise ImportFailure(result["error"], result["message"])
    return ExtractedDocument.model_validate(result)


if __name__ == "__main__":
    try:
        document = extract_pdf(sys.stdin.buffer.read(), int(sys.argv[1]), int(sys.argv[2]))
        sys.stdout.buffer.write(document.model_dump_json().encode("utf-8"))
    except ImportFailure as failure:
        sys.stdout.buffer.write(
            json.dumps({"error": failure.code, "message": failure.message}).encode("utf-8")
        )
