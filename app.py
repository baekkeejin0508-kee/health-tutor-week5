"""Run: streamlit run app.py
HEALTH QUEST — 간호 미션룸 (트렌디 에듀테크 스마트 디지털 학습지)
- 공공 무료 폰트 적용: 네이버 나눔스퀘어라운드(OFL 1.1) & 지마켓 산스(무료 공개 라이선스)
"""
import html
import streamlit as st
from firebase_integration import current_identity, get_backend, load_firebase_settings, persist_learning_now
from quest_engine import mission_passed, simulation_ready
from quest_ai import get_ai_status
from quest_data import SITE_CONFIG, UNIT_CATALOG
from quest_engine import (
    BADGE_DEFINITIONS,
    export_submitted_reports_xlsx,
    get_current_scenario_data,
    get_scenario_progress,
    init_quest_state,
    load_submitted_reports,
)
from quest_ui import (
    _md_html,
    inject_quest_css,
    render_collaboration_and_growth,
    render_mission_runner,
    render_one_time_notifications,
    render_progress_tracker_board,
    render_sound_effects,
    render_unit_inquiry_and_scenario_selection,
)

st.set_page_config(
    page_title="HEALTH QUEST — 간호탐구 PBL" if st.session_state.get("hq_five_stage_flow") else SITE_CONFIG["site_title"],
    page_icon=":material/clinical_notes:",
    layout="centered" if st.session_state.get("hq_five_stage_flow") else "wide",
)

# 크롬 자동 번역 왜곡 방지
_md_html(
    """
    <meta name="google" content="notranslate">
    <style>
        .notranslate, [translate="no"] {
            translate: no !important;
        }
    </style>
    """
)

init_quest_state()
if not st.session_state.get("hq_five_stage_flow"):
    inject_quest_css(reduce_motion=st.session_state.get("hq_reduce_motion", False))

NAV_OPTIONS = [
    "STEP 01 · 단원 질문 & 피드백",
    "STEP 02 · 기초·중급·심화 실습",
    "STEP 03 · 팀 협력 & 교사 피드백",
]

NAV_SHORT_LABELS = {
    NAV_OPTIONS[0]: "1. 단원 질문과 피드백",
    NAV_OPTIONS[1]: "2. 단계별 PBL 실습",
    NAV_OPTIONS[2]: "3. 팀 협력과 교사 피드백",
}

TOP_NAV_LABELS = ["단원 질문", "단계별 실습", "협력·피드백  \n인쇄/PDF"]

current_nav = st.session_state.get("hq_nav_view", NAV_OPTIONS[0])
five_stage = st.session_state.get("hq_five_stage_flow", False)
course_home = five_stage and not st.session_state.get("hq_is_pbl_page")
if five_stage:
    current_nav = NAV_OPTIONS[1 if st.session_state.get("hq_is_pbl_page") else 0]
    st.session_state["hq_nav_view"] = current_nav
if current_nav not in NAV_OPTIONS:
    current_nav = NAV_OPTIONS[0]
    st.session_state["hq_nav_view"] = current_nav


def _on_sidebar_nav_change():
    st.session_state["hq_nav_view"] = st.session_state["hq_sidebar_nav_radio"]
    st.session_state["hq_pending_sound"] = "pop"


def _unit_display_name(unit_name: str) -> str:
    """선택 상자에서는 앞의 [교과목명]을 숨기되 내부 단원 키는 유지합니다."""
    if unit_name.startswith("[") and "] " in unit_name:
        return unit_name.split("] ", 1)[1]
    return unit_name


# ---------------------------------------------------------
# 사이드바 (간결하고 산뜻한 구성을 적용)
# ---------------------------------------------------------
if course_home:
    st.title("간호탐구 PBL", anchor=False)

