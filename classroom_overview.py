"""Class roster, attendance and final-assessment completion."""

from datetime import datetime, timedelta, timezone

import altair as alt
import pandas as pd
import streamlit as st

from quest_data import UNIT_CATALOG
from answer_quality import invalid_saved_team_answer
from mission_standings import mission_standings, standings_table
from student_access import class_team_labels, distribution_mark


STATUS_COLORS = {
    "제출": "#087C70", "미제출": "#D68819", "출석": "#456BC0", "결석": "#C64D73", "미기록": "#7B8799",
}
CELL_COLORS = {
    "제출": ("#DDF6EF", "#08675C"), "미제출": ("#FFF0D3", "#754506"),
    "출석": ("#E7EFFF", "#294D9D"), "결석": ("#FCE5ED", "#922647"),
    "미기록": ("#EEF1F6", "#4D5B6F"),
}
CLASS_COLORS = ("blue", "violet", "green", "orange", "yellow", "red")


def status_chart(counts, *, donut):
    states = list(counts)
    rows = [{"상태": label, "수": count} for label, count in counts.items()]
    chart = alt.Chart(alt.Data(values=rows)).encode(
        color=alt.Color("상태:N", scale=alt.Scale(domain=states, range=[STATUS_COLORS[state] for state in states]),
                        legend=alt.Legend(title=None, orient="bottom")),
        tooltip=["상태:N", "수:Q"],
    ).properties(background="transparent")
    if donut:
        return chart.mark_arc(innerRadius=39, outerRadius=62, stroke="white", strokeWidth=1).encode(
            theta="수:Q",
        ).properties(height=172, padding={"top": 14, "bottom": 10, "left": 8, "right": 8})
    return chart.mark_bar(cornerRadiusEnd=4).encode(
        x=alt.X("수:Q", title="학생 수", scale=alt.Scale(domain=[0, max(sum(counts.values()), 1)]),
                axis=alt.Axis(tickMinStep=1)),
        y=alt.Y("상태:N", title=None, sort=states),
    ).properties(height=145, padding={"top": 14, "bottom": 10, "left": 8, "right": 14})


MILESTONES = ("초급 완료", "중급 완료", "심화 완료", "모의상황실습 완료")


def show_milestone_chart(counts, total):
    rows = [{"단계": step, "완료": count, "전체": total} for step, count in zip(MILESTONES, counts)]
    chart = alt.Chart(alt.Data(values=rows)).encode(
        x=alt.X("완료:Q", title="완료 학생 수", scale=alt.Scale(domain=[0, max(1, total)]),
                axis=alt.Axis(tickMinStep=1)),
        y=alt.Y("단계:N", title=None, sort=list(MILESTONES)),
        tooltip=["단계:N", "완료:Q", "전체:Q"],
    )
    bars = chart.mark_bar(cornerRadiusEnd=4).encode(
        color=alt.Color("단계:N", legend=None, scale=alt.Scale(
            domain=list(MILESTONES), range=["#65A5D4", "#DD8D7D", "#C39A28", "#299987"],
        ))
    )
    labels = chart.mark_text(align="left", dx=5, color="#172637").encode(text="완료:Q")
    st.altair_chart((bars + labels).properties(
                    height=168, padding={"top": 20, "bottom": 20, "left": 16, "right": 22}, background="transparent"),
                    width="stretch", theme=None, alt="단계별 완료 학생 수")


def milestone_counts(sessions, eligible_uids, covered):
    completed = [set(), set(), set(), set(covered) & eligible_uids]
    for row in sessions:
        uid = row.get("student_uid")
        unit = UNIT_CATALOG.get(row.get("hq_selected_unit"))
        if uid not in eligible_uids or unit is None:
            continue
        answers = row.get("hq_submissions") or {}
        for index, mission in enumerate(unit["scenarios"][0]["missions"][:3]):
            answer = answers.get(mission["id"]) or {}
            if answer.get("first_passed_at") or (answer.get("is_correct") and str(answer.get("rationale") or "").strip()):
                completed[index].add(uid)
        if row.get("ragpbl_review") or row.get("hq_final_submission_id"):
            completed[3].add(uid)
    return [len(group) for group in completed]


def color_roster_status(value):
    state = {"완료": "제출", "있음": "제출", "없음": "미기록"}.get(value, value)
    if state in CELL_COLORS:
        background, foreground = CELL_COLORS[state]
        return f"background-color: {background}; color: {foreground}; font-weight: 600"
    return ""


