"""Shared team work and representative-only performance submission."""

import streamlit as st

from answer_quality import ACCESS_CODE, ORIGINAL_WORK_WARNING, copied_example, redact_access_codes, team_answer_issue
from firebase_integration import persist_learning_now
from rag_pbl_single_agent import guard_student_text


def answer_error(answer, plan, *, complete):
    if ACCESS_CODE.search(answer):
        return "답안에 접속코드를 입력하지 마세요."
    guard = guard_student_text(answer)
    if not guard.safe:
        return guard.message
    if complete:
        scenario = plan.get("scenario", {})
        examples = [scenario.get(key, "") for key in ("hospital_situation", "pbl_task", "evidence_summary")]
        if copied_example(answer, examples):
            return ORIGINAL_WORK_WARNING
        return team_answer_issue(answer)
    return None


def show_collaboration(plan, members):
    for uid, answer in (plan.get("contributions") or {}).items():
        if uid in members:
            st.caption(members[uid])
            st.text(redact_access_codes(answer))
    if answer := plan.get("shared_answer"):
        st.markdown("**공동 초안**")
        st.text(redact_access_codes(answer))
    else:
        st.caption("공유된 공동 초안이 아직 없습니다.")


def render_team_collaboration(backend, identity, unit, plan, members):
    revision = plan.get("revision", 0)
    is_representative = identity.uid == plan.get("representative_uid")
    st.subheader("모둠 의견과 공동 초안")

    @st.fragment(run_every="5s")
    def shared_work():
        try:
            live = backend.get_team_simulation_plan(identity, unit)
        except Exception:
            st.caption("공유 답안을 다시 불러오는 중입니다.")
            return
        if live.get("revision", 0) != revision:
            st.rerun()
        show_collaboration(live, members)
        if live.get("shared_answer"):
            st.page_link("student_submission.py", label="수행평가 제출에서 최종답안 작성", icon=":material/arrow_forward:")

    shared_work()
    with st.form(f"team_contribution_{revision}"):
        opinion = st.text_area("내 의견과 판단 근거", value=(plan.get("contributions") or {}).get(identity.uid, ""),
                               max_chars=5000)
        send_opinion = st.form_submit_button("내 의견 공유")
    if is_representative:
        draft_key = f"team_shared_answer:{unit}:{revision}"
        notice_key = f"{draft_key}:notice"

        def share_draft(explicit=False):
            answer = st.session_state[draft_key].strip()
            if issue := answer_error(answer, plan, complete=True):
                if explicit:
                    st.session_state[notice_key] = issue
                return
            if answer != plan.get("shared_answer"):
                try:
                    backend.save_team_collaboration(identity, unit, answer, revision=revision, shared=True)
                except (ValueError, PermissionError) as exc:
                    st.session_state[notice_key] = str(exc)
                except Exception:
                    st.session_state[notice_key] = "공동 초안을 저장하지 못했습니다."

        st.text_area("함께 정리한 공동 초안", value=plan.get("shared_answer", ""), max_chars=5000,
                     key=draft_key, on_change=share_draft)
        st.caption("작성한 초안은 입력란을 벗어나면 저장됩니다. 버튼으로도 공유할 수 있습니다.")
        st.button("공동 초안 공유", on_click=share_draft, kwargs={"explicit": True}, type="primary")
        if notice := st.session_state.pop(notice_key, ""):
            st.warning(notice)
    if send_opinion:
        if issue := answer_error(opinion, plan, complete=False):
            st.warning(issue)
        else:
            try:
                backend.save_team_collaboration(identity, unit, opinion, revision=revision)
            except (ValueError, PermissionError) as exc:
                st.warning(str(exc))
            except Exception:
                st.error("모둠 기록을 저장하지 못했습니다. 다시 시도해 주세요.")
            else:
                st.rerun()


