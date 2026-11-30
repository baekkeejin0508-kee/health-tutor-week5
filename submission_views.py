"""Shared private attachment and assessment views."""

from time import monotonic

import streamlit as st

from answer_quality import invalid_saved_team_answer, redact_access_codes
from assessment_pdf import learning_record_pdf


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


def render_learning_record(snapshot, submissions, *, key, teacher=False, private_labels=(), already_open=False):
    if not already_open and not st.toggle("개인 통합 학습기록 PDF 보기", key=f"learning_record_{key}"):
        return
    updated = learning_record_pdf(snapshot, submissions, teacher=teacher, private_labels=private_labels)
    st.pdf(updated, key=f"learning_pdf_{key}", alt="개인 통합 학습기록")
    st.download_button("통합 학습기록 PDF 다운로드", data=updated, mime="application/pdf",
                       file_name="HEALTH_QUEST_개인_통합학습기록.pdf", key=f"save_learning_pdf_{key}",
                       on_click="ignore")


def submission_status(record, default):
    return "미작성 · 보완 필요" if invalid_saved_team_answer(record) else default
