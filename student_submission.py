"""Student file, image, audio, and video submission portal."""

import streamlit as st
from school_brand import SCHOOL_LOGO
from answer_quality import (
    ACCESS_CODE, ORIGINAL_WORK_WARNING, copied_example, displayed_submission_answer,
    invalid_saved_team_answer, redact_access_codes, team_answer_issue,
)

from evaluation_rubrics import status_label
from learning_record_view import render_learning_record
from quest_data import UNIT_CATALOG

from firebase_integration import (
    current_identity,
    get_backend,
    load_firebase_settings,
    validate_upload,
)
from submission_sample import alias_worksheet, sample_workbook
from student_access import team_display_name
from submission_views import inject_attachment_styles, render_original_file, submission_status


st.set_page_config(page_title="HEALTH QUEST — 수행평가 제출", page_icon=str(SCHOOL_LOGO), layout="wide")
settings = load_firebase_settings()
identity = current_identity()

if not settings.enabled or identity is None:
    st.error("Firebase 로그인 후 사용할 수 있는 페이지입니다.")
    st.stop()
if identity.role != "student":
    st.error("학생 계정만 수행평가를 제출할 수 있습니다.")
    st.stop()
inject_attachment_styles()


def show_learning_record(unit=None, submissions=None):
    st.subheader("내 학습기록 · 엑셀 / PDF", anchor=False)
    st.caption("앱에 저장한 답안, 성찰, 교사 평가를 단원별 파일에 자동으로 채웁니다.")
    key = "focused" if unit else "student"
    if not st.toggle("내 학습기록 열기", key=f"open_learning_record_{key}"):
        return
    if not unit:
        units = list(UNIT_CATALOG)
        current_unit = st.session_state.get("hq_selected_unit")
        unit = st.selectbox("학습기록 단원", units, index=units.index(current_unit) if current_unit in units else 0,
                            key="learning_record_unit")
    try:
        backend = get_backend(settings)
        snapshot = backend.get_learning_snapshot(identity, unit)
        records = backend.list_student_submissions(identity) if submissions is None else submissions
        profile = (backend.get_user_profile(identity.uid) or {}) if identity.flower_alias_only else {}
        render_learning_record(
            {**snapshot, "student_name": identity.name, "class_id": identity.class_id, "hq_selected_unit": unit},
            records, key=key, private_labels=(profile.get("roster_name"), profile.get("student_number")),
        )
    except Exception:
        st.warning("통합 학습기록을 불러오지 못했습니다. 다시 시도해 주세요.")


def show_receipts(focused_id: str = "") -> None:
    try:
        backend = get_backend(settings)
        records = backend.list_student_submissions(identity)
    except Exception as exc:
        st.error(f"제출 기록을 불러오지 못했습니다. 다시 시도해 주세요. ({type(exc).__name__})")
        return
    if focused_id:
        all_records = records
        records = [item for item in records if item.get("submission_id") == focused_id]
        if not records:
            st.warning("이 계정에서 해당 제출을 확인할 수 없습니다.")
        elif records[0].get("unit_name") in UNIT_CATALOG:
            show_learning_record(records[0]["unit_name"], all_records)
    for item in sorted(records, key=lambda value: str(value.get("submitted_at", "")), reverse=True):
        with st.container(border=True):
            invalid_answer = invalid_saved_team_answer(item)
            label = submission_status(item, status_label(item.get("status", "submitted")))
            st.text(f"{item.get('unit_name') or '단원 미입력'} · {label}")
            if item.get("activity") == "final_simulation":
                st.badge("모둠 답안 미작성" if invalid_answer else "모둠 최종 수행평가",
                         color="orange" if invalid_answer else "green")
            if item.get("team_name"):
                name = item["team_name"]
                if item.get("class_id") in settings.class_ids:
                    name = team_display_name(settings.class_ids, item["class_id"], name)
                st.text(f"{name} · {item.get('team_members', '')}")
            if invalid_answer:
                st.warning("모둠원과 상의해 공동 답안을 직접 작성하고 대표가 다시 제출하세요.")
                if st.button("모둠 최종 답안 작성으로 이동", key=f"repair_{item['submission_id']}", type="primary"):
                    unit = item.get("unit_name")
                    if unit in UNIT_CATALOG:
                        st.session_state["hq_selected_unit"] = unit
                    clear_receipt_focus()
                    st.switch_page("app_rag_pbl.py")
            elif item.get("reflection") and (focused_id or item.get("team_member_uids")):
                with st.expander("모둠이 제출한 답안" if item.get("team_name") else "내가 제출한 답안",
                                 expanded=bool(focused_id)):
                    st.text(displayed_submission_answer(item))
            submission_id = str(item.get("submission_id", ""))
            st.caption(f"제출번호 {submission_id[:8]}")
            if not focused_id and submission_id:
                st.button("내 제출 확인", key=f"open_receipt_{submission_id}",
                          on_click=lambda receipt=submission_id: st.session_state.update(hq_receipt_focus=receipt))
            for index, attached in enumerate(item.get("files", [])):
                render_original_file(backend, identity, item, index, attached, "student")
            if not invalid_answer and item.get("status") == "evaluated" and item.get("rubric_score") is not None:
                st.caption(f"확정 점수 {item['rubric_score']}/100")
            st.caption(f"교사 피드백: {redact_access_codes(item.get('teacher_feedback')) or '아직 등록되지 않았습니다.'}")
    if not records and not focused_id:
        st.caption("아직 Firebase에 저장된 제출 기록이 없습니다.")


