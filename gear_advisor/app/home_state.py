"""Small home-page snapshot: no inventory parsing or report work at startup."""

import json


def read_overview_file(path):
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return snapshot if isinstance(snapshot, dict) else {}


def report_counts(report):
    return [*(len(pool["selected"]) for pool in report["pools"].values()), len(report["unfinished"])]


def save_queue_summary(root, report):
    path = root / "data" / "queue_summary.json"
    temporary = path.with_suffix(".tmp")
    try:
        if report is None:
            path.unlink(missing_ok=True)
        else:
            temporary.write_text(json.dumps({"updated_at": report["meta"]["updated_at"],
                                             "counts": report_counts(report)}), encoding="utf-8")
            temporary.replace(path)
    except OSError:
        # The in-memory report remains usable if the overview cache cannot be written.
        pass


def overview_data(root, profile=None, report=None):
    data = root / "data"
    if profile is None:
        if not (data / "account_profile.json").is_file():
            return {}, None, (), None
        from src.account_profile import AccountProfileManager
        try:
            profile = AccountProfileManager(root).load() or {}
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            return {}, None, (), None
    meta = profile.get("meta", {})
    counts = report_counts(report) if report else None
    if report is None and meta.get("updated_at"):
        queue = read_overview_file(data / "queue_summary.json")
        if queue.get("updated_at") == meta["updated_at"]:
            counts = queue.get("counts")
    if not meta:
        return meta, None, (), None
    from src.account_profile import POOLS, shortage_summary
    return (meta, tuple(profile["pool_lambda"][pool] for pool in POOLS),
            shortage_summary(profile) if meta["source"] == "gear_txt" else (), counts)
