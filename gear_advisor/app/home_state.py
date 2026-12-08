"""Small home-page snapshot: no inventory parsing or report work at startup."""

import json


def read_overview_file(path):
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return snapshot if isinstance(snapshot, dict) else {}


def queue_snapshot(report):
    from src.roi_report import gear_label
    from .advice import decision_badge

    picks = []
    for row in report["recommended"][:3]:
        action, tone = decision_badge(row["decision"])
        picks.append({"id": row["queue_id"], "slot": row["slot"], "title": gear_label(row),
                      "action": action, "tone": tone, "reason": row["decision"]["reason"]})
    return {"updated_at": report["meta"]["updated_at"], "total": len(report["recommended"]),
            "unfinished": len(report["unfinished"]), "slot_counts": report["slot_counts"], "top_picks": picks}


def _cached_queue(path, updated_at):
    queue = read_overview_file(path)
    if queue.get("updated_at") != updated_at:
        return None
    if "slot_counts" in queue and "top_picks" in queue:
        return queue
    counts = queue.get("counts")
    if isinstance(counts, list) and len(counts) == 3 and all(type(n) is int and n >= 0 for n in counts):
        return {"total": counts[0] + counts[1], "unfinished": counts[2], "slot_counts": None, "top_picks": []}
    return None


def save_queue_summary(root, report):
    path = root / "data" / "queue_summary.json"
    temporary = path.with_suffix(".tmp")
    try:
        if report is None:
            path.unlink(missing_ok=True)
        else:
            temporary.write_text(json.dumps(queue_snapshot(report), ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
    except OSError:
        # The in-memory report remains usable if the overview cache cannot be written.
        pass


def overview_data(root, profile=None, report=None):
    data = root / "data"
    if profile is None:
        if not (data / "account_profile.json").is_file():
            return {}, (), None
        from src.account_profile import AccountProfileManager
        try:
            profile = AccountProfileManager(root).load() or {}
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            return {}, (), None
    meta = profile.get("meta", {})
    queue = queue_snapshot(report) if report else None
    if report is None and meta.get("updated_at"):
        queue = _cached_queue(data / "queue_summary.json", meta["updated_at"])
    if not meta:
        return meta, (), None
    from src.account_profile import shortage_summary
    return meta, shortage_summary(profile) if meta["source"] == "gear_txt" else (), queue