def clear_receipt_focus() -> None:
    st.session_state.pop("hq_receipt_focus", None)
    st.query_params.pop("receipt", None)


def show_team_assessment(backend, team, unit) -> None:
    st.subheader("모둠 최종 수행평가", anchor=False)
    st.caption(unit)
    try:
        receipt = backend.get_team_final_receipt(identity, unit[:200], team.get("team_key", team["name"]))
        if receipt:
            st.success("모둠 최종 답안과 녹음을 제출했습니다.")
            if st.button("모둠 제출과 교사 피드백 보기", type="primary"):
                st.session_state["hq_receipt_focus"] = receipt
                st.rerun()
            return
        draft = backend.get_team_draft(identity, unit)
        plan = backend.get_team_simulation_plan(identity, unit)
    except Exception:
        st.warning("모둠 답안이나 제출 내역을 불러오지 못했습니다.")
        st.button("모둠 수행평가 다시 불러오기")
        return

    scenario = plan.get("scenario") or {}
    representative = draft["representative_uid"] if draft else plan.get("representative_uid")
    answer = draft["answer"] if draft else plan.get("shared_answer", "")
    if not answer:
        st.info("모의상황실습에서 대표가 모둠 공동 초안을 작성하면 이곳에 표시됩니다.")
        if st.button("공동 초안 작성으로 이동"):
            st.switch_page("app_rag_pbl.py")
        return

    if title := (draft.get("title") if draft else scenario.get("title")):
        st.caption(title)
    st.markdown("**녹음하면서 읽을 모둠 답안**")
    with st.container(height=200, border=True):
        st.text(redact_access_codes(answer))

    if identity.uid != representative:
        st.info("모둠대표가 최종 녹음과 제출을 합니다. 제출 후 이곳에서 교사 피드백을 함께 확인할 수 있습니다.")
        st.button("대표 제출 여부 확인")
        return

    revision = plan.get("revision", 0)
    previous_flow_key = f"ragpbl_team_flow:{identity.uid}:{unit}:{revision}:{scenario.get('id')}"
    upload = None
    video = None
    if draft:
        st.success("저장한 녹음이 있습니다. 이 녹음으로 바로 제출할 수 있습니다.")
    else:
        if issue := team_answer_issue(answer):
            st.warning(issue)
            return
        if copied_example(answer, [scenario.get(key, "") for key in ("pbl_task", "evidence_summary", "hospital_situation")]):
            st.warning(ORIGINAL_WORK_WARNING)
            return
        st.caption("위 답안을 보며 녹음하세요. 기존 WAV·MP3 파일을 첨부해도 됩니다.")
        key = f"{unit}:{revision}:{scenario.get('id')}"
        recorded = st.audio_input("모둠 최종 음성 녹음", key=f"team_recording:{key}")
        attached = st.file_uploader("기존 모둠 녹음 첨부", type=["wav", "mp3"], key=f"team_audio:{key}")
        audio = recorded if recorded is not None else attached
        if audio is not None:
            upload = (audio.name, audio.type or "", audio.getvalue())
        else:
            previous = st.session_state.get(previous_flow_key, {})
            if previous.get("answer") == answer and previous.get("audio"):
                upload = previous["audio"]
                st.caption("이전에 녹음한 음성을 이어서 사용합니다.")
                st.audio(upload[2], format=upload[1] or "audio/wav")
        video = st.file_uploader("선택 · 모둠 영상 (MP4·WebM, 최대 10 MB)", type=["mp4", "webm"],
                                 key=f"team_video:{key}")

    private = st.checkbox("녹음과 영상에 실명, 학번, 연락처, 접속코드가 없는지 확인했습니다.",
                          key=f"team_submission_privacy:{unit}:{revision}")
    if st.button("모둠 답안과 녹음을 교사에게 제출", type="primary", width="stretch",
                 disabled=not private or (not draft and upload is None)):
        try:
            with st.spinner("모둠 답안과 녹음을 교사 제출함에 저장하고 있습니다."):
                if not draft:
                    video_upload = (video.name, video.type or "", video.getvalue()) if video else None
                    backend.save_team_draft(identity, unit, answer, upload, representative,
                                            revision=revision, video=video_upload)
                submission_id = backend.submit_team_draft(identity, unit)
            st.session_state.pop(previous_flow_key, None)
            st.session_state["hq_final_submission_id"] = submission_id
            st.session_state["hq_receipt_focus"] = submission_id
            st.session_state["hq_receipt_success"] = submission_id
            st.rerun()
        except (ValueError, PermissionError) as exc:
            st.error(str(exc))
        except Exception:
            st.error("제출을 마치지 못했습니다. 다시 눌러 이미 저장된 녹음이나 제출 기록을 확인할 수 있습니다.")


