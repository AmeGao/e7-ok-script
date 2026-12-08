"""Data-driven builder: derives sub_weights, main_stats, 7 global categories,
and clean display names purely from hero base stats + cluster median stats."""

from datetime import datetime, timezone
from typing import Dict, List, Optional
from .schema import DATA_SOURCES, VALID_SETS, build_provenance, cluster_modes, validate_cluster_record

ID_CODE = {
    "Speed": "spd",
    "CriticalHitChancePercent": "cr",
    "CriticalHitDamagePercent": "cd",
    "AttackPercent": "atk",
    "HealthPercent": "hp",
    "DefensePercent": "def",
    "EffectivenessPercent": "eff",
    "EffectResistancePercent": "er",
}


def derive_build_from_cluster(rec: Dict, source: str = "seed") -> Dict:
    b = rec["base"]
    m = rec["median"]
    primary_set4 = rec["set4"][0]

    atk_set = 45 if primary_set4 == "AttackSet" else 0
    hp_set = 20 if primary_set4 == "WarfareSet" else 0
    cd_set = 60 if primary_set4 == "DestructionSet" else 0
    speed_set_rate = {"SpeedSet": 0.25, "RevengeSet": 0.12, "ReversalSet": 0.15, "WeakeningSet": 0.15}
    spd_added = max(0.0, m["spd"] - b["spd"])
    spd_after_set = max(0.0, spd_added - b["spd"] * speed_set_rate.get(primary_set4, 0))
    wears_spd_boots = spd_after_set >= 48.0
    est_sub_spd = max(0.0, spd_after_set - (45.0 if wears_spd_boots else 0.0))

    # The source publishes the full panel and the primary set. Secondary sets
    # and most right-side main stats are only inferred from these aggregates.
    inv = {
        "AttackPercent":            max(0.0, (m["atk"] - 525  - b["atk"]) / max(b["atk"], 1) * 100.0 - atk_set),
        "DefensePercent":           max(0.0, (m["def"] - 310  - b["def"]) / max(b["def"], 1) * 100.0),
        "HealthPercent":            max(0.0, (m["hp"]  - 2835 - b["hp"])  / max(b["hp"], 1)  * 100.0 - hp_set),
        "Speed":                    est_sub_spd * (8.0 / 4.0),
        "CriticalHitChancePercent": max(0.0, (m["cr"]  - b["cr"])  * (8.0 / 5.0)),
        "CriticalHitDamagePercent": max(0.0, (m["cd"]  - b["cd"] - cd_set) * (8.0 / 7.0)),
        "EffectivenessPercent":     max(0.0, (m["eff"] - b["eff"]) * 1.0),
        "EffectResistancePercent":  max(0.0, (m["er"]  - b["er"])  * 1.0),
    }

    # Filter stray unintended rolls (< 25 GS across 6 full pieces ~= < 4 GS/piece)
    for k in list(inv.keys()):
        if inv[k] < 25.0:
            inv[k] = 0.0

    total_inv = sum(inv.values()) or 1.0
    shares = {k: round(v / total_inv, 3) for k, v in inv.items() if v > 0}

    # 2. Derive continuous sub_weights (0.0 .. 1.4)
    active_vals = sorted([v for v in inv.values() if v > 0], reverse=True)
    ref_gs = active_vals[1] if len(active_vals) >= 2 else (active_vals[0] if active_vals else 100.0)
    ref_gs = max(ref_gs, 85.0)

    sub_weights: Dict[str, float] = {}
    for k, v in inv.items():
        if v <= 0:
            sub_weights[k] = 0.0
        elif k == "Speed":
            if est_sub_spd >= 88:
                sub_weights[k] = 1.4
            elif est_sub_spd >= 55:
                sub_weights[k] = 1.1
            elif est_sub_spd >= 28:
                sub_weights[k] = 0.85
            elif spd_added >= 45:
                sub_weights[k] = 0.65
            else:
                sub_weights[k] = round(min(0.6, est_sub_spd / 50.0), 2)
        else:
            raw_w = v / ref_gs
            if raw_w >= 1.55:
                sub_weights[k] = 1.2
            elif raw_w >= 0.85:
                sub_weights[k] = 1.0
            elif raw_w >= 0.55:
                sub_weights[k] = round(0.7 + (raw_w - 0.55) * 1.0, 2)
            else:
                sub_weights[k] = round(max(0.25, raw_w * 1.15), 2)

    # Flat substat weights scale naturally with % weights and low base stats
    sub_weights["Attack"] = round(sub_weights["AttackPercent"] * (0.45 if b["atk"] < 1000 else 0.35), 2)
    sub_weights["Defense"] = round(sub_weights["DefensePercent"] * (0.45 if b["def"] < 560 else 0.35), 2)
    sub_weights["Health"] = round(
        sub_weights["HealthPercent"] * (0.55 if sub_weights["HealthPercent"] >= 1.15 or b["hp"] < 5000 else 0.35), 2
    )

    # 3. Derive speed_pref & allow_broken_for_speed
    if est_sub_spd >= 88:
        speed_pref = "opener"
    elif est_sub_spd >= 55:
        speed_pref = "fast"
    elif spd_added >= 45:
        speed_pref = "mid"
    elif spd_added >= 18:
        speed_pref = "slow"
    else:
        speed_pref = "zero"
    allow_broken = speed_pref == "opener"

    # 4. Derive right-side main_stats whitelist & preference weights
    neck_m: Dict[str, float] = {}
    if sub_weights["CriticalHitDamagePercent"] >= 0.8:
        neck_m["CriticalHitDamagePercent"] = 1.0
    if sub_weights["CriticalHitChancePercent"] >= 0.8:
        neck_m["CriticalHitChancePercent"] = 0.95
    if sub_weights["HealthPercent"] >= 0.7:
        neck_m["HealthPercent"] = 1.0 if not neck_m else 0.75
    if sub_weights["DefensePercent"] >= 0.8:
        neck_m["DefensePercent"] = 0.95 if sub_weights["DefensePercent"] >= 1.0 else 0.75
    if sub_weights["AttackPercent"] >= 0.8 and sub_weights["CriticalHitDamagePercent"] == 0:
        neck_m["AttackPercent"] = 1.0
    elif sub_weights["AttackPercent"] >= 0.95 and speed_pref == "zero":
        neck_m["AttackPercent"] = 0.75
    if not neck_m:
        neck_m["HealthPercent"] = 0.8

    ring_m: Dict[str, float] = {}
    for st in ("AttackPercent", "HealthPercent", "DefensePercent", "EffectivenessPercent", "EffectResistancePercent"):
        if sub_weights[st] >= 0.65:
            ring_m[st] = round(min(1.0, sub_weights[st]), 2)
    if not ring_m:
        ring_m["HealthPercent"] = 0.8

    boots_m: Dict[str, float] = {}
    if wears_spd_boots or speed_pref in ("opener", "fast"):
        boots_m["Speed"] = 1.0
    if speed_pref in ("zero", "slow", "mid"):
        for st in ("AttackPercent", "HealthPercent", "DefensePercent"):
            if sub_weights[st] >= 0.8:
                boots_m[st] = 1.0 if speed_pref in ("zero", "slow") else 0.8
    if not boots_m:
        boots_m["Speed"] = 1.0

    # 5. Classify into strictly 7 global equipment categories
    cr = inv["CriticalHitChancePercent"]
    cd = inv["CriticalHitDamagePercent"]
    atk = inv["AttackPercent"]
    hp = inv["HealthPercent"]
    df = inv["DefensePercent"]
    eff = inv["EffectivenessPercent"]
    er = inv["EffectResistancePercent"]

    if speed_pref == "opener":
        category = "一速"
    elif cr < 42 and cd >= 60:
        # 0-CR auto-crit (MA Ken, Charlotte, etc.)
        category = "特化输出"
    elif cr < 42 and cd < 42:
        # No-crit builds (tolerates stray ~15-25% accidental crit rolls on high-atk/tank units)
        if er >= 150 and atk < 120 and df < 220:
            category = "高抗肉辅"
        elif eff >= 110 and atk < 200 and df < 200:
            category = "控场辅助"
        elif atk >= 160 or df >= 210:
            category = "特化输出"
        else:
            category = "纯肉坦克"
    else:
        # Crit builds (including half-crit Zahhak)
        if (hp + df) >= 120:
            category = "肉C / 斗士"
        else:
            category = "纯输出"

    # 6. Clean display build name (defaults to primary 4-piece set; disambiguated later if same hero + same set4)
    display_build = rec.get("display_build") or VALID_SETS.get(primary_set4, primary_set4)

    # Deterministic build_id
    rank_pool = [
        (k, v) for k, v in inv.items()
        if v >= 40.0 and not (k == "Speed" and speed_pref in ("zero", "slow", "mid"))
    ]
    rank_pool.sort(key=lambda kv: -kv[1])
    suffix = primary_set4.replace("Set", "").lower() + "_" + ("_".join(ID_CODE[k] for k, _ in rank_pool[:2]) or "gen")
    build_id = rec.get("build_id") or f"{rec['hero_id']}_{suffix}"

    return {
        "hero_id": rec["hero_id"],
        "hero_name": rec["hero_name"],
        "aliases": rec.get("aliases", []),
        "build_id": build_id,
        "display_build": display_build,
        "category": category,
        "modes": cluster_modes(rec),
        "meta_weight": round(float(rec.get("meta_weight", 1.0)), 2),
        "usage_rate": round(float(rec.get("usage_rate", 0.5)), 3),
        "sets": {
            "set4": rec["set4"],
            "set2": rec["set2"],
        },
        "main_stats": {
            "Necklace": neck_m,
            "Ring": ring_m,
            "Boots": boots_m,
        },
        "median_stats": {k: int(round(m[k])) for k in ("atk", "hp", "def", "spd", "cr", "cd", "eff", "er")},
        "net_investment_gs": {k: round(v, 1) for k, v in inv.items() if v > 0},
        "net_investment_share": shares,
        "est_sub_speed": round(est_sub_spd, 1),
        "sub_weights": sub_weights,
        "speed_pref": speed_pref,
        "allow_broken_for_speed": allow_broken,
        "source": source,
        **build_provenance(rec, source),
    }


