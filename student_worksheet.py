"""Automatically assembled worksheet for the selected learning unit."""

import streamlit as st

from firebase_integration import build_learning_snapshot, current_identity, get_backend
from quest_data import UNIT_CATALOG
from submission_views import render_learning_record


st.set_page_config(page_title="HEALTH QUEST — 활동지", layout="wide")
st.title("개인 활동지", anchor=False)
identity = current_identity()
unit = st.session_state.get("hq_selected_unit", "")
st.caption(unit)
if identity is None:
    st.stop()
if identity.role == "teacher" and st.session_state.get("hq_teacher_preview") == identity.uid:
    snapshot = build_learning_snapshot(identity)
    snapshot["student_name"] = "교사용 미리보기"
    snapshot["team_practice_draft"] = st.session_state.get("preview_saved_team_draft")
    render_learning_record(snapshot, [], key="preview_worksheet", already_open=True)
    st.stop()
if identity.role != "student":
    st.stop()

current_unit = unit
unit = st.selectbox("활동지 단원", [current_unit, *(item for item in UNIT_CATALOG if item != current_unit)],
                    key="worksheet_unit")
refresh = st.button("최신 학습기록과 AI·교사 피드백 불러오기", key="refresh_worksheet", icon=":material/refresh:")
if refresh:
    st.session_state["hq_worksheet_feedback_unit"] = unit
snapshot = build_learning_snapshot(identity) if unit == current_unit else {}
snapshot.update(student_name=identity.name, class_id=identity.class_id, hq_selected_unit=unit)
records = []
private_labels = ()
unavailable = []
try:
    backend = get_backend()
except Exception:
    backend = None
    unavailable.append("학습기록과 피드백")
if backend is not None:
    try:
        saved = backend.get_learning_snapshot(identity, unit)
        if saved and not (unit == current_unit and st.session_state.get("hq_firebase_sync_error")):
            snapshot = {**saved, "student_name": identity.name, "class_id": identity.class_id, "hq_selected_unit": unit}
    except Exception:
        unavailable.append("저장된 학습기록과 AI 피드백")
    try:
        records = backend.list_student_submissions(identity)
    except Exception:
        unavailable.append("교사 피드백과 제출 기록")
    if identity.uses_flower_alias:
        try:
            profile = backend.get_user_profile(identity.uid) or {}
            private_labels = (profile.get("roster_name"), profile.get("student_number"))
        except Exception:
            unavailable.append("학생 프로필")
    try:
        if plan := backend.get_team_simulation_plan(identity, unit):
            snapshot["ragpbl_shared_scenario"] = plan.get("scenario")
            snapshot["team_practice_opinion"] = (plan.get("contributions") or {}).get(identity.uid)
            snapshot["team_practice_draft"] = plan.get("shared_answer")
            snapshot["team_final_suggestion"] = (plan.get("final_suggestions") or {}).get(identity.uid)
    except Exception:
        unavailable.append("모둠 실습 기록")
if unavailable:
    st.warning(f"일부 기록을 불러오지 못했습니다. 다시 시도해 주세요. ({', '.join(unavailable)})")
elif refresh:
    st.success("선택한 단원의 최신 기록을 확인했습니다. 아래에서 AI 보건튜터와 담당교사 피드백을 볼 수 있습니다.")
st.caption("단원 질문, 단계별 답안과 피드백, 모의상황실습 및 모둠 기록이 활동지에 자동으로 들어갑니다.")
render_learning_record(snapshot, records, key="worksheet", already_open=True, private_labels=private_labels,
                       show_feedback=st.session_state.get("hq_worksheet_feedback_unit") == unit)
