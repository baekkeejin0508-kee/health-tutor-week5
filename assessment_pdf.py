"""Printable records for individual missions and evaluated team answers."""

from io import BytesIO
from xml.sax.saxutils import escape
from answer_quality import displayed_submission_answer, invalid_saved_team_answer, redact_access_codes
from evaluation_rubrics import status_label
from quest_data import UNIT_CATALOG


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


def learning_record_fields(snapshot, submissions, *, teacher=False, private_labels=()):
    unit = snapshot.get("hq_selected_unit") or "단원 미선택"
    fields = [("꽃별명", snapshot.get("student_name")), ("학급과 단원", f"{snapshot.get('class_id', '')} · {unit}")]
    for index, question in enumerate(snapshot.get("hq_unit_questions") or [], 1):
        fields.append(("간호 미션룸 질문", question.get("question")))
        if feedback := question.get("feedback_markdown"):
            fields.append((f"단원 질문 {index} AI 피드백", feedback))
    titles = snapshot.get("mission_titles") or {}
    scenarios = UNIT_CATALOG.get(unit, {}).get("scenarios", [])
    scenario = next((entry for entry in scenarios if entry["scenario_id"] == snapshot.get("hq_selected_scenario_id")), {})
    if not scenario and titles:
        scenario = next((entry for entry in scenarios if set(titles) == {m["id"] for m in entry["missions"]}), {})
    missions = [(m["id"], titles.get(m["id"], m["title"]), m["options"]) for m in scenario.get("missions", [])]
    missions = missions or [(key, title, []) for key, title in titles.items()]
    answers = snapshot.get("hq_submissions") or {}
    reflections = snapshot.get("hq_reflections") or {}
    for index, level in enumerate(("기초", "중급", "심화")):
        mission_id, title, options = missions[index] if index < len(missions) else ("", "", [])
        record = answers.get(mission_id) or {}
        choice = record.get("selected_text")
        idx = record.get("selected_idx")
        if not choice and type(idx) is int and 0 <= idx < len(options):
            choice = options[idx]
        fields.append((f"{level} 실습", "\n".join((
            str(title), f"진행 상태: {'통과' if record.get('is_correct') else '재도전' if record else '미작성'}",
            f"선택한 답: {choice or '미작성'}", f"나의 판단 근거: {record.get('rationale') or '미작성'}",
            f"개인 성찰: {reflections.get(mission_id) or '미작성'}",
        )).strip()))
        if feedback := record.get("ai_individual_feedback"):
            fields.append((f"{level} 실습 AI 피드백", feedback))
    discovery = snapshot.get("ragpbl_discovery") or {}
    selected = snapshot.get("ragpbl_shared_scenario") or next(
        (row for row in discovery.get("scenarios", []) if row.get("id") == snapshot.get("ragpbl_selected_id")), {}
    )
    fields.append(("모의상황실습", selected.get("title") or "미선택"))
    if selected.get("hospital_situation"):
        situation = (selected["hospital_situation"], selected.get("pbl_task"))
        fields.append(("실습 상황과 과제", "\n".join(filter(None, situation))))
    for key, label in (("problem", "문제와 단서"), ("hypothesis", "판단"), ("action_plan", "행동 계획"),
                       ("evidence", "수업 근거"), ("evaluation", "평가와 개인 성찰")):
        fields.append((label, snapshot.get(f"ragpbl_{key}") or "미작성"))
    review = snapshot.get("ragpbl_review") or {}
    fields.append(("모의상황실습 AI 피드백", "\n".join(filter(None, [
        review.get("knowledge_alignment"), *(review.get("strengths") or []),
        *(review.get("evidence_gaps") or []), *(review.get("coaching_questions") or []),
        review.get("revision_task"), review.get("safety_feedback"), review.get("teacher_review_reason"),
    ])) or "기록 없음"))
    if review:
        scores = [f"{label} {review[key]}/3" for key, label in (
            ("concept_score", "개념 적용"), ("reasoning_score", "임상 추론"),
            ("evidence_score", "근거 활용"), ("reflection_score", "평가·성찰"),
        ) if review.get(key) is not None]
        fields.append(("AI 튜터 평가", " · ".join(scores)))
    related = [record for record in submissions if record.get("unit_name") == unit]
    if snapshot.get("team_practice_opinion"):
        fields.append(("모둠 실습에 공유한 내 의견", snapshot["team_practice_opinion"]))
    if snapshot.get("team_practice_draft"):
        fields.append(("모둠 공동 초안", snapshot["team_practice_draft"]))
    if snapshot.get("team_final_suggestion"):
        fields.append(("최종답안에 공유한 내 보완 의견", snapshot["team_final_suggestion"]))
    if not any(record.get("activity") == "final_simulation" for record in related):
        fields.append(("모둠 최종 답안", "미제출 · 수행평가 제출에서 최종답안과 녹음을 제출하세요."))
    teacher_fields = []
    for record in related:
        if record.get("activity") == "final_simulation":
            if record.get("team_name"):
                fields.append(("모둠 별명", record["team_name"]))
            fields.append(("모둠 최종 답안", displayed_submission_answer(record)))
        elif record.get("reflection"):
            fields.append(("제출 시 작성한 성찰", record["reflection"]))
        status = record.get("status", "submitted")
        score = record.get("rubric_score")
        label = "미작성 · 보완 필요" if invalid_saved_team_answer(record) else status_label(status)
        if score is not None and (teacher or status == "evaluated") and not invalid_saved_team_answer(record):
            label += f" · {score}/100점"
        kind = "모둠" if record.get("submission_type") == "팀" or record.get("activity") == "final_simulation" else "개인"
        teacher_fields.append((f"{kind} 교사 평가", f"{label}\n{record.get('teacher_feedback') or '피드백 없음'}"))
    if not related:
        teacher_fields.append(("교사 평가", "아직 등록된 교사 피드백이 없습니다."))
    fields.extend(teacher_fields)

    growth = snapshot.get("hq_growth_log") or []
    fields.append(("학생 성장기록", f"학습 경험치 {snapshot.get('hq_xp') or 0} XP"))
    if attempts := snapshot.get("ragpbl_attempts"):
        fields.append(("모의상황실습 피드백 횟수", f"{attempts}회"))
    from quest_engine import BADGE_DEFINITIONS

    badges = [BADGE_DEFINITIONS.get(key, {}).get("title", key) for key in snapshot.get("hq_earned_badges") or []]
    if badges:
        fields.append(("획득 배지", " · ".join(badges)))
    for event in growth:
        fields.append(("성장 활동", " · ".join(filter(None, [
            str(event.get("timestamp") or ""), str(event.get("label") or ""),
            f"+{event['xp_gain']} XP" if event.get("xp_gain") is not None else "",
        ]))))
    if not growth:
        fields.append(("성장 활동", "기록 없음"))
    safe_fields = []
    for label, value in fields:
        text = redact_access_codes(value)
        for private in private_labels:
            if private and len(private) >= 2:
                text = text.replace(private, "[개인정보 숨김]")
        safe_fields.append((label, text))
    return safe_fields


def learning_record_pdf(snapshot, submissions, *, teacher=False, private_labels=()):
    return assessment_pdf("개인 통합 학습기록", learning_record_fields(
        snapshot, submissions, teacher=teacher, private_labels=private_labels,
    ))
