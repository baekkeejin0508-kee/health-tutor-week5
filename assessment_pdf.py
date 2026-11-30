"""Printable records for individual missions and evaluated team answers."""

from io import BytesIO
from xml.sax.saxutils import escape
from answer_quality import redact_access_codes


def assessment_pdf(title, fields):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    font = "HYSMyeongJo-Medium"
    pdfmetrics.registerFont(UnicodeCIDFont(font))
    base = ParagraphStyle("Body", fontName=font, fontSize=11, leading=17,
                          alignment=TA_LEFT, wordWrap="CJK", spaceAfter=12)
    heading = ParagraphStyle("Heading", parent=base, fontSize=13, leading=19,
                             textColor=colors.HexColor("#19365F"), spaceAfter=4, keepWithNext=True)
    title_style = ParagraphStyle("Title", parent=heading, fontSize=22, leading=30, spaceAfter=18)
    content = [Paragraph(escape(title), title_style)]
    for label, value in fields:
        content.append(Paragraph(escape(str(label)), heading))
        visible = value if value is not None and value != "" else "—"
        text = escape(redact_access_codes(str(visible)).replace(" · ", " / ")).replace("\n", "<br/>")
        content.append(Paragraph(text, base))

    def footer(canvas, document):
        canvas.setFont("Helvetica", 9)
        canvas.setFillColor(colors.HexColor("#53657A"))
        canvas.drawString(48, 30, "HEALTH QUEST")
        canvas.drawRightString(A4[0] - 48, 30, str(document.page))

    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, title=title, author="HEALTH QUEST",
                      leftMargin=48, rightMargin=48, topMargin=48, bottomMargin=48).build(
        content, onFirstPage=footer, onLaterPages=footer
    )
    return output.getvalue()
