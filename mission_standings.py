"""Rank mission achievements without using teacher evaluation scores."""

from quest_data import UNIT_CATALOG


def mission_standings(sessions, unit):
    if unit not in UNIT_CATALOG:
        return []
    missions = {
        mission["id"]
        for scenario in UNIT_CATALOG[unit]["scenarios"]
        for mission in scenario["missions"]
    }
    entries = []
    for row in sessions:
        uid = row.get("student_uid")
        if not uid or row.get("hq_selected_unit") != unit:
            continue
        completed = []
        first_tries = 0
        for mission_id, answer in (row.get("hq_submissions") or {}).items():
            if mission_id not in missions or not isinstance(answer, dict):
                continue
            first_pass = answer.get("first_passed_at")
            if not first_pass and not (answer.get("is_correct") and len(str(answer.get("rationale") or "").strip()) >= 10):
                continue
            completed.append(first_pass or answer.get("submitted_at") or "")
            first_tries += int(answer.get("first_pass_attempt", answer.get("attempts")) == 1)
        if completed:
            timing = max(completed) if all(completed) else "\uffff"
            entries.append(((-len(completed), -first_tries, timing), uid))
    result = []
    previous = None
    rank = 0
    for index, (key, uid) in enumerate(sorted(entries), start=1):
        if key != previous:
            rank = index
        result.append({"uid": uid, "순위": rank, "통과": -key[0], "첫 시도 통과": -key[1]})
        previous = key
    return result


def standings_table(entries, *, current_uid=None, labels=None):
    """Public student view displays only the viewer's row and anonymous classmates."""
    visible = entries if labels is not None else entries[:5]
    if current_uid and all(row["uid"] != current_uid for row in visible):
        visible = [*visible, *(row for row in entries if row["uid"] == current_uid)]
    return [
        {
            "순위": row["순위"],
            "학생": (labels.get(row["uid"], "별명 미선택") if labels is not None
                   else "나" if row["uid"] == current_uid else "같은 반 학생"),
            "통과": row["통과"],
            "첫 시도 통과": row["첫 시도 통과"],
        }
        for row in visible
    ]
