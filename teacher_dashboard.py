"""Authenticated teacher-only dashboard for Firebase classroom records."""

import csv
from datetime import datetime, timezone
from inspect import Parameter, signature
from io import BytesIO, StringIO

import streamlit as st
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from assessment_pdf import assessment_pdf
from evaluation_rubrics import FEEDBACK_TEMPLATES, RUBRICS, SCORE_LEVELS, rubric_for_submission, status_label
from answer_quality import displayed_submission_answer, invalid_saved_team_answer, redact_access_codes
from firebase_integration import (
    LEAD_TEACHER_EMAIL, PRODUCTION_GOOGLE_CLASSROOM, current_identity, get_backend, load_firebase_settings,
)
from quest_data import UNIT_CATALOG
from professor_review import review_session
from submission_views import inject_attachment_styles, render_learning_record, render_original_file, render_worksheet_actions, submission_status
from student_access import (
    MAX_CODES_PER_CLASS, class_team_labels, class_team_names, code_digest, distribution_mark,
    record_uses_access_code, team_display_name,
)


ACCESS_CODE_COLUMNS = ("학급", "배부 표식", "접속코드")


def access_codes_workbook(codes):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "학생 접속코드"
    sheet.append(ACCESS_CODE_COLUMNS)
    for row in codes:
        sheet.append([row[column] for column in ACCESS_CODE_COLUMNS])
        for cell in sheet[sheet.max_row]:
            cell.data_type = "s"
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="203864")
    for column, width in zip("ABC", (12, 22, 32)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def read_access_codes_csv(data):
    if len(data) > 65536:
        raise ValueError("접속코드 CSV 파일 크기를 확인해 주세요.")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = data.decode("cp949")
    reader = csv.DictReader(StringIO(content, newline=""), strict=True)
    if reader.fieldnames != list(ACCESS_CODE_COLUMNS):
        raise ValueError("‘학급’, ‘배부 표식’, ‘접속코드’ 열이 있는 발급용 CSV를 선택해 주세요.")
    rows = list(reader)
    if not rows or any(None in row or not code_digest(row["접속코드"] or "") for row in rows):
        raise ValueError("CSV에서 유효한 형식의 접속코드를 확인해 주세요.")
    return rows


st.set_page_config(page_title="HEALTH QUEST — 교사 대시보드", page_icon="📋", layout="wide")
settings = load_firebase_settings()
identity = current_identity()

if not settings.enabled or identity is None or identity.role != "teacher":
    st.error("등록된 교사 계정만 접근할 수 있습니다.")
    st.stop()

st.title("교사 평가 대시보드", anchor=False)
inject_attachment_styles()
read_only = review_session()
is_lead_teacher = not read_only and identity.email.strip().casefold() == LEAD_TEACHER_EMAIL
if is_lead_teacher:
    st.badge("대표교사 · 최종 점수 확정 가능", color="green")
st.caption(f"{identity.name} 교사 · 담당 학급 {len(settings.class_ids)}개")
if saved_receipt := st.session_state.pop("hq_rubric_saved", ""):
    st.session_state.pop(f"manual_status_{saved_receipt}", None)
    st.session_state.pop(f"manual_feedback_{saved_receipt}", None)
    st.success("항목별 루브릭 점수와 교사 평가를 저장했습니다.")

try:
    backend = get_backend(settings)
    data = backend.list_teacher_dashboard(identity)
except Exception as exc:
    st.error("Firebase 자료를 불러오지 못했습니다.")
    st.caption(f"오류 유형: {type(exc).__name__}")
    st.stop()

feedback_parameters = {} if read_only else signature(backend.save_teacher_feedback).parameters
rubric_save_available = "rubric_scores" in feedback_parameters or any(
    parameter.kind is Parameter.VAR_KEYWORD for parameter in feedback_parameters.values()
)
restart_message = "이 서버가 이전 평가 코드를 사용 중입니다. 입력한 점수와 피드백을 메모한 뒤 Streamlit 서버를 재시작해 주세요."
if not rubric_save_available and not read_only:
    st.warning(restart_message)


REVIEW_STATUSES = ("reviewing", "revision_requested", "evaluated")


def evaluation_status_selector(item, key):
    current = item.get("status")
    options = REVIEW_STATUSES if is_lead_teacher else REVIEW_STATUSES[:2]
    return st.selectbox(
        "평가 상태", options, key=key,
        format_func=lambda value: "최종 점수 반영" if value == "evaluated" else status_label(value),
        index=options.index(current) if current in options else 0,
    )


def evaluator_label(item):
    """Return a human-readable last evaluator without exposing an internal UID."""
    name = str(item.get("teacher_name") or "").strip()
    email = str(item.get("teacher_email") or "").strip()
    if name and email:
        return f"{name} ({email})"
    return name or email


def render_attachment(item, index, file_info, *, in_dialog=False):
    render_original_file(backend, identity, item, index, file_info, "rubric" if in_dialog else "teacher")


def feedback_examples(scores, feedback_key, disabled):
    ordered = sorted(enumerate(FEEDBACK_TEMPLATES), key=lambda entry: (
        scores[entry[1][0]] if scores.get(entry[1][0]) is not None else 100, entry[0],
    ))
    with st.expander("교사 피드백 예시 12개"):
        st.caption("낮게 채점한 항목의 예시를 먼저 표시합니다. 대괄호를 학생 답안에서 발견한 실제 근거로 바꿔 주세요.")
        for index, (_, label, message) in ordered:
            with st.chat_message("teacher", avatar=":material/forum:"):
                st.write(label)
                st.text(message)
                st.button("피드백에 추가", key=f"{feedback_key}_example_{index}", disabled=disabled,
                          on_click=append_feedback_example, args=(feedback_key, message))


def append_feedback_example(feedback_key, message):
    current = st.session_state.get(feedback_key, "").strip()
    st.session_state[feedback_key] = "\n\n".join(filter(None, (current, message)))[:5000]


def close_rubric_dialog():
    st.session_state.pop("hq_active_rubric", None)


@st.dialog("수업 내용별 루브릭 평가", width="large", on_dismiss=close_rubric_dialog)
def show_rubric_dialog(item):
    submission_id = item["submission_id"]
    rubric_id = rubric_for_submission(item)
    title, criteria = RUBRICS[rubric_id]
    unit_name = item.get("unit_name") or "단원 미입력"
    st.subheader(title)
    st.text(f"{unit_name} · 제출번호 {submission_id[:8]}")
    if evaluator := evaluator_label(item):
        st.caption(f"마지막 평가 교사: {evaluator}")
    mission_objectives = list(dict.fromkeys(
        (mission.get("level_label", ""), mission["learning_objective"])
        for scenario in UNIT_CATALOG.get(unit_name, {}).get("scenarios", [])
        for mission in scenario.get("missions", [])
        if mission.get("learning_objective")
    ))
    if mission_objectives:
        with st.expander("이 단원의 학습 목표", expanded=True):
            for level, objective in mission_objectives:
                st.markdown(f"- {level + ' · ' if level else ''}{objective}")
    if item.get("reflection") or item.get("files"):
        with st.expander("답안과 첨부파일 확인"):
            if item.get("reflection"):
                st.text(displayed_submission_answer(item))
            for index, file_info in enumerate(item.get("files", [])):
                render_attachment(item, index, file_info, in_dialog=True)

    details = item.get("rubric_details") or {}
    saved = details.get("scores", {}) if details.get("id") == rubric_id else {}
    levels = list(SCORE_LEVELS)
    st.caption("항목당 25점, 총 100점입니다. 제출물에서 확인한 근거에 맞는 수준을 각 항목에서 선택하세요.")
    scores = {}
    locked = invalid_saved_team_answer(item) or (item.get("status") == "evaluated" and not is_lead_teacher)
    if locked:
        st.info("모둠 답안의 재제출을 기다리고 있습니다." if invalid_saved_team_answer(item)
                else "대표교사가 최종 점수를 확정했습니다.")
    with st.container(key=f"rubric_form_{submission_id}"):
        for key, label, evidence in criteria:
            previous = saved.get(key)
            st.caption(f"{label} · 만점 기준: {evidence}")
            scores[key] = st.selectbox(
                label, levels, index=levels.index(previous) if previous in levels else None,
                placeholder="점수 수준 선택", format_func=lambda value: f"{value}점 · {SCORE_LEVELS[value]}",
                key=f"rubric_points_{submission_id}_{key}", disabled=locked,
            )
        feedback_key = f"rubric_feedback_{submission_id}"
        st.session_state.setdefault(feedback_key, redact_access_codes(item.get("teacher_feedback")))
        feedback_examples(scores, feedback_key, locked)
        feedback = st.text_area("교사 피드백", key=feedback_key, max_chars=5000, disabled=locked)
        status = evaluation_status_selector(item, f"rubric_status_{submission_id}")
        st.metric("평가 총점", f"{sum(value or 0 for value in scores.values())} / 100")
        submit = st.button(
            "항목별 점수와 평가 저장", type="primary", disabled=locked or not rubric_save_available,
            key=f"save_rubric_{submission_id}",
        )
    if not rubric_save_available:
        st.warning(restart_message)
    if submit:
        if any(value is None for value in scores.values()):
            st.warning("네 항목의 점수 수준을 모두 선택해 주세요.")
            return
        try:
            backend.save_teacher_feedback(identity, submission_id, sum(scores.values()), feedback, status,
                                          rubric_scores=scores)
        except Exception as exc:
            st.error(f"루브릭 평가를 저장하지 못했습니다. ({type(exc).__name__})")
        else:
            st.session_state["hq_rubric_saved"] = submission_id
            st.session_state.pop(feedback_key, None)
            close_rubric_dialog()
            st.rerun()


code_mode = settings.student_login_mode == "access_code"
alias_mode = code_mode or settings.classroom_cohort == PRODUCTION_GOOGLE_CLASSROOM
students = [item for item in data["users"] if item.get("role") == "student"
            and record_uses_access_code(item) == code_mode]
current_names = {item["uid"]: item["display_name"] for item in students
                 if item.get("uid") and item.get("display_name")}
submissions = [item for item in data["submissions"] if record_uses_access_code(item) == code_mode]
submissions = [
    {**item, "team_name": team_display_name(settings.class_ids, item["class_id"], item["team_name"])}
    if item.get("team_name") and item.get("class_id") in settings.class_ids else item
    for item in submissions
]
sessions = [item for item in data["sessions"] if record_uses_access_code(item) == code_mode]
if code_mode:
    submissions = [
        {**item, "student_name": current_names.get(item.get("student_uid"), item.get("student_name", "")),
         "team_members": ", ".join(
             current_names.get(uid, old_name)
             for uid, old_name in zip(item.get("team_member_uids", []), item.get("team_members", "").split(", "))
         ) or item.get("team_members", "")}
        for item in submissions
    ]
    sessions = [{**item, "student_name": current_names.get(item.get("student_uid"), item.get("student_name", ""))}
                for item in sessions]
teacher_menu = ["학급 현황", "제출·평가", "학급 관리"]
view = st.segmented_control("교사 메뉴", teacher_menu, default="학급 현황", key="teacher_view")
if view == "학급 현황" or view is None:
    from classroom_overview import render_classroom_overview

    render_classroom_overview(backend, identity, settings, students, sessions, submissions, read_only=read_only)
    st.stop()

if view == "학급 관리":
    if read_only:
        class_id = st.selectbox("학급", settings.class_ids, key="review_management_class")
        roster = backend.list_access_roster(identity) if code_mode else students
        st.subheader("학급 명단", anchor=False)
        names = {row.get("uid"): row.get("alias") or row.get("display_name") or "별명 미선택"
                 for row in roster if row.get("class_id") == class_id}
        if names:
            st.dataframe([{"학생": name} for name in sorted(names.values())], hide_index=True, width="stretch")
        teams = backend.list_class_teams(identity, class_id)
        labels = class_team_labels(settings.class_ids, class_id, teams)
        st.subheader("모둠 편성", anchor=False)
        if teams:
            st.dataframe([{"모둠": labels[key], "모둠원": ", ".join(names.get(uid, "별명 미선택")
                           for uid in team.get("member_uids", []))} for key, team in teams.items()],
                         hide_index=True, width="stretch")
        st.caption("조회 전용 세션에서는 명단이나 접속코드를 변경할 수 없습니다.")
        st.stop()
    if code_mode:
        with st.expander("저장한 접속코드 CSV를 엑셀로 변환"):
            st.caption("이미 받은 접속코드 CSV를 올려 엑셀 파일로 저장하세요. 학생 코드는 그대로 사용할 수 있습니다.")
            uploaded_codes = st.file_uploader("발급용 접속코드 CSV", type=["csv"])
            if uploaded_codes is not None:
                try:
                    saved_codes = read_access_codes_csv(uploaded_codes.getvalue())
                except (UnicodeError, csv.Error):
                    st.error("CSV 파일을 읽지 못했습니다. 앱에서 다운로드한 발급용 CSV를 선택해 주세요.")
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.download_button(
                        f"기존 접속코드 {len(saved_codes)}개 엑셀(.xlsx) 다운로드",
                        access_codes_workbook(saved_codes),
                        file_name="HEALTH_QUEST_개별접속코드.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        type="primary",
                        on_click="ignore",
                    )
        with st.expander("학생 접속코드 발급 및 꽃 별명 확인"):
            st.caption("학생에게는 접속코드만 전달하세요. 배부 표식은 교사가 명단과 접속코드를 대조할 때 사용합니다. 실명과 표식의 대응은 학교 내부 명부에만 기록하세요.")
            if st.session_state.pop("hq_aliases_normalized", False):
                st.success("다섯 반의 꽃 별명 정리를 마쳤습니다. 아래에서 배부 표식과 새 별명을 확인하세요.")
            st.caption("예전에 배정한 별명도 5개 반에서 겹치지 않게 정리할 수 있습니다. 학생 접속코드와 배부 표식은 그대로 사용할 수 있습니다.")
            if st.button("전체 학급 꽃 별명 중복 정리", key="normalize_student_aliases"):
                try:
                    backend.normalize_student_aliases(identity)
                except Exception:
                    st.error("꽃 별명을 정리하지 못했습니다. 다시 시도해 주세요.")
                else:
                    st.session_state["hq_aliases_normalized"] = True
                    st.rerun()
            with st.form("issue_student_codes"):
                class_id = st.selectbox("발급할 학급", settings.class_ids)
                count = st.number_input("발급 수", min_value=1, max_value=MAX_CODES_PER_CLASS, value=1,
                                        help=f"학급별 최대 {MAX_CODES_PER_CLASS}명까지 발급할 수 있습니다.")
                issue = st.form_submit_button("개별 접속코드 일괄 발급", type="primary")
            if issue:
                try:
                    st.session_state["issued_student_codes"] = backend.issue_student_access_codes(
                        identity, class_id, int(count)
                    )
                except ValueError as exc:
                    st.error(str(exc))
                except Exception:
                    st.error("접속코드를 발급하지 못했습니다. Firebase 연결을 확인하고 다시 시도해 주세요.")
            alias_class = st.selectbox("기존 접속코드 별명을 배정할 학급", settings.class_ids)
            if st.button("기존 코드의 미배정 꽃 별명 채우기", key="assign_pending_aliases"):
                try:
                    assigned_count = backend.assign_pending_aliases(identity, alias_class)
                    st.success(f"꽃 별명 {assigned_count}개를 배정했습니다. 아래 배부 표식으로 확인하세요.")
                except Exception:
                    st.error("기존 코드의 꽃 별명을 배정하지 못했습니다.")

            try:
                roster = sorted(backend.list_access_roster(identity),
                                key=lambda item: (item["class_id"], distribution_mark(item["uid"])))
            except Exception:
                roster = []
                st.error("배부 표식과 별명 목록을 불러오지 못했습니다.")
            if roster:
                st.dataframe([
                    {"학급": row["class_id"], "배부 표식": distribution_mark(row["uid"]),
                     "꽃 별명": row.get("alias") or "선택 전",
                     "만료일": row["expires_at"].date().isoformat()}
                    for row in roster
                ], hide_index=True)
                roster_by_uid = {row["uid"]: row for row in roster}
                now = datetime.now(timezone.utc)
                active_uids = [
                    row["uid"] for row in roster
                    if row["class_id"] in settings.class_ids and row["expires_at"] > now
                ]
                if active_uids:
                    with st.form("replace_all_student_codes"):
                        st.subheader("전체 학생 접속코드 재발급")
                        st.caption(
                            f"기존 학생 {len(active_uids)}명의 새 접속코드를 엑셀 또는 CSV 파일로 받습니다. "
                            "배부 표식, 별명, 학습 기록과 제출물은 유지됩니다."
                        )
                        confirm_all = st.checkbox("대상 학생 모두의 기존 코드가 즉시 중단됨을 확인했습니다.")
                        replace_all = st.form_submit_button(f"{len(active_uids)}명 접속코드 재발급")
                    if replace_all and not confirm_all:
                        st.warning("전체 학생의 기존 코드 중단을 확인해 주세요.")
                    elif replace_all:
                        try:
                            st.session_state["issued_student_codes"] = backend.reissue_student_access_codes(
                                identity, active_uids,
                            )
                        except ValueError as exc:
                            st.error(str(exc))
                        except Exception:
                            st.error("전체 코드를 재발급하지 못했습니다. Firebase 연결을 확인해 주세요.")
                        else:
                            st.success("새 코드가 준비됐습니다. 아래에서 엑셀 또는 CSV 파일을 다운로드하세요.")
                with st.form("replace_student_code"):
                    selected_uid = st.selectbox(
                        "코드를 분실한 학생", list(roster_by_uid),
                        format_func=lambda uid: (
                            f"{roster_by_uid[uid]['class_id']} · {roster_by_uid[uid].get('alias') or '별명 선택 전'} · {distribution_mark(uid)}"
                        ),
                    )
                    confirmed = st.checkbox("기존 코드 사용이 즉시 중단됨을 확인했습니다.")
                    replace = st.form_submit_button("접속코드 재발급")
                if replace and not confirmed:
                    st.warning("기존 코드 중단을 확인해 주세요.")
                elif replace:
                    try:
                        st.session_state["issued_student_codes"] = [backend.reissue_student_access_code(identity, selected_uid)]
                    except ValueError as exc:
                        st.error(str(exc))
                    except Exception:
                        st.error("코드를 재발급하지 못했습니다.")
            if codes := st.session_state.get("issued_student_codes"):
                st.warning("접속코드 파일을 지금 저장하세요. ‘접속코드’ 열의 값만 각 학생에게 개별 전달하세요.")
                aliases = {distribution_mark(row["uid"]): row.get("alias") for row in roster}
                st.table([{**row, "꽃 별명": aliases.get(row["배부 표식"]) or "미배정"} for row in codes])
                st.download_button(
                    f"접속코드 {len(codes)}개 엑셀(.xlsx) 다운로드",
                    access_codes_workbook(codes),
                    file_name="HEALTH_QUEST_개별접속코드.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    type="primary",
                    on_click="ignore",
                )
                buffer = StringIO()
                writer = csv.DictWriter(buffer, fieldnames=ACCESS_CODE_COLUMNS)
                writer.writeheader()
                writer.writerows(codes)
                st.download_button(f"접속코드 {len(codes)}개 CSV 다운로드", buffer.getvalue().encode("utf-8-sig"),
                                   file_name="HEALTH_QUEST_개별접속코드.csv", mime="text/csv")
                if st.button("코드 표시 닫기"):
                    st.session_state.pop("issued_student_codes", None)
                    st.rerun()
    with st.expander("모둠 편성 관리"):
        st.caption("접속한 학생을 꽃 별명 순으로 정렬해 4명씩 편성합니다. 인원에 따라 5~6명으로 조정됩니다.")
        team_class = st.selectbox("모둠을 편성할 학급", settings.class_ids)
        if code_mode:
            logged_in = {row.get("uid") for row in students}
            class_students = {row["uid"]: row["alias"] for row in roster
                              if row["class_id"] == team_class and row.get("alias") and row["uid"] in logged_in
                              and row["expires_at"] > datetime.now(timezone.utc)}
        else:
            class_students = {row["uid"]: row["display_name"] if alias_mode else f"{row['student_number']} {row['display_name']}" for row in students
                              if row.get("class_id") == team_class and row.get("uid")
                              and row.get("student_number") and row.get("display_name")}
        try:
            teams = backend.list_class_teams(identity, team_class)
        except Exception:
            st.error("모둠 명단을 가져오지 못했습니다.")
        else:
            team_labels = class_team_labels(settings.class_ids, team_class, teams)
            if st.button("미편성 학생 자동으로 모둠 편성", type="primary", key="auto_arrange"):
                try:
                    created, remaining = backend.arrange_class_teams(identity, team_class)
                    st.toast(f"{created}개 모둠 편성 · 대기 {remaining}명", icon=":material/groups:")
                    st.rerun()
                except Exception:
                    st.error("자동 모둠 편성을 저장하지 못했습니다.")
            if teams:
                st.dataframe([
                    {"모둠 이름": team_labels[name], "모둠원": ", ".join(team["aliases"])}
                    for name, team in teams.items()
                ], hide_index=True)
            if len(class_students) < 4:
                st.info("이 학급에 접속한 학생이 4명 이상이면 모둠을 만들 수 있습니다.")
            else:
                used_labels = set(team_labels.values())
                names = list(teams) + [name for name in class_team_names(settings.class_ids, team_class)
                                       if name not in used_labels and name not in teams]
                team_name = st.selectbox("모둠 이름 선택", names, key=f"team_name_{team_class}",
                                         format_func=lambda name: team_labels.get(name, name))
                assigned = {uid for name, team in teams.items() if name != team_name for uid in team["member_uids"]}
                eligible = [uid for uid in class_students if uid not in assigned]
                current = teams.get(team_name, {}).get("member_uids", [])
                with st.form(f"save_team_{team_class}_{team_name}"):
                    selected = st.multiselect(
                        "모둠원 꽃 별명" if alias_mode else "모둠원 학번·이름", eligible,
                        default=[uid for uid in current if uid in eligible],
                        format_func=class_students.__getitem__, max_selections=6,
                    )
                    save_team = st.form_submit_button("모둠 편성 저장", type="primary")
                if save_team:
                    try:
                        backend.save_class_team(identity, team_class, team_name, selected)
                        st.toast(f"{team_name} 모둠을 저장했습니다.")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))
                    except Exception:
                        st.error("모둠 편성을 저장하지 못했습니다.")
    st.stop()

