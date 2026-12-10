"""PDF preview, confirmation and removal of obsolete page offsets."""

import io

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

pytestmark = pytest.mark.integration


async def test_pdf_confirmation(registered: httpx.AsyncClient) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 10 100 Td (Rule) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    buffer = io.BytesIO()
    writer.write(buffer)
    project = (await registered.post("/api/projects", json={"name": "PDF"})).json()
    path = f"/api/projects/{project['id']}"
    imported = await registered.post(
        f"{path}/requirement-imports",
        files={"file": ("rules.pdf", buffer.getvalue(), "application/pdf")},
    )
    assert imported.status_code == 201, imported.text
    preview = imported.json()
    assert preview["page_count"] == 1
    assert preview["fragments"][0]["page_number"] == 1
    assert not (await registered.get(f"{path}/requirements")).json()["items"]
    confirmed = await registered.post(
        f"{path}/requirements",
        json={"raw_text": "Изменённое 😀", "source_import_id": preview["id"]},
    )
    assert confirmed.status_code == 201, confirmed.text
    assert confirmed.json()["source_modified"]
    assert confirmed.json()["fragments"][0]["page_number"] is None
    downloaded = await registered.get(f"{path}/requirement-imports/{preview['id']}/file")
    assert downloaded.content == buffer.getvalue()