with (st.container(border=True, key="hq_course_filters") if course_home else st.sidebar):
    if not five_stage:
        _md_html(
            f'<div class="hq-sidebar-brand"><div class="hq-sidebar-title">{html.escape(SITE_CONFIG["site_title"])}</div></div>'
        )
    subjects = ["전체", *dict.fromkeys(unit["subject"] for unit in UNIT_CATALOG.values())]
    if course_home:
        chosen_subj = st.pills("교과목", subjects, default="전체", required=True, wrap=True,
                              key="hq_course_subject_tabs", label_visibility="collapsed")
    else:
        chosen_subj = st.selectbox("교과목", subjects, index=0, key="hq_course_subject")

    all_unit_names = list(UNIT_CATALOG.keys())
    if chosen_subj in (None, "전체"):
        filtered_units = all_unit_names
    else:
        filtered_units = [u for u in all_unit_names if UNIT_CATALOG[u].get("subject") == chosen_subj] or all_unit_names

    cur_unit = st.session_state.get("hq_selected_unit", filtered_units[0])
    if cur_unit not in filtered_units:
        cur_unit = filtered_units[0]

    chosen_unit = st.selectbox(
        "실습 단원",
        filtered_units,
        index=filtered_units.index(cur_unit),
        format_func=_unit_display_name,
        key="hq_course_unit",
    )
    if chosen_unit != st.session_state.get("hq_selected_unit"):
        st.session_state["hq_selected_unit"] = chosen_unit
        st.session_state["hq_selected_scenario_id"] = UNIT_CATALOG[chosen_unit]["scenarios"][0]["scenario_id"]
        st.session_state["hq_active_mission_idx"] = 0
        st.session_state["hq_selected_term_idx"] = 0
        for key in ("hq_receipt_focus", "hq_receipt_success", "hq_team_recording_guide"):
            st.session_state.pop(key, None)
        st.query_params.pop("receipt", None)
        st.session_state["hq_pending_sound"] = "chime"
        st.rerun()

if not five_stage:
    with st.sidebar:
        st.session_state["hq_sidebar_nav_radio"] = st.session_state["hq_nav_view"]
        st.radio(
            "2. 학습 단계", NAV_OPTIONS, format_func=lambda value: NAV_SHORT_LABELS[value],
            key="hq_sidebar_nav_radio", on_change=_on_sidebar_nav_change,
        )

with st.sidebar:
    if five_stage:
        st.caption("학습 기록은 선택한 단원에 저장됩니다.")
    else:
        _md_html("<hr style='margin: 0.6rem 0; border-color: #E0E7FF;'>")
    sound_val = st.toggle(
        "효과음 켜기",
        value=st.session_state.get("hq_sound_enabled", False),
    )
    if sound_val != st.session_state.get("hq_sound_enabled", False):
        st.session_state["hq_sound_enabled"] = sound_val
        st.rerun()

    reduce_motion_val = st.toggle(
        "화면 효과 줄이기",
        value=st.session_state.get("hq_reduce_motion", False),
    )
    if reduce_motion_val != st.session_state.get("hq_reduce_motion", False):
        st.session_state["hq_reduce_motion"] = reduce_motion_val
        st.rerun()

    with st.container(key="sidebar_home_palette"):
        if st.button("처음 단계로 이동", key="sidebar_home", use_container_width=True):
            st.session_state["hq_active_mission_idx"] = 0
            st.session_state["hq_nav_view"] = NAV_OPTIONS[0]
            st.session_state["hq_pending_sound"] = "pop"
            if five_stage:
                st.switch_page("app.py")
            st.rerun()

    if not five_stage:
        st.info("학습이 끝나면 ‘내 제출용 Excel 받기’로 파일을 저장하고, 선생님이 안내한 제출처에 올리세요.")

    ai_status = get_ai_status()
    if not five_stage and ai_status["configured"]:
        st.caption("AI 피드백: 수업 자료 RAG · 보건튜터 팀 연결됨")
    elif not five_stage:
        st.caption("AI 피드백: 규칙형 안전 모드 · 서버 AI 설정 확인 필요")

    if not st.session_state.get("hq_integrated_mode", False):
        with st.expander("선생님용 제출 관리"):
            reps = load_submitted_reports()
            st.caption(f"현재 이 앱에 제출된 기록: {len(reps)}건")
            st.download_button(
                label=f"전체 제출물 Excel 받기 ({len(reps)}건)",
                data=export_submitted_reports_xlsx(),
                file_name="HEALTH_QUEST_학생제출보고서_전체목록.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                key="sidebar_teacher_excel_dl",
            )
            st.caption("현재는 선생님 인증이 없는 시연 기능입니다. 실제 수업 배포 전에는 교사 로그인과 Firebase 저장소 연결이 필요합니다.")

