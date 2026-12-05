"""Firebase authentication context, privileged storage, and authorization guards.

The Streamlit app is the only data client. Firestore and Storage rules therefore
deny direct browser access, while every Admin SDK operation is guarded again in
Python by the authenticated user's role and UID.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import uuid
from base64 import b64encode
from functools import cache
from pathlib import Path, PurePosixPath
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any, Iterable, Mapping

import streamlit as st
from answer_quality import ACCESS_CODE, ORIGINAL_WORK_WARNING, invalid_saved_team_answer, normalized_answer, team_answer_issue

from evaluation_rubrics import rubric_for_submission, validate_rubric_scores

from student_access import (
    MAX_CODES_PER_CLASS,
    access_expiration,
    allocate_class_names,
    class_flower_aliases,
    class_team_labels,
    class_team_names,
    code_digest,
    distribution_mark,
    generate_access_code,
    record_uses_access_code,
    team_sizes,
)


DEFAULT_CLASSES = ("1반", "2반", "3반", "4반", "5반")
PRODUCTION_CLASSROOM = "classroom-20261130"
PRODUCTION_GOOGLE_CLASSROOM = "classroom-google-20261130"
LEAD_TEACHER_EMAIL = "baekkeejin0508@gmail.com"
_firebase_app_init_lock = Lock()
ALLOWED_UPLOAD_TYPES = {
    "application/pdf": 5 * 1024 * 1024,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": 5 * 1024 * 1024,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": 5 * 1024 * 1024,
    "image/jpeg": 5 * 1024 * 1024,
    "image/png": 5 * 1024 * 1024,
    "audio/mpeg": 5 * 1024 * 1024,
    "audio/wav": 5 * 1024 * 1024,
    "audio/x-wav": 5 * 1024 * 1024,
    "audio/webm": 5 * 1024 * 1024,
    "video/mp4": 10 * 1024 * 1024,
    "video/webm": 10 * 1024 * 1024,
    "text/plain": 1024 * 1024,
}
MAX_SUBMISSION_BYTES = 15 * 1024 * 1024
MAX_NEW_CLASSROOM_UPLOAD_BYTES = 1024 ** 3
UPLOAD_TYPES_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".mp4": "video/mp4",
    ".webm": "video/webm", ".txt": "text/plain",
}


class FirebaseConfigurationError(RuntimeError):
    """Raised when Firebase is enabled but its private server config is incomplete."""


class AuthorizationError(PermissionError):
    """Raised before a privileged Firebase operation when the role check fails."""


@dataclass(frozen=True)
class FirebaseSettings:
    enabled: bool = False
    project_id: str = ""
    storage_bucket: str = ""
    service_account: dict[str, Any] = field(default_factory=dict)
    teacher_emails: tuple[str, ...] = ()
    class_ids: tuple[str, ...] = DEFAULT_CLASSES
    student_login_mode: str = "google"
    classroom_cohort: str = ""

    @property
    def configured(self) -> bool:
        required = {"project_id", "client_email", "private_key", "token_uri"}
        return bool(
            self.enabled
            and self.project_id
            and self.storage_bucket
            and required.issubset(self.service_account)
        )


@dataclass(frozen=True)
class AppIdentity:
    uid: str
    email: str
    name: str
    role: str
    class_id: str = ""
    student_number: str = ""
    access_number: str = ""
    login_method: str = "google"
    flower_alias_only: bool = False

    @property
    def uses_access_code(self) -> bool:
        return self.login_method == "access_code" or bool(self.access_number)

    @property
    def uses_flower_alias(self) -> bool:
        return self.uses_access_code or self.flower_alias_only

    def as_dict(self) -> dict[str, str]:
        fields = dataclasses.asdict(self)
        if self.uses_access_code:
            fields.pop("access_number", None)
            fields["login_method"] = "access_code"
        return fields


def _plain_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, Any] = {}
    for key, item in value.items():
        if hasattr(item, "to_dict"):
            item = item.to_dict()
        result[str(key)] = item
    return result


def load_firebase_settings() -> FirebaseSettings:
    """Read non-secret flags plus private credentials from Streamlit Secrets."""
    try:
        firebase_section = _plain_mapping(st.secrets.get("firebase", {}))
        authz_section = _plain_mapping(st.secrets.get("authz", {}))
    except (FileNotFoundError, KeyError):
        return FirebaseSettings()

    service_account = _plain_mapping(firebase_section.get("service_account", {}))
    if service_account.get("private_key"):
        service_account["private_key"] = str(service_account["private_key"]).replace("\\n", "\n")

    teachers = tuple(
        sorted(
            {
                str(email).strip().casefold()
                for email in authz_section.get("teacher_emails", [])
                if str(email).strip()
            }
        )
    )
    classes = tuple(
        str(value).strip()
        for value in authz_section.get("class_ids", DEFAULT_CLASSES)
        if str(value).strip()
    ) or DEFAULT_CLASSES

    login_mode = (st.session_state.get("hq_fixed_student_login_mode") or os.environ.get(
        "HEALTH_QUEST_STUDENT_LOGIN_MODE", str(authz_section.get("student_login_mode", "google"))
    )).strip().lower()
    if login_mode not in {"google", "access_code"}:
        raise FirebaseConfigurationError("학생 로그인 방식은 google 또는 access_code여야 합니다.")

    return FirebaseSettings(
        enabled=bool(firebase_section.get("enabled", False)),
        project_id=str(firebase_section.get("project_id", "")).strip(),
        storage_bucket=str(firebase_section.get("storage_bucket", "")).strip().removeprefix("gs://"),
        service_account=service_account,
        teacher_emails=teachers,
        class_ids=classes,
        classroom_cohort=str(st.session_state.get("hq_classroom_cohort", "")),
        student_login_mode=login_mode,
    )


def resolve_role(email: str, teacher_emails: Iterable[str]) -> str:
    normalized = email.strip().casefold()
    allowed = {item.strip().casefold() for item in teacher_emails}
    return "teacher" if normalized and normalized in allowed else "student"


def require_role(identity: AppIdentity, *allowed_roles: str, owner_uid: str | None = None) -> None:
    if identity.role not in allowed_roles:
        raise AuthorizationError("이 작업을 수행할 권한이 없습니다.")
    if owner_uid is not None and identity.role != "teacher" and identity.uid != owner_uid:
        raise AuthorizationError("다른 학생의 자료에는 접근할 수 없습니다.")


def normalize_upload_type(filename: str, content_type: str) -> str:
    extension = PurePosixPath(filename).suffix.lower()
    expected = UPLOAD_TYPES_BY_EXTENSION.get(extension)
    supplied = content_type.partition(";")[0].strip().lower()
    if expected is None:
        return ""
    if supplied in {"", "application/octet-stream", expected}:
        return expected
    if extension == ".wav" and supplied in {"audio/x-wav", "audio/wave"}:
        return expected
    if extension == ".webm" and supplied == "audio/webm":
        return supplied
    if extension == ".xlsx" and supplied in {"application/vnd.ms-excel", "application/zip"}:
        return expected
    return ""


def validate_upload(filename: str, content_type: str, size: int) -> str | None:
    content_type = normalize_upload_type(filename, content_type)
    limit = ALLOWED_UPLOAD_TYPES.get(content_type)
    if limit is None:
        return f"허용되지 않은 파일 형식입니다: {filename} ({content_type or '형식 없음'})"
    if size <= 0:
        return f"빈 파일은 제출할 수 없습니다: {filename}"
    if size > limit:
        return f"파일 용량 제한을 초과했습니다: {filename} ({limit // (1024 * 1024)}MB 이하)"
    return None


def safe_storage_name(filename: str) -> str:
    name = re.sub(r"[^0-9A-Za-z가-힣._-]+", "_", filename.strip())
    name = name.strip("._") or "upload.bin"
    return name[:120]


def _json_safe(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump(mode="json"))
    if dataclasses.is_dataclass(value):
        return _json_safe(dataclasses.asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "__dict__"):
        return _json_safe(vars(value))
    return str(value)


SIMULATION_ANSWER_KEYS = (
    "ragpbl_problem", "ragpbl_hypothesis", "ragpbl_action_plan",
    "ragpbl_evidence", "ragpbl_evaluation",
)

LEARNING_KEYS = (
        "ragpbl_plan_revision",
        "hq_selected_unit",
        "hq_selected_scenario_id",
        "hq_unit_questions",
        "hq_scenarios_generated",
        "hq_submissions",
        "hq_reflections",
        "hq_xp",
        "hq_growth_log",
        "hq_earned_badges",
        "hq_rewarded_keys",
        "hq_final_submission_id",
        "ragpbl_questions",
        "ragpbl_discovery",
        "ragpbl_prior_knowledge",
        "ragpbl_selected_id",
        "ragpbl_shared_scenario",
        "ragpbl_review",
        "ragpbl_attempts",
        "ragpbl_source_mode",
        "ragpbl_review_source_mode",
        "ragpbl_saved_answer",
)


def build_learning_snapshot(identity: AppIdentity) -> dict[str, Any]:
    """Save the current unit only, with no account credentials or widget data."""
    from quest_engine import get_current_scenario_data, get_unit_questions_for_current

    unit = st.session_state["hq_selected_unit"]
    missions = get_current_scenario_data()["missions"]
    snapshot = {key: _json_safe(st.session_state.get(key)) for key in LEARNING_KEYS if key in st.session_state}
    snapshot["hq_unit_questions"] = _json_safe(get_unit_questions_for_current())
    for key in ("hq_submissions", "hq_reflections"):
        snapshot[key] = {m["id"]: snapshot[key][m["id"]] for m in missions if m["id"] in snapshot.get(key, {})}
    snapshot["mission_titles"] = {m["id"]: m["title"] for m in missions}
    if st.session_state.get("ragpbl_last_unit") != unit:
        snapshot = {key: value for key, value in snapshot.items() if not key.startswith("ragpbl_")}
    snapshot.update(snapshot.get("ragpbl_saved_answer") or {})
    snapshot.update(
        {
            "student_uid": identity.uid,
            "student_name": identity.name,
            "class_id": identity.class_id,
        }
    )
    if identity.uses_access_code:
        snapshot["login_method"] = "access_code"
    elif not identity.uses_flower_alias:
        snapshot.update(student_email=identity.email, student_number=identity.student_number)
    return snapshot


class FirebaseBackend:
    """Small privileged backend. Every public method enforces application authorization."""

    def __init__(self, settings: FirebaseSettings):
        if not settings.configured:
            raise FirebaseConfigurationError("Firebase 서버 설정이 완성되지 않았습니다.")
        try:
            import firebase_admin
            from firebase_admin import credentials, firestore, storage
        except ImportError as exc:
            raise FirebaseConfigurationError("firebase-admin 패키지가 설치되지 않았습니다.") from exc

        app_name = f"health-quest-{settings.project_id}"
        # Streamlit starts a separate script thread for each browser tab.
        # Both the lookup and creation must share the same initialization lock.
        with _firebase_app_init_lock:
            try:
                app = firebase_admin.get_app(app_name)
            except ValueError:
                try:
                    credential = credentials.Certificate(settings.service_account)
                except ValueError as exc:
                    raise FirebaseConfigurationError("서비스 계정 인증 정보 형식을 확인해 주세요.") from exc
                app = firebase_admin.initialize_app(
                    credential,
                    {"projectId": settings.project_id, "storageBucket": settings.storage_bucket},
                    name=app_name,
                )

        self._firestore = firestore
        self.settings = settings
        self.db = firestore.client(app=app)
        self.bucket = storage.bucket(app=app)
        self._cohort_root = (
            self.db.collection("classroom_cohorts").document(settings.classroom_cohort)
            if settings.classroom_cohort else None
        )

    def _collection(self, name: str):
        root = getattr(self, "_cohort_root", None)
        return root.collection(name) if root is not None else self.db.collection(name)

    def _storage_path(self, path: str) -> str:
        root = getattr(self, "_cohort_root", None)
        return f"{root.path}/{path}" if root is not None else path

    def _reserve_upload_bytes(self, size):
        if not size or getattr(self, "_cohort_root", None) is None:
            return
        if self.settings.classroom_cohort not in {PRODUCTION_CLASSROOM, PRODUCTION_GOOGLE_CLASSROOM}:
            return
        ref = self.db.collection("health_quest_upload_limits").document("classroom_uploads")

        @self._firestore.transactional
        def reserve(transaction):
            record = ref.get(transaction=transaction).to_dict() or {}
            total = int(record.get("bytes_reserved", 0)) + size
            if total > MAX_NEW_CLASSROOM_UPLOAD_BYTES:
                raise ValueError("수업의 새 업로드 용량 한도에 도달했습니다. 선생님께 문의하세요.")
            transaction.set(ref, {"bytes_reserved": total})

        reserve(self.db.transaction())

    def check_original_work(self, identity, scope, answers):
        require_role(identity, "student")
        normalized = [normalized_answer(answer) for answer in answers]
        digests = {hashlib.sha256(f"{scope}:{value}".encode()).hexdigest()
                   for value in normalized if len(value) >= 28}
        if not digests:
            return
        refs = [self._collection("answer_fingerprints").document(value) for value in sorted(digests)]

        @self._firestore.transactional
        def check(transaction):
            missing = []
            for ref in refs:
                record = ref.get(transaction=transaction).to_dict()
                if not record:
                    missing.append(ref)
                elif record.get("student_uid") != identity.uid:
                    raise ValueError(ORIGINAL_WORK_WARNING)
            for ref in missing:
                transaction.create(ref, {"student_uid": identity.uid})

        check(self.db.transaction())

    def get_user_profile(self, uid: str) -> dict[str, Any] | None:
        if not uid:
            return None
        snapshot = self._collection("users").document(uid).get()
        return snapshot.to_dict() if snapshot.exists else None

    def issue_student_access_codes(self, teacher: AppIdentity, class_id: str, count: int) -> list[dict[str, str]]:
        require_role(teacher, "teacher")
        if self.settings.student_login_mode != "access_code" or class_id not in self.settings.class_ids:
            raise ValueError("학생 개별코드를 사용할 학급을 확인해 주세요.")
        if not 1 <= count <= MAX_CODES_PER_CLASS:
            raise ValueError(f"발급 수를 1~{MAX_CODES_PER_CLASS}개로 입력해 주세요.")
        now = datetime.now(timezone.utc)
        counter_ref = self._collection("student_access_counters").document(class_id)
        access_collection = self._collection("student_access")
        credentials = [(uuid.uuid4().hex, generate_access_code()) for _ in range(count)]

        @self._firestore.transactional
        def issue(transaction):
            counter = counter_ref.get(transaction=transaction).to_dict() or {}
            total = int(counter.get("issued", 0)) + count
            if total > MAX_CODES_PER_CLASS:
                raise ValueError(f"학급별로 최대 {MAX_CODES_PER_CLASS}명까지 발급할 수 있습니다. 남은 수를 확인해 주세요.")
            candidates = self._available_alias_refs(class_id, transaction)
            result = []
            for (uid, code), (alias, alias_ref) in zip(credentials, candidates, strict=False):
                transaction.create(access_collection.document(uid), {
                    "class_id": class_id,
                    "code_hash": code_digest(code),
                    "issued_at": now,
                    "expires_at": access_expiration(now),
                    "alias": alias,
                })
                transaction.create(alias_ref, {"class_id": class_id, "alias": alias, "uid": uid})
                result.append({"학급": class_id, "배부 표식": distribution_mark(uid), "접속코드": code})
            if len(result) != count:
                raise ValueError("이 학급에 배정 가능한 꽃 별명이 부족합니다.")
            transaction.set(counter_ref, {"issued": total})
            return result

        return issue(self.db.transaction())

    def _available_alias_refs(self, class_id, transaction):
        collection = self._collection("student_aliases")
        pool = class_flower_aliases(self.settings.class_ids, class_id)
        refs = {alias: collection.document(f"{class_id}_{alias}") for alias in pool}
        occupied = {doc.id for doc in self.db.get_all(list(refs.values()), transaction=transaction) if doc.exists}
        return [(alias, ref) for alias, ref in refs.items() if ref.id not in occupied]

    def normalize_student_aliases(self, teacher: AppIdentity) -> int:
        """Assign globally distinct names without replacing codes, student IDs or team keys."""
        require_role(teacher, "teacher")
        if self.settings.student_login_mode != "access_code":
            raise ValueError("개별코드 방식에서 꽃 별명을 정리할 수 있습니다.")
        from google.cloud.firestore_v1.base_query import FieldFilter

        @self._firestore.transactional
        def normalize(transaction):
            access = self._collection("student_access")
            users = self._collection("users")
            aliases = self._collection("student_aliases")
            planned = []
            for class_id in self.settings.class_ids:
                query = access.where(filter=FieldFilter("class_id", "==", class_id))
                credentials = {doc.id: doc for doc in query.stream(transaction=transaction)}
                pool = class_flower_aliases(self.settings.class_ids, class_id)
                current = {uid: doc.to_dict().get("alias") for uid, doc in credentials.items()}
                names = allocate_class_names(current, pool)
                changed = {uid: alias for uid, alias in names.items() if alias != current[uid]}
                if not changed:
                    continue
                profiles = {doc.id: doc for doc in self.db.get_all(
                    [users.document(uid) for uid in changed], transaction=transaction,
                ) if doc.exists}
                team_ref = self._class_teams_document(class_id, "access_code")
                teams = (team_ref.get(transaction=transaction).to_dict() or {}).get("teams", {})
                planned.append((class_id, credentials, changed, profiles, team_ref, teams))

            count = 0
            for class_id, credentials, changed, profiles, team_ref, teams in planned:
                for uid, alias in changed.items():
                    transaction.update(credentials[uid].reference, {"alias": alias})
                    transaction.set(aliases.document(f"{class_id}_{alias}"), {
                        "class_id": class_id, "alias": alias, "uid": uid,
                    })
                    if uid in profiles:
                        transaction.update(profiles[uid].reference, {"display_name": alias})
                for team in teams.values():
                    roster = dict(zip(team["member_uids"], team["aliases"]))
                    team["aliases"] = [changed.get(uid, roster.get(uid, "")) for uid in team["member_uids"]]
                if teams:
                    transaction.update(team_ref, {"teams": teams})
                count += len(changed)
            return count

        return normalize(self.db.transaction())

    def assign_pending_aliases(self, teacher: AppIdentity, class_id: str) -> int:
        require_role(teacher, "teacher")
        if self.settings.student_login_mode != "access_code" or class_id not in self.settings.class_ids:
            raise ValueError("개별코드를 사용할 학급을 확인해 주세요.")
        pending = [row["uid"] for row in self.list_access_roster(teacher)
                   if row["class_id"] == class_id and not row.get("alias")]
        if not pending:
            return 0

        @self._firestore.transactional
        def assign(transaction):
            now = datetime.now(timezone.utc)
            refs = [self._collection("student_access").document(uid) for uid in pending]
            eligible = [doc for doc in self.db.get_all(refs, transaction=transaction)
                        if doc.exists and not doc.to_dict().get("alias") and doc.to_dict()["expires_at"] > now]
            candidates = self._available_alias_refs(class_id, transaction)[:len(eligible)]
            for doc, (alias, ref) in zip(eligible, candidates, strict=True):
                transaction.create(ref, {"class_id": class_id, "alias": alias, "uid": doc.id})
                transaction.update(doc.reference, {"alias": alias})
            return len(eligible)

        return assign(self.db.transaction())

    def find_student_access(self, code_hash: str) -> tuple[str, dict[str, Any]] | None:
        from google.cloud.firestore_v1.base_query import FieldFilter

        if self.settings.student_login_mode != "access_code" or not re.fullmatch(r"[0-9a-f]{64}", code_hash):
            return None
        matches = self._collection("student_access").where(
            filter=FieldFilter("code_hash", "==", code_hash)
        ).limit(1).get()
        return (matches[0].id, matches[0].to_dict()) if matches else None

    def verify_student_access(self, uid: str, code_hash: str) -> dict[str, Any] | None:
        if self.settings.student_login_mode != "access_code" or not re.fullmatch(r"[0-9a-f]{32}", uid):
            return None
        credential = self._collection("student_access").document(uid).get().to_dict()
        if not credential or credential.get("code_hash") != code_hash:
            return None
        if credential["expires_at"] <= datetime.now(timezone.utc):
            return None
        return credential

    def list_access_roster(self, teacher: AppIdentity) -> list[dict[str, Any]]:
        require_role(teacher, "teacher")
        return [
            {"uid": doc.id, **{key: value for key, value in doc.to_dict().items() if key != "code_hash"}}
            for doc in self._collection("student_access").stream()
        ]

    def reissue_student_access_code(self, teacher: AppIdentity, uid: str) -> dict[str, str]:
        return self.reissue_student_access_codes(teacher, [uid])[0]

    def reissue_student_access_codes(self, teacher: AppIdentity, uids: list[str]) -> list[dict[str, str]]:
        require_role(teacher, "teacher")
        if self.settings.student_login_mode != "access_code":
            raise ValueError("개별코드 방식이 꺼져 있습니다.")
        if not uids or len(uids) != len(set(uids)) or len(uids) > MAX_CODES_PER_CLASS * len(self.settings.class_ids):
            raise ValueError("재발급할 학생 목록을 확인해 주세요.")
        collection = self._collection("student_access")
        replacements = [(uid, collection.document(uid), generate_access_code()) for uid in uids]

        @self._firestore.transactional
        def reissue(transaction):
            now = datetime.now(timezone.utc)
            result = []
            for uid, ref, code in replacements:
                credential = ref.get(transaction=transaction).to_dict()
                if not credential or credential["expires_at"] <= now:
                    raise ValueError("만료되었거나 존재하지 않는 발급번호입니다.")
                result.append({"학급": credential["class_id"], "배부 표식": distribution_mark(uid),
                               "접속코드": code})
            for _, ref, code in replacements:
                transaction.update(ref, {"code_hash": code_digest(code)})
            return result

        return reissue(self.db.transaction())

    def claim_student_alias(self, uid: str, code_hash: str, alias: str) -> bool:
        if not self.verify_student_access(uid, code_hash):
            raise AuthorizationError("접속코드를 다시 입력해 주세요.")
        credential_ref = self._collection("student_access").document(uid)
        profile_ref = self._collection("users").document(uid)

        @self._firestore.transactional
        def claim(transaction):
            credential = credential_ref.get(transaction=transaction).to_dict()
            if not credential or credential["code_hash"] != code_hash or credential["expires_at"] <= datetime.now(timezone.utc):
                raise AuthorizationError("접속코드를 다시 입력해 주세요.")
            if credential.get("alias"):
                return credential["alias"] == alias
            class_id = credential["class_id"]
            if alias not in class_flower_aliases(self.settings.class_ids, class_id):
                raise ValueError("이 학급의 목록에서 꽃 별명을 선택해 주세요.")
            alias_ref = self._collection("student_aliases").document(f"{class_id}_{alias}")
            if alias_ref.get(transaction=transaction).exists:
                return False
            transaction.create(alias_ref, {"class_id": class_id, "alias": alias, "uid": uid})
            transaction.update(credential_ref, {"alias": alias})
            transaction.create(profile_ref, {
                "uid": uid, "role": "student", "display_name": alias,
                "class_id": class_id, "login_method": "access_code",
                "updated_at": self._firestore.SERVER_TIMESTAMP,
            })
            return True

        return claim(self.db.transaction())

    def _class_aliases(self, class_id: str) -> list[str]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        docs = self._collection("student_aliases").where(
            filter=FieldFilter("class_id", "==", class_id)
        ).stream()
        return sorted(doc.to_dict()["alias"] for doc in docs)

    def available_student_aliases(self, uid: str, code_hash: str) -> list[str]:
        credential = self.verify_student_access(uid, code_hash)
        if credential is None:
            raise AuthorizationError("접속코드를 다시 입력해 주세요.")
        occupied = set(self._class_aliases(credential["class_id"]))
        return [alias for alias in class_flower_aliases(self.settings.class_ids, credential["class_id"]) if alias not in occupied]

    def _class_teams_document(self, class_id: str, login_mode: str):
        collection = "student_teams" if login_mode == "access_code" else "student_teams_google"
        return self._collection(collection).document(class_id)

    def list_class_teams(self, teacher: AppIdentity, class_id: str) -> dict[str, Any]:
        require_role(teacher, "teacher")
        ref = self._class_teams_document(class_id, self.settings.student_login_mode)
        return (ref.get().to_dict() or {}).get("teams", {})

    def arrange_class_teams(self, teacher: AppIdentity, class_id: str) -> tuple[int, int]:
        require_role(teacher, "teacher")
        if class_id not in self.settings.class_ids:
            raise ValueError("등록된 학급을 선택해 주세요.")
        code_mode = self.settings.student_login_mode == "access_code"
        ref = self._class_teams_document(class_id, self.settings.student_login_mode)
        from google.cloud.firestore_v1.base_query import FieldFilter

        @self._firestore.transactional
        def arrange(transaction):
            teams = (ref.get(transaction=transaction).to_dict() or {}).get("teams", {})
            assigned = {uid for team in teams.values() for uid in team["member_uids"]}
            query = self._collection("users").where(filter=FieldFilter("class_id", "==", class_id))
            students = [(doc.id, doc.to_dict()) for doc in query.stream(transaction=transaction)
                        if doc.id not in assigned]
            if code_mode and students:
                refs = [self._collection("student_access").document(uid) for uid, _ in students]
                now = datetime.now(timezone.utc)
                active = {doc.id for doc in self.db.get_all(refs, transaction=transaction)
                          if doc.exists and doc.to_dict()["expires_at"] > now}
                students = [(uid, row) for uid, row in students if uid in active]
            eligible = sorted((row["display_name"], uid) for uid, row in students
                              if row.get("role") == "student" and row.get("display_name")
                              and record_uses_access_code(row) == code_mode
                              and (code_mode or row.get("student_number")))
            sizes = team_sizes(len(eligible))
            assigned_names = set(class_team_labels(self.settings.class_ids, class_id, teams).values())
            names = [name for name in class_team_names(self.settings.class_ids, class_id) if name not in assigned_names]
            if len(names) < len(sizes):
                raise ValueError("사용할 수 있는 모둠 이름이 부족합니다.")
            start = 0
            for name, size in zip(names, sizes):
                members = eligible[start:start + size]
                teams[name] = {"name": name, "member_uids": [uid for _, uid in members],
                               "aliases": [alias for alias, _ in members]}
                start += size
            if sizes:
                transaction.set(ref, {"teams": teams})
            return len(sizes), len(eligible) - start

        return arrange(self.db.transaction())

    def save_class_team(self, teacher: AppIdentity, class_id: str, name: str, member_uids: list[str]) -> None:
        require_role(teacher, "teacher")
        if class_id not in self.settings.class_ids:
            raise ValueError("등록된 학급을 선택해 주세요.")
        if not 4 <= len(member_uids) <= 6 or len(member_uids) != len(set(member_uids)):
            raise ValueError("모둠원은 서로 다른 학생 4~6명으로 지정해 주세요.")
        code_mode = self.settings.student_login_mode == "access_code"
        uid_pattern = r"[0-9a-f]{32}" if code_mode else r"[A-Za-z0-9_-]{1,128}"
        if not all(re.fullmatch(uid_pattern, uid) for uid in member_uids):
            raise ValueError("등록된 학생만 모둠에 넣을 수 있습니다.")
        team_ref = self._class_teams_document(class_id, self.settings.student_login_mode)
        collection = self._collection("student_access" if code_mode else "users")
        credentials = [collection.document(uid) for uid in member_uids]

        @self._firestore.transactional
        def save(transaction):
            teams = (team_ref.get(transaction=transaction).to_dict() or {}).get("teams", {})
            if name not in teams:
                available = set(class_team_names(self.settings.class_ids, class_id))
                available.difference_update(class_team_labels(self.settings.class_ids, class_id, teams).values())
                if name not in available:
                    raise ValueError("이 학급에서 아직 사용하지 않은 모둠 이름을 선택해 주세요.")
            for existing_name, existing in teams.items():
                if existing_name != name and set(member_uids).intersection(existing["member_uids"]):
                    raise ValueError(f"이미 {existing_name} 모둠에 속한 학생이 있습니다. 기존 모둠 편성을 먼저 확인해 주세요.")
            profiles = {doc.id: doc.to_dict() or {} for doc in self.db.get_all(credentials, transaction=transaction)}
            members = [profiles.get(uid, {}) for uid in member_uids]
            if any(member.get("class_id") != class_id for member in members):
                raise ValueError("같은 학급으로 등록된 학생만 모둠에 넣을 수 있습니다.")
            if code_mode:
                now = datetime.now(timezone.utc)
                if any(not m.get("alias") or m["expires_at"] <= now for m in members):
                    raise ValueError("꽃 별명을 등록한 활성 학생만 모둠에 넣을 수 있습니다.")
                names = [member["alias"] for member in members]
            else:
                if any(m.get("role") != "student" or record_uses_access_code(m) or not m.get("display_name")
                       or not m.get("student_number") for m in members):
                    raise ValueError("학번과 이름을 등록한 Google 학생만 모둠에 넣을 수 있습니다.")
                names = [member["display_name"] for member in members]
            teams[name] = {"name": name, "member_uids": member_uids, "aliases": names}
            transaction.set(team_ref, {"teams": teams})

        save(self.db.transaction())

    def get_student_team(self, identity: AppIdentity) -> dict[str, Any] | None:
        require_role(identity, "student")
        if not identity.class_id:
            return None
        login_mode = "access_code" if identity.uses_access_code else "google"
        ref = self._class_teams_document(identity.class_id, login_mode)
        teams = (ref.get().to_dict() or {}).get("teams", {})
        labels = class_team_labels(self.settings.class_ids, identity.class_id, teams)
        return next((
            {**team, "team_key": name, "name": labels[name]}
            for name, team in teams.items() if identity.uid in team["member_uids"]
        ), None)

    def _team_final_document(self, identity: AppIdentity, unit_name: str, team_name: str):
        fields = ["final_simulation", identity.class_id, unit_name, team_name]
        if not identity.uses_access_code:
            fields.append("google")
        key = json.dumps(fields, ensure_ascii=False)
        submission_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self._collection("submissions").document(submission_id)

    def get_team_final_receipt(self, identity: AppIdentity, unit_name: str, team_name: str) -> str | None:
        require_role(identity, "student")
        doc = self._team_final_document(identity, unit_name, team_name)
        record = doc.get().to_dict()
        if record and not invalid_saved_team_answer(record) and identity.uid in record.get("team_member_uids", []):
            return doc.id
        return None

    def _team_draft_document(self, identity, unit_name, team, revision=0):
        final = self._team_final_document(identity, unit_name, team.get("team_key", team["name"]))
        key = f"{final.id}-{revision}" if revision else final.id
        return self._collection("team_simulation_drafts").document(key)

    def _team_plan_document(self, identity, unit_name, team):
        draft = self._team_draft_document(identity, unit_name, team)
        members = json.dumps(sorted(team["member_uids"]))
        key = hashlib.sha256(f"{draft.id}:{members}".encode()).hexdigest()[:32]
        return self._collection("team_simulation_plans").document(key)

    def get_team_simulation_plan(self, identity: AppIdentity, unit_name: str) -> dict:
        team = self.get_student_team(identity)
        if not team:
            return {}
        return self._team_plan_document(identity, unit_name, team).get().to_dict() or {}

    def get_teacher_team_simulation_plan(self, teacher: AppIdentity, class_id: str, unit_name: str, team_key: str) -> dict:
        require_role(teacher, "teacher")
        if class_id not in self.settings.class_ids:
            raise ValueError("학급을 선택하세요.")
        teams = self.list_class_teams(teacher, class_id)
        if team_key not in teams:
            return {}
        scope = dataclasses.replace(teacher, class_id=class_id, login_method=self.settings.student_login_mode)
        team = {**teams[team_key], "team_key": team_key, "name": team_key}
        return self._team_plan_document(scope, unit_name, team).get().to_dict() or {}

    def confirm_team_representative(self, identity, unit_name, representative_uid):
        team = self.get_student_team(identity)
        if not team or not 4 <= len(team["member_uids"]) <= 6 or representative_uid not in team["member_uids"]:
            raise ValueError("현재 모둠원 중 한 명을 대표로 선택해 주세요.")
        ref = self._team_plan_document(identity, unit_name, team)

        @self._firestore.transactional
        def confirm(transaction):
            plan = ref.get(transaction=transaction).to_dict()
            if not plan:
                transaction.create(ref, {"representative_uid": representative_uid})
            elif plan["representative_uid"] != representative_uid:
                raise ValueError("모둠대표가 이미 확정되었습니다. 모둠 기록을 다시 확인해 주세요.")

        confirm(self.db.transaction())

    def change_team_representative(self, identity, unit_name, representative_uid, *, revision):
        team = self.get_student_team(identity)
        if not team or representative_uid not in team["member_uids"]:
            raise ValueError("현재 모둠원 중에서 새 대표를 선택하세요.")
        ref = self._team_plan_document(identity, unit_name, team)
        final = self._team_final_document(identity, unit_name, team.get("team_key", team["name"]))

        @self._firestore.transactional
        def change(transaction):
            plan = ref.get(transaction=transaction).to_dict() or {}
            submission = final.get(transaction=transaction).to_dict()
            if submission and not invalid_saved_team_answer(submission):
                raise ValueError("최종 제출된 모둠은 대표를 변경할 수 없습니다.")
            if not plan or plan.get("revision", 0) != revision:
                raise ValueError("대표가 이미 변경되었습니다. 모둠 기록을 다시 확인하세요.")
            if plan["representative_uid"] == representative_uid:
                raise ValueError("기존 대표와 다른 모둠원을 선택해 주세요.")
            transaction.set(ref, {"representative_uid": representative_uid, "revision": revision + 1})

        change(self.db.transaction())

    def choose_team_simulation_scenario(self, identity, unit_name, candidate, *, revision=0):
        from rag_pbl_single_agent import ScenarioCandidate

        scenario = ScenarioCandidate.model_validate(candidate).model_dump(mode="json")
        team = self.get_student_team(identity)
        if not team:
            raise PermissionError("모둠에 배정된 학생만 참여할 수 있습니다.")
        ref = self._team_plan_document(identity, unit_name, team)

        @self._firestore.transactional
        def choose(transaction):
            plan = ref.get(transaction=transaction).to_dict() or {}
            if plan.get("representative_uid") != identity.uid:
                raise PermissionError("확정된 모둠대표만 모둠 상황을 선택할 수 있습니다.")
            if plan.get("revision", 0) != revision:
                raise ValueError("대표가 변경되었습니다. 현재 모둠 상황을 다시 확인하세요.")
            if plan.get("scenario"):
                if plan["scenario"] != scenario:
                    raise ValueError("모둠 상황이 이미 확정되었습니다.")
                return
            transaction.update(ref, {"scenario": scenario})

        choose(self.db.transaction())

    def save_team_collaboration(self, identity, unit_name, answer, *, revision, shared=False, final=False):
        team = self.get_student_team(identity)
        if not team:
            raise PermissionError("편성된 모둠원만 답안을 작성할 수 있습니다.")
        answer = answer.strip()
        if ACCESS_CODE.search(answer) or len(answer) > 5000:
            raise ValueError("접속코드 없이 5,000자 이내로 작성하세요.")
        if shared:
            if issue := team_answer_issue(answer):
                raise ValueError(issue)
        elif not answer:
            raise ValueError("공동 답안에 반영할 의견을 작성하세요.")
        ref = self._team_plan_document(identity, unit_name, team)
        final_ref = self._team_final_document(identity, unit_name, team.get("team_key", team["name"]))

        @self._firestore.transactional
        def save(transaction):
            plan = ref.get(transaction=transaction).to_dict() or {}
            submission = final_ref.get(transaction=transaction).to_dict()
            if submission and not invalid_saved_team_answer(submission):
                raise ValueError("이 단원의 모둠 최종답안이 이미 제출되었습니다.")
            if plan.get("revision", 0) != revision or not plan.get("scenario"):
                raise ValueError("모둠 상황이 바뀌었습니다. 상황을 다시 확인하세요.")
            if final and not plan.get("shared_answer"):
                raise ValueError("먼저 모의상황실습에서 공동 초안을 공유하세요.")
            if shared:
                if plan.get("representative_uid") != identity.uid:
                    raise PermissionError("모둠대표가 공동 초안과 최종답안을 확정합니다.")
                transaction.update(ref, {"final_answer" if final else "shared_answer": answer})
            else:
                field = "final_suggestions" if final else "contributions"
                contributions = dict(plan.get(field) or {})
                contributions[identity.uid] = answer
                transaction.update(ref, {field: contributions})

        save(self.db.transaction())

    def get_team_draft(self, identity: AppIdentity, unit_name: str):
        team = self.get_student_team(identity)
        if team:
            plan = self._team_plan_document(identity, unit_name, team).get().to_dict() or {}
            revision = plan.get("revision", 0)
            draft = self._team_draft_document(identity, unit_name, team, revision).get().to_dict()
            if (draft and draft.get("member_uids") == team["member_uids"]
                    and (not plan or draft.get("representative_uid") == plan.get("representative_uid"))
                    and not invalid_saved_team_answer({"activity": "final_simulation", "reflection": draft.get("answer")})):
                return draft
        return None

    def save_team_draft(self, identity, unit_name, answer, audio, representative_uid, *, revision=0, video=None):
        team = self.get_student_team(identity)
        if not team or not 4 <= len(team["member_uids"]) <= 6 or representative_uid not in team["member_uids"]:
            raise ValueError("4~6명 모둠에서 대표자를 선택해 주세요.")
        plan = self._team_plan_document(identity, unit_name, team).get().to_dict() or {}
        if (identity.uid != representative_uid or plan.get("representative_uid") != representative_uid or not plan.get("scenario")
                or plan.get("revision", 0) != revision):
            raise ValueError("먼저 모둠대표와 공통 실습 상황을 확정해 주세요.")
        title = plan["scenario"]["title"]
        if issue := team_answer_issue(answer):
            raise ValueError(issue)
        if plan.get("final_answer") and plan["final_answer"] != answer.strip():
            raise ValueError("모둠 최종답안이 바뀌었습니다. 확정한 답안을 확인해 주세요.")
        filename, content_type, data = audio
        content_type = normalize_upload_type(filename, content_type)
        error = validate_upload(filename, content_type, len(data))
        if error or not content_type.startswith("audio/"):
            raise ValueError(error or "모둠 음성 파일을 첨부해 주세요.")
        videos = []
        if video is not None:
            video_name, supplied_type, video_data = video
            video_type = normalize_upload_type(video_name, supplied_type)
            error = validate_upload(video_name, supplied_type, len(video_data))
            if error or not video_type.startswith("video/"):
                raise ValueError(error or "모둠 영상은 MP4 또는 WebM을 선택하세요.")
            videos.append((video_name, video_type, video_data))
        ref = self._team_draft_document(identity, unit_name, team, revision)
        plan_ref = self._team_plan_document(identity, unit_name, team)
        uploads = [(filename, content_type, data), *videos]
        total_bytes = sum(len(contents) for _, _, contents in uploads)
        if total_bytes > MAX_SUBMISSION_BYTES:
            raise ValueError("한 번에 제출하는 첨부파일의 합계는 15 MB 이하여야 합니다.")
        self._reserve_upload_bytes(total_bytes)
        blobs = []
        stored_video = None

        @self._firestore.transactional
        def save(transaction):
            live_plan = plan_ref.get(transaction=transaction).to_dict() or {}
            previous = ref.get(transaction=transaction).to_dict()
            if live_plan != plan:
                raise ValueError("대표 또는 모둠 상황이 변경되었습니다. 다시 확인해 주세요.")
            if previous and not invalid_saved_team_answer({"activity": "final_simulation", "reflection": previous.get("answer")}):
                raise ValueError("모둠 답안과 녹음이 이미 저장되었습니다.")
            transaction.set(ref, {"member_uids": team["member_uids"], "representative_uid": representative_uid,
                                  "revision": revision, "answer": answer.strip()[:5000], "title": title[:200],
                                  "audio_path": blobs[0].name, "audio_name": "모둠녹음" + PurePosixPath(filename).suffix.lower(),
                                  "audio_type": content_type, "video": stored_video})

        try:
            for index, (name, mime, contents) in enumerate(uploads):
                blob = self.bucket.blob(self._storage_path(f"team-drafts/{ref.id}/{uuid.uuid4().hex}"))
                blob.upload_from_string(contents, content_type=mime)
                blobs.append(blob)
                if index == 1:
                    stored_video = {"path": blob.name, "name": "모둠영상" + PurePosixPath(name).suffix.lower(), "type": mime}
            save(self.db.transaction())
        except Exception:
            for blob in blobs:
                try:
                    blob.delete()
                except Exception:
                    pass
            raise

    def submit_team_draft(self, identity, unit_name):
        draft = self.get_team_draft(identity, unit_name)
        if not draft or draft["representative_uid"] != identity.uid:
            raise PermissionError("선택된 모둠대표만 교사에게 제출할 수 있습니다.")
        blob = self.bucket.blob(draft["audio_path"])
        files = [(draft["audio_name"], draft["audio_type"], blob.download_as_bytes())]
        if video := draft.get("video"):
            files.append((video["name"], video["type"], self.bucket.blob(video["path"]).download_as_bytes()))
        return self.create_submission(identity, {
            "activity": "final_simulation", "unit_name": unit_name, "simulation_title": draft["title"],
            "submission_type": "팀", "reflection": draft["answer"],
        }, files)

    def upsert_user_profile(self, identity: AppIdentity, profile: Mapping[str, Any]) -> None:
        require_role(identity, "student", "teacher", owner_uid=identity.uid)
        allowed = {
            "uid": identity.uid,
            "email": identity.email,
            "display_name": str(profile.get("display_name", identity.name)).strip()[:80],
            "role": identity.role,
            "class_id": str(profile.get("class_id", identity.class_id)).strip()[:30],
            "student_number": str(profile.get("student_number", identity.student_number)).strip()[:30],
            "updated_at": self._firestore.SERVER_TIMESTAMP,
        }
        self._collection("users").document(identity.uid).set(allowed, merge=True)

    def register_code_student_profile(self, identity: AppIdentity) -> None:
        require_role(identity, "student")
        if not identity.uses_access_code:
            raise PermissionError("접속코드 학생만 등록할 수 있습니다.")
        self._collection("users").document(identity.uid).set({
            "uid": identity.uid, "display_name": identity.name, "class_id": identity.class_id,
            "role": "student", "login_method": "access_code",
        }, merge=True)

    def register_google_student(self, identity: AppIdentity) -> None:
        require_role(identity, "student")
        if self.settings.student_login_mode != "google" or self.settings.classroom_cohort != PRODUCTION_GOOGLE_CLASSROOM:
            raise AuthorizationError("Google 학생 등록을 지원하는 수업이 아닙니다.")
        if (not identity.email or identity.uses_access_code or identity.class_id not in self.settings.class_ids
                or not identity.student_number.strip() or not identity.name.strip()):
            raise ValueError("학급, 이름, 학번을 확인해 주세요.")
        profile = self._collection("users").document(identity.uid)

        @self._firestore.transactional
        def register(transaction):
            previous = profile.get(transaction=transaction).to_dict() or {}
            if previous.get("flower_alias"):
                return
            available = self._available_alias_refs(identity.class_id, transaction)
            if not available:
                raise ValueError("이 학급의 등록 정원이 찼습니다. 선생님께 문의하세요.")
            alias, alias_ref = available[0]
            transaction.create(alias_ref, {"class_id": identity.class_id, "alias": alias, "uid": identity.uid})
            transaction.set(profile, {
                "uid": identity.uid, "role": "student", "login_method": "google",
                "class_id": identity.class_id, "student_number": identity.student_number.strip()[:30],
                "roster_name": identity.name.strip()[:40], "display_name": alias, "flower_alias": alias,
                "updated_at": self._firestore.SERVER_TIMESTAMP,
            }, merge=True)

        register(self.db.transaction())

    def _learning_document(self, identity: AppIdentity, unit: str):
        unit_key = hashlib.sha256(unit.encode("utf-8")).hexdigest()[:20]
        return self._collection("learning_sessions").document(f"{identity.uid}_{unit_key}")

    def get_learning_snapshot(self, identity: AppIdentity, unit: str) -> dict[str, Any]:
        require_role(identity, "student")
        return self._learning_document(identity, unit).get().to_dict() or {}

    def get_student_mission_standings(self, identity: AppIdentity, unit: str) -> list[dict]:
        from google.cloud.firestore_v1.base_query import FieldFilter
        from mission_standings import mission_standings, standings_table
        from quest_data import UNIT_CATALOG

        require_role(identity, "student")
        if identity.class_id not in self.settings.class_ids or unit not in UNIT_CATALOG:
            return []
        query = self._collection("learning_sessions").where(filter=FieldFilter("class_id", "==", identity.class_id))
        query = query.where(filter=FieldFilter("hq_selected_unit", "==", unit)).select(
            ["student_uid", "hq_selected_unit", "hq_submissions"]
        )
        rankings = mission_standings((doc.to_dict() for doc in query.stream(timeout=12)), unit)
        return standings_table(rankings, current_uid=identity.uid)

    def save_learning_snapshot(self, identity: AppIdentity, snapshot: Mapping[str, Any]) -> None:
        require_role(identity, "student")
        payload = dict(_json_safe(snapshot))
        payload["student_uid"] = identity.uid
        payload["updated_at"] = self._firestore.SERVER_TIMESTAMP
        self._learning_document(identity, str(snapshot["hq_selected_unit"])).set(payload)

    def create_submission(
        self,
        identity: AppIdentity,
        metadata: Mapping[str, Any],
        files: list[tuple[str, str, bytes]],
    ) -> str:
        require_role(identity, "student", owner_uid=identity.uid)
        verified_files = []
        for filename, supplied_type, data in files:
            content_type = normalize_upload_type(filename, supplied_type)
            error = validate_upload(filename, supplied_type, len(data))
            if error:
                raise ValueError(error)
            if identity.uses_flower_alias:
                extension = PurePosixPath(filename).suffix.lower()
                filename = f"{identity.name}_첨부{len(verified_files) + 1}{extension}"
            verified_files.append((filename, content_type, data))
        upload_bytes = sum(len(data) for _, _, data in verified_files)
        if upload_bytes > MAX_SUBMISSION_BYTES:
            raise ValueError("한 번에 제출하는 첨부파일의 합계는 15 MB 이하여야 합니다.")
        reflection = str(metadata.get("reflection", "")).strip()
        if ACCESS_CODE.search(reflection) or ACCESS_CODE.search(str(metadata.get("unit_name") or "")):
            raise ValueError("답안에 접속코드를 입력하지 마세요.")
        submission_type = str(metadata.get("submission_type", "개인"))
        team_members = ""
        team_name = ""
        team = None
        if submission_type == "팀":
            team = self.get_student_team(identity)
            if team is None:
                raise ValueError("교사가 모둠을 편성한 뒤 팀 자료를 제출할 수 있습니다.")
            team_name = team["name"]
            team_members = ", ".join(team["aliases"])
        final_simulation = metadata.get("activity") == "final_simulation"
        if submission_type not in {"개인", "팀"} or (submission_type == "팀" and not team_members):
            raise ValueError("교사가 편성한 모둠 명단을 확인해 주세요.")
        if not reflection and not verified_files:
            raise ValueError("성찰 내용을 작성하거나 파일을 추가해 주세요.")
        if final_simulation and (
            submission_type != "팀" or not team_name or not reflection
            or not any(mime.startswith("audio/") for _, mime, _ in verified_files)
        ):
            raise ValueError("최종 제출에는 모둠명, 팀 답안과 음성 파일이 필요합니다.")
        if final_simulation and getattr(self, "_cohort_root", None) is not None:
            if issue := team_answer_issue(reflection):
                raise ValueError(issue)
        unit_name = str(metadata.get("unit_name", ""))[:200]
        shared_final = bool(team and final_simulation)
        individual_missions = metadata.get("activity") == "individual_missions"
        attempt_id = uuid.uuid4().hex
        if shared_final:
            team_key = team.get("team_key", team_name)
            doc = self._team_final_document(identity, unit_name, team_key)
            submission_id = doc.id
            previous = doc.get().to_dict()
            if previous and not invalid_saved_team_answer(previous):
                if identity.uid in previous.get("team_member_uids", []):
                    return submission_id
                raise ValueError("이 모둠의 해당 단원 제출이 이미 있습니다. 교사에게 확인해 주세요.")
            draft = self.get_team_draft(identity, unit_name)
            if not draft or draft["representative_uid"] != identity.uid or draft["answer"] != reflection:
                raise PermissionError("선택된 모둠대표만 확정한 답안을 제출할 수 있습니다.")
            storage_id = f"{submission_id}/{attempt_id}"
        elif individual_missions:
            submission_id = hashlib.sha256(f"individual_missions:{identity.uid}:{unit_name}".encode()).hexdigest()[:32]
            doc = self._collection("submissions").document(submission_id)
            if doc.get().exists:
                return submission_id
            storage_id = f"{submission_id}/{attempt_id}"
        else:
            submission_id = storage_id = attempt_id
            doc = self._collection("submissions").document(submission_id)
        stored_files: list[dict[str, Any]] = []
        uploaded_blobs = []

        def discard_uploads():
            for blob in uploaded_blobs:
                try:
                    blob.delete()
                except Exception:
                    pass

        try:
            self._reserve_upload_bytes(upload_bytes)
            for index, (filename, content_type, data) in enumerate(verified_files, start=1):
                path = self._storage_path(
                    f"classes/{identity.class_id}/students/{identity.uid}/"
                    f"submissions/{storage_id}/{index:02d}_{safe_storage_name(filename)}"
                )
                blob = self.bucket.blob(path)
                blob.upload_from_string(data, content_type=content_type)
                uploaded_blobs.append(blob)
                stored_files.append({
                    "name": filename,
                    "content_type": content_type,
                    "size": len(data),
                    "storage_path": f"gs://{self.bucket.name}/{path}",
                })
        except Exception:
            discard_uploads()
            raise

        payload = {
            "submission_id": submission_id,
            "student_uid": identity.uid,
            "student_name": identity.name,
            "class_id": identity.class_id,
            "unit_name": unit_name,
            "submission_type": submission_type,
            "team_members": team_members[:500],
            "team_name": team_name[:80],
            "simulation_title": str(metadata.get("simulation_title", ""))[:200],
            "activity": "final_simulation" if final_simulation else "individual_missions" if individual_missions else "attachment",
            "reflection": reflection[:5000],
            "status": "submitted",
            "files": stored_files,
            "teacher_feedback": "",
            "rubric_score": None,
            "submitted_at": self._firestore.SERVER_TIMESTAMP,
            "updated_at": self._firestore.SERVER_TIMESTAMP,
        }
        if identity.uses_access_code:
            payload["login_method"] = "access_code"
        elif not identity.uses_flower_alias:
            payload.update(student_email=identity.email, student_number=identity.student_number)
        if team:
            payload["team_member_uids"] = team["member_uids"]
        if shared_final and getattr(self, "_cohort_root", None) is not None:
            plan_ref = self._team_plan_document(identity, unit_name, team)
            archive = doc.collection("previous_attempts").document(attempt_id)

            @self._firestore.transactional
            def finalize(transaction):
                active = doc.get(transaction=transaction).to_dict()
                plan = plan_ref.get(transaction=transaction).to_dict()
                if active and not invalid_saved_team_answer(active):
                    if identity.uid not in active.get("team_member_uids", []):
                        raise ValueError("이미 제출된 모둠 기록이 있습니다.")
                    return False
                if plan and (plan.get("representative_uid") != identity.uid
                             or plan.get("revision", 0) != draft.get("revision", 0)):
                    raise ValueError("대표가 변경되었습니다. 새 상황의 답안을 제출해 주세요.")
                if active:
                    transaction.create(archive, active)
                transaction.set(doc, payload)
                return True

            try:
                if not finalize(self.db.transaction()):
                    discard_uploads()
            except ValueError:
                discard_uploads()
                raise
        elif shared_final or individual_missions:
            from google.api_core.exceptions import AlreadyExists

            try:
                doc.create(payload)
            except AlreadyExists:
                discard_uploads()
                if shared_final and self.get_team_final_receipt(identity, unit_name, team_key) is None:
                    raise ValueError("이 모둠의 해당 단원 제출이 이미 있습니다. 교사에게 확인해 주세요.")
        else:
            doc.set(payload)
        return submission_id

    def list_student_submissions(self, identity: AppIdentity) -> list[dict[str, Any]]:
        require_role(identity, "student", owner_uid=identity.uid)
        from google.cloud.firestore_v1.base_query import FieldFilter

        collection = self._collection("submissions")
        own = collection.where(filter=FieldFilter("student_uid", "==", identity.uid)).stream()
        records = {item.id: item.to_dict() for item in own}
        shared = collection.where(filter=FieldFilter("team_member_uids", "array_contains", identity.uid)).stream()
        records.update({item.id: item.to_dict() for item in shared})
        return list(records.values())

    def list_teacher_dashboard(self, identity: AppIdentity) -> dict[str, list[dict[str, Any]]]:
        require_role(identity, "teacher")
        users = [item.to_dict() for item in self._collection("users").stream()]
        sessions = [item.to_dict() for item in self._collection("learning_sessions").stream()]
        submissions = [item.to_dict() for item in self._collection("submissions").stream()]
        return {"users": users, "sessions": sessions, "submissions": submissions}

    def _attendance_document(self, teacher, class_id, day):
        require_role(teacher, "teacher")
        if class_id not in self.settings.class_ids:
            raise ValueError("학급을 선택하세요.")
        key = hashlib.sha256(f"{self.settings.student_login_mode}:{class_id}:{day.isoformat()}".encode()).hexdigest()
        return self._collection("class_attendance").document(key)

    def get_class_absences(self, teacher, class_id, day):
        record = self._attendance_document(teacher, class_id, day).get().to_dict()
        return set(record["absent_uids"]) if record else None

    def save_class_absences(self, teacher, class_id, day, absent_uids):
        self._attendance_document(teacher, class_id, day).set({
            "class_id": class_id, "date": day.isoformat(), "absent_uids": sorted(set(absent_uids)),
            "updated_at": self._firestore.SERVER_TIMESTAMP,
        })

    def save_teacher_feedback(
        self,
        identity: AppIdentity,
        submission_id: str,
        score: int,
        feedback: str,
        status: str,
        *,
        rubric_scores: Mapping[str, int] | None = None,
    ) -> None:
        require_role(identity, "teacher")
        if status not in {"reviewing", "revision_requested", "evaluated"}:
            raise ValueError("허용되지 않은 평가 상태입니다.")
        reference = self._collection("submissions").document(submission_id)
        is_lead = identity.email.strip().casefold() == LEAD_TEACHER_EMAIL
        if status == "evaluated" and not is_lead:
            raise PermissionError("대표교사만 최종 점수를 반영할 수 있습니다.")

        @self._firestore.transactional
        def save(transaction):
            saved = reference.get(transaction=transaction).to_dict()
            if not saved:
                raise ValueError("평가할 제출물을 찾을 수 없습니다.")
            if invalid_saved_team_answer(saved):
                raise ValueError("모둠 답안을 다시 제출한 뒤 평가할 수 있습니다.")
            if saved.get("status") == "evaluated" and not is_lead:
                raise PermissionError("확정된 평가는 대표교사만 수정할 수 있습니다.")
            total = score
            rubric_details = None
            if rubric_scores is not None:
                rubric_id = rubric_for_submission(saved)
                scores = validate_rubric_scores(rubric_id, rubric_scores)
                total = sum(scores.values())
                rubric_details = {"id": rubric_id, "scores": scores}
            if not 0 <= total <= 100:
                raise ValueError("평가 점수는 0~100점이어야 합니다.")
            transaction.update(reference, {
                "rubric_score": int(total),
                "rubric_details": rubric_details,
                "teacher_feedback": feedback.strip()[:5000],
                "status": status,
                "teacher_uid": identity.uid,
                "teacher_name": identity.name,
                "teacher_email": identity.email,
                "evaluated_at": self._firestore.SERVER_TIMESTAMP,
                "updated_at": self._firestore.SERVER_TIMESTAMP,
            })

        save(self.db.transaction())

    def signed_download_url(self, identity: AppIdentity, storage_path: str) -> str:
        require_role(identity, "teacher")
        return self._sign_submission_file(storage_path)

    def submission_file_url(self, identity: AppIdentity, submission_id: str, index: int) -> str:
        require_role(identity, "student", "teacher")
        if not re.fullmatch(r"[0-9a-f]{32}", submission_id) or type(index) is not int or index < 0:
            raise ValueError("첨부파일을 다시 선택해 주세요.")
        record = self._collection("submissions").document(submission_id).get().to_dict()
        if not record or (identity.role == "student" and identity.uid != record.get("student_uid")
                          and identity.uid not in record.get("team_member_uids", [])):
            raise AuthorizationError("내 제출 또는 소속 모둠의 첨부파일만 열 수 있습니다.")
        files = record.get("files") or []
        if index >= len(files):
            raise ValueError("첨부파일을 찾을 수 없습니다.")
        return self._sign_submission_file(files[index]["storage_path"])

    def _sign_submission_file(self, storage_path: str) -> str:
        prefix = f"gs://{self.bucket.name}/"
        if not storage_path.startswith(prefix):
            raise ValueError("잘못된 Storage 경로입니다.")
        path = storage_path.removeprefix(prefix)
        if not path.startswith(self._storage_path("classes/")):
            raise ValueError("현재 수업의 제출 파일만 열 수 있습니다.")
        blob = self.bucket.blob(path)
        return blob.generate_signed_url(expiration=timedelta(minutes=10), method="GET")


def get_backend(settings: FirebaseSettings | None = None) -> FirebaseBackend:
    from professor_review import ReadOnlyClassroom, review_session

    backend = FirebaseBackend(settings or load_firebase_settings())
    return ReadOnlyClassroom(backend) if review_session() else backend


def current_identity() -> AppIdentity | None:
    raw = st.session_state.get("hq_identity")
    if not isinstance(raw, Mapping):
        return None
    required = ("uid", "name", "role")
    if not all(raw.get(key) for key in required):
        return None
    return AppIdentity(
        uid=str(raw["uid"]),
        email=str(raw.get("email", "")),
        name=str(raw["name"]),
        role=str(raw["role"]),
        class_id=str(raw.get("class_id", "")),
        student_number=str(raw.get("student_number", "")),
        access_number=str(raw.get("access_number", "")),
        login_method=str(raw.get("login_method", "google")),
        flower_alias_only=bool(raw.get("flower_alias_only", False)),
    )


def _user_value(key: str, default: str = "") -> str:
    try:
        value = getattr(st.user, key, None)
        if value is None and hasattr(st.user, "get"):
            value = st.user.get(key, default)
        return str(value or default)
    except Exception:
        return default


def sign_out_student_code() -> None:
    cohort = st.session_state.get("hq_classroom_cohort")
    st.session_state.clear()
    if cohort is not None:
        st.session_state["hq_classroom_cohort"] = cohort


@cache
def _school_emblem_uri() -> str:
    # Emblem reused from the HEALTH QUEST presentation demo.
    return "data:image/png;base64," + b64encode(Path(__file__).with_name("school_emblem.png").read_bytes()).decode("ascii")


def _render_login_landing(settings: FirebaseSettings) -> None:
    st.html(Path(__file__).with_name("login_landing.css"))
    with st.container(key="hq_login_landing"):
        intro, entry = st.columns(2, gap=None, vertical_alignment="top")
        with intro:
            st.html(f"""
                <section class="hq-login-hero">
                  <div class="hq-login-brand">
                    <img src="{_school_emblem_uri()}" alt="서울의료보건고등학교 교표" width="65" height="65">
                    <div><strong>HEALTH QUEST</strong><span>서울의료보건고등학교</span></div>
                  </div>
                  <h1><span>간호탐구</span> <span>PBL수업</span></h1>
                  <p>간호 미션을 풀고, 모의상황에서 모둠과 함께 판단 근거를 나누고 실습하세요.</p>
                </section>
            """)
        with entry.container(key="hq_login_panel"):
            st.header("수업공간 입장", anchor=False)
            student_tab, teacher_tab = st.tabs(["학생", "교사"])
            _render_login_options(settings, student_tab, teacher_tab)


def _render_login_options(settings, student_tab, teacher_tab) -> None:
    with student_tab:
        if settings.student_login_mode == "access_code":
            st.caption("새 수업에서 받은 개인 접속코드를 입력하세요.")
            with st.form("student_access_login", clear_on_submit=True, border=False):
                code = st.text_input("개별 접속코드", type="password", max_chars=35, placeholder="개인 접속코드 입력")
                submitted = st.form_submit_button("학생 로그인", type="primary", width="stretch")
            if submitted:
                submitted_hash = code_digest(code)
                try:
                    match = get_backend(settings).find_student_access(submitted_hash) if submitted_hash else None
                except Exception:
                    st.error("접속코드를 확인하지 못했습니다. 잠시 뒤 다시 시도해 주세요.")
                else:
                    if not match or match[1]["expires_at"] <= datetime.now(timezone.utc):
                        st.error("접속코드가 올바르지 않거나 사용 기간이 끝났습니다.")
                    else:
                        sign_out_student_code()
                        st.session_state["hq_access_credentials"] = (match[0], submitted_hash)
                        st.rerun()
        else:
            st.write("학생은 학교에서 안내받은 Google 계정으로 들어갑니다.")
            if st.button("Google 계정으로 학생 로그인", type="primary", width="stretch"):
                st.login("google")
    with teacher_tab:
        st.write("교사는 등록된 Google 계정으로 들어갑니다.")
        if st.button("Google 계정으로 교사 로그인", type="primary", width="stretch"):
            st.login("google")


def require_authenticated_identity(settings: FirebaseSettings) -> AppIdentity | None:
    """Open a verified teacher or student session according to the deployment settings."""
    if not settings.enabled:
        st.session_state["hq_firebase_mode"] = False
        st.session_state.pop("hq_identity", None)
        return None

    st.session_state["hq_firebase_mode"] = True
    try:
        logged_in = bool(st.user.is_logged_in)
    except Exception:
        logged_in = False
    if not logged_in:
        if settings.student_login_mode != "access_code" and st.session_state.get("hq_access_credentials"):
            sign_out_student_code()
        if settings.student_login_mode == "access_code" and st.session_state.get("hq_access_credentials"):
            uid, code_hash = st.session_state["hq_access_credentials"]
            try:
                backend = get_backend(settings)
                credential = backend.verify_student_access(uid, code_hash)
            except Exception:
                st.error("학생 접속 정보를 확인하지 못했습니다. 잠시 뒤 다시 시도해 주세요.")
                st.stop()
            if credential:
                if not credential.get("alias"):
                    st.title("나의 꽃 별명 선택")
                    st.button("접속코드 로그아웃", on_click=sign_out_student_code)
                    try:
                        aliases = backend.available_student_aliases(uid, code_hash)
                    except Exception:
                        st.error("별명 목록을 불러오지 못했습니다. 다시 접속해 주세요.")
                        st.stop()
                    if not aliases:
                        st.warning("사용 가능한 꽃 별명이 없습니다. 선생님에게 알려 주세요.")
                        st.stop()
                    with st.form("claim_student_alias"):
                        alias = st.selectbox("꽃 별명", aliases)
                        chosen = st.form_submit_button("이 별명으로 시작", type="primary")
                    if chosen:
                        try:
                            if backend.claim_student_alias(uid, code_hash, alias):
                                st.rerun()
                            st.warning("방금 사용된 별명입니다. 다른 별명을 선택해 주세요.")
                        except Exception:
                            st.error("별명을 저장하지 못했습니다. 다시 시도해 주세요.")
                    st.stop()
                identity = AppIdentity(
                    uid=uid, email="", name=credential["alias"], role="student",
                    class_id=credential["class_id"], login_method="access_code",
                )
                profile_key = (uid, identity.name)
                if st.session_state.get("hq_code_registered_uid") != profile_key:
                    try:
                        backend.register_code_student_profile(identity)
                    except Exception:
                        st.error("학생의 접속 기록을 등록하지 못했습니다. 다시 접속해 주세요.")
                        st.stop()
                    st.session_state["hq_code_registered_uid"] = profile_key
                st.session_state["hq_identity"] = identity.as_dict()
                st.session_state["hq_student_label"] = identity.name
                return identity
            sign_out_student_code()
            st.warning("접속코드가 교체됐거나 만료되었습니다. 사용 가능한 코드를 입력해 주세요.")
        else:
            st.session_state.pop("hq_identity", None)
        _render_login_landing(settings)
        st.stop()

    email = _user_value("email").strip().casefold()
    uid = _user_value("sub") or _user_value("id")
    name = _user_value("name") or email.split("@", 1)[0]
    if not email or not uid or _user_value("email_verified").casefold() != "true":
        st.error("Google 로그인 정보에서 이메일 또는 사용자 ID를 확인할 수 없습니다.")
        st.button("로그아웃", on_click=st.logout)
        st.stop()

    old_identity = current_identity()
    role = resolve_role(email, settings.teacher_emails)
    if role == "student" and settings.student_login_mode == "access_code":
        st.session_state.pop("hq_identity", None)
        st.warning("학생은 선생님에게 받은 개별 접속코드로 로그인하세요.")
        st.button("Google 로그아웃", on_click=st.logout)
        st.stop()
    if old_identity and (old_identity.uid != uid or old_identity.role != role):
        for key in list(st.session_state):
            del st.session_state[key]
    st.session_state["hq_firebase_mode"] = True
    provisional = AppIdentity(uid=uid, email=email, name=name, role=role)
    try:
        backend = get_backend(settings)
        profile = backend.get_user_profile(uid) or {}
    except Exception as exc:
        st.error("Firebase 서버 연결 설정을 확인해 주세요.")
        st.caption(f"오류 유형: {type(exc).__name__}")
        if isinstance(exc, FirebaseConfigurationError):
            st.caption(str(exc))
        if st.button("Firebase 연결 다시 시도"):
            st.rerun()
        st.stop()

    if role == "teacher":
        identity = provisional
        st.session_state.pop("hq_access_credentials", None)
        backend.upsert_user_profile(identity, {"display_name": name})
    else:
        flower_mode = settings.classroom_cohort == PRODUCTION_GOOGLE_CLASSROOM
        class_id = str(profile.get("class_id", ""))
        student_number = str(profile.get("student_number", ""))
        display_name = str(profile.get("display_name", name))
        flower_alias = str(profile.get("flower_alias") or "")
        if not class_id or not student_number or (flower_mode and not flower_alias):
            st.header("학생 정보 등록", icon=":material/badge:")
            st.write("처음 한 번만 학급과 학번을 등록합니다. 이후 학습기록은 이 계정에 연결됩니다.")
            if flower_mode:
                st.caption("등록 후 꽃별명이 자동 배정됩니다. 학습 활동과 모둠에서는 꽃별명을 사용합니다.")
            with st.form("student_profile_form"):
                entered_name = st.text_input("이름", value=str(profile.get("roster_name") or display_name), max_chars=40)
                selected_class = st.selectbox("학급", settings.class_ids)
                entered_number = st.text_input("학번", placeholder="예: 2101", max_chars=30)
                saved = st.form_submit_button("학생 정보 저장", type="primary", use_container_width=True)
            if saved:
                if not entered_name.strip() or not entered_number.strip():
                    st.error("이름과 학번을 입력해 주세요.")
                else:
                    identity = AppIdentity(
                        uid=uid,
                        email=email,
                        name=entered_name.strip(),
                        role="student",
                        class_id=selected_class,
                        student_number=entered_number.strip(),
                    )
                    try:
                        if flower_mode:
                            backend.register_google_student(identity)
                        else:
                            backend.upsert_user_profile(identity, identity.as_dict())
                    except ValueError as exc:
                        st.error(str(exc))
                    except Exception:
                        st.error("학생 정보를 등록하지 못했습니다. 다시 시도해 주세요.")
                    else:
                        st.rerun()
            st.stop()
        identity = AppIdentity(
            uid=uid,
            email="" if flower_mode else email,
            name=flower_alias if flower_mode else display_name,
            role="student",
            class_id=class_id,
            student_number="" if flower_mode else student_number,
            flower_alias_only=flower_mode,
        )

    st.session_state["hq_identity"] = identity.as_dict()
    if identity.role == "student":
        st.session_state["hq_student_label"] = f"{identity.student_number} {identity.name}".strip()
    return identity


def persist_current_learning_state(settings: FirebaseSettings, identity: AppIdentity | None) -> None:
    if not settings.enabled or identity is None or identity.role != "student":
        return
    snapshot = build_learning_snapshot(identity)
    if not any(snapshot.get(key) for key in ("hq_unit_questions", "hq_submissions", "ragpbl_discovery")):
        return
    if snapshot["hq_selected_unit"] != st.session_state.get("hq_loaded_unit"):
        return
    serialized = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    if st.session_state.get("hq_last_firebase_snapshot_hash") == digest:
        return
    try:
        get_backend(settings).save_learning_snapshot(identity, snapshot)
        st.session_state["hq_last_firebase_snapshot_hash"] = digest
        st.session_state["hq_firebase_sync_error"] = ""
    except Exception as exc:
        st.session_state["hq_firebase_sync_error"] = type(exc).__name__


def persist_learning_now() -> None:
    if st.session_state.get("hq_firebase_mode"):
        persist_current_learning_state(load_firebase_settings(), current_identity())


def restore_learning_unit(settings: FirebaseSettings, identity: AppIdentity) -> None:
    from rag_pbl_single_agent import DiscoveryResult, PBLReview

    unit = st.session_state["hq_selected_unit"]
    if st.session_state.get("hq_loaded_unit") == unit:
        return
    try:
        record = get_backend(settings).get_learning_snapshot(identity, unit)
    except Exception as exc:
        st.session_state["hq_firebase_sync_error"] = type(exc).__name__
        st.error("저장된 학습기록을 불러오지 못했습니다. 연결이 복구되면 다시 시도해 주세요.")
        if st.button("학습기록 다시 불러오기"):
            st.rerun()
        st.stop()

    for key in list(st.session_state):
        if key.startswith(("ragpbl_", "rat_", "radio_")):
            del st.session_state[key]
    for key in ("hq_submissions", "hq_reflections", "hq_scenarios_generated"):
        st.session_state[key] = record.get(key) or {}
    for key in ("hq_unit_questions", "hq_growth_log", "hq_earned_badges", "hq_rewarded_keys"):
        st.session_state[key] = record.get(key) or []
    st.session_state["hq_xp"] = record.get("hq_xp") or 0
    st.session_state["hq_final_submission_id"] = record.get("hq_final_submission_id") or ""
    if record.get("hq_selected_scenario_id"):
        st.session_state["hq_selected_scenario_id"] = record["hq_selected_scenario_id"]
    if record.get("ragpbl_discovery") or record.get("ragpbl_shared_scenario"):
        st.session_state["ragpbl_last_unit"] = unit
        for key in LEARNING_KEYS:
            if key.startswith("ragpbl_") and key in record:
                st.session_state[key] = record[key]
        if record.get("ragpbl_discovery"):
            st.session_state["ragpbl_discovery"] = DiscoveryResult.model_validate(record["ragpbl_discovery"])
        if record.get("ragpbl_review"):
            st.session_state["ragpbl_review"] = PBLReview.model_validate(record["ragpbl_review"])
        st.session_state["ragpbl_saved_answer"] = {
            key: record[key] for key in SIMULATION_ANSWER_KEYS if key in record
        }
    st.session_state["hq_loaded_unit"] = unit
    st.session_state["hq_firebase_sync_error"] = ""
