"""Run: streamlit run app_rag_pbl.py

HEALTH QUEST — RAG PBL 실습실
기존 app.py와 독립적으로 배포하는 질문 기반 단일 에이전트 학습 앱.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import streamlit as st
from school_brand import SCHOOL_LOGO
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from assessment_pdf import assessment_pdf
from answer_quality import ACCESS_CODE, ORIGINAL_WORK_WARNING, copied_example, redact_access_codes, team_answer_issue
from quest_data import UNIT_CATALOG
from firebase_integration import (
    SIMULATION_ANSWER_KEYS,
    current_identity,
    get_backend,
    persist_learning_now,
)
from quest_engine import get_current_scenario_data, simulation_ready
from rag_pbl_single_agent import (
    DiscoveryResult,
    PBLReview,
    ScenarioCandidate,
    generate_scenarios,
    guard_student_text,
    rag_status,
    review_pbl_answer,
)


st.set_page_config(
    page_title="HEALTH QUEST — RAG PBL 실습실",
    page_icon=str(SCHOOL_LOGO),
    layout="wide",
)

firebase_mode = bool(st.session_state.get("hq_firebase_mode"))
identity = current_identity() if firebase_mode else None
if firebase_mode and (identity is None or identity.role != "student"):
    st.error("학생 계정으로 로그인한 뒤 모의상황실습을 진행하세요.")
    st.stop()
if firebase_mode and not simulation_ready(get_current_scenario_data()):
    st.warning("기초 → 중급 → 심화 순서로 통과하면 모의상황실습이 열립니다.")
    if st.button("간호 미션룸으로 돌아가기"):
        st.switch_page("app.py")
    st.stop()

st.html(
    """
    <style>
    .st-key-ragpbl_hero {
        background: linear-gradient(135deg, #eaf2ff 0%, #dce9ff 58%, #f3f7ff 100%);
        border: 1px solid #bfd2f2;
        border-radius: 24px;
        box-shadow: 0 14px 34px rgba(60, 91, 143, 0.10);
        padding: 1.9rem 2rem 1.7rem;
    }

    .st-key-ragpbl_hero h1 {
        color: #19365f;
        font-size: clamp(2rem, 3vw, 3.15rem);
        letter-spacing: -0.035em;
        line-height: 1.18;
    }

    .st-key-ragpbl_hero p {
        color: #314b70;
    }

    .st-key-ragpbl_question_help details {
        background: linear-gradient(135deg, #fdebe6 0%, #f9ddd7 100%);
        border: 1px solid #efbfb4;
        border-radius: 16px;
        box-shadow: 0 8px 20px rgba(151, 82, 68, 0.08);
        overflow: hidden;
    }

    .st-key-ragpbl_question_help details > summary {
        color: #6f3d35;
        font-weight: 700;
        letter-spacing: -0.015em;
    }

    .st-key-ragpbl_discovery_form {
        background: rgba(255, 253, 249, 0.92);
        border-color: #d8e2ef;
        border-radius: 20px;
        box-shadow: 0 10px 28px rgba(40, 57, 83, 0.06);
    }

    @media (max-width: 700px) {
        .st-key-ragpbl_hero {
            border-radius: 18px;
            padding: 1.3rem 1.15rem 1.2rem;
        }
        .st-key-ragpbl_hero h1 { font-size: 1.65rem; }
        .st-key-ragpbl_steps button { min-height: 44px; }
        .st-key-ragpbl_scenarios [data-testid="stHorizontalBlock"] { flex-direction: column; }
        .st-key-ragpbl_scenarios [data-testid="stColumn"] { width: 100%; flex: auto; }
    }
    .st-key-ragpbl_steps button { color: #17466F; border-color: #729AC0; }
    .st-key-ragpbl_next button { background: #11685B; border-color: #11685B; color: white; }
    .st-key-ragpbl_voice button[kind="primary"] { background: #624093; border-color: #624093; color: white; }
    .st-key-ragpbl_send button { background: #20518A; border-color: #20518A; color: white; }
    </style>
    """
)


STATE_DEFAULTS = {
    "ragpbl_discovery": None,
    "ragpbl_selected_id": None,
    "ragpbl_review": None,
    "ragpbl_attempts": 0,
    "ragpbl_source_mode": "",
    "ragpbl_review_source_mode": "",
    "ragpbl_last_unit": "",
    "ragpbl_questions": [],
    "ragpbl_prior_knowledge": "",
    "ragpbl_last_error": "",
    "ragpbl_saved_answer": {},
}
for state_key, default in STATE_DEFAULTS.items():
    st.session_state.setdefault(state_key, default)


def unit_display_name(unit_name: str) -> str:
    if unit_name.startswith("[") and "] " in unit_name:
        return unit_name.split("] ", 1)[1]
    return unit_name


def show_final_receipt(receipt: str) -> None:
    st.success(f"모의상황실습 최종 제출이 등록돼 있습니다. 제출번호 {receipt[:8]}")
    if st.button("내 모둠 제출 확인 및 교사 평가 보기", type="primary"):
        st.session_state["hq_receipt_focus"] = receipt
        st.switch_page("student_submission.py")


def show_team_draft(backend, identity, unit_name, members, draft) -> None:
    representative = draft["representative_uid"]
    st.info(f"모둠대표 {members[representative]} 학생이 답안과 녹음을 교사에게 제출해 주세요.",
            title="5-4단계 · 대표 제출")
    with st.expander("확정된 모둠 답안 보기"):
        st.text(redact_access_codes(draft["answer"]))
    if identity.uid != representative:
        st.button("대표 제출 상태 새로고침", width="stretch")
        return
    with st.container(key="ragpbl_send"):
        send = st.button("모둠원 전체 명단과 함께 교사에게 제출", type="primary", width="stretch")
    if send:
        try:
            with st.spinner("모둠 답안과 녹음을 교사 제출함에 저장하고 있습니다."):
                st.session_state["hq_final_submission_id"] = backend.submit_team_draft(identity, unit_name)
            persist_learning_now()
            st.rerun()
        except Exception:
            st.error("모둠 제출을 완료하지 못했습니다. 다시 시도해 주세요.")


def reset_learning() -> None:
    for state_key, default in STATE_DEFAULTS.items():
        st.session_state[state_key] = default
    for state_key in SIMULATION_ANSWER_KEYS:
        st.session_state.pop(state_key, None)
    for key in list(st.session_state):
        if key.startswith("ragpbl_team_flow:") or key == "ragpbl_visible_stage":
            st.session_state.pop(key)


def fallback_discovery(unit_name: str, questions: list[str], prior_knowledge: str) -> DiscoveryResult:
    unit = UNIT_CATALOG[unit_name]
    combined = " ".join([*questions, prior_knowledge])
    reasoning_words = ("왜", "차이", "근거", "우선", "관찰", "평가", "보고", "때문")
    reasoning_count = sum(combined.count(word) for word in reasoning_words)
    if len(prior_knowledge) >= 150 and reasoning_count >= 4:
        level = "심화"
        level_reason = "여러 개념을 임상 단서·우선순위·평가와 연결해 질문하고 있습니다."
    elif len(prior_knowledge) >= 60 or reasoning_count >= 2:
        level = "발전"
        level_reason = "핵심 개념을 알고 있으며 실제 상황에 적용하려는 질문이 나타납니다."
    else:
        level = "기초"
        level_reason = "핵심 용어의 뜻과 기본 적용부터 확인하면 다음 판단이 더 쉬워집니다."

    source_scenarios = unit.get("scenarios", [])
    missions = source_scenarios[0].get("missions", []) if source_scenarios else []
    candidates: list[ScenarioCandidate] = []
    for index, mission in enumerate(missions[:3]):
        candidates.append(
            ScenarioCandidate(
                id=("A", "B", "C")[index],
                title=str(mission.get("title", f"모의실습 {index + 1}")).replace("[기초] ", "").replace("[중급] ", "").replace("[심화] ", ""),
                hospital_situation=mission.get("situation", unit.get("summary", "가상 병동 상황")),
                why_this_fits=f"학생 질문과 {mission.get('learning_objective', '단원 학습목표')}를 연결해 생각할 수 있습니다.",
                concepts_to_use=list(mission.get("required_keywords", []))[:5] or list(unit.get("key_terms", {}).keys())[:4],
                clinical_clues=list(mission.get("clinical_clues", []))[:4],
                pbl_task=mission.get("question", "환자 안전을 위한 우선순위 해결안을 근거와 함께 작성하세요."),
                evidence_summary=mission.get("reference_source", "현재 단원 자료 — 교사 검토 필요"),
            )
        )
    while len(candidates) < 3:
        index = len(candidates)
        candidates.append(
            ScenarioCandidate(
                id=("A", "B", "C")[index],
                title=f"{unit_display_name(unit_name)} 적용 상황 {index + 1}",
                hospital_situation=unit.get("summary", "가상의 병동에서 환자 안전 문제를 확인하는 상황입니다."),
                why_this_fits="현재 단원의 핵심 개념을 병원과 유사한 상황에 적용할 수 있습니다.",
                concepts_to_use=list(unit.get("key_terms", {}).keys())[:4],
                clinical_clues=["환자의 호소", "관찰 가능한 변화", "안전과 보고 원칙"],
                pbl_task="문제를 정의하고 가장 안전한 해결 순서와 평가 방법을 작성하세요.",
                evidence_summary="현재 단원 수업 자료 — 교사 검토 필요",
            )
        )
    return DiscoveryResult(
        knowledge_level=level,
        level_reason=level_reason,
        question_summary=" / ".join(questions),
        key_concepts=list(unit.get("key_terms", {}).keys())[:5],
        scenarios=candidates,
        safety_note="가상 상황에서 관찰·보고·비침습적 안전 간호 범위로 해결하세요.",
        teacher_review_needed=True,
    )


def fallback_review(answer_parts: list[str]) -> PBLReview:
    lengths = [len(part.strip()) for part in answer_parts]
    score = lambda length: 3 if length >= 100 else 2 if length >= 50 else 1 if length >= 20 else 0
    return PBLReview(
        knowledge_alignment="현재 답안은 단원 자료와 연결해 교사가 확인해야 하는 시연 모드 결과입니다.",
        strengths=["문제·판단·해결·평가를 나누어 PBL 답안을 작성했습니다."],
        evidence_gaps=["임상 단서와 해결 행동이 왜 연결되는지 수업 용어를 사용해 한 문장 더 설명해 보세요."],
        safety_feedback="실제 처치 지시가 아닌 가상 상황의 관찰·보고·비침습적 안전 간호 범위를 유지하세요.",
        coaching_questions=["가장 먼저 확인해야 할 단서는 무엇이며, 그 단서가 우선순위를 바꾸는 이유는 무엇인가요?"],
        revision_task="피드백을 반영해 근거와 평가 기준을 각각 한 문장 이상 보완하세요.",
        concept_score=score(lengths[3]),
        reasoning_score=score(lengths[1]),
        evidence_score=score(lengths[2]),
        reflection_score=score(lengths[4]),
        teacher_review_needed=True,
        teacher_review_reason="RAG 연결 없이 현재 단원 데이터로 생성한 시연 피드백이므로 교사 확인이 필요합니다.",
    )


def selected_scenario() -> ScenarioCandidate | None:
    discovery = st.session_state.get("ragpbl_discovery")
    selected_id = st.session_state.get("ragpbl_selected_id")
    if not discovery or not selected_id:
        return None
    return next((item for item in discovery.scenarios if item.id == selected_id), None)


@st.fragment(run_every="5s")
def show_shared_team_progress(backend, identity, unit_name, plan):
    refresh = st.button("대표가 선택한 상황 확인" if not plan.get("scenario") else "모둠 진행 상태 확인",
                        key="ragpbl_check_team_progress", width="stretch")
    try:
        current = backend.get_team_simulation_plan(identity, unit_name)
    except Exception:
        st.warning("모둠 진행 상태를 불러오지 못했습니다. 다시 확인해 주세요.")
        return
    if refresh or any(current.get(key) != plan.get(key) for key in ("representative_uid", "revision", "scenario")):
        st.rerun()
    if not current.get("scenario"):
        st.info("모둠대표가 실습 상황을 고르고 있습니다.")
    elif current.get("shared_answer"):
        with st.expander("대표가 공유한 공동 답안 초안", expanded=True):
            st.text(current["shared_answer"])
    else:
        st.caption("대표가 공동 답안을 작성하면 이곳에서 확인할 수 있습니다.")


def build_excel_report(
    learner_code: str,
    group_name: str,
    subject: str,
    unit_name: str,
    discovery: DiscoveryResult | None,
    scenario: ScenarioCandidate,
    review: PBLReview,
    *,
    alias_only: bool = False,
) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "RAG PBL 학습기록"
    rows = [
        ("개인 별명" if alias_only else "학습자 코드", learner_code or "미입력"),
        ("모둠 별명" if alias_only else "모둠", group_name or ("미편성" if alias_only else "미입력")),
        ("교과", subject),
        ("단원", unit_display_name(unit_name)),
        ("지식수준", f"{discovery.knowledge_level} — {discovery.level_reason}" if discovery else "개인 질문 분석 없음"),
        ("학생 질문", " / ".join(st.session_state.get("ragpbl_questions", []))),
        ("선택 상황", f"{scenario.id}. {scenario.title}"),
        ("가상 병원 상황", scenario.hospital_situation),
        ("PBL 과제", scenario.pbl_task),
        ("문제 정의와 핵심 단서", st.session_state.get("ragpbl_problem", "")),
        ("가설과 판단", st.session_state.get("ragpbl_hypothesis", "")),
        ("우선순위 해결안", st.session_state.get("ragpbl_action_plan", "")),
        ("수업 지식에 근거한 이유", st.session_state.get("ragpbl_evidence", "")),
        ("평가 방법과 성찰", st.session_state.get("ragpbl_evaluation", "")),
        ("AI 코칭 — 잘한 점", " / ".join(review.strengths)),
        ("AI 코칭 — 보완할 근거", " / ".join(review.evidence_gaps)),
        ("다음 수정 과제", review.revision_task),
        ("교사 검토", review.teacher_review_reason if review.teacher_review_needed else "현재 추가 검토 표시 없음"),
    ]
    sheet.append(["HEALTH QUEST — RAG PBL 실습 기록", ""])
    for label, value in rows:
        sheet.append([label, value])
        if sheet.cell(sheet.max_row, 2).data_type == "f":
            sheet.cell(sheet.max_row, 2).data_type = "s"
    sheet["A1"].font = Font(bold=True, size=15, color="17324D")
    sheet["A1"].fill = PatternFill("solid", fgColor="DCECE5")
    sheet["B1"].fill = PatternFill("solid", fgColor="DCECE5")
    for row in range(2, sheet.max_row + 1):
        sheet.cell(row, 1).font = Font(bold=True, color="17324D")
        sheet.cell(row, 1).fill = PatternFill("solid", fgColor="EEF5F1")
        sheet.cell(row, 2).alignment = Alignment(wrap_text=True, vertical="top")
    sheet.column_dimensions["A"].width = 28
    sheet.column_dimensions["B"].width = 100
    sheet.freeze_panes = "A2"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


status = rag_status()
subjects = sorted({unit.get("subject", "보건간호") for unit in UNIT_CATALOG.values()})

with st.sidebar:
    st.header("RAG PBL 실습실", icon=":material/clinical_notes:")
    st.caption("질문에서 시작하는 단일 AI 보건튜터")

    if firebase_mode:
        unit_name = st.session_state["hq_selected_unit"]
        subject = UNIT_CATALOG[unit_name].get("subject", "보건간호")
        st.write(unit_display_name(unit_name))
    else:
        subject = st.selectbox("교과목", subjects, key="ragpbl_subject")
        units = [name for name, value in UNIT_CATALOG.items() if value.get("subject") == subject]
        unit_name = st.selectbox("실습 단원", units, format_func=unit_display_name, key="ragpbl_unit")

    if st.session_state.ragpbl_last_unit and st.session_state.ragpbl_last_unit != unit_name:
        reset_learning()
    st.session_state.ragpbl_last_unit = unit_name

    if not status["configured"]:
        st.warning(
            "서버 RAG 설정이 없어 현재 단원 데이터 시연 모드로 실행됩니다.",
            icon=":material/warning:",
        )

    if st.button("새 학습 시작", icon=":material/restart_alt:", width="stretch"):
        reset_learning()
        st.session_state.ragpbl_last_unit = unit_name
        persist_learning_now()
        st.rerun()

    if firebase_mode:
        st.info("개인 답안과 AI 피드백을 확인한 뒤 모둠이 한 기기에서 함께 녹음해 제출하세요.")
    else:
        st.info("완료 후 Excel을 내려받아 선생님이 안내한 제출처에 올리세요.")
    st.caption("실제 환자 정보, 학생의 건강정보, 전화번호·이메일·주민등록번호는 입력하지 마세요.")


assigned_team = None
backend = None
representative = None
shared_scenario = None
members = {}
plan_revision = 0
if identity:
    try:
        backend = get_backend()
        assigned_team = backend.get_student_team(identity)
    except Exception:
        st.error("모둠 정보를 불러오지 못했습니다. 잠시 후 다시 확인해 주세요.")
        st.button("모둠 정보 다시 불러오기")
        st.stop()
    if assigned_team:
        notice = f"당신의 모둠 이름은 {assigned_team['name']}입니다."
        if st.session_state.get("ragpbl_team_notice") != notice:
            st.toast(notice, icon=":material/groups:")
            st.session_state["ragpbl_team_notice"] = notice
        st.info(notice)
        st.caption("모둠원 · " + " · ".join(assigned_team["aliases"]))

    report_key = f"ragpbl_missions_receipt:{unit_name}"
    if backend and not st.session_state.get(report_key):
        try:
            scenario_data = get_current_scenario_data()
            submissions = st.session_state["hq_submissions"]
            fields = [("학급과 꽃별명", f"{identity.class_id} · {identity.name}"), ("단원", unit_name)]
            for label, mission in zip(("기초", "중급", "심화"), scenario_data["missions"]):
                answer = submissions[mission["id"]]
                choice = mission["options"][answer["selected_idx"]]
                fields.append((label, f"{mission['title']}\n선택: {choice}\n나의 근거: {answer.get('rationale', '')}"))
            pdf = assessment_pdf("개인 미션 활동 기록", fields)
            st.session_state[report_key] = backend.create_submission(identity, {
                "activity": "individual_missions", "submission_type": "개인", "unit_name": unit_name,
            }, [("개인_미션_활동기록.pdf", "application/pdf", pdf)])
        except Exception:
            st.warning("개인 미션 PDF를 교사 제출함에 저장하지 못했습니다. 다시 시도할 수 있습니다.")
            st.button("개인 PDF 다시 제출", key="ragpbl_retry_individual")

    if not assigned_team:
        st.info("선생님이 모둠을 편성하면 대표를 정하고 실습을 시작할 수 있습니다.")
        st.button("모둠 편성 확인", width="stretch")
        st.stop()
    members = dict(zip(assigned_team["member_uids"], assigned_team["aliases"], strict=True))
    try:
        plan = backend.get_team_simulation_plan(identity, unit_name)
        receipt = backend.get_team_final_receipt(
            identity, unit_name[:200], assigned_team.get("team_key", assigned_team["name"]),
        )
        if not plan:
            previous_draft = None if receipt else backend.get_team_draft(identity, unit_name)
        if plan.get("scenario"):
            shared_scenario = ScenarioCandidate.model_validate(plan["scenario"])
    except Exception:
        st.error("모둠 실습 기록을 불러오지 못했습니다. 다시 시도해 주세요.")
        st.button("모둠 기록 다시 불러오기")
        st.stop()
    if receipt:
        show_final_receipt(receipt)
        st.stop()
    if not plan:
        if previous_draft:
            show_team_draft(backend, identity, unit_name, members, previous_draft)
            st.stop()
        if not 4 <= len(members) <= 6:
            st.warning("모둠원이 4~6명이 되도록 선생님에게 편성을 확인해 달라고 하세요.")
            st.stop()
        st.info("모둠원과 상의해 한 명을 정하세요. 대표가 실습 상황 3개 중 하나를 고르고, 나중에 모둠 답안도 제출합니다.",
                title="준비 단계 · 모둠대표 선정")
        nominee = st.selectbox("모둠대표자를 누구로 할까요?", list(members), index=None,
                               format_func=members.__getitem__, key="ragpbl_nominee")
        if st.button("모둠대표 확정", key="ragpbl_confirm_representative", type="primary",
                     disabled=nominee is None, width="stretch"):
            try:
                backend.confirm_team_representative(identity, unit_name, nominee)
            except ValueError as exc:
                st.warning(str(exc))
            except Exception:
                st.error("모둠대표를 확정하지 못했습니다. 다시 시도해 주세요.")
            else:
                st.rerun()
        st.button("다른 모둠원이 확정한 대표 확인", width="stretch")
        st.stop()
    representative = plan["representative_uid"]
    st.caption(f"모둠대표 · {members[representative]}")
    plan_revision = plan.get("revision", 0)
    with st.expander("모둠대표 수정"):
        st.caption("새 대표가 질문을 다시 작성하고 상황을 다시 고릅니다. 이전 모둠 답안 초안은 새 실습에 반영되지 않습니다.")
        replacement = st.selectbox("새 모둠대표", [uid for uid in members if uid != representative],
                                   index=None, format_func=members.__getitem__, key=f"ragpbl_replacement_{plan_revision}")
        if st.button("대표 변경하고 모둠 상황 다시 정하기", disabled=replacement is None, type="primary", width="stretch"):
            try:
                backend.change_team_representative(identity, unit_name, replacement, revision=plan_revision)
            except ValueError as exc:
                st.warning(str(exc))
            except Exception:
                st.error("모둠대표를 변경하지 못했습니다. 다시 시도해 주세요.")
            else:
                st.rerun()
    if st.session_state.get("ragpbl_plan_revision", 0) != plan_revision:
        st.session_state.pop("ragpbl_shared_scenario", None)
        if identity.uid == representative:
            reset_learning()
            st.session_state.ragpbl_last_unit = unit_name
        else:
            st.session_state.ragpbl_selected_id = None
            st.session_state.ragpbl_review = None
            st.session_state.ragpbl_saved_answer = {}
            st.session_state.pop("ragpbl_visible_stage", None)
            for key in SIMULATION_ANSWER_KEYS:
                st.session_state.pop(key, None)
        st.session_state["ragpbl_plan_revision"] = plan_revision
        persist_learning_now()
    if plan_revision and not shared_scenario:
        st.info("새 모둠대표가 질문을 작성하고 실습 상황을 다시 선택합니다.")
        st.button("변경된 모둠 실습 상황 확인", width="stretch")
    if shared_scenario:
        st.success(f"우리 모둠의 실습 상황 · {shared_scenario.title}")
    if identity.uid != representative:
        show_shared_team_progress(backend, identity, unit_name, plan)
        if not shared_scenario:
            st.stop()

discovery: DiscoveryResult | None = st.session_state.ragpbl_discovery
if shared_scenario and (
    st.session_state.get("ragpbl_shared_scenario") != shared_scenario.model_dump(mode="json")
    or st.session_state.ragpbl_selected_id != shared_scenario.id
):
    previous = st.session_state.get("ragpbl_shared_scenario")
    same_scenario = (
        previous == shared_scenario.model_dump(mode="json") if previous else selected_scenario() == shared_scenario
    ) and st.session_state.ragpbl_selected_id == shared_scenario.id
    st.session_state["ragpbl_shared_scenario"] = shared_scenario.model_dump(mode="json")
    st.session_state.ragpbl_selected_id = shared_scenario.id
    if not same_scenario:
        st.session_state.ragpbl_review = None
        st.session_state.ragpbl_saved_answer = {}
        st.session_state["ragpbl_visible_stage"] = 3
        for key in SIMULATION_ANSWER_KEYS:
            st.session_state.pop(key, None)
    persist_learning_now()

scenario = shared_scenario if identity else selected_scenario()
review: PBLReview | None = st.session_state.ragpbl_review if scenario else None
stage = 4 if review else 3 if scenario else 2 if discovery else 1
latest = 5 if identity and review else stage
visible = min(st.session_state.get("ragpbl_visible_stage", latest), latest) if identity else None
labels = ("질문과 배경지식", "실습 상황 선택", "개인 해결안", "AI 피드백", "모둠 최종 답안")
instructions = (
    "수업에서 궁금했던 질문 두 가지와 현재 알고 있는 내용을 적어 보세요.",
    "모둠대표가 상황 3개 중 하나를 선택하면 모든 모둠원이 같은 상황으로 진행합니다.",
    "선택한 상황의 문제, 안전 행동과 판단 근거를 자신의 말로 작성하세요.",
    "AI 피드백을 읽고 모둠에서 비교할 의견을 찾아보세요.",
    "4~6명이 함께 의견을 비교한 뒤 합의한 답안을 작성하고 음성으로 설명하세요.",
)

with st.container(key="ragpbl_hero"):
    st.title("HEALTH QUEST — RAG PBL 실습실")
    st.markdown("학생의 질문을 수업 근거와 연결해 나만의 임상 모의실습을 설계합니다.")
    st.caption("예상 소요시간 10~15분 · 질문 분석 → 상황 선택 → 서술형 PBL 해결 → 피드백과 재도전")
    st.progress((visible or stage) / (5 if identity else 4), text=f"현재 {visible or stage}/{5 if identity else 4}단계")

if identity:
    st.info(instructions[visible - 1], title=f"{visible}단계 · {labels[visible - 1]}")
    with st.container(horizontal=True, key="ragpbl_steps"):
        if visible > 1 and st.button("이전 단계 보기", key="ragpbl_previous"):
            st.session_state["ragpbl_visible_stage"] = visible - 1
            st.rerun()
        if visible < latest and st.button(f"다음 · {labels[visible]}", key="ragpbl_next_stage", type="primary"):
            st.session_state["ragpbl_visible_stage"] = visible + 1
            st.rerun()


if not discovery and (not identity or visible == 1):
    st.header("1. 내가 궁금한 질문과 현재 생각", icon=":material/edit_note:")
    st.caption("질문의 어려운 단어보다 개념을 어떻게 연결하는지가 중요합니다. 두 질문은 필수이고 세 번째는 선택입니다.")
    unit = UNIT_CATALOG[unit_name]
    samples = list(unit.get("sample_questions", []))[:3]
    with st.container(key="ragpbl_question_help"):
        with st.expander("질문을 만드는 데 도움이 필요하면 보기", icon=":material/lightbulb:"):
            for sample in samples:
                st.markdown(f"- {sample}")
            st.caption("예시는 참고만 하고, 궁금한 점을 자신의 말로 바꾸어 적으세요.")

    with st.form("ragpbl_discovery_form", border=True):
        question_1 = st.text_input(
            "질문 1",
            placeholder="예: 장갑을 벗은 뒤에도 손 위생이 필요한 이유는 무엇일까?",
            max_chars=300,
        )
        question_2 = st.text_input(
            "질문 2",
            placeholder="예: 환자 상황에서 어떤 단서를 먼저 확인해야 할까?",
            max_chars=300,
        )
        question_3 = st.text_input(
            "질문 3 — 선택",
            placeholder="추가로 궁금한 의학용어나 판단 질문이 있으면 적으세요.",
            max_chars=300,
        )
        prior_knowledge = st.text_area(
            "내가 현재 알고 있는 내용",
            placeholder="수업에서 배운 개념을 자신의 말로 2~4문장 적으세요. 잘 몰라도 괜찮습니다.",
            height=130,
            max_chars=1200,
        )
        analyze_label = "내 질문과 배경지식 저장" if identity and (identity.uid != representative or shared_scenario) else (
            "질문 분석하고 모의실습 3개 만들기"
        )
        analyze = st.form_submit_button(
            analyze_label,
            icon=":material/psychology:",
            type="primary",
            width="stretch",
        )

    if analyze:
        questions = [item.strip() for item in (question_1, question_2, question_3) if item.strip()]
        if len(questions) < 2:
            st.error("서로 다른 질문을 두 개 이상 작성해 주세요.")
        elif len({item.casefold() for item in questions}) != len(questions):
            st.error("같은 질문을 반복하지 말고 서로 다른 궁금증을 작성해 주세요.")
        elif any(copied_example(question, [*samples, "장갑을 벗은 뒤에도 손 위생이 필요한 이유는 무엇일까?",
                                                        "환자 상황에서 어떤 단서를 먼저 확인해야 할까?"])
                 for question in questions):
            st.warning(ORIGINAL_WORK_WARNING)
        elif ACCESS_CODE.search(" ".join([*questions, prior_knowledge])):
            st.warning("질문과 배경지식에 접속코드를 입력하지 마세요.")
        elif len(prior_knowledge.strip()) < 20:
            st.error("현재 알고 있는 내용을 자신의 말로 20자 이상 작성해 주세요.")
        else:
            guard = guard_student_text(" ".join([*questions, prior_knowledge]))
            if not guard.safe:
                st.error(guard.message)
            else:
                st.session_state.ragpbl_questions = questions
                st.session_state.ragpbl_prior_knowledge = prior_knowledge.strip()
                with st.spinner("질문과 현재 학습 내용을 분석하고 있습니다..."):
                    result = None
                    st.session_state.ragpbl_last_error = ""
                    if status["configured"]:
                        try:
                            result = generate_scenarios(
                                subject=subject,
                                unit=unit_display_name(unit_name),
                                questions=questions,
                                prior_knowledge=prior_knowledge.strip(),
                            )
                        except Exception as exc:
                            st.session_state.ragpbl_last_error = type(exc).__name__
                    if result is None:
                        result = fallback_discovery(unit_name, questions, prior_knowledge.strip())
                        source_mode = "현재 단원 데이터 시연"
                    else:
                        source_mode = "교과서·공공자료 RAG"
                st.session_state.ragpbl_discovery = result
                st.session_state.ragpbl_source_mode = source_mode
                st.session_state.pop("ragpbl_visible_stage", None)
                persist_learning_now()
                st.rerun()
elif visible in (None, 1):
    with st.container(border=True):
        st.badge(f"현재 지식수준: {discovery.knowledge_level}", color="green")
        st.markdown(discovery.level_reason)
        st.caption("이 표시는 질문 수가 아니라 개념 연결과 근거 표현을 바탕으로 한 학습 출발점이며, 성적 판정이 아닙니다.")
        st.markdown("핵심 개념: " + " · ".join(discovery.key_concepts))
        st.caption(f"생성 방식: {st.session_state.ragpbl_source_mode}")
        if status["configured"] and st.session_state.ragpbl_last_error:
            st.warning(
                "RAG 호출을 완료하지 못해 단원 데이터 시연 결과를 표시했습니다. 서버의 API 키·Vector Store·사용량 설정을 확인하세요.",
                icon=":material/cloud_off:",
            )


if identity and visible == 2 and shared_scenario:
    st.info("대표가 확정한 상황입니다. ‘다음 · 개인 해결안’으로 이동해 답안을 작성하세요.")
    st.markdown(shared_scenario.hospital_situation)
    st.markdown(shared_scenario.pbl_task)
elif discovery and visible in (None, 2):
    st.header("2. 모의실습 상황 3개 중 하나 선택", icon=":material/view_carousel:")
    if identity:
        st.caption("대표 학생은 모둠원과 세 상황을 비교한 뒤 함께 해결할 상황 하나를 확정하세요.")
    else:
        st.caption("각 상황의 임상 단서와 PBL 과제를 비교한 뒤, 내가 가장 깊이 해결해 보고 싶은 상황을 고르세요.")
    cards = st.container(key="ragpbl_scenarios").columns(3, gap="medium")
    for column, item in zip(cards, discovery.scenarios):
        with column.container(border=True, height="stretch"):
            st.badge(f"상황 {item.id}", color="blue")
            st.subheader(item.title)
            st.markdown(item.hospital_situation)
            st.caption("핵심 단서")
            for clue in item.clinical_clues:
                st.markdown(f"- {clue}")
            st.caption("연결할 개념: " + " · ".join(item.concepts_to_use))
            st.markdown(item.pbl_task)
            st.space("stretch")
            selected = not identity and st.session_state.ragpbl_selected_id == item.id
            button_label = f"상황 {item.id} 선택"
            if identity:
                button_label = f"상황 {item.id}로 모둠 실습 시작"
            elif selected:
                button_label = "선택됨"
            if st.button(
                button_label,
                key=f"ragpbl_select_{item.id}",
                type="primary" if selected else "secondary",
                icon=":material/check_circle:" if selected else ":material/arrow_forward:",
                width="stretch",
            ):
                if identity:
                    try:
                        revision_kwargs = {"revision": plan_revision} if plan_revision else {}
                        backend.choose_team_simulation_scenario(identity, unit_name, item.model_dump(mode="json"), **revision_kwargs)
                    except (ValueError, PermissionError) as exc:
                        st.warning(str(exc))
                    except Exception:
                        st.error("모둠 상황을 저장하지 못했습니다. 다시 시도해 주세요.")
                    else:
                        st.session_state["ragpbl_visible_stage"] = 3
                        st.rerun()
                    continue
                if not selected:
                    st.session_state.ragpbl_selected_id = item.id
                    st.session_state.ragpbl_review = None
                    st.session_state.ragpbl_saved_answer = {}
                    for key in SIMULATION_ANSWER_KEYS:
                        st.session_state.pop(key, None)
                    persist_learning_now()
                st.session_state["ragpbl_visible_stage"] = 3
                st.rerun()


if scenario and visible in (None, 3):
    for key, value in st.session_state.ragpbl_saved_answer.items():
        st.session_state.setdefault(key, value)
    st.header("3. 선택한 상황의 PBL 해결안 작성", icon=":material/edit_note:")
    with st.container(border=True):
        st.badge(f"선택 상황 {scenario.id}", color="green")
        st.subheader(scenario.title)
        st.markdown(scenario.hospital_situation)
        st.info(scenario.pbl_task, title="PBL 핵심 과제", icon=":material/target:")
        st.caption("자료 근거 요약: " + scenario.evidence_summary)

    st.caption("정답 문장을 찾기보다 임상 단서 → 판단 → 우선순위 → 근거 → 평가가 이어지도록 자신의 말로 작성하세요.")
    with st.form("ragpbl_answer_form", border=True):
        st.text_area(
            "1. 문제 정의와 핵심 단서",
            key="ragpbl_problem",
            placeholder="환자 상황에서 가장 중요한 문제와 관찰한 단서를 구분해 적으세요.",
            height=110,
            max_chars=1800,
        )
        st.text_area(
            "2. 나의 가설과 판단",
            key="ragpbl_hypothesis",
            placeholder="단서가 무엇을 의미한다고 판단했는지 적으세요.",
            height=110,
            max_chars=1800,
        )
        st.text_area(
            "3. 우선순위 해결안",
            key="ragpbl_action_plan",
            placeholder="학생이 수행할 수 있는 관찰·보고·비침습적 안전 간호를 우선순위대로 적으세요.",
            height=130,
            max_chars=2200,
        )
        st.text_area(
            "4. 수업에서 배운 지식에 근거한 이유",
            key="ragpbl_evidence",
            placeholder="어떤 단원 개념을 적용했고 왜 이 해결안이 필요한지 설명하세요.",
            height=130,
            max_chars=2200,
        )
        st.text_area(
            "5. 결과를 확인할 평가 방법과 나의 성찰",
            key="ragpbl_evaluation",
            placeholder="환자 상태가 좋아졌는지 무엇으로 확인할지, 다음에 보완할 점을 적으세요.",
            height=110,
            max_chars=1800,
        )
        submit_answer = st.form_submit_button(
            "내 PBL 해결안 제출하고 근거 피드백 받기",
            icon=":material/fact_check:",
            type="primary",
            width="stretch",
        )

    if submit_answer:
        answer_parts = [st.session_state.get(key, "") for key in SIMULATION_ANSWER_KEYS]
        short_sections = [index + 1 for index, value in enumerate(answer_parts) if len(value.strip()) < 20]
        guard = guard_student_text(" ".join(answer_parts))
        if short_sections:
            st.error("자신의 생각이 드러나도록 모든 항목을 20자 이상 작성해 주세요. 보완할 항목: " + ", ".join(map(str, short_sections)))
        elif any(copied_example(part, [scenario.pbl_task, scenario.hospital_situation,
                                      scenario.evidence_summary, *scenario.clinical_clues]) for part in answer_parts):
            st.warning(ORIGINAL_WORK_WARNING)
        elif ACCESS_CODE.search(" ".join(answer_parts)):
            st.warning("개인 답안에 접속코드를 입력하지 마세요.")
        elif not guard.safe:
            st.error(guard.message)
        else:
            if identity:
                try:
                    backend.check_original_work(identity, f"simulation:{unit_name}", answer_parts)
                except ValueError as exc:
                    st.warning(str(exc))
                    st.stop()
                except Exception:
                    st.error("서술을 확인하지 못했습니다. 다시 시도해 주세요.")
                    st.stop()
            result = None
            if status["configured"]:
                with st.spinner("수업 자료를 다시 검색해 답안의 개념·추론·근거·성찰을 확인하고 있습니다..."):
                    try:
                        result = review_pbl_answer(
                            subject=subject,
                            unit=unit_display_name(unit_name),
                            discovery=discovery,
                            scenario=scenario,
                            problem_definition=answer_parts[0],
                            hypothesis=answer_parts[1],
                            action_plan=answer_parts[2],
                            evidence=answer_parts[3],
                            evaluation=answer_parts[4],
                        )
                    except Exception:
                        result = None
            review_source = "교과서·공공자료 RAG" if result is not None else "현재 단원 데이터 시연"
            if result is None:
                if status["configured"]:
                    review_source = "RAG 연결 실패 · 현재 단원 데이터 시연"
                result = fallback_review(answer_parts)
            st.session_state.ragpbl_review = result
            st.session_state.ragpbl_review_source_mode = review_source
            st.session_state.ragpbl_saved_answer = dict(zip(SIMULATION_ANSWER_KEYS, answer_parts))
            st.session_state.ragpbl_attempts += 1
            st.session_state.pop("ragpbl_visible_stage", None)
            persist_learning_now()
            st.rerun()


review = st.session_state.ragpbl_review
if review and scenario and discovery and visible in (None, 4):
    st.header("4. 답안 피드백과 성장 기록", icon=":material/trending_up:")
    if st.session_state.ragpbl_review_source_mode:
        st.caption(f"피드백 방식: {st.session_state.ragpbl_review_source_mode}")
    score_columns = st.columns(4)
    score_data = (
        ("개념 적용", review.concept_score),
        ("임상 추론", review.reasoning_score),
        ("근거 활용", review.evidence_score),
        ("평가·성찰", review.reflection_score),
    )
    for column, (label, value) in zip(score_columns, score_data):
        column.metric(label, f"{value}/3", border=True, height="stretch")

    feedback_columns = st.columns(2, gap="medium")
    with feedback_columns[0].container(border=True, height="stretch"):
        st.subheader("확인된 강점", icon=":material/check_circle:")
        for item in review.strengths:
            st.markdown(f"- {item}")
        st.markdown(review.knowledge_alignment)
    with feedback_columns[1].container(border=True, height="stretch"):
        st.subheader("다음에 보완할 근거", icon=":material/rate_review:")
        for item in review.evidence_gaps:
            st.markdown(f"- {item}")
        for item in review.coaching_questions:
            st.markdown(f"- 생각 질문: {item}")

    st.info(review.revision_task, title="재도전 과제", icon=":material/replay:")
    st.caption("안전 피드백: " + review.safety_feedback)
    if review.teacher_review_needed:
        st.warning(review.teacher_review_reason, title="교사 확인 필요", icon=":material/supervisor_account:")

    if identity:
        learner_code = identity.name if identity.uses_flower_alias else identity.student_number
        group_name = "확인 불가" if team_lookup_failed else ""
        if assigned_team:
            group_name = assigned_team["name"]
    else:
        learner_columns = st.columns(2)
        learner_code = learner_columns[0].text_input(
            "학습자 코드 — 교사가 부여한 번호", key="ragpbl_learner_code",
            placeholder="예: 2-1-07", max_chars=30,
        )
        group_name = learner_columns[1].text_input(
            "모둠 이름 — 선택", key="ragpbl_group_name",
            placeholder="예: 나이팅게일 1모둠", max_chars=40,
        )
    if not firebase_mode:
        st.caption("학습자 코드와 모둠 이름은 Excel 파일에만 포함되며 AI 분석에는 전송하지 않습니다.")

    with st.container(horizontal=True):
        if st.button("피드백 반영해 다시 작성", icon=":material/edit:", width="stretch"):
            st.session_state.ragpbl_review = None
            persist_learning_now()
            st.rerun()
        report_bytes = build_excel_report(
            learner_code,
            group_name,
            subject,
            unit_name,
            discovery,
            scenario,
            review,
            alias_only=bool(identity and identity.uses_flower_alias),
        )
        st.download_button(
            "내 RAG PBL 학습기록 Excel 받기",
            data=report_bytes,
            file_name="HEALTH_QUEST_RAG_PBL_학습기록.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            icon=":material/download:",
            type="primary",
            width="stretch",
        )
    st.caption(f"피드백 받은 횟수: {st.session_state.ragpbl_attempts}회")

if identity and visible == 5 and review and scenario:
    with st.expander("모둠 토의에 가져갈 내 AI 피드백"):
        st.write(review.revision_task)
        for question in review.coaching_questions:
            st.write(question)
    if not 4 <= len(assigned_team["member_uids"]) <= 6:
        st.warning("모둠원이 4~6명이 되도록 선생님에게 편성을 확인해 달라고 하세요.")
        st.stop()
    try:
        team_receipt = backend.get_team_final_receipt(
            identity, unit_name[:200], assigned_team.get("team_key", assigned_team["name"]),
        )
        draft = None if team_receipt else backend.get_team_draft(identity, unit_name)
    except Exception:
        st.error("모둠 제출 기록을 불러오지 못했습니다. 다시 시도해 주세요.")
        st.button("모둠 기록 다시 불러오기")
        st.stop()
    if team_receipt:
        show_final_receipt(team_receipt)
        st.stop()
    if draft:
        show_team_draft(backend, identity, unit_name, members, draft)
        st.stop()
    if identity.uid != representative:
        st.info("모둠대표가 공동 답안과 녹음을 저장합니다. 위에서 공유된 답안을 함께 확인하세요.")
        st.stop()

    flow_key = f"ragpbl_team_flow:{identity.uid}:{unit_name}:{plan_revision}:{scenario.id}"
    flow = st.session_state.setdefault(flow_key, {})
    if not flow.get("answer"):
        st.info("각자의 판단과 근거를 돌아가며 설명하세요. 의견이 다른 점을 비교하고, 합의한 행동 순서와 그 이유를 한 답안에 적으세요.",
                title="5-1단계 · 공동 토의와 답안 작성")
        answer = st.text_area("토의 후 합의한 모둠 최종 답안", max_chars=5000,
                              value=plan.get("shared_answer", ""), key=f"{flow_key}:answer")
        st.caption("입력란 밖을 누르면 초안이 공유되고 모둠원 화면은 5초마다 확인합니다.")
        guard = guard_student_text(answer) if answer.strip() else None
        shared = answer.strip() == plan.get("shared_answer", "")
        if not shared:
            try:
                if ACCESS_CODE.search(answer) or (guard and not guard.safe):
                    st.warning("공유 답안에는 접속코드나 민감한 정보를 입력하지 마세요.")
                else:
                    backend.share_team_answer(identity, unit_name, answer, revision=plan_revision)
                    shared = True
            except Exception:
                st.error("공동 답안 초안을 공유하지 못했습니다. 다시 시도해 주세요.")
        next_step = st.button("공동 답안 저장하고 녹음으로 이동", type="primary", width="stretch",
                              disabled=not shared)
        if next_step:
            if issue := team_answer_issue(answer):
                st.warning(issue)
            elif copied_example(answer, [scenario.pbl_task, scenario.evidence_summary, scenario.hospital_situation]):
                st.warning(ORIGINAL_WORK_WARNING)
            elif guard and not guard.safe:
                st.warning(guard.message)
            else:
                flow["answer"] = answer.strip()
                st.rerun()
    elif not flow.get("audio"):
        st.info("합의한 행동 순서와 판단 이유를 소리 내어 설명하세요. 녹음을 마치면 답안과 녹음을 확인할 수 있습니다.",
                title="5-2단계 · 모둠 음성 녹음")
        with st.container(border=True, key="ragpbl_voice"):
            recorded = st.audio_input("모둠 음성 녹음")
            uploaded = st.file_uploader("기존 녹음 첨부", type=["wav", "mp3"])
        audio = recorded if recorded is not None else uploaded
        if audio is not None:
            flow["audio"] = (audio.name, audio.type or "", audio.getvalue())
            st.rerun()
        if st.button("공동 답안 다시 작성"):
            flow.clear()
            st.rerun()
    else:
        st.info(f"녹음을 확인하고 저장하면 처음에 정한 대표 {members[representative]} 학생이 교사에게 제출할 수 있습니다.",
                title="5-3단계 · 답안과 녹음 확인")
        st.audio(flow["audio"][2], format=flow["audio"][1] or "audio/wav")
        video = st.file_uploader("선택 · 모둠 영상 (MP4 또는 WebM, 최대 10 MB)", type=["mp4", "webm"],
                                 key=f"ragpbl_team_video_{plan_revision}")
        privacy_confirmed = st.checkbox("녹음·영상에는 꽃별명만 사용했으며 학번, 실명, 접속코드가 없습니다.")
        with st.container(key="ragpbl_next"):
            confirm = st.button("답안과 녹음 저장", type="primary", width="stretch", disabled=not privacy_confirmed)
        if confirm:
            try:
                revision_kwargs = {"revision": plan_revision} if plan_revision else {}
                if video:
                    revision_kwargs["video"] = (video.name, video.type or "", video.getvalue())
                backend.save_team_draft(identity, unit_name, flow["answer"], flow["audio"], representative, **revision_kwargs)
                st.session_state.pop(flow_key, None)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
            except Exception:
                st.error("답안과 녹음을 저장하지 못했습니다. 새로고침해 모둠 기록을 확인하세요.")
        if st.button("다시 녹음"):
            flow.pop("audio")
            st.rerun()
