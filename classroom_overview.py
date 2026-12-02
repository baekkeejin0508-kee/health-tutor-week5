"""Class roster, attendance and final-assessment completion."""

from datetime import datetime, timedelta, timezone

import altair as alt
import streamlit as st

from quest_data import UNIT_CATALOG
from answer_quality import invalid_saved_team_answer
from student_access import distribution_mark


def render_classroom_overview(backend, teacher, settings, students, sessions, submissions):
    with st.container(horizontal=True):
        class_id = st.selectbox("학급", settings.class_ids, key="overview_class")
        unit = st.selectbox("실습 단원", ["전체 단원", *UNIT_CATALOG], key="overview_unit")
        day = st.date_input("출결 날짜", datetime.now(timezone(timedelta(hours=9))).date(), key="overview_day")
    profiles = {row["uid"]: row for row in students if row.get("uid") and row.get("class_id") == class_id}
    try:
        if settings.student_login_mode == "access_code":
            roster = backend.list_access_roster(teacher)
            now = datetime.now(timezone.utc)
            profiles = {
                row["uid"]: {**profiles.get(row["uid"], {}), **row}
                for row in roster if row.get("class_id") == class_id and row.get("expires_at") and row["expires_at"] > now
            }
        absences = backend.get_class_absences(teacher, class_id, day)
    except Exception:
        st.error("명단과 출결을 불러오지 못했습니다. 다시 확인해 주세요.")
        return

    def student_label(uid):
        row = profiles[uid]
        return row.get("alias") or row.get("display_name") or f"별명 미선택 · {distribution_mark(uid)}"

    def in_unit(row, field):
        return row.get("class_id") == class_id and (unit == "전체 단원" or row.get(field) == unit)

    practiced = {row.get("student_uid") for row in sessions if in_unit(row, "hq_selected_unit")}
    finals = [
        row for row in submissions if in_unit(row, "unit_name") and row.get("activity") == "final_simulation"
        and not invalid_saved_team_answer(row)
    ]
    covered = {uid for row in finals for uid in (row.get("team_member_uids") or [row.get("student_uid")])}
    individual = {row.get("student_uid") for row in submissions
                  if in_unit(row, "unit_name") and row.get("submission_type", "개인") == "개인"
                  and row.get("activity") != "final_simulation"}
    status_rows = []
    for uid in sorted(profiles, key=student_label):
        status_rows.append({
            "학생": student_label(uid),
            "출결": "결석" if uid in (absences or ()) else "출석" if absences is not None else "미기록",
            "모둠 최종 제출": "완료" if uid in covered else "미제출",
            "개인 자료 제출": "있음" if uid in individual else "미제출",
            "개인 학습 기록": "있음" if uid in practiced else "없음",
        })
    absent_count = sum(row["출결"] == "결석" for row in status_rows)
    complete_count = sum(row["모둠 최종 제출"] == "완료" for row in status_rows)
    missing_count = len(status_rows) - complete_count
    with st.container(horizontal=True):
        st.metric("명단 학생", len(status_rows), border=True)
        st.metric("결석", absent_count if absences is not None else "미기록", border=True)
        st.metric("모둠 제출 완료 학생", complete_count, border=True)
        st.metric("모둠 미제출 학생", missing_count, border=True)
    st.caption("출결은 선택한 날짜 기준입니다. 제출은 선택한 단원 누적 기준입니다.")
    if unit == "전체 단원":
        st.caption("전체 단원은 어느 한 단원에서라도 모둠 제출이 있으면 완료로 표시합니다.")
    if settings.student_login_mode != "access_code":
        st.caption("Google 로그인 학급의 명단은 앱에 등록을 마친 학생을 기준으로 표시합니다.")
    if not status_rows:
        st.info("이 학급에 표시할 학생이 없습니다.")
        return

    chart_col, roster_col = st.columns([1, 2])
    with chart_col.container(border=True):
        st.subheader("모둠 제출 현황", anchor=False)
        chart = alt.Chart(alt.Data(values=[
            {"상태": "완료", "학생 수": complete_count},
            {"상태": "미제출", "학생 수": missing_count},
        ])).mark_arc(innerRadius=44).encode(
            theta="학생 수:Q",
            color=alt.Color("상태:N", scale=alt.Scale(domain=["완료", "미제출"], range=["#26816c", "#e8aa61"])),
            tooltip=["상태:N", "학생 수:Q"],
        ).properties(height=200)
        st.altair_chart(chart, width="stretch", alt="완료 및 미제출 학생 수")
    with roster_col.container(border=True):
        view = st.segmented_control("명단 보기", ["전체", "결석", "모둠 미제출", "개인 미제출", "학습 기록 없음"],
                                    default="전체")
        rows = [row for row in status_rows if view in (None, "전체")
                or (view == "결석" and row["출결"] == "결석")
                or (view == "모둠 미제출" and row["모둠 최종 제출"] == "미제출")
                or (view == "개인 미제출" and row["개인 자료 제출"] == "미제출")
                or (view == "학습 기록 없음" and row["개인 학습 기록"] == "없음")]
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch", alt="날짜별 출결과 단원별 제출 현황")
        else:
            st.caption("해당 학생이 없습니다.")

    with st.expander("선택한 날짜의 결석 기록"):
        st.caption("명단에서 결석한 학생의 꽃별명이나 이름을 고르면 결석 인원이 자동으로 계산됩니다.")
        with st.form(f"attendance:{class_id}:{day}"):
            absent_students = st.multiselect("결석 학생", sorted(profiles, key=student_label),
                                             default=sorted((absences or set()) & profiles.keys()),
                                             format_func=student_label)
            st.caption("결석자가 없는 날은 빈 상태로 저장하세요.")
            save = st.form_submit_button("출결 저장", type="primary")
        if save:
            try:
                backend.save_class_absences(teacher, class_id, day, absent_students)
            except Exception:
                st.error("출결을 저장하지 못했습니다.")
            else:
                st.rerun()
