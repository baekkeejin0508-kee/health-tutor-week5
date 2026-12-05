import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from answer_quality import copied_example, displayed_submission_answer, invalid_saved_team_answer, team_answer_issue

from firebase_integration import (
    AppIdentity,
    AuthorizationError,
    FirebaseBackend,
    FirebaseSettings,
    LEAD_TEACHER_EMAIL,
    PRODUCTION_CLASSROOM,
    PRODUCTION_GOOGLE_CLASSROOM,
    resolve_role,
    require_role,
    safe_storage_name,
    validate_upload,
)
from student_access import (
    FLOWER_ALIASES, access_expiration, class_flower_aliases, class_team_labels, class_team_names,
    code_digest, distribution_mark, generate_access_code,
    team_display_name, team_sizes,
)


class FirebaseAuthorizationTest(unittest.TestCase):
    def test_professor_backend_blocks_writes_and_other_identities(self):
        from professor_review import REVIEW_UID, ReadOnlyClassroom

        backend = Mock()
        reviewer = AppIdentity(REVIEW_UID, "", "평가용 교수님", "teacher")
        ordinary_teacher = AppIdentity("other", "", "교사", "teacher")
        scoped = ReadOnlyClassroom(backend)
        with patch("professor_review.review_authorized", return_value=True):
            scoped.list_teacher_dashboard(reviewer)
            with self.assertRaises(PermissionError):
                scoped.list_teacher_dashboard(ordinary_teacher)
            with self.assertRaises(PermissionError):
                scoped.reissue_student_access_codes(reviewer, ["student"])
            with self.assertRaises(PermissionError):
                scoped.save_teacher_feedback(reviewer, "submission", 50, "", "reviewing")
        with patch("professor_review.review_authorized", return_value=False):
            with self.assertRaises(PermissionError):
                scoped.list_teacher_dashboard(reviewer)
        backend.list_teacher_dashboard.assert_called_once_with(reviewer)
        backend.reissue_student_access_codes.assert_not_called()
        backend.save_teacher_feedback.assert_not_called()

    def setUp(self):
        self.student = AppIdentity(
            uid="student-a",
            email="student@example.com",
            name="학생A",
            role="student",
            class_id="1반",
            student_number="101",
        )
        self.teacher = AppIdentity(
            uid="teacher-a",
            email=LEAD_TEACHER_EMAIL,
            name="교사A",
            role="teacher",
        )

    def test_teacher_allowlist_is_case_insensitive(self):
        self.assertEqual(resolve_role("Teacher@Example.com", ["teacher@example.com"]), "teacher")
        self.assertEqual(resolve_role("student@example.com", ["teacher@example.com"]), "student")

    def test_new_classroom_uses_separate_codes_and_submission_storage(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(student_login_mode="access_code", classroom_cohort=PRODUCTION_CLASSROOM)
        backend.db = Mock()
        backend.bucket = Mock()
        backend.bucket.name = "bucket"
        backend._cohort_root = Mock(path=f"classroom_cohorts/{PRODUCTION_CLASSROOM}")
        legacy_uid = "a" * 32
        digest = code_digest(generate_access_code())
        scoped = backend._cohort_root.collection.return_value.document.return_value
        scoped.get.return_value.to_dict.return_value = None
        self.assertIsNone(backend.verify_student_access(legacy_uid, digest))
        backend._cohort_root.collection.assert_called_with("student_access")
        backend.db.collection.assert_not_called()
        with self.assertRaises(ValueError):
            backend.signed_download_url(self.teacher, "gs://bucket/classes/1반/test.pdf")
        backend.signed_download_url(
            self.teacher, f"gs://bucket/classroom_cohorts/{PRODUCTION_CLASSROOM}/classes/1반/new.pdf",
        )
        backend.bucket.blob.assert_called_once_with(f"classroom_cohorts/{PRODUCTION_CLASSROOM}/classes/1반/new.pdf")

    def test_google_registration_assigns_a_persistent_flower_alias_in_its_classroom(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(student_login_mode="google", classroom_cohort=PRODUCTION_GOOGLE_CLASSROOM)
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback, SERVER_TIMESTAMP="now")
        backend.db = Mock()
        profile = backend.db.collection.return_value.document.return_value
        profile.get.return_value.to_dict.return_value = None
        alias_ref = Mock()
        backend._available_alias_refs = Mock(return_value=[("수국", alias_ref)])
        identity = AppIdentity("google-student", "student@example.test", "학생 이름", "student", "2반", "2102")
        backend.register_google_student(identity)
        transaction = backend.db.transaction.return_value
        transaction.create.assert_called_once_with(alias_ref, {
            "class_id": "2반", "alias": "수국", "uid": identity.uid,
        })
        profile_data = transaction.set.call_args.args[1]
        self.assertEqual(profile_data["display_name"], "수국")
        self.assertEqual(profile_data["roster_name"], "학생 이름")
        self.assertNotIn("email", profile_data)
        profile.get.return_value.to_dict.return_value = profile_data
        backend.register_google_student(identity)
        self.assertEqual(transaction.create.call_count, 1)

    def test_student_cannot_access_teacher_operation(self):
        with self.assertRaises(AuthorizationError):
            require_role(self.student, "teacher")
        require_role(self.teacher, "teacher")

    def test_student_cannot_access_another_students_record(self):
        require_role(self.student, "student", owner_uid="student-a")
        with self.assertRaises(AuthorizationError):
            require_role(self.student, "student", owner_uid="student-b")
        require_role(self.teacher, "teacher", owner_uid="student-b")

    def test_upload_allowlist_and_limits(self):
        self.assertIsNone(validate_upload("report.pdf", "application/pdf", 1000))
        self.assertIsNotNone(validate_upload("script.exe", "application/octet-stream", 1000))
        self.assertIsNotNone(validate_upload("large.pdf", "application/pdf", 21 * 1024 * 1024))
        self.assertEqual(safe_storage_name("../환자 자료?.pdf"), "환자_자료_.pdf")

    def test_student_attachment_and_team_submission_reach_teacher_dashboard(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend._firestore = SimpleNamespace(SERVER_TIMESTAMP="server-time", transactional=lambda callback: callback)
        backend.bucket = Mock()
        backend.bucket.name = "test-bucket"
        backend.db = Mock()
        collection = backend.db.collection.return_value
        document = collection.document.return_value
        names_and_types = [
            ("학습 기록.xlsx", "application/octet-stream"),
            ("recording.wav", "audio/x-wav"),
            ("image.png", "image/png"),
            ("video.mp4", "video/mp4"),
            ("성찰.txt", "text/plain; charset=utf-8"),
        ]
        files = [(name, mime, b"test bytes") for name, mime in names_and_types]
        with self.assertRaises(AuthorizationError):
            backend.create_submission(self.teacher, {}, files)
        with self.assertRaises(ValueError):
            backend.create_submission(self.student, {"activity": "final_simulation"}, files)
        backend.bucket.blob.assert_not_called()
        submission_id = backend.create_submission(self.student, {"unit_name": "단원"}, files)
        record = document.set.call_args.args[0]
        self.assertEqual(record["student_uid"], self.student.uid)
        self.assertEqual(record["submission_id"], submission_id)
        self.assertEqual(record["class_id"], "1반")
        self.assertEqual([value["name"] for value in record["files"]], [name for name, _ in names_and_types])
        self.assertTrue(record["files"][0]["content_type"].endswith("spreadsheetml.sheet"))
        self.assertEqual(record["files"][1]["content_type"], "audio/wav")
        collection.stream.return_value = [SimpleNamespace(to_dict=lambda: record)]
        self.assertEqual(backend.list_teacher_dashboard(self.teacher)["submissions"], [record])
        with self.assertRaises(AuthorizationError):
            backend.save_teacher_feedback(self.student, submission_id, 90, "평가", "evaluated")
        document.get.return_value.to_dict.return_value = record
        backend.save_teacher_feedback(self.teacher, submission_id, 90, "평가", "evaluated")
        saved_evaluation = backend.db.transaction.return_value.update.call_args.args[1]
        self.assertEqual(saved_evaluation["teacher_feedback"], "평가")
        self.assertEqual(saved_evaluation["teacher_uid"], self.teacher.uid)
        self.assertEqual(saved_evaluation["teacher_name"], self.teacher.name)
        self.assertEqual(saved_evaluation["teacher_email"], self.teacher.email)
        backend.get_student_team = Mock(return_value={
            "name": "햇살", "member_uids": [self.student.uid, "google-student-b"], "aliases": ["학생A", "학생B"],
        })
        backend.get_team_draft = Mock(return_value={"representative_uid": self.student.uid, "answer": "모둠 결론"})
        document.get.return_value.to_dict.return_value = None
        backend.create_submission(self.student, {
            "activity": "final_simulation", "submission_type": "팀", "reflection": "모둠 결론",
        }, [files[1]])
        final_record = document.create.call_args.args[0]
        self.assertEqual(final_record["activity"], "final_simulation")
        self.assertEqual(final_record["team_member_uids"], [self.student.uid, "google-student-b"])
        self.assertEqual(final_record["team_name"], "햇살")

    def test_invalid_attachment_cannot_leave_half_uploaded_record(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.bucket = Mock()
        with self.assertRaises(ValueError):
            backend.create_submission(self.student, {}, [
                ("photo.png", "image/png", b"sample"),
                ("report.xlsx", "text/html", b"sample"),
            ])
        backend.bucket.blob.assert_not_called()

    def test_codes_are_normalized_and_expire_after_three_calendar_years(self):
        code = generate_access_code()
        self.assertTrue(code_digest(code))
        self.assertEqual(code_digest(code.lower().replace("-", " ")), code_digest(code))
        self.assertFalse(code_digest("백합"))
        self.assertEqual(len(set(FLOWER_ALIASES)), 100)
        issued = datetime(2028, 2, 29, tzinfo=timezone.utc)
        self.assertEqual(access_expiration(issued), datetime(2031, 2, 28, tzinfo=timezone.utc))

    def test_issuance_and_rotation_store_only_hashes(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(student_login_mode="access_code")
        backend.db = Mock()
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        transaction = backend.db.transaction.return_value
        reference = backend.db.collection.return_value.document.return_value
        reference.get.return_value.to_dict.return_value = {"issued": 5}
        backend.db.get_all.return_value = []

        with self.assertRaises(AuthorizationError):
            backend.issue_student_access_codes(self.student, "1반", 2)
        issued = backend.issue_student_access_codes(self.teacher, "1반", 2)
        issued_uid = backend.db.collection.return_value.document.call_args.args[0]
        self.assertEqual(len({row["배부 표식"] for row in issued}), 2)
        self.assertEqual(issued[-1]["배부 표식"], distribution_mark(issued_uid))
        saved = transaction.create.call_args_list[-2].args[1]
        self.assertEqual(saved["alias"], "장미")
        self.assertNotIn("access_number", saved)
        self.assertEqual(saved["code_hash"], code_digest(issued[-1]["접속코드"]))
        self.assertNotIn(issued[-1]["접속코드"], str(saved))

        reference.get.return_value.to_dict.return_value = {**saved, "alias": "백합"}
        refreshed = backend.reissue_student_access_code(self.teacher, issued_uid)
        self.assertEqual(refreshed["배부 표식"], issued[-1]["배부 표식"])
        change = transaction.update.call_args.args[1]
        self.assertEqual(change, {"code_hash": code_digest(refreshed["접속코드"])})
        reference.get.return_value.to_dict.return_value = {**saved, **change, "alias": "백합"}
        self.assertIsNone(backend.verify_student_access("a" * 32, saved["code_hash"]))
        self.assertEqual(backend.verify_student_access("a" * 32, change["code_hash"])["alias"], "백합")
        reference.get.return_value.to_dict.return_value["expires_at"] = datetime.now(timezone.utc) - timedelta(days=1)
        self.assertIsNone(backend.verify_student_access("a" * 32, change["code_hash"]))
        reference.get.return_value.to_dict.return_value = {"issued": 19}
        with self.assertRaisesRegex(ValueError, "최대 20명"):
            backend.issue_student_access_codes(self.teacher, "1반", 2)
        self.assertTrue(backend.issue_student_access_codes(self.teacher, "1반", 1)[0]["배부 표식"].startswith("HQ-"))
        self.assertEqual(transaction.set.call_args.args[1]["issued"], 20)

    def test_alias_claim_prevents_duplicates_and_profile_has_no_real_identity_fields(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(student_login_mode="access_code")
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback, SERVER_TIMESTAMP="server-time")
        backend.db = Mock()
        reference = backend.db.collection.return_value.document.return_value
        hashed = code_digest(generate_access_code())
        reference.get.return_value.to_dict.return_value = {
            "class_id": "1반", "access_number": "1반-007", "code_hash": hashed,
            "expires_at": datetime.now(timezone.utc) + timedelta(days=30),
        }
        transaction = backend.db.transaction.return_value
        reference.get.return_value.exists = True
        self.assertFalse(backend.claim_student_alias("a" * 32, hashed, "백합"))
        transaction.create.assert_not_called()

        reference.get.return_value.exists = False
        self.assertTrue(backend.claim_student_alias("a" * 32, hashed, "백합"))
        profile = transaction.create.call_args.args[1]
        self.assertEqual(profile["display_name"], "백합")
        self.assertNotIn("student_number", profile)
        self.assertNotIn("email", profile)
        self.assertNotIn("code_hash", profile)
        self.assertNotIn("access_number", profile)
        self.assertEqual(profile["login_method"], "access_code")

    def test_alias_submission_uses_the_teacher_assigned_team(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend._firestore = SimpleNamespace(SERVER_TIMESTAMP="server-time")
        backend.db = Mock()
        backend.get_student_team = Mock(return_value=None)
        student = AppIdentity("a" * 32, "", "백합", "student", "1반", access_number="1반-001")
        fields = {"submission_type": "팀", "reflection": "함께 도출한 결론"}
        with self.assertRaises(ValueError):
            backend.create_submission(student, {**fields, "team_name": "임의 모둠"}, [])
        backend.get_student_team.return_value = {
            "name": "햇살", "member_uids": [student.uid, "b" * 32], "aliases": ["백합", "장미"],
        }
        backend.create_submission(student, {
            **fields, "team_name": "임의 모둠", "team_members": "실명은 사용하지 않음"
        }, [])
        record = backend.db.collection.return_value.document.return_value.set.call_args.args[0]
        self.assertEqual(record["student_name"], "백합")
        self.assertEqual(record["team_name"], "햇살")
        self.assertEqual(record["team_members"], "백합, 장미")
        self.assertEqual(record["team_member_uids"], [student.uid, "b" * 32])
        self.assertEqual(record["login_method"], "access_code")
        self.assertNotIn("access_number", record)
        self.assertNotIn("student_email", record)
        self.assertNotIn("student_number", record)

    def test_teacher_can_assign_four_students_but_not_duplicate_membership(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(student_login_mode="access_code")
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        backend.db = Mock()
        members = [letter * 32 for letter in "abcd"]
        expires = datetime.now(timezone.utc) + timedelta(days=30)
        backend.db.get_all.return_value = [
            SimpleNamespace(id=uid, to_dict=lambda alias=alias: {
                "alias": alias, "class_id": "1반", "expires_at": expires,
            })
            for uid, alias in zip(members, ["백합", "장미", "라벤더", "수국"])
        ]
        ref = backend.db.collection.return_value.document.return_value
        ref.get.return_value.to_dict.return_value = {}
        with self.assertRaises(AuthorizationError):
            backend.save_class_team(self.student, "1반", "햇살", members)
        backend.save_class_team(self.teacher, "1반", "햇살", members)
        saved = backend.db.transaction.return_value.set.call_args.args[1]
        self.assertEqual(saved["teams"]["햇살"]["aliases"], ["백합", "장미", "라벤더", "수국"])
        ref.get.return_value.to_dict.return_value = saved
        with self.assertRaisesRegex(ValueError, "이미 햇살"):
            backend.save_class_team(self.teacher, "1반", "구름", [members[0], *[letter * 32 for letter in "ef0"]])
        outsider = AppIdentity("e" * 32, "", "민들레", "student", "1반", access_number="1반-005")
        self.assertIsNone(backend.get_student_team(outsider))

    def test_teacher_can_assign_google_students_without_mixing_code_rosters(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(student_login_mode="google")
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        backend.db = Mock()
        member_ids = [f"100000{i}" for i in range(1, 5)]
        backend.db.get_all.return_value = [
            SimpleNamespace(id=uid, to_dict=lambda i=i: {
                "display_name": f"학생{i}", "student_number": f"2010{i}", "class_id": "1반", "role": "student",
            })
            for i, uid in enumerate(member_ids, start=1)
        ]
        ref = backend.db.collection.return_value.document.return_value
        ref.get.return_value.to_dict.return_value = {}
        backend.save_class_team(self.teacher, "1반", "햇살", member_ids)
        self.assertEqual(backend.db.collection.call_args_list[0].args, ("student_teams_google",))
        self.assertEqual(backend.db.collection.call_args_list[1].args, ("users",))
        saved = backend.db.transaction.return_value.set.call_args.args[1]
        self.assertEqual(saved["teams"]["햇살"]["aliases"], ["학생1", "학생2", "학생3", "학생4"])

    def test_auto_arrangement_saves_only_active_unassigned_students(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(class_ids=("1반",), student_login_mode="access_code")
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        backend.db = Mock()
        ref = backend.db.collection.return_value.document.return_value
        ref.get.return_value.to_dict.return_value = None
        profiles = [
            Mock(id=f"student-{i}", **{"to_dict.return_value": {
                "role": "student", "login_method": "access_code", "display_name": f"꽃별명{i}",
            }}) for i in range(7)
        ]
        backend.db.collection.return_value.where.return_value.stream.return_value = profiles
        backend.db.get_all.return_value = [
            Mock(id=profile.id, exists=True, **{"to_dict.return_value": {
                "expires_at": datetime(2100 if i < 6 else 2000, 1, 1, tzinfo=timezone.utc),
            }}) for i, profile in enumerate(profiles)
        ]
        self.assertEqual(backend.arrange_class_teams(self.teacher, "1반"), (1, 0))
        _, saved = backend.db.transaction.return_value.set.call_args.args
        self.assertEqual(next(iter(saved["teams"].values()))["member_uids"], [row.id for row in profiles[:6]])

    def test_only_confirmed_representative_can_lock_one_scenario(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        backend.db = Mock()
        member_ids = ["student-a", "student-b", "student-c", "student-d"]
        backend.get_student_team = Mock(return_value={"member_uids": member_ids})
        ref = Mock()
        backend._team_plan_document = Mock(return_value=ref)
        teammate = AppIdentity("student-b", "", "장미", "student", "1반")
        candidate = {
            "id": "A", "title": "상황 A", "hospital_situation": "연습 상황",
            "why_this_fits": "학습 단원", "concepts_to_use": [], "clinical_clues": [],
            "pbl_task": "근거 설명", "evidence_summary": "안전 원칙",
        }
        ref.get.return_value.to_dict.return_value = None
        with self.assertRaises(ValueError):
            backend.confirm_team_representative(self.student, "감염관리", "outsider")
        backend.confirm_team_representative(self.student, "감염관리", teammate.uid)
        transaction = backend.db.transaction.return_value
        transaction.create.assert_called_once_with(ref, {"representative_uid": teammate.uid})
        ref.get.return_value.to_dict.return_value = {"representative_uid": teammate.uid}
        with self.assertRaises(ValueError):
            backend.confirm_team_representative(self.student, "감염관리", self.student.uid)
        with self.assertRaises(PermissionError):
            backend.choose_team_simulation_scenario(self.student, "감염관리", candidate)
        backend.choose_team_simulation_scenario(teammate, "감염관리", candidate)
        ref.get.return_value.to_dict.return_value["scenario"] = candidate
        with self.assertRaises(ValueError):
            backend.choose_team_simulation_scenario(teammate, "감염관리", {**candidate, "id": "B"})
        transaction.update.assert_called_once_with(ref, {"scenario": candidate})

    def test_shared_and_final_answers_are_written_by_the_current_representative_only(self):
        answer = "환자 상태를 확인하고 관찰한 근거를 정리한 뒤 담당 간호사에게 보고합니다."
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.db = Mock()
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        backend.get_student_team = Mock(return_value={"name": "햇살"})
        plan_ref = Mock()
        plan_ref.get.return_value.to_dict.return_value = {
            "representative_uid": self.student.uid, "revision": 2, "scenario": {"id": "B"},
        }
        backend._team_plan_document = Mock(return_value=plan_ref)
        final_ref = Mock()
        final_ref.get.return_value.to_dict.return_value = None
        backend._team_final_document = Mock(return_value=final_ref)
        other = AppIdentity("other", "", "장미", "student", "1반")
        with self.assertRaises(PermissionError):
            backend.save_team_collaboration(other, "감염관리", answer, revision=2, shared=True)
        with self.assertRaises(ValueError):
            backend.save_team_collaboration(self.student, "감염관리", answer, revision=1, shared=True)
        backend.save_team_collaboration(self.student, "감염관리", answer, revision=2, shared=True)
        update = backend.db.transaction.return_value.update
        update.assert_called_once_with(plan_ref, {"shared_answer": answer})
        with self.assertRaises(ValueError):
            backend.save_team_collaboration(self.student, "감염관리", answer, revision=2, shared=True, final=True)
        plan_ref.get.return_value.to_dict.return_value["shared_answer"] = answer
        backend.save_team_collaboration(self.student, "감염관리", answer, revision=2, shared=True, final=True)
        update.assert_called_with(plan_ref, {"final_answer": answer})

    def test_team_final_is_created_once_and_shared_with_submitting_team(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend._firestore = SimpleNamespace(SERVER_TIMESTAMP="server-time")
        backend.db = Mock()
        backend.bucket = Mock(name="bucket")
        backend.bucket.name = "test-bucket"
        lily = AppIdentity("a" * 32, "", "백합", "student", "1반", access_number="1반-001")
        rose = AppIdentity("b" * 32, "", "장미", "student", "1반", access_number="1반-002")
        backend.get_student_team = Mock(return_value={
            "name": "햇살", "member_uids": [lily.uid, rose.uid], "aliases": ["백합", "장미"],
        })
        doc = backend.db.collection.return_value.document.return_value
        doc.id = "d" * 32
        doc.get.return_value.to_dict.return_value = None
        fields = {"activity": "final_simulation", "unit_name": "감염관리", "submission_type": "팀", "reflection": "공동 답안"}
        backend.get_team_draft = Mock(return_value={"representative_uid": lily.uid, "answer": fields["reflection"]})
        with self.assertRaises(ValueError):
            backend.create_submission(lily, fields, [])
        with self.assertRaises(PermissionError):
            backend.create_submission(rose, fields, [("recording.wav", "audio/wav", b"test audio")])
        receipt = backend.create_submission(lily, fields, [("recording.wav", "audio/wav", b"test audio")])
        record = doc.create.call_args.args[0]
        self.assertEqual(record["team_name"], "햇살")
        self.assertEqual(record["student_name"], "백합")
        self.assertEqual(record["files"][0]["content_type"], "audio/wav")
        doc.get.return_value.to_dict.return_value = record
        self.assertEqual(backend.get_team_final_receipt(rose, "감염관리", "햇살"), receipt)
        self.assertEqual(backend.create_submission(rose, fields, [("recording.wav", "audio/wav", b"new audio")]), receipt)
        doc.create.assert_called_once()
        backend.bucket.blob.assert_called_once()

    def test_one_team_can_have_distinct_final_records_in_multiple_units(self):
        from quest_data import UNIT_CATALOG

        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend._firestore = SimpleNamespace(SERVER_TIMESTAMP="server-time")
        backend.db = Mock()
        backend.bucket = Mock(name="bucket")
        backend.bucket.name = "test-bucket"
        student = AppIdentity("student", "", "백합", "student", "1반", login_method="access_code")
        backend.get_student_team = Mock(return_value={
            "team_key": "햇살", "name": "햇살", "member_uids": [student.uid], "aliases": ["백합"],
        })
        docs = {}

        def new_document(doc_id):
            if doc_id not in docs:
                doc = Mock(id=doc_id)
                doc.get.return_value.to_dict.return_value = None
                doc.create.side_effect = lambda record: setattr(doc.get.return_value.to_dict, "return_value", record)
                docs[doc_id] = doc
            return docs[doc_id]

        backend.db.collection.return_value.document.side_effect = new_document
        units = [next(unit for unit in UNIT_CATALOG if label in unit)
                 for label in ("감염관리", "배뇨", "모자보건과 노인간호")]
        receipts = []
        for unit in units:
            answer = f"{unit}에서 환자 상태를 확인하고 관찰한 내용을 담당 간호사에게 보고합니다."
            backend.get_team_draft = Mock(return_value={"representative_uid": student.uid, "answer": answer})
            receipts.append(backend.create_submission(student, {
                "activity": "final_simulation", "unit_name": unit, "submission_type": "팀", "reflection": answer,
            }, [("recording.wav", "audio/wav", b"test audio")]))
        self.assertEqual(len(set(receipts)), len(units))
        for receipt, unit in zip(receipts, units):
            docs[receipt].create.assert_called_once()
            self.assertEqual(docs[receipt].create.call_args.args[0]["unit_name"], unit)

    def test_rubric_saves_item_scores_and_calculates_total_on_server(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend._firestore = SimpleNamespace(SERVER_TIMESTAMP="server-time", transactional=lambda callback: callback)
        backend.db = Mock()
        doc = backend.db.collection.return_value.document.return_value
        doc.get.return_value.to_dict.return_value = {
            "activity": "final_simulation", "submission_type": "팀",
            "reflection": "관찰한 단서를 함께 비교한 뒤 안전 확보를 먼저 하기로 합의했습니다.",
        }
        scores = {"concept": 25, "safety": 20, "collaboration": 15, "communication": 10}
        assistant_teacher = AppIdentity("additional-teacher", "other@example.com", "교사B", "teacher")
        with self.assertRaises(PermissionError):
            backend.save_teacher_feedback(assistant_teacher, "team", 100, "확인", "evaluated", rubric_scores=scores)
        with self.assertRaises(ValueError):
            backend.save_teacher_feedback(self.teacher, "team", 100, "확인", "evaluated",
                                          rubric_scores={**scores, "communication": 24})
        transaction = backend.db.transaction.return_value
        transaction.update.assert_not_called()
        backend.save_teacher_feedback(self.teacher, "team", 100, "확인", "evaluated", rubric_scores=scores)
        saved = transaction.update.call_args.args[1]
        self.assertEqual(saved["rubric_score"], 70)
        self.assertEqual(saved["rubric_details"], {"id": "team_simulation_v1", "scores": scores})
        self.assertEqual(saved["teacher_feedback"], "확인")
        doc.get.return_value.to_dict.return_value = {"status": "evaluated"}
        with self.assertRaises(PermissionError):
            backend.save_teacher_feedback(assistant_teacher, "team", 80, "", "reviewing")

    def test_class_team_names_and_group_sizes(self):
        class_ids = FirebaseSettings().class_ids
        names = [name for class_id in class_ids for name in class_team_names(class_ids, class_id)]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(team_display_name(class_ids, "5반", "햇살"), "5반 햇살")
        first = class_team_labels(class_ids, "1반", {"햇살": {}})
        fifth = class_team_labels(class_ids, "5반", {"햇살": {}, "북극성": {}})
        self.assertEqual(first["햇살"], "햇살")
        self.assertEqual(fifth["햇살"], "초승달")
        self.assertTrue(set(first.values()).isdisjoint(fifth.values()))
        for count, expected in {3: [], 4: [4], 6: [6], 7: [6], 9: [5, 4], 20: [4] * 5}.items():
            self.assertEqual(team_sizes(count), expected)

    def test_all_five_classes_have_one_hundred_unique_flower_aliases(self):
        classes = FirebaseSettings().class_ids
        pools = [class_flower_aliases(classes, class_id) for class_id in classes]
        self.assertEqual([len(pool) for pool in pools], [20] * 5)
        self.assertEqual(len({alias for pool in pools for alias in pool}), 100)
        self.assertIn("튤립", pools[0])
        self.assertNotIn("튤립", pools[1])
        self.assertEqual(class_flower_aliases(("2반",), "2반"), pools[1])

    def test_legacy_duplicate_alias_is_replaced_without_reissuing_code(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.settings = FirebaseSettings(student_login_mode="access_code", class_ids=("1반", "2반"))
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        backend.db = Mock()
        refs = {name: Mock(name=name) for name in ("student_access", "student_aliases", "users", "student_teams")}
        backend.db.collection.side_effect = refs.__getitem__
        first = SimpleNamespace(id="a" * 32, reference=Mock(), to_dict=lambda: {"alias": "튤립"})
        second = SimpleNamespace(id="b" * 32, reference=Mock(), to_dict=lambda: {"alias": "튤립"})
        user = SimpleNamespace(id=second.id, reference=Mock(), exists=True)
        refs["student_access"].where.side_effect = lambda filter: SimpleNamespace(
            stream=lambda transaction: [first] if filter.value == "1반" else [second],
        )
        team_ref = refs["student_teams"].document.return_value
        team_ref.get.return_value.to_dict.return_value = {
            "teams": {"햇살": {"member_uids": [second.id], "aliases": ["튤립"]}},
        }
        backend.db.get_all.return_value = [user]
        self.assertEqual(backend.normalize_student_aliases(self.teacher), 1)
        transaction = backend.db.transaction.return_value
        transaction.update.assert_any_call(second.reference, {"alias": "수국"})
        transaction.update.assert_any_call(user.reference, {"display_name": "수국"})
        transaction.update.assert_any_call(team_ref, {
            "teams": {"햇살": {"member_uids": [second.id], "aliases": ["수국"]}},
        })
        self.assertTrue(all(call.args[0] != first.reference for call in transaction.update.call_args_list))

    def test_code_only_team_answer_never_appears_as_a_written_answer(self):
        sample = "ZZZZZ - 22222 - ZZZZZ - 22222"
        record = {"activity": "final_simulation", "reflection": sample, "rubric_score": 65}
        self.assertTrue(team_answer_issue(sample))
        self.assertTrue(invalid_saved_team_answer(record))
        self.assertIn("미작성", displayed_submission_answer(record))
        self.assertNotIn("ZZZZZ", displayed_submission_answer(record))
        valid = "모둠은 관찰한 단서를 비교한 뒤 안전을 확보하고 담당자에게 보고하기로 합의했습니다."
        self.assertFalse(team_answer_issue(valid))
        self.assertTrue(copied_example(valid, [valid + "!"]))

    def test_only_owner_team_or_teacher_can_open_original_attachment(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.db = Mock()
        backend._sign_submission_file = Mock(return_value="https://files.example.test/private")
        document = backend.db.collection.return_value.document.return_value
        document.get.return_value.to_dict.return_value = {
            "student_uid": "sender", "team_member_uids": [self.student.uid],
            "files": [{"storage_path": "gs://test/classes/file.pdf"}],
        }
        self.assertTrue(backend.submission_file_url(self.student, "a" * 32, 0))
        self.assertTrue(backend.submission_file_url(self.teacher, "a" * 32, 0))
        outsider = AppIdentity("another", "", "다른 학생", "student")
        with self.assertRaises(AuthorizationError):
            backend.submission_file_url(outsider, "a" * 32, 0)
        with self.assertRaises(ValueError):
            backend.submission_file_url(self.teacher, "a" * 32, 1)

    def test_changing_representative_clears_selection_and_rejects_old_revision(self):
        backend = FirebaseBackend.__new__(FirebaseBackend)
        backend.db = Mock()
        backend._firestore = SimpleNamespace(transactional=lambda callback: callback)
        backend.get_student_team = Mock(return_value={
            "name": "햇살", "member_uids": [self.student.uid, "student-b", "student-c", "student-d"],
        })
        plan = Mock()
        plan.get.return_value.to_dict.return_value = {
            "representative_uid": self.student.uid, "revision": 0, "scenario": {"id": "A"},
        }
        archived = Mock()
        archived.get.return_value.to_dict.return_value = None
        backend._team_plan_document = Mock(return_value=plan)
        backend._team_final_document = Mock(return_value=archived)
        backend.change_team_representative(self.student, "감염관리", "student-b", revision=0)
        transaction = backend.db.transaction.return_value
        transaction.set.assert_called_once_with(plan, {"representative_uid": "student-b", "revision": 1})
        plan.get.return_value.to_dict.return_value = {"representative_uid": "student-b", "revision": 1}
        with self.assertRaises(ValueError):
            backend.change_team_representative(self.student, "감염관리", "student-c", revision=0)

    def test_rules_are_deny_by_default(self):
        for path in ("firestore.rules", "storage.rules"):
            text = Path(path).read_text(encoding="utf-8")
            self.assertIn("allow read, write: if false;", text)
            self.assertNotIn("allow read, write: if true;", text)


if __name__ == "__main__":
    unittest.main()