with st.container(horizontal=True):
    selected_class = st.selectbox("학급", ["전체", *settings.class_ids])
    selected_unit = st.selectbox("단원", ["전체", *UNIT_CATALOG])
    search_name = st.text_input("꽃 별명·학생 이름·모둠 검색").strip().casefold()

category = st.segmented_control(
    "자료 유형", ["모둠 최종 제출", "모둠 추가 자료", "개인 제출", "학생별 활동지", "모둠별 활동지"],
    default="모둠 최종 제출",
) or "모둠 최종 제출"
student_profiles = {student["uid"]: student for student in students if student.get("uid")}


def matches_filters(item, unit_field):
    profile = student_profiles.get(item.get("student_uid"), {})
    name_fields = ("student_name", "team_name", "team_members")
    names = [str(item.get(field) or "") for field in name_fields]
    if not code_mode:
        names.extend(str(profile.get(field) or "") for field in ("roster_name", "student_number"))
    return (
        (selected_class == "전체" or item.get("class_id") == selected_class)
        and (selected_unit == "전체" or item.get(unit_field) == selected_unit)
        and search_name in " ".join(names).casefold()
    )


def record_label(item, unit_field):
    return " · ".join(str(value) for value in (
        item.get("class_id"), item.get("team_name") or item.get("student_name"), item.get(unit_field),
    ) if value)