def _disambiguate_same_hero_display(builds: List[Dict]) -> None:
    """If the same hero has 2+ builds with the same display_build, differentiate them by their biggest stat contrast."""
    by_key: Dict[str, List[Dict]] = {}
    for b in builds:
        key = f"{b['hero_id']}::{b['display_build']}"
        by_key.setdefault(key, []).append(b)

    STAT_PAIR_TAG = [
        ("eff", 40, "高命", "常规"),
        ("er", 50, "高抗", "低抗"),
        ("chd", 45, "输出", "功能"),
        ("spd", 30, "高速", "慢速"),
        ("hp", 3500, "肉装", "输出"),
        ("atk", 700, "高攻", "肉装"),
    ]

    for group in by_key.values():
        if len(group) <= 1:
            continue
        base_name = group[0]["display_build"].replace("套", "")
        if len(group) == 2:
            a, b = group[0]["median_stats"], group[1]["median_stats"]
            # Map median_stats keys (cd vs chd)
            a_m = {**a, "chd": a["cd"]}
            b_m = {**b, "chd": b["cd"]}
            tagged = False
            for k, thresh, hi_tag, lo_tag in STAT_PAIR_TAG:
                diff = a_m[k] - b_m[k]
                if abs(diff) >= thresh:
                    group[0]["display_build"] = f"{base_name}·{hi_tag if diff > 0 else lo_tag}"
                    group[1]["display_build"] = f"{base_name}·{lo_tag if diff > 0 else hi_tag}"
                    tagged = True
                    break
            if not tagged:
                group[0]["display_build"] = f"{base_name}·主流"
                group[1]["display_build"] = f"{base_name}·备选"
        else:
            for idx, item in enumerate(group, 1):
                item["display_build"] = f"{base_name}·方案{idx}"


