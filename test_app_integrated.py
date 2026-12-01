import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from firebase_integration import AppIdentity, PRODUCTION_CLASSROOM, PRODUCTION_GOOGLE_CLASSROOM
from quest_data import UNIT_CATALOG
from rag_pbl_single_agent import DiscoveryResult, PBLReview
from student_access import code_digest, generate_access_code


def _complete_current_scenario(at: AppTest) -> str:
    unit_name = at.session_state["hq_selected_unit"]
    scenario_id = at.session_state["hq_selected_scenario_id"]
    scenario = next(
        item
        for item in UNIT_CATALOG[unit_name]["scenarios"]
        if item["scenario_id"] == scenario_id
    )
    at.session_state["hq_submissions"] = {
        mission["id"]: {
            "selected_idx": mission.get("answer_index", 0),
            "is_correct": True,
            "rationale": "학생이 작성한 임상 판단 근거입니다.",
            "rationale_status": "개인 서술 완료",
            "ai_individual_feedback": "피드백 확인 완료",
        }
        for mission in scenario["missions"]
    }
    return unit_name


def _button_count(at: AppTest, key: str) -> int:
    return sum(1 for button in at.button if button.key == key)


def _demo_app():
    app = AppTest.from_file("app_integrated.py", default_timeout=30)
    app.secrets["firebase"] = {"enabled": False}
    return app.run()