def submission_kind(item):
    if item.get("activity") == "final_simulation":
        return "모둠 최종 제출"
    return "모둠 추가 자료" if item.get("submission_type") == "팀" else "개인 제출"


if category == "학생별 활동지":
    recent = sorted((row for row in sessions if matches_filters(row, "hq_selected_unit")),
                    key=lambda row: str(row.get("updated_at", "")), reverse=True)
    if not recent:
        st.info("조건에 맞는 학생 활동지가 없습니다. 학생이 학습을 저장하면 활동지가 표시됩니다.")
        st.stop()
    index = st.selectbox("학생과 단원", range(len(recent)), index=None,
                         format_func=lambda idx: record_label(recent[idx], "hq_selected_unit"))
    if index is not None:
        record = recent[index]
        uid = record.get("student_uid")
        related = [item for item in submissions if uid and (
            item.get("student_uid") == uid or uid in item.get("team_member_uids", [])
        )]
        profile = student_profiles.get(uid, {})
        render_learning_record(record, related, key="teacher_growth", teacher=True, already_open=True,
                               private_labels=(profile.get("roster_name"), profile.get("student_number")))
    st.stop()

if category == "모둠별 활동지":
    group_class = selected_class if selected_class != "전체" else st.selectbox("활동지 학급", settings.class_ids)
    class_submissions = [row for row in submissions if row.get("class_id") == group_class and row.get("team_name")]
    try:
        roster_teams = backend.list_class_teams(identity, group_class)
        named_teams = class_team_labels(settings.class_ids, group_class, roster_teams)
    except Exception:
        roster_teams, named_teams = {}, {}
        st.warning("현재 모둠 편성을 불러오지 못했습니다. 저장된 모둠 제출 기록을 확인할 수 있습니다.")
    team_search_names = {name: " ".join(roster_teams[key].get("aliases") or []) for key, name in named_teams.items()}
    for row in class_submissions:
        name = row["team_name"]
        team_search_names[name] = f"{team_search_names.get(name, '')} {row.get('team_members') or ''}"
    teams = sorted(name for name, aliases in team_search_names.items() if search_name in f"{name} {aliases}".casefold())
    if not teams:
        st.info("조건에 맞는 모둠이 없습니다.")
        st.stop()
    group_name = st.selectbox("활동지 모둠", teams, index=None)
    if not group_name:
        st.stop()
    unit_options = [*UNIT_CATALOG, *sorted({row["unit_name"] for row in class_submissions
                    if row.get("unit_name") and row["unit_name"] not in UNIT_CATALOG})]
    group_unit = selected_unit if selected_unit != "전체" else st.selectbox("활동지 단원", unit_options)
    team_key = next((key for key, label in named_teams.items() if label == group_name), None)
    team = roster_teams.get(team_key, {})
    team_plan = {}
    if team_key is not None:
        try:
            team_plan = backend.get_teacher_team_simulation_plan(identity, group_class, group_unit, team_key)
        except Exception:
            st.warning("모둠 실습 초안을 불러오지 못했습니다.")
    group_records = [row for row in class_submissions if row["team_name"] == group_name and row.get("unit_name") == group_unit]
    final = next((row for row in group_records if row.get("activity") == "final_simulation"), {})
    group_uids = team.get("member_uids") or final.get("team_member_uids") or []
    aliases = dict(zip(group_uids, team.get("aliases") or (final.get("team_members") or "").split(", ")))
    fields = [
        ("모둠", group_name), ("학급과 단원", f"{group_class} · {group_unit}"),
        ("모둠원", ", ".join(aliases.values())), ("모둠대표", aliases.get(team_plan.get("representative_uid")) or final.get("student_name")),
    ]
    scenario = team_plan.get("scenario") or {}
    fields.extend([
        ("모의상황실습", scenario.get("title") or final.get("simulation_title") or "미선택"),
        ("실습 상황", scenario.get("hospital_situation") or "기록 없음"),
        ("공동 초안", team_plan.get("shared_answer") or "미작성"),
        ("모둠 최종답안", displayed_submission_answer(final) if final else team_plan.get("final_answer") or "미제출"),
    ])
    if not final:
        fields.append(("제출 상태", "미제출"))
    for key, label in (("contributions", "공유 의견"), ("final_suggestions", "보완 의견")):
        for uid, answer in (team_plan.get(key) or {}).items():
            if uid in aliases:
                fields.append((f"{aliases[uid]} · {label}", answer))
    unit_progress = {row["student_uid"]: row for row in sessions if row.get("student_uid") in group_uids
                     and row.get("class_id") == group_class and row.get("hq_selected_unit") == group_unit}
    for uid, alias in aliases.items():
        record = unit_progress.get(uid, {})
        passed = sum(bool(result.get("is_correct")) for result in (record.get("hq_submissions") or {}).values())
        practice = "작성 완료" if record.get("ragpbl_review") else "작성 중" if record.get("ragpbl_discovery") else "기록 없음"
        fields.append(("성장 활동", f"{alias} · 단계별 실습 {passed}/3 통과 · 모의상황실습 {practice}"))
    for row in group_records:
        assessment = submission_status(row, status_label(row.get("status") or "submitted"))
        score = row.get("rubric_score")
        if score is not None and not invalid_saved_team_answer(row):
            assessment += f" · {score}/100점"
        fields.append((f"{submission_kind(row)} · 교사 평가", f"{assessment}\n{row.get('teacher_feedback') or '피드백 없음'}"))
    st.subheader(f"{group_class} · {group_name} 활동지", anchor=False)
    render_worksheet_actions([(label, redact_access_codes(value)) for label, value in fields],
                             key="teacher_team_worksheet", team=True)
    st.stop()

