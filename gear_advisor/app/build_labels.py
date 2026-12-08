"""Display labels for the provenance of a recommended build."""


def build_labels(match):
    source = match.get("data_source")
    if source == "fribbels_live":
        date = (match.get("synced_at") or "")[:10] or "同步日期未记录"
        return (
            f"Fribbels 实采 (N={match['sample_size']:,} · {date})",
            "参考中位面板",
            f"实采使用率 {match['usage_pct']}%",
        )
    if source == "custom":
        return "自定义流派", "自定义目标面板", ""
    return "初始预设（未同步实采）", "预设参考面板", f"预设权重 {match['usage_pct']}%"