focused_receipt = st.session_state.get("hq_receipt_focus", "") or st.query_params.get("receipt", "")
if focused_receipt:
    st.title("제출 내용 확인", anchor=False)
    st.button("제출 화면과 전체 기록으로 돌아가기", on_click=clear_receipt_focus)
    if result := st.session_state.pop("hq_receipt_success", ""):
        st.success(f"교사 제출함에 저장했습니다. 제출번호 {result[:8]}")
    show_receipts(focused_receipt)
    st.stop()

st.title("수행평가 자료 제출", anchor=False)
st.caption(identity.name if identity.uses_flower_alias else f"{identity.class_id} · {identity.student_number} {identity.name}")
show_learning_record()
st.divider()
st.info("실제 환자의 얼굴·이름·연락처·진료정보가 포함된 파일은 제출하지 마세요.", icon=":material/privacy_tip:")
if not identity.uses_flower_alias:
    st.download_button(
        "제출 테스트용 Excel 받기", sample_workbook(),
        file_name="HEALTH_QUEST_제출테스트.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/download:", on_click="ignore",
    )
assigned_team = None
if identity.uses_flower_alias:
    st.caption("새 학습지는 아래 별명 양식으로 시작하세요.")
try:
    backend = get_backend(settings)
    assigned_team = backend.get_student_team(identity)
except Exception:
    st.warning("모둠 편성을 가져오지 못했습니다. 팀 자료를 제출하려면 다시 접속해 주세요.")
if assigned_team:
    st.info(f"내 모둠 · {assigned_team['name']} — {', '.join(assigned_team['aliases'])}")
    current_unit = st.session_state.get("hq_selected_unit")
    if current_unit in UNIT_CATALOG:
        show_team_assessment(backend, assigned_team, current_unit)
else:
    st.caption("교사가 모둠을 편성하면 여기에 모둠 이름과 모둠원이 표시됩니다. 개인 자료는 지금 제출할 수 있습니다.")