selected_status = st.selectbox("평가 상태", ["전체", "submitted", *REVIEW_STATUSES], format_func=status_label)
available_teams = sorted({row["team_name"] for row in submissions if row.get("team_name")
                          and matches_filters(row, "unit_name") and submission_kind(row) == category})
selected_team = st.selectbox("모둠", ["전체", *available_teams]) if available_teams else "전체"
filtered = [
    row for row in submissions if matches_filters(row, "unit_name") and submission_kind(row) == category
    and (selected_team == "전체" or row.get("team_name") == selected_team)
    and (selected_status == "전체" or selected_status == (
        "revision_requested" if invalid_saved_team_answer(row) else row.get("status")
    ))
]
st.subheader(f"{category} · {len(filtered)}건", anchor=False)
ordered = sorted(filtered, key=lambda row: str(row.get("submitted_at", "")), reverse=True)
labels = {
    row["submission_id"]: f"{record_label(row, 'unit_name')} · {row['submission_id'][:8]}" for row in ordered
}
selected = None
if ordered:
    st.dataframe([
        {"학급": row.get("class_id"), "학생·모둠": row.get("team_name") or row.get("student_name"),
         "단원": row.get("unit_name"), "평가 상태": submission_status(row, status_label(row.get("status") or "submitted")),
         "총점": row.get("rubric_score") if not invalid_saved_team_answer(row) else None,
         "첨부": len(row.get("files") or [])} for row in ordered
    ], hide_index=True, width="stretch", alt="선택한 유형의 제출 목록")
    selected = st.selectbox("열어 볼 제출물", list(labels), index=None, key="teacher_selected_submission",
                            format_func=labels.__getitem__, placeholder="학생·모둠과 단원으로 제출물을 선택하세요")

