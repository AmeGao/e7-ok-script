"""Schema definitions and strict validators for E7 Gear Advisor data foundation."""

from datetime import datetime
from typing import Dict, List, Optional, Tuple

SLOT_NAMES = {
    "Weapon": "武器", "Helmet": "头盔", "Armor": "铠甲",
    "Necklace": "项链", "Ring": "戒指", "Boots": "鞋子",
}
SLOTS = tuple(SLOT_NAMES)

VALID_SETS = {
    "SpeedSet": "速度套",
    "CriticalSet": "暴击套",
    "HitSet": "命中套",
    "DestructionSet": "破灭套",
    "LifestealSet": "吸血套",
    "CounterSet": "反击套",
    "ResistSet": "抗性套",
    "HealthSet": "生命套",
    "AttackSet": "攻击套",
    "DefenseSet": "防御套",
    "ImmunitySet": "免疫套",
    "UnitySet": "夹攻套",
    "RageSet": "愤怒套",
    "RevengeSet": "复仇套",
    "InjurySet": "伤口套",
    "PenetrationSet": "穿透套",
    "TorrentSet": "激流套",
    "ProtectionSet": "守护套",
    "ReversalSet": "逆袭套",
    "RiposteSet": "回击套",
    "PursuitSet": "追击套",
    "WarfareSet": "开战套",
    "WeakeningSet": "弱化套",
    "FervorSet": "全力套",
}

SET4_KEYS = {
    "SpeedSet", "DestructionSet", "LifestealSet", "CounterSet", "AttackSet",
    "RageSet", "RevengeSet", "InjurySet", "ProtectionSet",
    "ReversalSet", "RiposteSet", "PursuitSet", "WarfareSet", "WeakeningSet",
}

SET2_KEYS = {
    "CriticalSet", "HitSet", "ResistSet", "HealthSet", "DefenseSet",
    "ImmunitySet", "UnitySet", "PenetrationSet", "TorrentSet", "FervorSet",
}

VALID_CATEGORIES = {
    "一速",
    "纯输出",
    "肉C / 斗士",
    "高抗肉辅",
    "控场辅助",
    "纯肉坦克",
    "特化输出",
}

VALID_SPEED_PREFS = {"opener", "fast", "mid", "slow", "zero"}

STAT_KEYS = [
    "Speed",
    "CriticalHitChancePercent",
    "CriticalHitDamagePercent",
    "AttackPercent",
    "HealthPercent",
    "DefensePercent",
    "EffectivenessPercent",
    "EffectResistancePercent",
    "Attack",
    "Health",
    "Defense",
]

REQUIRED_BASE_KEYS = {"atk", "def", "hp", "spd", "cr", "cd", "eff", "er"}

DATA_SOURCES = ("fribbels_live", "seed_preset", "custom")
PLAY_MODES = ("RTA", "GVG", "PVE")
DEFAULT_MODES = ("RTA", "GVG")
# These are core PvE builds, not an assertion that every build for the hero is PvE.
PVE_CORE_SETS = {
    "sigret": {"DestructionSet", "AttackSet"},
    "muwi": {"SpeedSet", "HitSet"},
    "furious": {"SpeedSet", "HitSet"},
    "angelic_montmorancy": {"SpeedSet", "HealthSet"},
    "tamarinne": {"SpeedSet", "HealthSet"},
    "brieg": {"SpeedSet", "CounterSet", "HealthSet"},
    "adventurer_ras": {"SpeedSet", "HealthSet"},
    "camilla": {"SpeedSet", "AttackSet"},
    "cermia": {"DestructionSet", "AttackSet"},
    "adventure_ras": {"SpeedSet", "HealthSet"},
}


def cluster_modes(record: Dict) -> List[str]:
    if "modes" in record:
        return list(record["modes"])
    primary = next(iter(record["set4"]), None)
    if primary == "RageSet":
        return ["PVE"]
    if primary in PVE_CORE_SETS.get(record.get("hero_id"), ()):
        return [*DEFAULT_MODES, "PVE"]
    return list(DEFAULT_MODES)


def _validate_modes(record: Dict, prefix: str) -> List[str]:
    if "modes" not in record:
        return []
    modes = record["modes"]
    if (not isinstance(modes, list) or not modes or
            any(mode not in PLAY_MODES for mode in modes) or len(set(modes)) != len(modes)):
        return [f"{prefix}: modes must be a non-empty, unique list of RTA, GVG or PVE"]
    return []


def build_provenance(record: Dict, source: Optional[str] = None) -> Dict:
    if source == "custom":
        return {"data_source": "custom", "sample_size": 0, "synced_at": None}
    legacy_count = record.get("sample_count", 0)
    has_legacy_samples = type(legacy_count) is int and legacy_count > 0
    data_source = record.get("data_source", "fribbels_live" if has_legacy_samples else "seed_preset")
    return {
        "data_source": data_source,
        "sample_size": record.get("sample_size", legacy_count if data_source == "fribbels_live" else 0),
        "synced_at": record.get("synced_at"),
    }


