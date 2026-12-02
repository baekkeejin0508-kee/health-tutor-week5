"""Shared private attachment and assessment views."""

from time import monotonic

import streamlit as st
from streamlit.errors import StreamlitAPIException

from answer_quality import invalid_saved_team_answer, redact_access_codes
from assessment_pdf import assessment_pdf, learning_record_fields
from learning_record_excel import REPORT_TITLE, learning_record_xlsx
from printable_learning_record import printable_learning_record


def inject_attachment_styles():
    st.html("""
    <style>
    [class*="st-key-media_pdf_"] button {background:#174B88;color:white;border-color:#174B88}
    [class*="st-key-media_audio_"] button {background:#126556;color:white;border-color:#126556}
    [class*="st-key-media_video_"] button {background:#624093;color:white;border-color:#624093}
    [class*="st-key-media_other_"] button {background:#495A6D;color:white;border-color:#495A6D}
    </style>
    """)


def render_original_file(backend, identity, item, index, file_info, location):
    submission_id = item.get("submission_id", "")
    if not submission_id or not file_info.get("storage_path"):
        st.text(redact_access_codes(file_info.get("name", "첨부파일")))
        return
    content_type = str(file_info.get("content_type", ""))
    kind = "other"
    label = "첨부파일 열기"
    if content_type == "application/pdf":
        kind, label = "pdf", "원본 PDF 열기"
    elif content_type.startswith("audio/"):
        kind, label = "audio", "음성 녹음 듣기"
    elif content_type.startswith("video/"):
        kind, label = "video", "동영상 재생"
    key = f"{location}_{submission_id}_{index}"
    preview_key = f"hq_original_{key}"
    size = file_info.get("size")
    filename = redact_access_codes(file_info.get("name", "첨부파일"))
    st.caption(f"{filename}{f' · {size / 1024 ** 2:.1f} MB' if type(size) is int else ''}")
    with st.container(key=f"media_{kind}_{key}"):
        if st.button(label, key=f"open_original_{key}", width="stretch"):
            try:
                url = backend.submission_file_url(identity, submission_id, index)
                st.session_state[preview_key] = (url, monotonic() + 590)
            except Exception:
                st.error("첨부파일을 열지 못했습니다. 잠시 뒤 다시 시도해 주세요.")
    if preview := st.session_state.get(preview_key):
        url, expires = preview
        if monotonic() >= expires:
            st.session_state.pop(preview_key, None)
            st.caption("열람 시간이 지났습니다. 다시 열어 주세요.")
            return
        if kind == "audio":
            st.audio(url)
        elif kind == "video":
            st.video(url)
        elif content_type.startswith("image/"):
            st.image(url)
        st.link_button("원본을 새 탭에서 열기", url, icon=":material/open_in_new:")


def render_learning_record(snapshot, submissions, *, key, teacher=False, private_labels=(), already_open=False,
                           show_feedback=False):
    if not already_open and not st.toggle("개인 통합 학습기록 보기", key=f"learning_record_{key}"):
        return
    fields = learning_record_fields(snapshot, submissions, teacher=teacher, private_labels=private_labels)
    render_worksheet_actions(fields, key=key, show_feedback=show_feedback)


@st.dialog("디지털 학습 결과지 · 인쇄", width="large")
def show_printable_worksheet(fields, team):
    st.iframe(printable_learning_record(fields, team=team), height=570, alt="인쇄할 수 있는 디지털 학습 결과지")


@st.dialog("PDF 파일 미리보기", width="large")
def show_worksheet_pdf(pdf, title, key, fields, team):
    if pdf:
        try:
            st.pdf(pdf, height=570, key=f"learning_pdf_{key}", alt=title)
            return
        except (ImportError, StreamlitAPIException):
            pass
    st.iframe(printable_learning_record(fields, team=team, show_print=False), height=570, alt=title)


def render_worksheet_actions(fields, *, key, team=False, show_feedback=False):
    label = "모둠" if team else "개인"
    title = "모둠 통합 학습기록" if team else REPORT_TITLE
    growth_fields = {"학생 성장기록", "획득 배지", "성장 활동", "모의상황실습 피드백 횟수"}
    if not team:
        with st.expander("최신 학습기록", expanded=show_feedback):
            for field, value in fields:
                if field in growth_fields or field in {"꽃별명", "학급과 단원", "AI 튜터 평가"}:
                    continue
                if "교사 평가" not in field and not field.endswith("AI 피드백"):
                    st.caption(field)
                    st.text(value)
        with st.expander("AI 보건튜터 피드백", expanded=show_feedback):
            tutor_feedback = [(field, value) for field, value in fields
                              if (field.endswith("AI 피드백") or field == "AI 튜터 평가") and value not in {"기록 없음", ""}]
            if not tutor_feedback:
                st.caption("이 단원에 저장된 AI 보건튜터 피드백이 아직 없습니다.")
            for field, value in tutor_feedback:
                st.caption(field)
                st.text(value)
    with st.expander("담당교사 피드백", expanded=show_feedback):
        teacher_feedback = [(field, value) for field, value in fields if "교사 평가" in field]
        if not teacher_feedback:
            st.caption("이 단원에 저장된 교사 피드백이 아직 없습니다.")
        for field, value in teacher_feedback:
            st.caption(field)
            st.text(value)
    with st.expander("모둠원 학습 현황" if team else "학생 성장기록"):
        for field, value in fields:
            if field in growth_fields:
                st.text(f"{field} · {value}")
    excel_col, pdf_col = st.columns(2)
    excel_col.download_button(f"{label} 활동지 Excel 받기", learning_record_xlsx(fields, title),
                              file_name=f"HEALTH_QUEST_{label}_통합학습기록.xlsx",
                              mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                              key=f"save_learning_xlsx_{key}", on_click="ignore", width="stretch")
    try:
        pdf = assessment_pdf(title, fields)
    except ImportError:
        pdf = None
        pdf_col.warning("현재 PDF를 만들 수 없습니다. Excel 활동지는 받을 수 있습니다.")
    else:
        pdf_col.download_button(f"{label} 활동지 PDF 받기", pdf,
                                file_name=f"HEALTH_QUEST_{label}_통합학습기록.pdf", mime="application/pdf",
                                key=f"save_learning_pdf_{key}", on_click="ignore", width="stretch")
    preview_col, print_col = st.columns(2)
    preview_requested = preview_col.button("PDF 파일 미리보기", key=f"preview_learning_pdf_{key}",
                                          icon=":material/visibility:", width="stretch")
    print_requested = print_col.button("인쇄 / PDF 저장", key=f"print_learning_record_{key}", icon=":material/print:",
                                       type="primary", width="stretch")
    if preview_requested:
        show_worksheet_pdf(pdf, title, key, fields, team)
    elif print_requested:
        show_printable_worksheet(fields, team)


def submission_status(record, default):
    return "미작성 · 보완 필요" if invalid_saved_team_answer(record) else default