for item in ordered:
    if item.get("submission_id") != selected:
        continue
    submission_id = str(item.get("submission_id", ""))
    invalid_answer = invalid_saved_team_answer(item)
    if item.get("activity") == "final_simulation":
        kind = "모둠 답안 미작성" if invalid_answer else "모둠 최종 제출"
        label = f"{item.get('team_name') or '모둠'} · {kind} · 제출자 {item.get('student_name', '')}"
    elif item.get("submission_type") == "팀":
        label = f"{item.get('team_name') or '모둠'} 팀 자료 · 제출자 {item.get('student_name', '')}"
    else:
        student_number = "" if code_mode else f"{item.get('student_number', '')} "
        label = f"개인 자료 · {student_number}{item.get('student_name', '')}"
    title = f"{item.get('class_id', '')} · {label} · {item.get('unit_name', '단원 미입력')}"
    with st.expander(title):
        if item.get("activity") == "individual_missions":
            st.badge("기초·중급·심화 개인 미션 기록", color="blue")
        if item.get("activity") == "final_simulation":
            st.badge("미작성 · 보완 필요" if invalid_answer else "모의상황실습 최종 제출",
                     color="orange" if invalid_answer else "green")
            if invalid_answer:
                st.warning("유효한 모둠 답안이 없습니다. 모둠대표가 답안과 음성을 다시 제출하면 평가할 수 있습니다.")
            st.text(item.get("simulation_title", ""))
            if st.toggle("모둠 답안과 평가 PDF 보기", key=f"team_pdf_{submission_id}"):
                score = None if invalid_answer else item.get("rubric_score")
                rubric_id = rubric_for_submission(item)
                details = {} if invalid_answer else (item.get("rubric_details") or {}).get("scores", {})
                pdf = assessment_pdf("모둠 최종 답안과 교사 평가", [
                    ("학급과 모둠", f"{item.get('class_id', '')} · {item.get('team_name', '')}"),
                    ("모둠원", item.get("team_members")),
                    ("대표 제출자", item.get("student_name")),
                    ("단원과 상황", f"{item.get('unit_name', '')} · {item.get('simulation_title', '')}"),
                    ("모둠 최종 답안", displayed_submission_answer(item)),
                    ("평가 상태", submission_status(item, status_label(item.get("status", "submitted")))),
                    ("평가 총점", f"{score}/100" if score is not None else "채점 전"),
                    ("항목별 점수", " · ".join(f"{name} {details[key]}/25" for key, name, _ in RUBRICS[rubric_id][1] if key in details)),
                    ("교사 피드백", item.get("teacher_feedback")),
                ])
                st.pdf(pdf, key=f"team_pdf_preview_{submission_id}", alt="모둠 답안과 교사 평가")
                st.download_button("모둠 답안 PDF 다운로드", pdf, f"모둠답안_{submission_id[:8]}.pdf",
                                   "application/pdf", key=f"download_team_pdf_{submission_id}", on_click="ignore")
        if item.get("team_members"):
            st.text(f"{item.get('team_name') or '모둠'} · {item['team_members']}")
        st.text(displayed_submission_answer(item) or "성찰 내용 없음")
        st.caption(
            f"제출 유형: {item.get('submission_type', '개인')} · "
            f"상태: {submission_status(item, status_label(item.get('status', 'submitted')))} · 제출번호 {submission_id[:8]}"
        )
        if evaluator := evaluator_label(item):
            st.caption(f"마지막 평가 교사: {evaluator}")
        for index, file_info in enumerate(item.get("files", [])):
            render_attachment(item, index, file_info)

        if invalid_answer:
            continue
        rubric_id = rubric_for_submission(item)
        details = item.get("rubric_details") or {}
        rubric_scores = details.get("scores") if details.get("id") == rubric_id else None
        if rubric_scores:
            st.caption(" · ".join(f"{label} {rubric_scores.get(key, 0)}/25" for key, label, _ in RUBRICS[rubric_id][1]))
        if read_only:
            if item.get("rubric_score") is not None:
                st.caption(f"평가 총점 {item['rubric_score']}/100점")
            if item.get("teacher_feedback"):
                st.text(redact_access_codes(item["teacher_feedback"]))
            continue
        st.button(
            "루브릭 기준 열기 · 항목별 채점", key=f"rubric_{submission_id}", type="primary",
            on_click=lambda selected=submission_id: st.session_state.update(hq_active_rubric=selected),
        )

        locked = item.get("status") == "evaluated" and not is_lead_teacher
        quick = st.toggle("총점과 피드백만 입력", key=f"quick_grade_{submission_id}")
        if not quick:
            continue
        with st.form(f"feedback_{submission_id}"):
            score = st.slider("평가 총점", 0, 100, int(item.get("rubric_score") or 0), disabled=bool(rubric_scores),
                              help="항목별 채점을 저장한 뒤에는 루브릭 팝업에서 점수를 수정합니다.")
            feedback = st.text_area(
                "교사 피드백",
                value=redact_access_codes(item.get("teacher_feedback")),
                max_chars=5000,
                key=f"manual_feedback_{submission_id}",
            )
            status = evaluation_status_selector(item, f"manual_status_{submission_id}")
            save = st.form_submit_button("평가 저장", type="primary", disabled=locked or not rubric_save_available)
        if save:
            try:
                backend.save_teacher_feedback(identity, submission_id, score, feedback, status, rubric_scores=rubric_scores)
                st.success("교사 평가를 저장했습니다.")
                st.rerun()
            except Exception as exc:
                st.error(f"평가 저장 실패: {type(exc).__name__}")

if not filtered:
    st.info("조건에 맞는 제출 자료가 없습니다.")

if not read_only and (active_rubric := st.session_state.get("hq_active_rubric")):
    selected_item = next((item for item in filtered if item.get("submission_id") == active_rubric), None)
    if selected_item:
        show_rubric_dialog(selected_item)
    else:
        close_rubric_dialog()