# ---------------------------------------------------------
# 상단 히어로 배너 (세련되고 간결한 구성)
# ---------------------------------------------------------
cur_unit_obj = UNIT_CATALOG[st.session_state["hq_selected_unit"]]
custom_topic_str = st.session_state.get("hq_custom_unit_topic", "")
topic_badge_html = f"<span class='hq-hero-pill'>{html.escape(custom_topic_str)}</span>" if custom_topic_str else ""

if not five_stage:
    _md_html(
    f"""
    <div class="hq-hero-banner notranslate" translate="no">
        <div>
            <span class="hq-hero-pill">{html.escape(cur_unit_obj.get('subject', '보건간호'))}</span>
            <span class="hq-hero-pill">{html.escape(st.session_state['hq_selected_unit'])}</span>
            {topic_badge_html}
        </div>
        <h1>{html.escape(SITE_CONFIG['site_title'])}</h1>
        <div class="hq-hero-sub">개념을 묻고, 임상 상황을 판단하고, 팀으로 해결하는 PBL 실습</div>
    </div>
    """
)

# 실시간 진도율 보드
if not five_stage and not st.session_state.get("hq_firebase_mode"):
    render_progress_tracker_board()

if course_home:
    missions = get_current_scenario_data()["missions"]
    ready = simulation_ready(get_current_scenario_data())
    final_done = bool(st.session_state.get("hq_final_submission_id"))
    levels = ("기초", "중급", "심화")
    completed = [mission_passed(mission) for mission in missions]
    next_index = next((i for i, passed in enumerate(completed) if not passed), len(missions))
    with st.container(border=True, gap="small", key="hq_course_progress"):
        st.subheader(_unit_display_name(st.session_state["hq_selected_unit"]), anchor=False)
        st.progress(sum(completed) / len(missions), text=f"내 진도 · {sum(completed)} / {len(missions)} 완료")
    mission_columns = st.columns(3, gap="small")
    for i, (level, mission) in enumerate(zip(levels, missions)):
        card_state = "active" if i == next_index else "done" if completed[i] else "locked"
        with mission_columns[i].container(border=True, gap="small", height="stretch",
                                          key=f"hq_mission_card_{i}_{card_state}"):
            status = "완료" if completed[i] else "도전 가능" if i == next_index else "앞 단계 완료 후 열림"
            marker = "check_circle" if completed[i] else "play_circle" if i == next_index else "lock"
            st.badge(f"{level} · {status}", color=("blue", "orange", "yellow")[i],
                     icon=f":material/{marker}:")
            st.markdown(f"**{mission['title'].split('] ', 1)[-1]}**")
            st.space("stretch")
            action_label = "다시 보기" if completed[i] else "시작" if i == next_index else "잠김"
            if st.button(action_label, key=f"home_mission_{i}",
                             type="primary" if i == next_index else "secondary",
                             icon=":material/arrow_forward:" if i == next_index else None,
                             disabled=i > next_index, width="stretch"):
                st.session_state["hq_active_mission_idx"] = i
                st.switch_page("pbl_practice.py")
    with st.container(border=True, key="hq_simulation_entry"):
        if final_done:
            st.page_link("student_submission.py", label="모둠 제출 확인", icon=":material/check:")
        elif ready:
            if st.button("모의실습 시작", key="integrated_simulation_start", type="primary"):
                persist_learning_now()
                st.switch_page("app_rag_pbl.py")
        else:
            st.caption(":material/lock: 미션 3개를 마치면 모의실습이 열려요.")
    with st.expander("내 보상", icon=":material/workspace_premium:"):
        st.badge(f"이 단원에서 모은 {st.session_state.get('hq_xp', 0)} XP",
                 icon=":material/stars:", color="yellow")
        st.caption("첫 시도에 정답과 판단 근거를 제출하면 배지와 10 XP를 받아요.")
        with st.container(horizontal=True):
            for badge in st.session_state.get("hq_earned_badges", []):
                if badge in BADGE_DEFINITIONS:
                    st.badge(BADGE_DEFINITIONS[badge]["title"], icon=":material/workspace_premium:", color="yellow")
    identity = current_identity()
    if identity and identity.role == "student" and st.toggle("우리 반 미션 순위", key="hq_show_standings"):
        try:
            rows = get_backend(load_firebase_settings()).get_student_mission_standings(identity, chosen_unit)
        except Exception:
            st.caption("순위를 불러오지 못했어요. 잠시 뒤 다시 열어 주세요.")
        else:
            st.caption("통과한 미션 수, 첫 시도 통과 수, 마지막 통과 시각 순으로 정해요.")
            if rows:
                st.dataframe(rows, hide_index=True, width="stretch", alt="우리 반 미션 순위")
            else:
                st.caption("이 단원에 미션을 통과한 학생이 아직 없어요.")