def _validate_provenance(record: Dict, prefix: str) -> List[str]:
    provenance = build_provenance(record)
    source = provenance["data_source"]
    size = provenance["sample_size"]
    synced_at = provenance["synced_at"]
    errors = []
    if source not in DATA_SOURCES:
        errors.append(f"{prefix}: invalid data_source {source!r}")
    if type(size) is not int or (size <= 0 if source == "fribbels_live" else size != 0):
        errors.append(f"{prefix}: invalid sample_size for {source!r}")
    if synced_at is not None:
        try:
            if not isinstance(synced_at, str):
                raise ValueError
            datetime.fromisoformat(synced_at.replace("Z", "+00:00"))
        except ValueError:
            errors.append(f"{prefix}: synced_at must be an ISO timestamp or null")
    return errors


def validate_cluster_record(rec: Dict, idx: int = 0) -> List[str]:
    errors: List[str] = []
    prefix = f"cluster[{idx}]({rec.get('hero_id', '?')})"

    for field in ("hero_id", "hero_name", "set4", "set2", "base", "median"):
        if field not in rec:
            errors.append(f"{prefix}: missing required field '{field}'")
    if errors:
        return errors

    if not isinstance(rec["set4"], list) or not rec["set4"]:
        errors.append(f"{prefix}: set4 must be a non-empty list")
    else:
        for s in rec["set4"]:
            if s not in VALID_SETS:
                errors.append(f"{prefix}: unknown set '{s}' in set4")

    if not isinstance(rec["set2"], list) or not rec["set2"]:
        errors.append(f"{prefix}: set2 must be a non-empty list")
    else:
        for s in rec["set2"]:
            if s not in VALID_SETS:
                errors.append(f"{prefix}: unknown set '{s}' in set2")

    for block in ("base", "median"):
        missing = REQUIRED_BASE_KEYS - set(rec[block].keys())
        if missing:
            errors.append(f"{prefix}: {block} missing keys {sorted(missing)}")
        else:
            for k in REQUIRED_BASE_KEYS:
                val = rec[block][k]
                if not isinstance(val, (int, float)) or val < 0:
                    errors.append(f"{prefix}: {block}.{k} must be non-negative number")

    ur = rec.get("usage_rate", 0.5)
    if not isinstance(ur, (int, float)) or not (0.0 < ur <= 1.0):
        errors.append(f"{prefix}: usage_rate must be in (0, 1]")

    mw = rec.get("meta_weight", 1.0)
    if not isinstance(mw, (int, float)) or not (0.1 <= mw <= 2.0):
        errors.append(f"{prefix}: meta_weight must be in [0.1, 2.0]")

    errors.extend(_validate_provenance(rec, prefix))
    errors.extend(_validate_modes(rec, prefix))
    return errors


def validate_built_library(lib: Dict) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    if "builds" not in lib or not isinstance(lib["builds"], list):
        return False, ["Library missing 'builds' list"]

    seen_ids = set()
    for idx, b in enumerate(lib["builds"]):
        bid = b.get("build_id")
        if not bid:
            errors.append(f"build[{idx}]: missing build_id")
        elif bid in seen_ids:
            errors.append(f"build[{idx}]: duplicate build_id '{bid}'")
        else:
            seen_ids.add(bid)

        if b.get("category") not in VALID_CATEGORIES:
            errors.append(f"build[{idx}]({bid}): invalid category '{b.get('category')}'")
        if b.get("speed_pref") not in VALID_SPEED_PREFS:
            errors.append(f"build[{idx}]({bid}): invalid speed_pref '{b.get('speed_pref')}'")

        sw = b.get("sub_weights", {})
        for sk in STAT_KEYS:
            if sk not in sw:
                errors.append(f"build[{idx}]({bid}): sub_weights missing '{sk}'")
            elif not isinstance(sw[sk], (int, float)) or not (0.0 <= sw[sk] <= 2.0):
                errors.append(f"build[{idx}]({bid}): sub_weights.{sk} out of [0, 2]")

        sets = b.get("sets", {})
        for s in sets.get("set4", []) + sets.get("set2", []):
            if s not in VALID_SETS:
                errors.append(f"build[{idx}]({bid}): invalid set '{s}'")

        med = b.get("median_stats", {})
        if REQUIRED_BASE_KEYS - set(med.keys()):
            errors.append(f"build[{idx}]({bid}): median_stats incomplete")
        errors.extend(_validate_provenance(b, f"build[{idx}]({bid})"))
        errors.extend(_validate_modes(b, f"build[{idx}]({bid})"))

    for source, count_key in zip(DATA_SOURCES, ("live_build_count", "preset_build_count", "custom_build_count")):
        if count_key in lib:
            count = sum(build_provenance(b, b.get("source"))["data_source"] == source for b in lib["builds"])
            if type(lib[count_key]) is not int or lib[count_key] != count:
                errors.append(f"Library {count_key} does not match its builds")

    return len(errors) == 0, errors
