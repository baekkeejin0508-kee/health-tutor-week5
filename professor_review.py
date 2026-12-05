"""Expiring, read-only access to the existing classroom dashboard."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
from time import monotonic

import streamlit as st


REVIEW_UID = "health-quest-professor-review"
REVIEW_EXPIRY = datetime.fromisoformat("2027-02-01T00:00:00+09:00")
# Require the private 192-bit invitation in addition to the requested numeric login.
REVIEW_INVITE_HASH = "16c70d3c399c5d8bb2ecfc01192251af18c2b236d164aa2f6c221f20982de957"
REVIEW_VERIFIER = "766eb120c3570901429addffbb0841a2b30ac4587843e822ae291dd72ad7427a"
SESSION_LIFETIME = timedelta(hours=4)


def review_session() -> bool:
    return bool(st.session_state.get("professor_review_until"))


def review_authorized() -> bool:
    until = st.session_state.get("professor_review_until")
    return (
        isinstance(until, datetime)
        and datetime.now(timezone.utc) < min(until, REVIEW_EXPIRY)
        and st.session_state.get("professor_review_verifier") == REVIEW_VERIFIER
    )


def exit_review() -> None:
    st.session_state.clear()
    st.query_params.pop("review", None)
    st.rerun()


def require_review_login(classroom_cohort: str) -> None:
    if review_authorized():
        return
    now = datetime.now(timezone.utc)
    invite = st.query_params.get("review", "")
    valid_invite = len(invite) <= 64 and compare_digest(sha256(invite.encode()).hexdigest(), REVIEW_INVITE_HASH)
    st.session_state.pop("hq_identity", None)
    with st.container(border=True, key="hq_professor_login", width=500, horizontal_alignment="left"):
        st.title("시연용 로그인", anchor=False)
        st.caption("HEALTH QUEST · 운영 학급 조회 전용")
        if now >= REVIEW_EXPIRY:
            st.info("시연용 계정의 이용 기간이 종료되었습니다.")
        elif not valid_invite:
            st.info("전달받은 시연용 전용 링크에서 열어 주세요.")
        else:
            with st.form("professor_review_login", clear_on_submit=True, border=False):
                account = st.text_input("아이디", max_chars=80)
                password = st.text_input("비밀번호", type="password", max_chars=128)
                submit = st.form_submit_button("로그인", type="primary", width="stretch")
            if submit:
                attempt = monotonic()
                if attempt - st.session_state.get("professor_review_last_attempt", -10) >= 2:
                    st.session_state["professor_review_last_attempt"] = attempt
                    candidate = sha256(f"{invite}\0{account.strip()}\0{password}".encode()).hexdigest()
                    if compare_digest(candidate, REVIEW_VERIFIER):
                        st.session_state.clear()
                        st.session_state["hq_classroom_cohort"] = classroom_cohort
                        st.session_state["professor_review_until"] = min(now + SESSION_LIFETIME, REVIEW_EXPIRY)
                        st.session_state["professor_review_verifier"] = REVIEW_VERIFIER
                        st.rerun()
                st.error("아이디와 비밀번호를 확인하고 잠시 뒤 다시 시도해 주세요.")
        if st.button("일반 로그인으로"):
            exit_review()
    st.stop()


class ReadOnlyClassroom:
    """Only the documented review queries may reach the live backend."""

    _READS = frozenset({
        "get_class_absences", "get_teacher_team_simulation_plan", "list_access_roster",
        "list_class_teams", "list_teacher_dashboard", "submission_file_url",
    })

    def __init__(self, backend):
        self._backend = backend

    def __getattr__(self, name):
        if name not in self._READS:
            raise PermissionError("평가용 계정에서는 운영 기록을 변경할 수 없습니다.")

        def read(identity, *args, **kwargs):
            if not review_authorized() or identity.uid != REVIEW_UID or identity.role != "teacher":
                raise PermissionError("평가용 조회 세션이 만료되었습니다.")
            return getattr(self._backend, name)(identity, *args, **kwargs)

        return read