if identity.uses_flower_alias:
    st.download_button(
        "개인·모둠 별명 학습지 Excel 받기",
        alias_worksheet(identity.name, assigned_team["name"] if assigned_team else ""),
        file_name="HEALTH_QUEST_별명학습지.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/download:", on_click="ignore",
    )

available_types = ["개인", "팀"] if assigned_team else ["개인"]
st.divider()
st.subheader("개인·모둠 참고자료 첨부", anchor=False)
submission_type = st.radio(
    "참고자료 유형", available_types, horizontal=True, key="hq_attachment_submission_type",
)
if submission_type == "팀":
    st.caption("모둠 자료는 여기에 첨부할 수 있습니다. 최종 답안과 녹음은 위 ‘모둠 최종 수행평가’에서 제출하세요.")

with st.form("firebase_submission_form", clear_on_submit=False):
    unit_name = st.text_input(
        "단원 또는 모의상황 이름",
        value=str(st.session_state.get("hq_selected_unit", "")),
        max_chars=200,
    )
    reflection = st.text_area(
        "판단 근거와 성찰",
        placeholder="모의상황에서 어떤 단서를 근거로 판단했고 다음에는 무엇을 보완할지 작성하세요.",
        height=160,
        max_chars=5000,
    )
    files = st.file_uploader(
        "Excel·PDF·문서·텍스트 파일·이미지·음성·영상",
        type=["pdf", "docx", "xlsx", "txt", "png", "jpg", "jpeg", "mp3", "wav", "webm", "mp4"],
        accept_multiple_files=True,
        help="파일당 문서·이미지·음성 5MB, 텍스트 1MB, 영상 10MB. 한 번에 총 15MB까지 제출할 수 있습니다.",
    )
    recorded = st.audio_input("개인 참고 녹음", key="individual_reference_audio") if submission_type == "개인" else None
    privacy_checked = True
    if identity.uses_flower_alias:
        privacy_checked = st.checkbox("첨부파일과 녹음·영상에 실명, 학번, 연락처, 접속코드가 없는지 확인했습니다.")
    submitted = st.form_submit_button("참고자료 제출", type="secondary", width="stretch")

if submitted:
    upload_items: list[tuple[str, str, bytes]] = []
    errors: list[str] = []
    for uploaded in files or []:
        data = uploaded.getvalue()
        content_type = uploaded.type or ""
        if error := validate_upload(uploaded.name, content_type, len(data)):
            errors.append(error)
        else:
            upload_items.append((uploaded.name, content_type, data))
    if recorded is not None:
        data = recorded.getvalue()
        content_type = recorded.type or "audio/wav"
        if error := validate_upload("recording.wav", content_type, len(data)):
            errors.append(error)
        else:
            upload_items.append(("recording.wav", content_type, data))

    if not reflection.strip() and not upload_items:
        errors.append("성찰 내용을 작성하거나 제출 파일을 추가해 주세요.")
    if ACCESS_CODE.search(reflection) or ACCESS_CODE.search(unit_name):
        errors.append("성찰이나 단원 이름에 접속코드를 입력하지 마세요.")
    if upload_items and not privacy_checked:
        errors.append("첨부자료의 개인정보를 확인한 뒤 확인란을 선택해 주세요.")

    if errors:
        for error in errors:
            st.error(error)
    else:
        try:
            with st.spinner("Firebase Storage와 교사 제출함에 저장하는 중..."):
                submission_id = get_backend(settings).create_submission(
                    identity,
                    {
                        "unit_name": unit_name,
                        "submission_type": submission_type,
                        "reflection": reflection,
                    },
                    upload_items,
                )
            st.session_state["hq_receipt_focus"] = submission_id
            st.session_state["hq_receipt_success"] = submission_id
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
        except Exception as exc:
            st.error("제출 중 오류가 발생했습니다. 파일은 공개되지 않았습니다.")
            st.caption(f"오류 유형: {type(exc).__name__}")

st.divider()
st.subheader("나의 최근 제출 기록", anchor=False)
show_receipts()
