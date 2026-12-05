"""Shared runtime for the two HEALTH QUEST integrated deployments."""

from pathlib import Path

import streamlit as st

from firebase_integration import (
    AppIdentity,
    PRODUCTION_CLASSROOM,
    load_firebase_settings,
    persist_current_learning_state,
    require_authenticated_identity,
    restore_learning_unit,
    sign_out_student_code,
)
from professor_review import REVIEW_UID, exit_review, require_review_login, review_session
from quest_engine import get_current_scenario_data, init_quest_state, simulation_ready
from quest_data import UNIT_CATALOG


def render_student_menu(pages, active_page):
    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center",
                      border=True, key="hq_brand"):
        st.markdown("**:green[HEALTH QUEST]**", width="content")
        st.badge(f"{st.session_state.get('hq_xp', 0)} XP", icon=":material/stars:", color="yellow")
    with st.container(horizontal=True, wrap=True, gap="xsmall", vertical_alignment="center", key="hq_nav"):
        for page in pages:
            if page.url_path == active_page.url_path:
                with st.container(key="hq_current_page", width="content"):
                    st.page_link(page, width="content")
            else:
                st.page_link(page, width="content")


def open_simulation() -> None:
    if not st.session_state.get("hq_firebase_mode"):
        unit = st.session_state["hq_selected_unit"]
        if st.session_state.get("ragpbl_last_unit") != unit:
            for key in list(st.session_state):
                if key.startswith("ragpbl_"):
                    st.session_state.pop(key)
            st.session_state["ragpbl_discovery"] = None
            st.session_state["ragpbl_last_unit"] = unit
        st.session_state["ragpbl_unit"] = unit
        st.session_state["ragpbl_subject"] = UNIT_CATALOG[unit].get("subject", "보건간호")
    st.session_state["ragpbl_entry_source"] = "mission_room"
    st.switch_page("app_rag_pbl.py")


def run_integrated_app(*, firebase_required: bool = False, student_login_mode: str | None = None,
                       classroom_cohort: str = "") -> None:
    """Render the integrated mission-room and simulation application."""
    st.set_page_config(
        page_title="HEALTH QUEST — 통합 간호 PBL",
        page_icon=":material/clinical_notes:",
        layout="wide",
    )

    if st.session_state.get("hq_classroom_cohort", "") != classroom_cohort:
        st.session_state.clear()
    if student_login_mode:
        st.session_state["hq_fixed_student_login_mode"] = student_login_mode
    st.session_state["hq_classroom_cohort"] = classroom_cohort
    firebase_settings = load_firebase_settings()
    if firebase_required and not firebase_settings.enabled:
        st.error("Firebase 설정을 확인해 주세요. 학생 자료 보호를 위해 로그인 화면을 열 수 없습니다.")
        st.stop()
    reviewer = classroom_cohort == PRODUCTION_CLASSROOM and (
        review_session() or st.query_params.get("review") == "1"
    )
    if reviewer:
        st.html(Path(__file__).with_name("classroom_theme.css"))
        require_review_login(classroom_cohort)
        identity = AppIdentity(REVIEW_UID, "", "평가용 교수님", "teacher")
        st.session_state["hq_identity"] = identity.as_dict()
    else:
        identity = require_authenticated_identity(firebase_settings)
    st.session_state["hq_classroom_cohort"] = classroom_cohort
    if student_login_mode:
        st.session_state["hq_fixed_student_login_mode"] = student_login_mode

    if identity is not None and not reviewer:
        st.html(Path(__file__).with_name("classroom_theme.css"))
    st.session_state["hq_integrated_mode"] = True
    init_quest_state()
    preview = False

    if identity is not None:
        if reviewer:
            st.sidebar.caption("교수님 평가용 · 조회 전용")
            if st.sidebar.button("평가용 로그아웃", key="hq_logout_global"):
                exit_review()
        elif identity.uses_access_code:
            st.sidebar.caption(identity.name)
            st.sidebar.button("접속코드 로그아웃", on_click=sign_out_student_code, key="hq_logout_global")
        else:
            if identity.uses_flower_alias:
                st.sidebar.caption(f"{identity.class_id} · {identity.name}")
            else:
                st.sidebar.caption(f"{identity.name} · {'교사' if identity.role == 'teacher' else '학생'} · {identity.email}")
            st.sidebar.button("Google 계정 전환 / 로그아웃", on_click=st.logout, key="hq_logout_global")
        if identity.role == "student":
            restore_learning_unit(firebase_settings, identity)
        elif identity.role == "teacher":
            preview = st.session_state.get("hq_teacher_preview") == identity.uid
            if st.sidebar.button("교사 화면으로 돌아가기" if preview else "학생 화면 미리보기",
                                 icon=":material/swap_horiz:", key="hq_switch_preview"):
                for key in list(st.session_state):
                    if key.startswith(("hq_", "ragpbl_", "rat_", "radio_", "preview_")) and key not in {
                        "hq_identity", "hq_classroom_cohort", "hq_fixed_student_login_mode",
                    }:
                        st.session_state.pop(key)
                if not preview:
                    st.session_state["hq_teacher_preview"] = identity.uid
                st.rerun()
            if not preview:
                st.navigation([
                    st.Page("teacher_dashboard.py", title="교사 대시보드", icon=":material/dashboard:", default=True),
                ], position="top").run()
                return
            st.session_state["hq_firebase_mode"] = False
            st.session_state["hq_student_label"] = "교사용 미리보기"
            st.info("교사용 학생 화면 미리보기 · 연습 입력은 이 세션에서만 사용됩니다.")

    pages = [
        st.Page(
            "app.py",
            title="간호탐구 PBL" if firebase_settings.enabled else "간호 미션룸",
            icon=":material/clinical_notes:",
            default=True,
        )
    ]

    if firebase_settings.enabled:
        pages.append(st.Page("pbl_practice.py", title="미션", url_path="pbl_practice",
                             icon=":material/assignment:"))

    if firebase_settings.enabled or simulation_ready(get_current_scenario_data()):
        pages.append(
            st.Page(
                "app_rag_pbl.py",
                title="모의실습" if firebase_settings.enabled else "모의상황실습",
                icon=":material/biotech:",
            )
        )

    if firebase_settings.enabled and identity is not None and (identity.role == "student" or preview):
        pages.append(
            st.Page(
                "student_submission.py",
                title="제출",
                icon=":material/upload_file:",
                url_path="student_submission",
            )
        )
        pages.append(st.Page("student_worksheet.py", title="활동지", icon=":material/description:"))

    navigation = st.navigation(pages, position="hidden" if firebase_settings.enabled else "top")
    if firebase_settings.enabled:
        st.session_state["hq_five_stage_flow"] = True
        st.session_state["hq_is_pbl_page"] = navigation.url_path == "pbl_practice"
        render_student_menu(pages, navigation)
    if st.session_state.pop("hq_open_simulation", False) and simulation_ready(get_current_scenario_data()):
        if not st.session_state.get("hq_firebase_sync_error"):
            open_simulation()
    navigation.run()
    persist_current_learning_state(firebase_settings, identity)
    if st.session_state.get("hq_firebase_sync_error"):
        st.warning("Firebase에 학습기록을 저장하지 못했습니다. 화면을 유지하고 다시 저장해 주세요.")
