from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output" / "pdf"
OUTPUT.mkdir(parents=True, exist_ok=True)
pdfmetrics.registerFont(TTFont("Body", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
pdfmetrics.registerFont(TTFont("Heading", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))


def footer(canvas, document):
    canvas.setStrokeColor(colors.HexColor("#dce3eb"))
    canvas.line(48, 44, A4[0] - 48, 44)
    canvas.setFont("Body", 8)
    canvas.setFillColor(colors.HexColor("#65758a"))
    canvas.drawString(48, 29, "Agent Analyst | Требования к модулю заявок")
    canvas.drawRightString(A4[0] - 48, 29, str(document.page))


for source, title, version in (
    ("01-conflict", "Исходная версия", "1"),
    ("02-fixed", "Исправленная версия", "2"),
):
    text = (ROOT / "examples" / "defense" / f"{source}.txt").read_text()
    heading = ParagraphStyle(
        "Heading",
        fontName="Heading",
        fontSize=23,
        leading=30,
        textColor=colors.HexColor("#172b45"),
        spaceAfter=10,
    )
    subtitle = ParagraphStyle(
        "Subtitle",
        fontName="Body",
        fontSize=11,
        leading=17,
        textColor=colors.HexColor("#65758a"),
        spaceAfter=25,
    )
    body = ParagraphStyle(
        "Body",
        fontName="Body",
        fontSize=11,
        leading=18,
        textColor=colors.HexColor("#25354a"),
        spaceAfter=14,
        alignment=TA_LEFT,
    )
    document = SimpleDocTemplate(
        str(OUTPUT / f"{source}.pdf"),
        pagesize=A4,
        rightMargin=48,
        leftMargin=48,
        topMargin=48,
        bottomMargin=64,
        title=f"Требования к заявке. Версия {version}",
        author="Agent Analyst",
    )
    story = [
        Paragraph("Требования к модулю заявок", heading),
        Paragraph(f"{title} · версия {version}", subtitle),
    ]
    story.extend(Paragraph(line.strip(), body) for line in text.splitlines() if line.strip())
    story.append(Spacer(1, 12))
    document.build(story, onFirstPage=footer, onLaterPages=footer)