def render_team_performance(backend, identity, unit, team):
    st.subheader("모둠 최종 수행평가")
    if not unit or not team:
        st.caption("교과목·단원을 선택하고 모의상황실습에서 모둠 활동을 시작하세요.")
        return None
    plan = backend.get_team_simulation_plan(identity, unit)
    receipt = backend.get_team_final_receipt(identity, unit[:200], team.get("team_key", team["name"]))
    if receipt:
        st.success(f"모둠 최종답안과 녹음 제출 완료 · {receipt[:8]}")
        return receipt
    draft = backend.get_team_draft(identity, unit)
    members = dict(zip(team["member_uids"], team["aliases"]))
    representative = draft["representative_uid"] if draft else plan.get("representative_uid")
    if not draft and not plan.get("shared_answer"):
        st.caption("모의상황실습에서 모둠 의견을 정리하고 공동 초안을 공유하면 이곳에 표시됩니다.")
        st.page_link("app_rag_pbl.py", label="모의상황실습 열기")
        return None
    st.caption(f"모둠대표 · {members.get(representative, '확인 필요')}")
    with st.expander("모둠원 의견과 공동 초안", expanded=identity.uid != representative):
        show_collaboration(plan, members)
    revision = plan.get("revision", 0)
    if not draft:
        @st.fragment(run_every="5s")
        def show_final_work():
            try:
                live = backend.get_team_simulation_plan(identity, unit)
            except Exception:
                st.caption("최종답안 기록을 다시 불러오는 중입니다.")
                return
            if live.get("revision", 0) != revision:
                st.rerun()
            for uid, suggestion in (live.get("final_suggestions") or {}).items():
                if uid in members:
                    st.caption(f"{members[uid]} · 최종답안 보완 의견")
                    st.text(redact_access_codes(suggestion))
            if identity.uid != representative and live.get("final_answer"):
                st.markdown("**대표가 확정한 최종답안**")
                st.text(redact_access_codes(live["final_answer"]))

        show_final_work()
    if draft:
        st.markdown("**확정한 모둠 최종답안**")
        st.text(redact_access_codes(draft["answer"]))
    if identity.uid != representative:
        if not draft:
            with st.form(f"final_suggestion:{unit}:{revision}"):
                message = st.text_area("최종답안에 반영할 보완 의견", max_chars=5000,
                                       value=(plan.get("final_suggestions") or {}).get(identity.uid, ""))
                send = st.form_submit_button("모둠에 보완 의견 공유")
            if send:
                if issue := answer_error(message, plan, complete=False):
                    st.warning(issue)
                else:
                    try:
                        backend.save_team_collaboration(identity, unit, message, revision=revision, final=True)
                    except (ValueError, PermissionError) as exc:
                        st.warning(str(exc))
                    except Exception:
                        st.error("보완 의견을 저장하지 못했습니다.")
                    else:
                        st.rerun()
        st.caption("모둠대표가 보완 의견을 확인하고 최종답안과 녹음을 제출합니다.")
        st.button("제출 상태 확인", key="refresh_team_performance")
        return None

    if not draft:
        prefix = f"team_performance:{unit}:{revision}"
        confirmed_answer = plan.get("final_answer", "")
        with st.form(f"{prefix}:answer"):
            answer = st.text_area("모둠 최종답안", value=confirmed_answer or plan["shared_answer"],
                                  max_chars=5000)
            confirm = st.form_submit_button("최종답안 확정하고 녹음 열기", type="primary")
        if confirm:
            if issue := answer_error(answer, plan, complete=True):
                st.warning(issue)
            else:
                try:
                    backend.save_team_collaboration(identity, unit, answer, revision=revision, shared=True, final=True)
                except (ValueError, PermissionError) as exc:
                    st.warning(str(exc))
                except Exception:
                    st.error("최종답안을 저장하지 못했습니다.")
                else:
                    st.rerun()
        if not (answer := confirmed_answer):
            return None
        with st.container(border=True):
            st.markdown("**녹음할 때 볼 최종답안**")
            st.text(redact_access_codes(answer))
            audio = st.audio_input("모둠대표 음성 녹음", key=f"{prefix}:mic")
            upload = st.file_uploader("또는 녹음 파일 첨부", type=["wav", "mp3"], key=f"{prefix}:upload")
            audio = audio if audio is not None else upload
            video = st.file_uploader("선택 · 모둠 영상", type=["mp4", "webm"], key=f"{prefix}:video")
            privacy = st.checkbox("녹음과 영상에 실명, 학번, 접속코드가 없습니다.", key=f"{prefix}:privacy")
            if not st.button("최종답안과 녹음을 교사에게 제출", type="primary", disabled=audio is None or not privacy):
                return None
        try:
            backend.save_team_draft(identity, unit, answer, (audio.name, audio.type or "", audio.getvalue()),
                                    representative, revision=revision,
                                    video=(video.name, video.type or "", video.getvalue()) if video else None)
        except (ValueError, PermissionError) as exc:
            st.error(str(exc))
            return None
        except Exception:
            st.error("답안과 녹음을 저장하지 못했습니다. 다시 시도해 주세요.")
            return None
    elif not st.button("저장된 답안과 녹음을 교사에게 제출", type="primary"):
        return None
    try:
        receipt = backend.submit_team_draft(identity, unit)
    except Exception:
        st.error("교사 제출함에 전송하지 못했습니다. 화면을 새로고침하면 저장된 녹음으로 다시 제출할 수 있습니다.")
        return None
    st.session_state.update(hq_final_submission_id=receipt, hq_receipt_focus=receipt, hq_receipt_success=receipt)
    persist_learning_now()
    st.rerun()