class IntegratedAppTest(unittest.TestCase):
    def test_student_can_open_saved_reports_for_both_login_modes(self):
        unit = next(iter(UNIT_CATALOG))
        for mode in ("access_code", "google"):
            with self.subTest(login_mode=mode):
                identity = AppIdentity("student-test", "", "백합", "student", "1반", login_method=mode,
                                       flower_alias_only=mode == "google")
                backend = Mock()
                backend.get_student_team.return_value = None
                backend.get_user_profile.return_value = {}
                backend.list_student_submissions.return_value = []
                backend.get_learning_snapshot.return_value = {"hq_unit_questions": [{"question": "학생이 작성한 질문"}]}
                at = AppTest.from_file("student_submission.py", default_timeout=30)
                at.secrets["firebase"] = {"enabled": True}
                at.session_state["hq_identity"] = identity.as_dict()
                with (patch("firebase_integration.get_backend", return_value=backend),
                      patch("learning_record_view.learning_record_pdf", return_value=b"%PDF-1.4") as pdf):
                    at.run()
                    backend.get_learning_snapshot.assert_not_called()
                    at.toggle(key="open_learning_record_student").set_value(True).run()
                    self.assertFalse(at.exception)
                    backend.get_learning_snapshot.assert_called_once_with(identity, unit)
                    self.assertIn(("내가 작성한 단원 질문", "학생이 작성한 질문"), pdf.call_args.args[0])
                    labels = [item.proto.label for item in at.get("download_button")]
                    self.assertIn("학습기록 엑셀(.xlsx) 받기", labels)
                    self.assertIn("학습기록 PDF 받기", labels)

    def test_team_submission_displays_the_shared_answer_with_the_recorder(self):
        identity = AppIdentity("student-test", "", "백합", "student", "1반", login_method="access_code")
        unit = next(iter(UNIT_CATALOG))
        answer = "모둠의 의견을 비교한 뒤 확인한 단서와 판단 이유를 선생님께 설명하기로 했습니다."
        receipt_id = "a" * 32
        backend = Mock()
        backend.get_student_team.return_value = {
            "name": "햇살", "aliases": ["백합", "장미", "국화", "연꽃"],
            "member_uids": [identity.uid, "member", "other-a", "other-b"],
        }
        backend.list_student_submissions.return_value = []
        backend.get_team_final_receipt.return_value = None
        backend.get_team_draft.return_value = None
        backend.get_team_simulation_plan.return_value = {
            "representative_uid": identity.uid, "revision": 0, "shared_answer": answer,
            "scenario": {"id": "A", "title": "가상 상황"},
        }
        backend.submit_team_draft.return_value = receipt_id
        at = AppTest.from_file("student_submission.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.session_state["hq_identity"] = identity.as_dict()
        at.session_state["hq_selected_unit"] = unit
        with patch("firebase_integration.get_backend", return_value=backend):
            at.run()
            self.assertFalse(at.exception)
            self.assertTrue(any(element.value == answer for element in at.text))
            self.assertIn("모둠 최종 음성 녹음", [entry.proto.label for entry in at.get("audio_input")])
            at.radio(key="hq_attachment_submission_type").set_value("팀").run()
            self.assertEqual([entry.proto.label for entry in at.get("audio_input")], ["모둠 최종 음성 녹음"])
            self.assertFalse(any(b.label == "모의상황실습으로 이동" for b in at.button))
            submit_label = "모둠 답안과 녹음을 교사에게 제출"
            self.assertTrue(next(b for b in at.button if b.label == submit_label).proto.disabled)

            # A recording kept in the previous simulation flow can be submitted without recording again.
            audio = ("recording.wav", "audio/wav", b"test audio")
            at.session_state[f"ragpbl_team_flow:{identity.uid}:{unit}:0:A"] = {"answer": answer, "audio": audio}
            at.checkbox(key=f"team_submission_privacy:{unit}:0").check().run()
            next(b for b in at.button if b.label == submit_label).click().run()
            self.assertFalse(at.exception)
            backend.save_team_draft.assert_called_once_with(identity, unit, answer, audio, identity.uid,
                                                           revision=0, video=None)
            backend.submit_team_draft.assert_called_once_with(identity, unit)
            self.assertEqual(at.session_state["hq_receipt_focus"], receipt_id)

            member = AppIdentity("member", "", "장미", "student", "1반", login_method="access_code")
            at.session_state["hq_identity"] = member.as_dict()
            at.session_state["hq_receipt_focus"] = ""
            at.run()
            self.assertTrue(any(element.value == answer for element in at.text))
            self.assertFalse(any(b.label == submit_label for b in at.button))
            self.assertFalse(at.get("audio_input"))

            at.session_state["hq_identity"] = identity.as_dict()
            backend.get_team_draft.return_value = {
                "representative_uid": identity.uid, "answer": answer, "title": "저장된 모의상황",
            }
            at.run()
            self.assertFalse(at.get("audio_input"))
            self.assertTrue(any("저장한 녹음이 있습니다" in state.value for state in at.success))
            backend.get_team_final_receipt.return_value = receipt_id
            at.run()
            self.assertFalse(any(b.label == submit_label for b in at.button))
            self.assertTrue(any(b.label == "모둠 제출과 교사 피드백 보기" for b in at.button))

    def test_stale_backend_shows_restart_instruction_before_writing_rubric(self):
        identity = AppIdentity("teacher-test", "teacher@example.test", "교사", "teacher")
        backend = Mock()
        backend.list_teacher_dashboard.return_value = {"users": [], "sessions": [], "submissions": [{
            "submission_id": "legacy-backend", "student_name": "학생", "class_id": "1반",
        }]}
        backend.list_class_teams.return_value = {}

        def old_save(teacher, submission_id, score, feedback, status):
            self.fail("An old server must not overwrite a detailed rubric.")

        backend.save_teacher_feedback = old_save
        at = AppTest.from_file("teacher_dashboard.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.secrets["authz"] = {"student_login_mode": "google"}
        at.session_state["hq_identity"] = identity.as_dict()
        with patch("firebase_integration.get_backend", return_value=backend):
            at.run()
            self.assertFalse(at.exception)
            self.assertTrue(any("서버를 재시작" in alert.value for alert in at.warning))
            at.button(key="rubric_legacy-backend").click().run()
            self.assertFalse(at.exception)
            self.assertTrue(next(b for b in at.button if b.label == "항목별 점수와 평가 저장").disabled)

    def test_dedicated_entrypoints_select_their_own_login_modes(self):
        for filename, code_mode in (("app_firebase_codes.py", True), ("app_firebase_google.py", False)):
            with self.subTest(filename=filename):
                at = AppTest.from_file(filename, default_timeout=30)
                at.secrets["firebase"] = {"enabled": True}
                at.secrets["authz"] = {"student_login_mode": "google" if code_mode else "access_code"}
                at.run()
                self.assertFalse(at.exception)
                self.assertEqual(any(w.label == "개별 접속코드" for w in at.text_input), code_mode)
                self.assertEqual(any(b.label == "Google 계정으로 학생 로그인" for b in at.button), not code_mode)
                self.assertTrue(any(b.label == "Google 계정으로 교사 로그인" for b in at.button))

    def test_teacher_opens_unit_specific_scoring_dialog(self):
        identity = AppIdentity("teacher-test", "teacher@example.test", "교사", "teacher")
        unit_name = next(iter(UNIT_CATALOG))
        submission_id = "d" * 32
        backend = Mock()
        backend.list_access_roster.return_value = []
        backend.list_class_teams.return_value = {}
        backend.list_teacher_dashboard.return_value = {"users": [], "sessions": [], "submissions": [{
            "submission_id": submission_id, "unit_name": unit_name, "student_name": "백합",
            "class_id": "1반", "team_name": "햇살", "access_number": "1반-001",
            "submission_type": "팀", "activity": "final_simulation", "reflection": "공동 답안",
        }]}
        def save_score(teacher, receipt, total, feedback, status, **kwargs):
            backend.list_teacher_dashboard.return_value["submissions"][0].update(
                rubric_score=total, status=status, teacher_feedback=feedback,
            )

        backend.save_teacher_feedback.side_effect = save_score
        at = AppTest.from_file("teacher_dashboard.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.secrets["authz"] = {"student_login_mode": "access_code"}
        at.session_state["hq_identity"] = identity.as_dict()
        with patch("firebase_integration.get_backend", return_value=backend):
            at.run()
            at.button(key=f"rubric_{submission_id}").click().run()
            self.assertFalse(at.exception)
            self.assertTrue(any(item.label == "이 단원의 학습 목표" for item in at.expander))
            self.assertTrue(any(item.label == "음성 전달과 답안 일치" for item in at.selectbox))
            for label in ("상황 분석과 수업 근거", "환자 안전과 우선순위", "모둠 합의와 역할", "음성 전달과 답안 일치"):
                next(item for item in at.selectbox if item.label == label).set_value(25)
            at.run()
            self.assertTrue(any(metric.label == "평가 총점" and metric.value == "100 / 100" for metric in at.metric))
            next(button for button in at.button if button.label == "항목별 점수와 평가 저장").click().run()
            self.assertFalse(at.exception)
            backend.save_teacher_feedback.assert_called_once_with(
                identity, submission_id, 100, "", "reviewing",
                rubric_scores={"concept": 25, "safety": 25, "collaboration": 25, "communication": 25},
            )
            self.assertEqual(len(at.get("vega_lite_chart")), 1)

    def test_google_app_registers_with_google_and_enters_with_a_flower_alias(self):
        backend = Mock()
        profile = {}
        backend.get_user_profile.return_value = profile
        backend.get_learning_snapshot.return_value = {}
        backend.register_google_student.side_effect = lambda identity: profile.update(
            class_id=identity.class_id, student_number=identity.student_number,
            flower_alias="수국", display_name="수국", roster_name=identity.name,
        )
        claims = {"email": "student@example.test", "sub": "google-student",
                  "name": "학생 이름", "email_verified": "true"}
        at = AppTest.from_file("app_firebase_google.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.secrets["authz"] = {"student_login_mode": "access_code"}
        with (
            patch("firebase_integration.get_backend", return_value=backend),
            patch("streamlit.user", SimpleNamespace(is_logged_in=True)),
            patch("firebase_integration._user_value", side_effect=lambda key, default="": claims.get(key, default)),
        ):
            at.run()
            self.assertFalse(at.exception)
            self.assertEqual(at.session_state["hq_classroom_cohort"], PRODUCTION_GOOGLE_CLASSROOM)
            next(item for item in at.selectbox if item.label == "학급").select("2반")
            next(item for item in at.text_input if item.label == "학번").set_value("2102")
            next(button for button in at.button if button.label == "학생 정보 저장").click().run()
            self.assertFalse(at.exception)
            backend.register_google_student.assert_called_once()
            identity = at.session_state["hq_identity"]
            self.assertEqual((identity["name"], identity["class_id"], identity["login_method"]), ("수국", "2반", "google"))
            self.assertEqual((identity["email"], identity["student_number"]), ("", ""))
            self.assertTrue(any("수국" in caption.value for caption in at.sidebar.caption))
            backend.find_student_access.assert_not_called()

    def test_teacher_sees_code_only_team_submission_as_incomplete_without_the_code(self):
        teacher = AppIdentity("qa-teacher", "teacher@example.test", "교사", "teacher")
        submission_id = "a" * 32
        backend = Mock()
        backend.list_access_roster.return_value = []
        backend.list_class_teams.return_value = {}
        backend.list_teacher_dashboard.return_value = {"users": [], "sessions": [], "submissions": [{
            "submission_id": submission_id, "activity": "final_simulation", "submission_type": "팀",
            "class_id": "4반", "team_name": "조약돌", "student_name": "꽃별명",
            "reflection": "ZZZZZ - 22222 - ZZZZZ - 22222", "login_method": "access_code",
            "status": "evaluated", "rubric_score": 65,
        }]}
        at = AppTest.from_file("teacher_dashboard.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.secrets["authz"] = {"student_login_mode": "access_code"}
        at.session_state["hq_identity"] = teacher.as_dict()
        with patch("firebase_integration.get_backend", return_value=backend):
            at.run()
        self.assertFalse(at.exception)
        self.assertTrue(any("미작성" in item.value for item in at.text))
        self.assertFalse(any("ZZZZZ" in item.value for item in at.text))
        self.assertEqual(_button_count(at, f"rubric_{submission_id}"), 0)
        self.assertFalse(at.get("vega_lite_chart"))

    def test_teacher_dashboard_opens_and_saves_team_members(self):
        identity = AppIdentity("teacher-test", "teacher@example.test", "교사", "teacher")
        members = {letter * 32: alias for letter, alias in zip("abcd", ("백합", "장미", "수국", "목련"))}
        expires = datetime.now(timezone.utc) + timedelta(days=30)
        backend = Mock()
        backend.list_teacher_dashboard.return_value = {
            "users": [{"uid": uid, "role": "student", "login_method": "access_code"} for uid in members],
            "submissions": [], "sessions": [],
        }
        backend.list_access_roster.return_value = [
            {"uid": uid, "alias": alias, "class_id": "1반", "access_number": f"1반-{number:03d}", "expires_at": expires}
            for number, (uid, alias) in enumerate(members.items(), start=1)
        ]
        backend.list_class_teams.return_value = {}
        at = AppTest.from_file("teacher_dashboard.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.secrets["authz"] = {"student_login_mode": "access_code", "class_ids": ["1반"]}
        at.session_state["hq_identity"] = identity.as_dict()
        with patch("firebase_integration.get_backend", return_value=backend):
            at.run()
            self.assertFalse(at.exception)
            self.assertTrue(any(item.label == "모둠 편성 관리" for item in at.expander))
            next(item for item in at.multiselect if item.label == "모둠원 꽃 별명").set_value(list(members))
            next(button for button in at.button if button.label == "모둠 편성 저장").click().run()
            self.assertFalse(at.exception)
            backend.save_class_team.assert_called_once_with(identity, "1반", "햇살", list(members))

    def test_google_dashboard_and_code_dashboard_offer_the_same_team_workflow(self):
        identity = AppIdentity("teacher-test", "teacher@example.test", "교사", "teacher")
        backend = Mock()
        backend.list_teacher_dashboard.return_value = {"users": [
            {"uid": "google-a", "role": "student", "class_id": "1반", "display_name": "학생A", "student_number": "20101"},
            {"uid": "google-b", "role": "student", "class_id": "1반", "display_name": "학생B", "student_number": "20102"},
            {"uid": "google-c", "role": "student", "class_id": "1반", "display_name": "학생C", "student_number": "20103"},
            {"uid": "google-d", "role": "student", "class_id": "1반", "display_name": "학생D", "student_number": "20104"},
        ], "submissions": [], "sessions": []}
        backend.list_class_teams.return_value = {}
        at = AppTest.from_file("teacher_dashboard.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.secrets["authz"] = {"student_login_mode": "google", "class_ids": ["1반"]}
        at.session_state["hq_identity"] = identity.as_dict()
        with patch("firebase_integration.get_backend", return_value=backend):
            at.run()
            self.assertFalse(at.exception)
            widget = next(item for item in at.multiselect if item.label == "모둠원 학번·이름")
            self.assertEqual(widget.options, ["20101 학생A", "20102 학생B", "20103 학생C", "20104 학생D"])
            member_ids = ["google-a", "google-b", "google-c", "google-d"]
            widget.set_value(member_ids)
            next(button for button in at.button if button.label == "모둠 편성 저장").click().run()
            self.assertFalse(at.exception)
            backend.save_class_team.assert_called_once_with(identity, "1반", "햇살", member_ids)
            backend.list_access_roster.assert_not_called()

    def test_team_member_sees_submitted_team_answer_and_feedback(self):
        identity = AppIdentity("b" * 32, "", "장미", "student", "1반", access_number="1반-002")
        backend = Mock()
        backend.get_student_team.return_value = None
        backend.list_student_submissions.return_value = [{
            "submission_id": "d" * 32, "student_uid": "a" * 32,
            "team_member_uids": ["a" * 32, identity.uid],
            "unit_name": "감염관리", "team_name": "햇살", "team_members": "백합, 장미",
            "activity": "final_simulation", "reflection": "모둠이 합의한 공동 답안",
            "teacher_feedback": "모둠 평가 완료",
        }]
        at = AppTest.from_file("student_submission.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.session_state["hq_identity"] = identity.as_dict()
        with patch("firebase_integration.get_backend", return_value=backend):
            at.run()
        self.assertFalse(at.exception)
        self.assertTrue(any(item.value == "모둠이 합의한 공동 답안" for item in at.text))
        self.assertTrue(any("모둠 평가 완료" in item.value for item in at.caption))
        with patch("firebase_integration.get_backend", return_value=backend):
            at.button(key=f"open_receipt_{'d' * 32}").click().run()
            self.assertFalse(at.exception)
            self.assertEqual(at.session_state["hq_identity"]["uid"], identity.uid)
            self.assertTrue(any(item.value == "제출 내용 확인" for item in at.title))
            self.assertTrue(any(item.value == "모둠이 합의한 공동 답안" for item in at.text))
            next(button for button in at.button if button.label == "제출 화면과 전체 기록으로 돌아가기").click().run()
            self.assertFalse(at.exception)
            self.assertTrue(any(item.value == "수행평가 자료 제출" for item in at.title))

    def test_public_access_code_app_keeps_student_login_mode(self):
        code = generate_access_code()
        student_uid = "a" * 32
        credential = {
            "class_id": "1반", "access_number": "1반-001",
            "alias": "백합",
            "expires_at": datetime.now(timezone.utc) + timedelta(days=1),
        }
        backend = Mock()
        backend.find_student_access.return_value = (student_uid, credential)
        backend.verify_student_access.return_value = credential
        backend.get_learning_snapshot.return_value = {}
        at = AppTest.from_file("app_firebase.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.secrets["authz"] = {"student_login_mode": "access_code"}
        at.session_state["issued_student_codes"] = ["old classroom value"]
        with patch("firebase_integration.get_backend", return_value=backend) as get_backend:
            at.run()
            self.assertFalse(at.exception)
            self.assertNotIn("issued_student_codes", at.session_state)
            self.assertEqual(at.session_state["hq_classroom_cohort"], PRODUCTION_CLASSROOM)
            self.assertTrue(any("새 수업에서 받은" in caption.value for caption in at.caption))
            self.assertFalse(any(button.label == "Google 계정으로 학생 로그인" for button in at.button))
            next(entry for entry in at.text_input if entry.label == "개별 접속코드").set_value(code)
            next(button for button in at.button if button.label == "학생 로그인").click().run()
            self.assertFalse(at.exception)
            backend.find_student_access.assert_called_once_with(code_digest(code))
            self.assertTrue(all(call.args[0].classroom_cohort == PRODUCTION_CLASSROOM
                                for call in get_backend.call_args_list if call.args))
            backend.claim_student_alias.assert_not_called()
            registered = at.session_state["hq_identity"]
            self.assertEqual((registered["name"], registered["login_method"]), ("백합", "access_code"))
            self.assertNotIn("access_number", registered)
            self.assertTrue(any(caption.value == "백합" for caption in at.sidebar.caption))
            self.assertFalse(any("1반-001" in caption.value for caption in at.sidebar.caption))
            self.assertEqual((registered["email"], registered["student_number"]), ("", ""))
            at.secrets["authz"] = {"student_login_mode": "google"}
            at.run()
            self.assertFalse(at.exception)
            self.assertFalse(any(button.label == "Google 계정으로 학생 로그인" for button in at.button))
            self.assertEqual(at.session_state["hq_identity"]["uid"], student_uid)

    def test_representative_selects_the_shared_scenario_before_team_work(self):
        unit_name, unit = next(iter(UNIT_CATALOG.items()))
        scenario = unit["scenarios"][0]
        identity = AppIdentity("test-uid", "student@example.test", "학생", "student", "1반", "123")
        at = AppTest.from_file("app_rag_pbl.py", default_timeout=30)
        for key, value in {
            "hq_firebase_mode": True,
            "hq_identity": identity.as_dict(),
            "hq_selected_unit": unit_name,
            "hq_selected_scenario_id": scenario["scenario_id"],
            "hq_submissions": {m["id"]: {"is_correct": True, "rationale": "판단 근거"} for m in scenario["missions"]},
            f"ragpbl_missions_receipt:{unit_name}": "sample-personal-receipt",
            "ragpbl_last_unit": unit_name,
            "ragpbl_selected_id": "A",
            "ragpbl_discovery": DiscoveryResult(
                knowledge_level="기초", level_reason="개념 확인", question_summary="질문 요약",
                key_concepts=["환자 안전"], safety_note="교육용",
                scenarios=[
                    {"id": letter, "title": f"상황 {letter}", "hospital_situation": "가상 상황",
                     "why_this_fits": "학습 단원", "concepts_to_use": ["환자 안전"],
                     "clinical_clues": ["핵심 단서"], "pbl_task": "판단 근거 설명", "evidence_summary": "안전 원칙"}
                    for letter in "ABC"
                ],
            ),
            "ragpbl_review": PBLReview(
                knowledge_alignment="안전 원칙", strengths=["경청"], evidence_gaps=[],
                safety_feedback="교육용", coaching_questions=[], revision_task="근거 보완",
                concept_score=2, reasoning_score=2, evidence_score=2, reflection_score=2,
            ),
        }.items():
            at.session_state[key] = value

        with patch("firebase_integration.get_backend") as get_backend:
            backend = get_backend.return_value
            backend.get_student_team.return_value = {
                "name": "햇살", "aliases": ["학생", "학생B", "학생C", "학생D"],
                "member_uids": [identity.uid, "b", "c", "d"],
            }
            backend.get_team_final_receipt.return_value = None
            backend.get_team_draft.return_value = None
            plan = {}
            backend.get_team_simulation_plan.return_value = plan
            backend.confirm_team_representative.side_effect = (
                lambda student, unit, uid: plan.update(representative_uid=uid)
            )
            backend.choose_team_simulation_scenario.side_effect = (
                lambda student, unit, candidate: plan.update(scenario=candidate)
            )
            at.run()
            self.assertFalse(at.exception)
            self.assertEqual(_button_count(at, "ragpbl_select_A"), 0)
            at.selectbox(key="ragpbl_nominee").set_value(identity.uid).run()
            at.button(key="ragpbl_confirm_representative").click().run()
            backend.confirm_team_representative.assert_called_once_with(identity, unit_name, identity.uid)
            self.assertEqual(sum(_button_count(at, f"ragpbl_select_{letter}") for letter in "ABC"), 3)

            member = AppIdentity("b", "member@example.test", "학생B", "student", "1반", "124")
            member_app = AppTest.from_file("app_rag_pbl.py", default_timeout=30)
            for key in ("hq_firebase_mode", "hq_selected_unit", "hq_selected_scenario_id", "hq_submissions",
                        f"ragpbl_missions_receipt:{unit_name}", "ragpbl_last_unit"):
                member_app.session_state[key] = at.session_state[key]
            member_app.session_state["hq_identity"] = member.as_dict()
            member_app.run()
            self.assertFalse(member_app.exception)
            self.assertEqual(_button_count(member_app, "ragpbl_select_A"), 0)
            self.assertEqual(member_app.button(key="ragpbl_check_team_progress").label, "대표가 선택한 상황 확인")
            self.assertFalse(any(entry.label == "1. 문제 정의와 핵심 단서" for entry in member_app.text_area))
            at.button(key="ragpbl_select_A").click().run()
            self.assertEqual(plan["scenario"]["id"], "A")
            self.assertTrue(any("우리 모둠의 실습 상황" in entry.value for entry in at.success))

            member_app.button(key="ragpbl_check_team_progress").click().run()
            self.assertFalse(member_app.exception)
            self.assertEqual(member_app.session_state["ragpbl_selected_id"], "A")
            self.assertIsNone(member_app.session_state["ragpbl_discovery"])
            self.assertTrue(any(entry.label == "1. 문제 정의와 핵심 단서" for entry in member_app.text_area))
            at.session_state["ragpbl_review"] = PBLReview(
                knowledge_alignment="안전 원칙", strengths=[], evidence_gaps=[],
                safety_feedback="교육용", coaching_questions=[], revision_task="근거 보완",
                concept_score=2, reasoning_score=2, evidence_score=2, reflection_score=2,
            )
            at.session_state["ragpbl_visible_stage"] = 5
            at.run()
            self.assertFalse(at.exception)
            self.assertTrue(any("햇살" in entry.value for entry in at.info))
            self.assertEqual(len(at.get("audio_input")), 0)
            shared_answer = "모둠에서 서로 다른 의견을 비교하고 안전 확인 후 관찰 결과를 보고하기로 합의했습니다."
            backend.share_team_answer.side_effect = lambda student, unit, answer, **_: plan.update(shared_answer=answer)
            next(entry for entry in at.text_area if "합의한 모둠" in entry.label).set_value(shared_answer).run()
            backend.share_team_answer.assert_called_once_with(identity, unit_name, shared_answer, revision=0)
            member_app.button(key="ragpbl_check_team_progress").click().run()
            self.assertTrue(any(entry.value == shared_answer for entry in member_app.text))
            self.assertFalse(any("합의한 모둠" in entry.label for entry in member_app.text_area))
            self.assertTrue(any(button.label == "수행평가로 이동" for button in at.button))
            self.assertFalse(at.get("audio_input"))
            self.assertFalse(any("모둠대표자" in entry.label for entry in at.selectbox))
            backend.submit_team_draft.assert_not_called()

    def test_receipt_displays_only_records_from_current_student(self):
        owned_id = "a" * 32
        identity = AppIdentity("test-uid", "student@example.test", "학생", "student", "1반", "123")
        backend = Mock()
        backend.list_student_submissions.return_value = [{
            "submission_id": owned_id,
            "unit_name": "감염관리",
            "files": [{"name": "학습기록.xlsx"}],
        }]
        at = AppTest.from_file("student_submission.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.session_state["hq_identity"] = identity.as_dict()
        with patch("firebase_integration.get_backend", return_value=backend):
            at.query_params["receipt"] = "b" * 32
            at.run()
            self.assertFalse(at.exception)
            self.assertTrue(any("확인할 수 없습니다" in entry.value for entry in at.warning))
            self.assertFalse(any("학습기록.xlsx" in entry.value for entry in at.text))
            at.query_params["receipt"] = owned_id
            at.run()
            self.assertFalse(at.exception)
            self.assertTrue(any("학습기록.xlsx" in entry.value for entry in at.text))
            backend.list_student_submissions.assert_called_with(identity)

    def test_firebase_entrypoint_requires_login(self):
        at = AppTest.from_file("app_firebase.py", default_timeout=30)
        at.secrets["firebase"] = {"enabled": True}
        at.run()

        self.assertFalse(at.exception)
        self.assertTrue(any("학생 로그인" in button.label for button in at.button))

    def test_firebase_student_requires_correct_answers_and_cannot_edit_feedback(self):
        def signed_in(settings):
            import streamlit as st

            identity = AppIdentity("test-uid", "student@example.test", "학생", "student", "1반", "123")
            st.session_state["hq_firebase_mode"] = True
            st.session_state["hq_identity"] = identity.as_dict()
            st.session_state["hq_student_label"] = "123 학생"
            st.session_state["hq_loaded_unit"] = st.session_state.get("hq_selected_unit")
            return identity

        with (
            patch("integrated_app_runtime.require_authenticated_identity", side_effect=signed_in),
            patch("integrated_app_runtime.restore_learning_unit"),
            patch("integrated_app_runtime.persist_current_learning_state"),
        ):
            at = AppTest.from_file("app_firebase.py", default_timeout=30)
            at.secrets["firebase"] = {"enabled": True}
            at.run()
            self.assertFalse(at.exception)
            at.button(key="hq_next_learning").click().run()
            self.assertTrue(next(button for button in at.button if button.label == "중급 학습").disabled)
            self.assertTrue(next(button for button in at.button if button.label == "심화 학습").disabled)
            _complete_current_scenario(at)
            answers = at.session_state["hq_submissions"]
            next(iter(answers.values()))["is_correct"] = False
            at.run()
            self.assertEqual(_button_count(at, "integrated_simulation_start"), 0)
            next(iter(answers.values()))["is_correct"] = True
            at.session_state["hq_nav_view"] = "STEP 03 · 팀 협력 & 교사 피드백"
            at.run()
            self.assertFalse(at.exception)
            self.assertEqual(_button_count(at, "integrated_simulation_start"), 1)
            self.assertFalse(any("교사 직접 코멘트" in expander.label for expander in at.expander))

    def test_simulation_lab_unlocks_only_after_all_missions(self):
        at = _demo_app()
        self.assertFalse(at.exception)
        self.assertEqual(_button_count(at, "integrated_simulation_start"), 0)

        _complete_current_scenario(at)
        at.run(timeout=30)

        self.assertFalse(at.exception)
        self.assertEqual(_button_count(at, "integrated_simulation_start"), 1)

    def test_completing_last_mission_opens_simulation(self):
        at = _demo_app()
        unit = _complete_current_scenario(at)
        submissions = at.session_state["hq_submissions"]
        last_mission_id = next(reversed(submissions))
        submissions.pop(last_mission_id)
        at.session_state["hq_active_mission_idx"] = 2
        at.session_state["hq_nav_view"] = "STEP 02 · 기초·중급·심화 실습"
        at.session_state["hq_student_label"] = "테스트 학생"

        def pass_mission(mission, option, rationale):
            import streamlit as st

            st.session_state["hq_submissions"][mission["id"]] = {
                "selected_idx": option, "is_correct": True, "rationale": rationale,
            }

        with (
            patch("quest_ui.evaluate_mission_submission", side_effect=pass_mission),
            patch("quest_ui.save_individual_progress_to_teacher"),
        ):
            at.run()
            next(input_ for input_ in at.text_area if "판단 근거" in input_.label).set_value(
                "관찰에서 확인한 단서를 근거로 안전을 먼저 확보해야 합니다."
            )
            next(button for button in at.button if "개인 해결안 제출" in button.label).click().run()
        self.assertFalse(at.exception)
        self.assertIn(last_mission_id, at.session_state["hq_submissions"])
        self.assertEqual(at.session_state["ragpbl_entry_source"], "mission_room")
        self.assertEqual(at.session_state["ragpbl_unit"], unit)

    def test_launch_hands_unit_to_rag_page_and_clears_stale_unit_state(self):
        at = _demo_app()
        unit_name = _complete_current_scenario(at)
        at.session_state["ragpbl_last_unit"] = "이전 단원"
        at.session_state["ragpbl_discovery"] = "stale result"
        at.run(timeout=30)

        at.button(key="integrated_simulation_start").click().run(timeout=30)

        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["ragpbl_unit"], unit_name)
        self.assertEqual(at.session_state["ragpbl_last_unit"], unit_name)
        self.assertEqual(at.session_state["ragpbl_entry_source"], "mission_room")
        self.assertIsNone(at.session_state["ragpbl_discovery"])


if __name__ == "__main__":
    unittest.main()
