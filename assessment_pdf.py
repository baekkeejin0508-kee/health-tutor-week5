"""Printable records for individual missions and evaluated team answers."""

from io import BytesIO
from xml.sax.saxutils import escape
from answer_quality import displayed_submission_answer, invalid_saved_team_answer, redact_access_codes
from evaluation_rubrics import status_label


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


def learning_record_pdf(snapshot, submissions, *, teacher=False, private_labels=()):
    unit = snapshot.get("hq_selected_unit") or "단원 미선택"
    fields = [("꽃별명", snapshot.get("student_name")), ("학급과 단원", f"{snapshot.get('class_id', '')} · {unit}")]
    missions = list((snapshot.get("mission_titles") or {}).items())
    answers = snapshot.get("hq_submissions") or {}
    reflections = snapshot.get("hq_reflections") or {}
    for index, level in enumerate(("기초", "중급", "심화")):
        mission_id, title = missions[index] if index < len(missions) else ("", "")
        record = answers.get(mission_id) or {}
        fields.append((f"{level} 실습", "\n".join((
            str(title), f"나의 판단 근거: {record.get('rationale') or '미작성'}",
            f"AI 피드백: {record.get('ai_individual_feedback') or '기록 없음'}",
            f"개인 성찰: {reflections.get(mission_id) or '미작성'}",
        )).strip()))
    discovery = snapshot.get("ragpbl_discovery") or {}
    selected = next((row for row in discovery.get("scenarios", []) if row.get("id") == snapshot.get("ragpbl_selected_id")), {})
    fields.append(("모의상황실습", selected.get("title") or "미선택"))
    for key, label in (("problem", "문제와 단서"), ("hypothesis", "판단"), ("action_plan", "행동 계획"),
                       ("evidence", "수업 근거"), ("evaluation", "평가와 개인 성찰")):
        fields.append((label, snapshot.get(f"ragpbl_{key}") or "미작성"))
    review = snapshot.get("ragpbl_review") or {}
    fields.append(("모의상황실습 AI 피드백", "\n".join(filter(None, [
        review.get("knowledge_alignment"), *(review.get("strengths") or []),
        *(review.get("evidence_gaps") or []), review.get("revision_task"),
    ])) or "기록 없음"))
    related = [record for record in submissions if record.get("unit_name") == unit]
    if not any(record.get("activity") == "final_simulation" for record in related):
        fields.append(("모둠 최종 답안", "미작성 · 모의상황실습에서 공동 답안을 작성하세요."))
    for record in related:
        if record.get("activity") == "final_simulation":
            fields.append(("모둠 최종 답안", displayed_submission_answer(record)))
        elif record.get("reflection"):
            fields.append(("제출 시 작성한 성찰", record["reflection"]))
        status = record.get("status", "submitted")
        score = record.get("rubric_score")
        label = "미작성 · 보완 필요" if invalid_saved_team_answer(record) else status_label(status)
        if score is not None and (teacher or status == "evaluated") and not invalid_saved_team_answer(record):
            label += f" · {score}/100점"
        fields.append(("교사 평가", f"{label}\n{record.get('teacher_feedback') or '피드백 없음'}"))
    safe_fields = []
    for label, value in fields:
        text = str(value or "")
        for private in private_labels:
            if private and len(private) >= 2:
                text = text.replace(private, "[개인정보 숨김]")
        safe_fields.append((label, text))
    return assessment_pdf("개인 통합 학습기록", safe_fields)
