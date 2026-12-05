"""Interactive presentation walkthrough with fictional data and no live services."""

from pathlib import Path

import streamlit as st

from classroom_overview import show_milestone_chart
from mission_standings import mission_standings, standings_table
from quest_data import UNIT_CATALOG
from submission_views import render_worksheet_actions


STEPS = ("예시 질문", "초급", "중급", "심화", "모의상황실습", "디지털 활동지")


def render_presentation_demo():
    st.set_page_config(page_title="HEALTH QUEST · 시연용", page_icon=":material/clinical_notes:")
    st.html(Path(__file__).with_name("classroom_theme.css"))
    st.title("간호탐구 PBL · 시연용", anchor=False)
    st.caption("예시 답안으로 진행합니다. 실제 학생 기록을 사용하거나 저장하지 않습니다.")
    step = st.session_state.get("presentation_stage", 0)
    unit = next(iter(UNIT_CATALOG))
    curriculum = UNIT_CATALOG[unit]
    missions = curriculum["scenarios"][0]["missions"]
    questions = curriculum.get("sample_questions") or [missions[0]["question"], missions[1]["question"]]
    reasoning = [m.get("pbl_writing_guide") or "관찰한 단서와 판단의 근거를 적었습니다." for m in missions]
    title = unit.split("] ", 1)[-1]
    st.progress(step / 5, text=f"{STEPS[step]} · {step + 1}/{len(STEPS)}")

    def advance():
        st.session_state["presentation_stage"] = min(step + 1, 5)

    if step == 0:
        with st.container(border=True):
            st.subheader("예시 질문", anchor=False)
            for index, question in enumerate(questions[:2], 1):
                st.text_input(f"질문 {index}", value=question, disabled=True)
            st.button("질문 제출하고 초급 시작", type="primary", on_click=advance)
    elif step < 4:
        index = step - 1
        mission = missions[index]
        with st.container(border=True, key=f"hq_mission_reading_{index}"):
            st.badge(STEPS[step], color=("blue", "orange", "yellow")[index])
            st.subheader(mission["title"].split("] ", 1)[-1], anchor=False)
            st.write(mission["situation"])
            st.write(mission["question"])
            options = mission.get("options") or []
            if options:
                st.write("**예시 선택**")
                st.write(options[mission["correct_index"]])
            st.text_area("예시 판단 근거", value=reasoning[index], disabled=True, key=f"presentation_answer_{index}")
            st.button(f"{STEPS[step]} 완료 · 다음 단계", type="primary", on_click=advance)
    elif step == 4:
        st.subheader("모의상황 A·B·C", anchor=False)
        cards = st.container(key="presentation_scenarios").columns(3)
        for index, col in enumerate(cards):
            with col.container(border=True, height="stretch", key=f"hq_scenario_card_{index}"):
                st.badge(f"상황 {'ABC'[index]}", color=("blue", "orange", "yellow")[index])
                st.container(height="stretch").write(missions[index]["title"].split("] ", 1)[-1])
                st.button(f"상황 {'ABC'[index]} 선택", key=f"presentation_scenario_{index}", width="stretch",
                          on_click=lambda i=index: st.session_state.update(presentation_choice=i))
        selected = st.session_state.get("presentation_choice", 0)
        st.write(missions[selected]["situation"])
        st.text_area("예시 실습 답안", value="환자 안전을 먼저 살피고 관찰한 단서와 판단 근거를 정리해 담당 간호사에게 보고합니다.",
                     disabled=True)
        st.button("모의상황실습 완료 · 활동지 열기", on_click=advance, type="primary")
    else:
        st.subheader("디지털 학습 결과지", anchor=False)
        selected = st.session_state.get("presentation_choice", 0)
        fields = [
            ("꽃별명", "동백"), ("학급과 단원", f"예시 학급 · {title}"),
            *[(f"단원 질문 {i}", question) for i, question in enumerate(questions[:2], 1)],
            *[(label, f"완료 · {reason}") for label, reason in zip(("기초 실습", "중급 실습", "심화 실습"), reasoning)],
            ("모의상황실습", f"상황 {'ABC'[selected]} · 완료"),
            ("학생 성장기록", "초급·중급·심화 및 모의상황실습 완료"),
        ]
        render_worksheet_actions(fields, key="presentation")

    st.subheader("단계별 완료", anchor=False)
    show_milestone_chart([int(step > i) for i in range(1, 5)], 1)
    st.subheader("학생 순위 · 예시", anchor=False)
    entries = []
    for uid, count in (("동백", min(max(step - 1, 0), 3)), ("백합", 2), ("수선화", 1)):
        answers = {mission["id"]: {"first_passed_at": f"2026-12-05 10:0{i}:00", "first_pass_attempt": 1}
                   for i, mission in enumerate(missions[:count])}
        entries.append({"student_uid": uid, "hq_selected_unit": unit, "hq_submissions": answers})
    ranking = standings_table(mission_standings(entries, unit), labels={name: name for name in ("동백", "백합", "수선화")})
    st.dataframe(ranking, hide_index=True, width="stretch", alt="예시 학생 순위")
    if st.button("시연 다시 시작"):
        for key in ("presentation_stage", "presentation_choice"):
            st.session_state.pop(key, None)
        st.rerun()
