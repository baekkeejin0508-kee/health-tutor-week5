"""Browser-printable HEALTH QUEST worksheet using the original sheet styling."""

from html import escape


def printable_learning_record(fields, *, team=False, show_print=True) -> str:
    identity, questions, missions, practice, feedback, growth = ([], [], [], [], [], [])
    mission_feedback = {}
    for label, value in fields:
        stage = label.removesuffix(" AI 피드백").removesuffix(" 실습")
        if label in {"꽃별명", "학급과 단원", "모둠", "모둠원", "모둠대표"}:
            section = identity
        elif label == "간호 미션룸 질문" or label.startswith("단원 질문 "):
            section = questions
        elif stage in {"기초", "중급", "심화"}:
            if label.endswith(" AI 피드백"):
                mission_feedback[stage] = value
                continue
            label = stage
            section = missions
        elif "교사 평가" in label:
            section = feedback
        elif label in {"학생 성장기록", "획득 배지", "성장 활동", "모의상황실습 피드백 횟수"}:
            section = growth
        else:
            section = practice
        section.append((label, value))

    def details(rows, empty="아직 기록이 없습니다."):
        if not rows:
            return f"<p>{empty}</p>"
        return "".join(
            f'<div class="entry"><strong>{escape(label)}</strong><p>{escape(value or "미작성")}</p></div>'
            for label, value in rows
        )

    mission_rows = "".join(
        f"<tr><th scope='row'>{escape(label)}</th><td>{escape(value)}"
        f"<br>AI 피드백: {escape(mission_feedback.get(label, '기록 없음'))}</td></tr>"
        for label, value in missions
    )
    individual_sections = f"""
  <h2>나의 단원 질문과 AI 튜터 피드백</h2><div class="box">{details(questions)}</div>
  <h2>기초 · 중급 · 심화 개인별 PBL 해결 기록</h2>
  <table><thead><tr><th scope="col">단계</th><th scope="col">상황 · 선택 · 근거 · AI 튜터 피드백</th></tr></thead>
  <tbody>{mission_rows}</tbody></table>""" if not team else ""
    heading = "모둠 디지털 학습 결과지" if team else "디지털 학습 결과지"
    print_control = ('<footer class="no-print"><button type="button" onclick="window.print()">'
                     '인쇄 / PDF 저장</button></footer>') if show_print else ""
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>보건간호 디지털 PBL 학습지</title>
<style>
  body {{ font: 13px/1.6 'NanumSquareRound', 'Malgun Gothic', sans-serif;
          margin: 12px; color: #1e293b; background: #f8fafc; word-break: keep-all; overflow-wrap: anywhere; }}
  .sheet {{ box-sizing: border-box; max-width: 840px; margin: auto; padding: 22px 26px; background: #fff;
            border: 2px solid #c7d2fe; border-top: 6px solid #6366f1; border-radius: 16px; }}
  header {{ display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-between; align-items: center;
            border-bottom: 2px solid #e0e7ff; padding-bottom: 10px; margin-bottom: 12px; }}
  h1 {{ margin: 0; font-size: 19px; color: #1e1b4b; }}
  h2 {{ margin: 15px 0 6px; padding-left: 8px; border-left: 4px solid #6366f1;
        color: #4338ca; font-size: 14px; break-after: avoid; }}
  .meta {{ display: grid; grid-template-columns: 1fr 2fr; gap: 6px 14px; background: #eef2ff;
           border-radius: 10px; padding: 10px 14px; }}
  table {{ width: 100%; border-collapse: collapse; }}
  td, th {{ border: 1px solid #cbd5e1; padding: 7px 9px; text-align: left; vertical-align: top; }}
  thead {{ display: table-header-group; }}
  th {{ background: #eef2ff; color: #312e81; }}
  th[scope="row"] {{ width: 16%; }}
  p, td {{ white-space: pre-wrap; }}
  p {{ margin: 1px 0; }}
  .box, .teacher-box {{ background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 10px; padding: 9px 13px; }}
  .teacher-box {{ background: #fffbeb; border-color: #fcd34d; }}
  .entry + .entry {{ margin-top: 7px; }}
  .entry strong {{ break-after: avoid; }}
  button {{ border: 0; border-radius: 10px; padding: 8px 14px; color: white; font: inherit; font-weight: bold;
            background: #4338ca; cursor: pointer; }}
  footer {{ position: sticky; bottom: 0; display: flex; justify-content: flex-end;
            margin-top: 12px; padding: 8px 0; background: #fff; border-top: 1px solid #e0e7ff; }}
  @media (max-width: 540px) {{ body {{ margin: 3px; }} .sheet {{ padding: 13px; }} .meta {{ grid-template-columns: 1fr; }} }}
  @page {{ size: A4; margin: 13mm; }}
  @media print {{
    body {{ margin: 0; background: white; print-color-adjust: exact; -webkit-print-color-adjust: exact; }}
    .no-print {{ display: none; }}
    .sheet {{ max-width: none; border-radius: 0; }}
  }}
</style></head><body>
<main class="sheet">
  <header><h1>HEALTH QUEST — {heading}</h1></header>
  <div class="meta">{details(identity)}</div>
  {individual_sections}
  <h2>모의상황실습과 모둠 활동</h2><div class="box">{details(practice)}</div>
  <h2>담당 교사 피드백</h2><div class="teacher-box">{details(feedback, "평가 기록이 아직 없습니다.")}</div>
  <h2>{"모둠원 학습 현황" if team else "학생 성장기록"}</h2><div class="box">{details(growth)}</div>
  {print_control}
</main></body></html>"""