def compile_library(
    seed_clusters: List[Dict],
    custom_clusters: Optional[List[Dict]] = None,
    version_tag: Optional[str] = None,
) -> Dict:
    all_errors: List[str] = []
    for i, rec in enumerate(seed_clusters):
        all_errors.extend(validate_cluster_record(rec, i))
    for i, rec in enumerate(custom_clusters or []):
        all_errors.extend(validate_cluster_record(rec, i))
    if all_errors:
        raise ValueError("Cluster validation failed:\n" + "\n".join(all_errors[:20]))

    builds: List[Dict] = []
    seen_ids: Dict[str, int] = {}

    def _add(rec: Dict, src: str):
        item = derive_build_from_cluster(rec, source=src)
        bid = item["build_id"]
        if bid in seen_ids:
            seen_ids[bid] += 1
            item["build_id"] = f"{bid}_{seen_ids[bid]}"
        else:
            seen_ids[bid] = 1
        builds.append(item)

    # Custom builds take precedence if they explicitly specify a build_id matching a seed build
    custom_explicit_ids = {c["build_id"] for c in (custom_clusters or []) if c.get("build_id")}
    for rec in seed_clusters:
        if rec.get("build_id") and rec["build_id"] in custom_explicit_ids:
            continue
        _add(rec, "seed")
    for rec in (custom_clusters or []):
        _add(rec, "custom")

    _disambiguate_same_hero_display(builds)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    unique_heroes = len({b["hero_id"] for b in builds})
    source_counts = {source: 0 for source in DATA_SOURCES}
    for build in builds:
        source_counts[build["data_source"]] += 1
    return {
        "schema_version": "2.1-fribbels-gs",
        "version": version_tag or datetime.now(timezone.utc).strftime("%Y.%m.%d.%H%M"),
        "updated_at": now_iso,
        "hero_count": unique_heroes,
        "build_count": len(builds),
        "live_build_count": source_counts["fribbels_live"],
        "preset_build_count": source_counts["seed_preset"],
        "custom_build_count": source_counts["custom"],
        "builds": builds,
    }
