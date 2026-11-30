"""Checks shared by the mission room, simulation, and assessment views."""

import re
import unicodedata
from difflib import SequenceMatcher

ORIGINAL_WORK_WARNING = "본인이 직접 생각하고 판단한 내용을 기록하세요"
ACCESS_CODE = re.compile(r"(?<![A-Z0-9])[A-Z2-9]{5}(?:\s*[-–—]\s*[A-Z2-9]{5}){3}(?![A-Z0-9])", re.IGNORECASE)


def redact_access_codes(text):
    return ACCESS_CODE.sub("[접속코드 숨김]", str(text or ""))


def normalized_answer(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def copied_example(text, examples):
    submitted = normalized_answer(text)
    if len(submitted) < 10:
        return False
    return any(SequenceMatcher(None, submitted, candidate).ratio() >= 0.9
               for example in examples if (candidate := normalized_answer(example)))


def team_answer_issue(text):
    clean = str(text or "")
    if ACCESS_CODE.search(clean):
        return "답안에 접속코드를 입력하지 마세요."
    if len(re.findall(r"[가-힣A-Za-z]", clean)) < 12 or len(normalized_answer(clean)) < 18:
        return "관찰한 단서, 모둠이 합의한 행동, 그 이유를 문장으로 작성하세요."
    return ""


def displayed_submission_answer(record):
    answer = record.get("reflection") or ""
    if invalid_saved_team_answer(record):
        return "미작성 · 모둠 최종 답안 보완 필요"
    return redact_access_codes(answer)


def invalid_saved_team_answer(record):
    if not record or record.get("activity") != "final_simulation":
        return False
    text = record.get("reflection") or ""
    return not normalized_answer(text) or (
        bool(ACCESS_CODE.search(text)) and len(normalized_answer(ACCESS_CODE.sub("", text))) < 18
    )