def render_classroom_overview(backend, teacher, settings, students, sessions, submissions, *, read_only=False):
    with st.container(border=True, key="hq_teacher_filters"):
        class_id = st.pills("학급", settings.class_ids, default=settings.class_ids[0], required=True,
                            wrap=True, key="overview_class_pills")
        unit_col, day_col = st.columns([2, 1])
        unit = unit_col.selectbox("실습 단원", ["전체 단원", *UNIT_CATALOG], key="overview_unit")
        day = day_col.date_input("출결 날짜", datetime.now(timezone(timedelta(hours=9))).date(), key="overview_day")
    color = CLASS_COLORS[settings.class_ids.index(class_id) % len(CLASS_COLORS)]
    st.badge(class_id, icon=":material/groups:", color=color)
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
    if not status_rows:
        st.info("이 학급에 표시할 학생이 없습니다.")
        return
    attendance = f"결석 {absent_count}명" if absences is not None else "출결 미기록"
    st.caption(f"명단 {len(status_rows)}명 · {attendance}")

    individual_count = sum(row["개인 자료 제출"] == "있음" for row in status_rows)
    team_col, individual_col, attendance_col = st.columns(3)
    team_rows = []
    with team_col.container(border=True, key="hq_status_card_team", height="stretch"):
        st.subheader("모둠 제출 현황", anchor=False)
        try:
            teams = backend.list_class_teams(teacher, class_id)
        except Exception:
            st.warning("모둠 편성을 불러오지 못했습니다.")
        else:
            if teams:
                submitted_members = {
                    frozenset(row.get("team_member_uids") or ()) for row in finals
                } - {frozenset()}
                labels = class_team_labels(settings.class_ids, class_id, teams)
                for key, team in teams.items():
                    members = frozenset(team["member_uids"])
                    team_rows.append({"모둠": labels[key], "모둠원 수": len(members),
                                      "최종 제출": "제출" if members in submitted_members else "미제출"})
                completed_teams = sum(row["최종 제출"] == "제출" for row in team_rows)
                missing_teams = len(team_rows) - completed_teams
                st.caption(f"제출 {completed_teams}모둠 · 미제출 {missing_teams}모둠")
                st.altair_chart(status_chart({"제출": completed_teams, "미제출": missing_teams}, donut=True),
                                width="stretch", theme=None, alt="제출 및 미제출 모둠 수")
            else:
                st.caption("편성된 모둠이 없습니다.")
    with individual_col.container(border=True, key="hq_status_card_individual", height="stretch"):
        st.subheader("개인 제출 현황", anchor=False)
        st.caption(f"제출 {individual_count}명 · 미제출 {len(status_rows) - individual_count}명")
        st.altair_chart(status_chart({"제출": individual_count, "미제출": len(status_rows) - individual_count}, donut=False),
                        width="stretch", theme=None, alt="개인 자료 제출 및 미제출 학생 수")
    with attendance_col.container(border=True, key="hq_status_card_attendance", height="stretch"):
        st.subheader("출결 현황", anchor=False)
        st.caption(f"{day:%m월 %d일} · {attendance}")
        counts = ({"출석": len(status_rows) - absent_count, "결석": absent_count} if absences is not None
                  else {"미기록": len(status_rows)})
        st.altair_chart(status_chart(counts, donut=True), width="stretch", theme=None, alt="출석 및 결석 학생 수")
    with st.container(border=True):
        st.subheader("단계별 완료 현황", anchor=False)
        eligible_uids = set(profiles)
        selected_sessions = [row for row in sessions if in_unit(row, "hq_selected_unit")]
        show_milestone_chart(milestone_counts(selected_sessions, eligible_uids, covered), len(eligible_uids))
    with st.container(border=True, key="hq_roster_card"):
        st.subheader("제출 명단", anchor=False)
        if unit == "전체 단원":
            st.caption("어느 한 단원에서라도 제출한 경우 완료로 표시합니다.")
        view = st.pills("명단 보기", ["학생 전체", "결석 학생", "개인 미제출", "모둠 전체", "모둠 미제출"],
                        default="학생 전체", required=True, key="overview_roster_mode")
        team_view = view in ("모둠 전체", "모둠 미제출")
        if team_view:
            rows = [row for row in team_rows if view == "모둠 전체" or row["최종 제출"] == "미제출"]
            st.caption(f"{len(rows)}모둠")
            if view == "모둠 미제출" and team_rows:
                chart_counts = {"제출": len(team_rows) - len(rows), "미제출": len(rows)}
                st.altair_chart(status_chart(chart_counts, donut=True), width="stretch",
                                theme=None, alt="모둠 미제출 비율")
        else:
            rows = [row for row in status_rows if view in (None, "학생 전체")
                    or (view == "결석 학생" and row["출결"] == "결석")
                    or (view == "개인 미제출" and row["개인 자료 제출"] == "미제출")]
            st.caption(f"{len(rows)}명")
            if view == "개인 미제출":
                chart_counts = {"제출": individual_count, "미제출": len(status_rows) - individual_count}
                st.altair_chart(status_chart(chart_counts, donut=True), width="stretch",
                                theme=None, alt="개인 미제출 비율")
        if rows:
            frame = pd.DataFrame(rows)
            colored = frame.style.apply(
                lambda column: [color_roster_status(value) for value in column],
                subset=[col for col in frame.columns if col not in ("학생", "모둠", "모둠원 수")],
            )
            st.dataframe(colored, hide_index=True, width="stretch", alt="날짜별 출결과 단원별 제출 현황")
        else:
            st.caption("해당 모둠이 없습니다." if team_view else "해당 학생이 없습니다.")

    if unit != "전체 단원" and st.toggle("미션 달성 순위", key="overview_show_standings"):
        labels = {uid: student_label(uid) for uid in profiles}
        eligible = (row for row in sessions if row.get("class_id") == class_id and row.get("student_uid") in labels)
        rows = standings_table(mission_standings(eligible, unit), labels=labels)
        st.caption("통과한 미션 수, 첫 시도 통과 수, 마지막 통과 시각 순으로 표시합니다.")
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch", alt="선택한 학급과 단원의 미션 달성 순위")
        else:
            st.caption("이 단원에 미션을 통과한 학생이 없습니다.")

    if unit in UNIT_CATALOG:
        with st.expander("단원별 모의실습 예시 A·B·C"):
            st.caption("수업 자료의 예시입니다. 학생 질문을 반영해 만든 상황은 실제 제출 기록에서 확인할 수 있습니다.")
            missions = UNIT_CATALOG[unit]["scenarios"][0]["missions"]
            for label, mission in zip("ABC", missions):
                with st.container(border=True):
                    st.markdown(f"**{label} · {mission['title'].split('] ', 1)[-1]}**")
                    st.write(mission["situation"])
                    st.caption(mission["reference_source"])

    if read_only:
        return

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