# 상단 3단계 네비게이션 탭 버튼
if not five_stage:
    with st.container(key="top_nav_palette"):
        top_cols = st.columns(3, gap="small")
        for idx, label in enumerate(NAV_OPTIONS):
            btn_kind = "primary" if st.session_state["hq_nav_view"] == label else "secondary"
            with top_cols[idx]:
                if st.button(TOP_NAV_LABELS[idx], key=f"top_nav_{idx}", type=btn_kind, width="stretch"):
                    st.session_state["hq_nav_view"] = label
                    st.session_state["hq_pending_sound"] = "chime"
                    st.rerun()

_md_html("<hr style='margin: 0.55rem 0 0.95rem 0; border-color: #E0E7FF;'>")

render_one_time_notifications()

# ---------------------------------------------------------
# 선택된 단계 화면 렌더링
# ---------------------------------------------------------
active_view = st.session_state.get("hq_nav_view", NAV_OPTIONS[0])

if active_view == "STEP 01 · 단원 질문 & 피드백":
    if course_home:
        with st.expander("단원 질문과 참고 자료"):
            render_unit_inquiry_and_scenario_selection()
    else:
        render_unit_inquiry_and_scenario_selection()

elif active_view == "STEP 02 · 기초·중급·심화 실습":
    if five_stage and st.session_state.get("hq_firebase_mode") and simulation_ready(get_current_scenario_data()):
        if st.button("모의실습 시작", key="integrated_simulation_start", type="primary"):
            persist_learning_now()
            st.switch_page("app_rag_pbl.py")
    render_mission_runner()

elif active_view == "STEP 03 · 팀 협력 & 교사 피드백":
    render_collaboration_and_growth()


if st.session_state.get("hq_integrated_mode", False) and not st.session_state.get("hq_firebase_mode"):
    current_scenario = get_current_scenario_data()
    completed_missions, total_missions, _ = get_scenario_progress(current_scenario)

    if total_missions > 0 and completed_missions == total_missions:
        with st.container(border=True, key="integrated_simulation_launch"):
            st.subheader("간호 미션 완료 · 모의상황실습 열림", icon=":material/verified:")
            st.markdown(
                "지금까지의 판단 경험을 바탕으로 질문 2~3개를 작성하고, "
                "RAG 보건튜터가 제시하는 병원 모의실습 상황을 해결해 보세요."
            )
            if st.button(
                "모의상황실습 시작",
                key="integrated_simulation_start",
                icon=":material/biotech:",
                type="primary",
                width="stretch",
            ):
                from integrated_app_runtime import open_simulation

                st.session_state["hq_pending_sound"] = "chime"
                open_simulation()

render_sound_effects()
