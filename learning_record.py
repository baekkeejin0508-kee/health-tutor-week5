"""Build the same saved learning record for PDF and Excel exports."""

from io import BytesIO
from textwrap import wrap

from answer_quality import displayed_submission_answer, invalid_saved_team_answer, redact_access_codes
from assessment_pdf import assessment_pdf
from evaluation_rubrics import status_label
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.properties import PageSetupProperties
from quest_data import UNIT_CATALOG


REPORT_TITLE = "개인 통합 학습기록"


def learning_record_fields(snapshot, submissions, *, teacher=False, private_labels=()):
    unit = snapshot.get("hq_selected_unit") or "단원 미선택"
    identity_fields = [("꽃별명", snapshot.get("student_name")),
                       ("학급과 단원", f"{snapshot.get('class_id', '')} · {unit}")]
    questions = [question.get("question", "") for question in snapshot.get("hq_unit_questions") or []]
    fields = [*identity_fields, ("내가 작성한 단원 질문", "\n".join(filter(None, questions)) or "미작성")]
    titles = snapshot.get("mission_titles") or {}
    scenario = next((entry for entry in UNIT_CATALOG.get(unit, {}).get("scenarios", [])
                     if entry["scenario_id"] == snapshot.get("hq_selected_scenario_id")), {})
    if not scenario and titles:
        scenario = next((entry for entry in UNIT_CATALOG.get(unit, {}).get("scenarios", [])
                         if set(titles) == {mission["id"] for mission in entry["missions"]}), {})
    missions = [(mission["id"], titles.get(mission["id"], mission["title"]))
                for mission in scenario.get("missions", [])] or list(titles.items())
    answers = snapshot.get("hq_submissions") or {}
    reflections = snapshot.get("hq_reflections") or {}
    for index, level in enumerate(("기초", "중급", "심화")):
        mission_id, title = missions[index] if index < len(missions) else ("", "")
        record = answers.get(mission_id) or {}
        fields.append((f"{level} 실습", "\n".join(filter(None, (
            title, f"선택한 답: {record['selected_text']}" if record.get("selected_text") else "",
            f"나의 판단 근거: {record.get('rationale') or '미작성'}",
            f"AI 피드백: {record.get('ai_individual_feedback') or '기록 없음'}",
            f"개인 성찰: {reflections.get(mission_id) or '미작성'}",
        )))))

    discovery = snapshot.get("ragpbl_discovery") or {}
    selected = snapshot.get("ragpbl_shared_scenario") or next(
        (row for row in discovery.get("scenarios", []) if row.get("id") == snapshot.get("ragpbl_selected_id")), {}
    )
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
        activity = record.get("activity")
        if activity == "final_simulation":
            if name := record.get("team_name"):
                fields.append(("모둠 별명", name))
            fields.append(("모둠 최종 답안", displayed_submission_answer(record)))
        elif record.get("reflection"):
            fields.append(("제출 시 작성한 성찰", record["reflection"]))
        status = record.get("status", "submitted")
        score = record.get("rubric_score")
        invalid = invalid_saved_team_answer(record)
        label = "미작성 · 보완 필요" if invalid else status_label(status)
        if score is not None and (teacher or status == "evaluated") and not invalid:
            label += f" · {score}/100점"
        feedback = record.get("teacher_feedback") or "피드백 없음"
        fields.append(("모둠 교사 평가" if activity == "final_simulation" else "개인 교사 평가", f"{label}\n{feedback}"))
    if not related:
        fields.append(("교사 평가", "평가 기록 없음"))

    safe_fields = []
    for label, value in fields:
        text = redact_access_codes(value)
        for private in private_labels:
            if private and len(private) >= 2:
                text = text.replace(private, "[개인정보 숨김]")
        safe_fields.append((label, text))
    return safe_fields


def learning_record_pdf(fields):
    return assessment_pdf(REPORT_TITLE, fields)


def learning_record_xlsx(fields):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = REPORT_TITLE
    sheet.append([REPORT_TITLE])
    sheet.merge_cells("A1:B1")
    sheet.append(["학습 항목", "저장된 기록"])
    for row_number in (1, 2):
        for cell in sheet[row_number]:
            cell.fill = PatternFill("solid", fgColor="203B63")
            cell.font = Font(name="맑은 고딕", color="FFFFFF", bold=True, size=16 if row_number == 1 else 11)
            cell.alignment = Alignment(vertical="center", indent=1)
    sheet.row_dimensions[1].height = 34
    sheet.row_dimensions[2].height = 26
    for label, value in fields:
        clean = ILLEGAL_CHARACTERS_RE.sub("", value) or "—"
        # Keep long submissions readable within Excel's maximum row height.
        lines = [line for paragraph in clean.split("\n") for line in (wrap(paragraph, 50, replace_whitespace=False) or [""])]
        for start in range(0, len(lines), 18):
            block = lines[start:start + 18]
            sheet.append([label if start == 0 else f"{label} (계속)", "\n".join(block)])
            row = sheet.max_row
            sheet[f"B{row}"].data_type = "s"
            for cell in sheet[row]:
                cell.alignment = Alignment(vertical="top", wrap_text=True, indent=1)
                cell.font = Font(name="맑은 고딕", color="254868" if cell.column == 1 else "182E45", bold=cell.column == 1)
                cell.fill = PatternFill("solid", fgColor="EAF2FC" if cell.column == 1 else "F7FAFD" if row % 2 == 0 else "FFFFFF")
            sheet.row_dimensions[row].height = max(27, 16 * len(block) + 8)
    sheet.column_dimensions["A"].width = 27
    sheet.column_dimensions["B"].width = 104
    sheet.freeze_panes = "B3"
    sheet.sheet_view.showGridLines = False
    sheet.print_title_rows = "1:2"
    sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
