"""Fribbels exact GS engine, Lv85/88/90 rule validator, Monte Carlo expected GS simulator,
and hero build matching engine."""

import random
from typing import Dict, List, Optional, Tuple
from .schema import VALID_SETS, build_provenance

# Exact Fribbels Optimizer GS multipliers
FRIBBELS_WEIGHTS = {
    "Speed": 8.0 / 4.0,
    "CriticalHitChancePercent": 8.0 / 5.0,
    "CriticalHitDamagePercent": 8.0 / 7.0,
    "AttackPercent": 1.0,
    "HealthPercent": 1.0,
    "DefensePercent": 1.0,
    "EffectivenessPercent": 1.0,
    "EffectResistancePercent": 1.0,
    "Attack": 3.46 / 39.0,
    "Defense": 4.99 / 31.0,
    "Health": 3.09 / 174.0,
}

STAT_CN = {
    "Speed": "速度",
    "CriticalHitChancePercent": "暴击%",
    "CriticalHitDamagePercent": "暴伤%",
    "AttackPercent": "攻%",
    "HealthPercent": "生%",
    "DefensePercent": "防%",
    "EffectivenessPercent": "命中%",
    "EffectResistancePercent": "抗性%",
    "Attack": "固攻",
    "Health": "固生",
    "Defense": "固防",
}

ROLL_BOUNDS = {
    "Speed":                    {"minR": 2,   "minP": 1,   "maxR": 4,   "reforge": [0, 1, 2, 3, 4, 4],     "dist": [2, 3, 3, 4, 4]},
    "CriticalHitChancePercent": {"minR": 3,   "minP": 3,   "maxR": 5,   "reforge": [1, 2, 3, 4, 5, 6],     "dist": [3, 4, 5]},
    "CriticalHitDamagePercent": {"minR": 4,   "minP": 4,   "maxR": 7,   "reforge": [1, 2, 3, 4, 6, 7],     "dist": [4, 5, 6, 7]},
    "AttackPercent":            {"minR": 4,   "minP": 4,   "maxR": 8,   "reforge": [1, 3, 4, 5, 7, 8],     "dist": [4, 5, 6, 7, 8]},
    "HealthPercent":            {"minR": 4,   "minP": 4,   "maxR": 8,   "reforge": [1, 3, 4, 5, 7, 8],     "dist": [4, 5, 6, 7, 8]},
    "DefensePercent":           {"minR": 4,   "minP": 4,   "maxR": 8,   "reforge": [1, 3, 4, 5, 7, 8],     "dist": [4, 5, 6, 7, 8]},
    "EffectivenessPercent":     {"minR": 4,   "minP": 4,   "maxR": 8,   "reforge": [1, 3, 4, 5, 7, 8],     "dist": [4, 5, 6, 7, 8]},
    "EffectResistancePercent":  {"minR": 4,   "minP": 4,   "maxR": 8,   "reforge": [1, 3, 4, 5, 7, 8],     "dist": [4, 5, 6, 7, 8]},
    "Attack":                   {"minR": 33,  "minP": 30,  "maxR": 47,  "reforge": [11, 22, 33, 44, 55, 66], "dist": [35, 39, 43, 46]},
    "Health":                   {"minR": 157, "minP": 147, "maxR": 202, "reforge": [56, 112, 168, 224, 280, 336], "dist": [165, 178, 190, 200]},
    "Defense":                  {"minR": 28,  "minP": 25,  "maxR": 35,  "reforge": [9, 18, 27, 36, 45, 54], "dist": [29, 31, 33, 34]},
}

# (Epic min, Heroic min, Epic max, Heroic max) for native Lv88 rolls.
LV88_ROLL_BOUNDS = {
    "Speed": (3, 2, 5, 4),
    "CriticalHitChancePercent": (3, 3, 6, 6),
    "CriticalHitDamagePercent": (4, 4, 8, 8),
    "AttackPercent": (5, 5, 9, 9),
    "HealthPercent": (5, 5, 9, 9),
    "DefensePercent": (5, 5, 9, 9),
    "EffectivenessPercent": (5, 5, 9, 9),
    "EffectResistancePercent": (5, 5, 9, 9),
    "Attack": (37, 35, 53, 50),
    "Health": (178, 169, 229, 218),
    "Defense": (32, 30, 40, 38),
}

RIGHT_SLOTS = {"Necklace", "Ring", "Boots"}
FLAT_STATS = {"Attack", "Health", "Defense"}
LEFT_MAINS = {"Weapon": "Attack", "Helmet": "Health", "Armor": "Defense"}
COMMON_RIGHT_MAINS = ("HealthPercent", "DefensePercent", "AttackPercent", "Attack", "Health", "Defense", "flat")
MAIN_STATS_BY_SLOT = {
    **{slot: (stat,) for slot, stat in LEFT_MAINS.items()},
    "Necklace": ("CriticalHitDamagePercent", "CriticalHitChancePercent", *COMMON_RIGHT_MAINS),
    "Ring": ("AttackPercent", "HealthPercent", "DefensePercent", "EffectivenessPercent", "EffectResistancePercent",
             "Attack", "Health", "Defense", "flat"),
    "Boots": ("Speed", "AttackPercent", "HealthPercent", "DefensePercent", "Attack", "Health", "Defense", "flat"),
}
# Base values and fully reforged caps. Below +15, use a conservative lower
# bound to accommodate event items and differing equipment growth tables.
MAIN_STAT_BOUNDS = {
    "Attack": (95, 525), "Defense": (55, 310), "Health": (500, 2835),
    "Speed": (7, 45), "CriticalHitChancePercent": (9, 60), "CriticalHitDamagePercent": (11, 70),
    **dict.fromkeys(("AttackPercent", "DefensePercent", "HealthPercent", "EffectivenessPercent", "EffectResistancePercent"), (11, 65)),
}


def main_stat_error(slot: str, main: Dict, level: int, enhance: int) -> Optional[str]:
    stat = main.get("type", "")
    if stat not in MAIN_STATS_BY_SLOT.get(slot, ()):
        return f"主属性「{STAT_CN.get(stat, stat) or '未识别'}」与装备部位不符"
    if "value" not in main:  # Type-only manual assessments remain supported.
        return None
    value = main["value"]
    if type(value) not in (int, float) or not value > 0 or not value % 1 == 0:
        return "主属性数值须为正整数"
    if stat == "flat":  # Legacy inputs don't distinguish the flat stat type.
        return None if 55 <= value <= 2835 else "固定主属性数值超出范围"
    start, cap = MAIN_STAT_BOUNDS[stat]
    if level < 88:
        cap = {"Attack": 500, "Defense": 300, "Health": 2700, "Speed": 40}.get(stat, cap)
    elif level == 88 and stat == "Attack":
        cap = 515
    minimum = max(start, int(cap * (0.16 + 0.43 * enhance / 15)))
    if not minimum <= value <= cap:
        return f"主属性「{STAT_CN[stat]}」{value:g} 超出范围（{minimum}–{cap}）"
    return None


def calc_fribbels_gs(substats: List[Dict]) -> float:
    return sum(float(s["value"]) * FRIBBELS_WEIGHTS.get(s["type"], 0.0) for s in substats)


def completed_upgrades(rank: str, enhance: int) -> int:
    milestones = (3, 6, 9, 15) if rank == "Heroic" else (3, 6, 9, 12, 15)
    return sum(enhance >= step for step in milestones)


def forbidden_substats(slot: str, main_type: str) -> set:
    s = set()
    if slot == "Weapon":
        s.update({"DefensePercent", "Defense", "Attack"})
    elif slot == "Armor":
        s.update({"AttackPercent", "Attack", "Defense"})
    elif slot == "Helmet":
        s.add("Health")
    elif slot in RIGHT_SLOTS and main_type and main_type not in ("flat", "Flat"):
        s.add(main_type)
    return s


def _max_val(stat: str, rolls: int, rank: str, level: int) -> int:
    if level == 88:
        return LV88_ROLL_BOUNDS[stat][2 if rank == "Epic" else 3] * (1 + rolls)
    b = ROLL_BOUNDS[stat]
    rare_spd = 1 if (stat == "Speed" and rank == "Epic") else 0
    rf = b["reforge"][min(rolls, 5)] if level >= 90 else 0
    return b["maxR"] * (1 + rolls) + rare_spd + rf


def _min_val(stat: str, rolls: int, rank: str, level: int) -> int:
    if level == 88:
        return LV88_ROLL_BOUNDS[stat][0 if rank == "Epic" else 1] * (1 + rolls)
    b = ROLL_BOUNDS[stat]
    mp = b["minR"] if rank == "Epic" else b["minP"]
    rf = b["reforge"][min(rolls, 5)] if level >= 90 else 0
    return mp * (1 + rolls) + rf


def validate_gear(gear: Dict) -> Tuple[bool, List[str], List[Dict]]:
    result, _ = _validate_with_roll_level(gear, int(gear.get("level", 85)))
    return result


def _validate_with_roll_level(gear: Dict, level: int) -> Tuple[Tuple[bool, List[str], List[Dict]], int]:
    result = _validate_gear(gear, level)
    if level == 88 and not result[0]:
        # Some Lv88 event and shop items use the complete Lv85 roll table.
        legacy_result = _validate_gear(gear, 85)
        if legacy_result[0]:
            return legacy_result, 85
    return result, level


def _validate_gear(gear: Dict, level: int) -> Tuple[bool, List[str], List[Dict]]:
    errors: List[str] = []
    rank = gear.get("rank", "Epic")
    enhance = int(gear.get("enhance", 0))
    slot = gear.get("gear", "Weapon")
    main_type = gear.get("main", {}).get("type", "")
    is_mod = bool(gear.get("modified", False))
    subs = gear.get("substats", [])
    is_lv90 = level >= 90

    u = completed_upgrades(rank, 15 if is_lv90 else enhance)
    forb = forbidden_substats(slot, main_type)
    seen = set()
    enriched: List[Dict] = []
    min_sum = 0
    max_sum = 0

    for s in subs:
        st = s.get("type", "")
        val = s.get("value", 0)
        if st not in ROLL_BOUNDS:
            errors.append(f"未知副属性类型: {st}")
            continue
        if st in forb:
            errors.append(f"「{STAT_CN[st]}」不能出现在 {slot}({main_type}) 的副属性中")
            continue
        if st in seen:
            errors.append(f"副属性「{STAT_CN[st]}」重复")
            continue
        seen.add(st)

        if not isinstance(val, (int, float)) or val <= 0 or int(val) != val:
            errors.append(f"「{STAT_CN[st]}」数值须为正整数")
            continue
        val = int(val)

        min_base = (1 if st == "Speed" else (ROLL_BOUNDS[st]["minR"] // 2 if st in FLAT_STATS else 2)) if is_mod else _min_val(st, 0, rank, level)
        max_hard = _max_val(st, u, rank, level)
        if val < min_base:
            errors.append(f"「{STAT_CN[st]}」{val} 低于下限 {min_base}")
            continue
        if val > max_hard:
            errors.append(f"「{STAT_CN[st]}」{val} 超出当前等级上限 {max_hard}")
            continue

        mr = 0
        while mr <= u and val > _max_val(st, mr, rank, level):
            mr += 1
        xr = u
        while xr >= 0 and val < _min_val(st, xr, rank, level):
            xr -= 1
        xr = max(0, xr)
        min_sum += mr
        max_sum += xr
        enriched.append({"type": st, "value": val, "min_rolls": mr, "max_rolls": xr})

    if not errors and min_sum > u:
        errors.append(f"跨词条强化次数冲突：至少需 {min_sum} 跳，但当前等级最多 {u} 跳")

    expected_cnt = 3 if (rank == "Heroic" and enhance < 12 and not is_lv90) else 4
    if len(enriched) != expected_cnt:
        errors.append(f"识别不完整：当前强化阶段应有 {expected_cnt} 条副属性，仅识别到 {len(enriched)} 条")
    if not errors and not is_mod and max_sum < u:
        errors.append(f"总数值偏低（最多对应 {max_sum} 跳，无法达到当前 {u} 跳等级）")
    if "main" in gear:
        issue = main_stat_error(slot, gear["main"], int(gear.get("level", level)), 15 if is_lv90 else enhance)
        if issue:
            errors.append(issue)

    return len(errors) == 0, errors, enriched


def _sample_completed_rolls(substats: List[Dict], done_up: int, rng: random.Random) -> List[int]:
    rolls = [s["min_rolls"] for s in substats]
    for _ in range(done_up - sum(rolls)):
        eligible = [i for i, s in enumerate(substats) if rolls[i] < s["max_rolls"]]
        if not eligible:
            # A modified stat can obscure the original roll count.
            break
        rolls[rng.choice(eligible)] += 1
    return rolls


def simulate_reforge_gs(
    enriched_subs: List[Dict],
    rank: str,
    enhance: int,
    top_build_weights: Optional[Dict[str, float]] = None,
    trials: int = 1000,
    seed: int = 42,
    slot: str = "Weapon",
    main_type: str = "",
    *,
    roll_level: int = 85,
    include_reforge: bool = True,
) -> Optional[Dict]:
    if (enhance >= 15 and not include_reforge) or not enriched_subs or trials <= 0:
        return None
    rng = random.Random(seed)
    is_purple = rank == "Heroic"
    total_up = 4 if is_purple else 5
    done_up = completed_upgrades(rank, enhance)
    rem_up = max(0, total_up - done_up)
    need_unlock_4th = is_purple and enhance < 12
    roll_distributions = {stat: bounds["dist"] for stat, bounds in ROLL_BOUNDS.items()}
    if roll_level == 88:
        # Approximate native Lv88 roll weights using their supported integer values.
        roll_distributions = {
            stat: range(_min_val(stat, 0, rank, 88), _max_val(stat, 0, rank, 88) + 1)
            for stat in ROLL_BOUNDS
        }

    stat_types = [s["type"] for s in enriched_subs]
    excluded_stats = forbidden_substats(slot, main_type) | set(stat_types)
    unlock_candidates = [st for st in ROLL_BOUNDS if st not in excluded_stats]
    if need_unlock_4th and not unlock_candidates:
        return None
    gs_samples: List[float] = []
    eff_gs_samples: List[float] = []
    hit_spd20 = 0

    for _ in range(trials):
        vals = [s["value"] for s in enriched_subs]
        types = stat_types.copy()
        rolls = _sample_completed_rolls(enriched_subs, done_up, rng)
        for step in range(rem_up):
            # For Heroic gear, +12 unlocks a stat without consuming a roll.
            # The last remaining roll is +15 and includes all four stats.
            if need_unlock_4th and step == rem_up - 1:
                new_stat = rng.choice(unlock_candidates)
                types.append(new_stat)
                vals.append(rng.choice(roll_distributions[new_stat]))
                rolls.append(0)
            idx = rng.randrange(len(types))
            vals[idx] += rng.choice(roll_distributions[types[idx]])
            rolls[idx] += 1

        final_gs = 0.0
        final_eff_gs = 0.0
        final_speed = 0
        for i, st in enumerate(types):
            reforge_bonus = ROLL_BOUNDS[st]["reforge"][min(rolls[i], 5)] if include_reforge else 0
            final_value = vals[i] + reforge_bonus
            contrib = final_value * FRIBBELS_WEIGHTS[st]
            final_gs += contrib
            if top_build_weights:
                final_eff_gs += contrib * min(1.0, top_build_weights.get(st, 0.0))
            if st == "Speed":
                final_speed = final_value

        gs_samples.append(final_gs)
        eff_gs_samples.append(final_eff_gs)
        if final_speed >= 20:
            hit_spd20 += 1

    gs_samples.sort()
    eff_gs_samples.sort()
    out = {
        "median_gs": round(gs_samples[trials // 2], 1),
        "p25_gs": round(gs_samples[trials // 4], 1),
        "p75_gs": round(gs_samples[(trials * 3) // 4], 1),
        "prob_spd_20": round(hit_spd20 / trials * 100),
    }
    if top_build_weights:
        out["median_eff_gs"] = round(eff_gs_samples[trials // 2], 1)
    return out


def match_builds(gear: Dict, enriched_subs: List[Dict], builds: List[Dict], top_n: int = 5) -> List[Dict]:
    slot = gear.get("gear", "Weapon")
    gset = gear.get("set", "")
    main_type = gear.get("main", {}).get("type", "")
    is_mod = bool(gear.get("modified", False))
    right = slot in RIGHT_SLOTS
    gs = calc_fribbels_gs(enriched_subs)
    spd = next((s["value"] for s in enriched_subs if s["type"] == "Speed"), 0)
    forb = forbidden_substats(slot, main_type)

    matches: List[Dict] = []
    for b in builds:
        # Main stat check
        if right:
            if main_type in FLAT_STATS or main_type in ("flat", "Flat"):
                if b["allow_broken_for_speed"] and spd >= 4:
                    main_fit = 0.7
                    main_note = "固定主属性（一速散件可容忍）"
                else:
                    continue
            else:
                main_fit = b["main_stats"].get(slot, {}).get(main_type, 0.0)
                if main_fit == 0:
                    if b["allow_broken_for_speed"] and spd >= 4:
                        main_fit = 0.65
                        main_note = "非偏好主属性（仅高速散件放宽）"
                    else:
                        continue
                else:
                    main_note = f"主属性「{STAT_CN.get(main_type, main_type)}」契合（权重 {main_fit}）"
        else:
            main_fit = 1.0
            main_note = "左三件固定主属性"

        # Set check
        in_set4 = gset in b["sets"]["set4"]
        in_set2 = gset in b["sets"]["set2"]
        in_set = in_set4 or in_set2
        set_cn = VALID_SETS.get(gset, gset)
        if in_set4:
            disp_build = set_cn
            set_fit = 1.0
            set_note = f"当前「{set_cn}」命中推荐 4 件套"
        elif in_set2:
            disp_build = f"{b['display_build']} + {set_cn}"
            set_fit = 1.0
            set_note = f"当前「{set_cn}」命中推荐 2 件套"
        elif b["allow_broken_for_speed"] and spd >= 4:
            disp_build = b["display_build"]
            set_fit = 0.88
            set_note = "非推荐套装，但一速允许高速散件"
        else:
            disp_build = b["display_build"]
            set_fit = 0.42
            set_note = f"当前「{set_cn}」非推荐套装（仅副词条契合，已降权）"

        # Substat breakdown
        eff_gs = 0.0
        breakdown = []
        worst_zero = None
        for s in enriched_subs:
            st = s["type"]
            w = float(b["sub_weights"].get(st, 0.0))
            contrib = s["value"] * FRIBBELS_WEIGHTS[st] * min(1.0, w)
            eff_gs += contrib
            tier = "core" if w >= 0.8 else ("ok" if w >= 0.3 else "dead")
            breakdown.append({
                "type": st,
                "label": STAT_CN[st],
                "value": s["value"],
                "weight": w,
                "tier": tier,
                "min_rolls": s["min_rolls"],
            })
            if w < 0.35 and s["min_rolls"] == 0:
                if worst_zero is None or w < worst_zero["weight"]:
                    worst_zero = {"type": st, "label": STAT_CN[st], "weight": w, "gs": s["value"] * FRIBBELS_WEIGHTS[st]}

        eff_ratio = (eff_gs / gs) if gs > 0 else 0.0
        if b["speed_pref"] == "opener" and not (slot == "Boots" and main_type == "Speed") and spd < 3:
            continue
        if eff_ratio < 0.62:
            continue

        # Mod gem suggestion
        mod_tip = None
        if worst_zero and not is_mod:
            used = {s["type"] for s in enriched_subs}
            cands = [
                (k, w) for k, w in b["sub_weights"].items()
                if w >= 0.85 and k not in used and k not in forb and k not in FLAT_STATS
            ]
            cands.sort(key=lambda kv: -kv[1])
            if cands:
                target_k = cands[0][0]
                boost = min(0.99, (eff_gs + worst_zero["gs"] * 0.85) / gs)
                mod_tip = f"满级可把 0 跳「{worst_zero['label']}」洗成「{STAT_CN[target_k]}」（有效率提至 {round(boost*100)}%）"

        score = (eff_ratio * 0.64 + set_fit * 0.26 + main_fit * 0.10) * (0.92 + 0.08 * b["meta_weight"])
        rec_set4 = "/".join(VALID_SETS.get(s, s) for s in b["sets"]["set4"])
        rec_set2 = "/".join(VALID_SETS.get(s, s) for s in b["sets"]["set2"])

        matches.append({
            "hero_id": b["hero_id"],
            "hero_name": b["hero_name"],
            "build_id": b["build_id"],
            "display_build": disp_build,
            "category": b["category"],
            "usage_pct": round(b["usage_rate"] * 100),
            **build_provenance(b, b.get("source")),
            "match_score": min(99, round(score * 100)),
            "eff_ratio_pct": round(eff_ratio * 100),
            "eff_gs": round(eff_gs, 1),
            "in_set": in_set,
            "set_note": set_note,
            "recommended_sets": f"4件[{rec_set4}] + 2件[{rec_set2}]",
            "main_note": main_note,
            "substat_breakdown": breakdown,
            "mod_tip": mod_tip,
            "median_stats": b["median_stats"],
            "_weights": b["sub_weights"],
        })

    matches.sort(key=lambda m: -m["match_score"])
    return matches[:top_n]


def evaluate_gear(gear: Dict, builds: List[Dict], tier: str = "standard", profile: Dict = None, *,
                  recorded: bool = False) -> Dict:
    level = int(gear.get("level", 85))
    (ok, errors, enriched), roll_level = _validate_with_roll_level(gear, level)
    if recorded:
        subs = gear["substats"]
        if (not gear["main"]["type"] or gear["gear"] not in MAIN_STATS_BY_SLOT or gear["set"] not in VALID_SETS
                or gear["level"] <= 0 or not gear["main"]["value"] or not subs
                or any(s["type"] not in FRIBBELS_WEIGHTS or s["value"] <= 0 for s in subs)):
            return {"valid": False, "grade": "!", "errors": ["存档装备的等级、套装或属性不完整"]}
        if not ok:
            # Recorded stats are authoritative; forecasts still require a valid roll model.
            enriched = [{**stat, "min_rolls": None} for stat in subs]
    elif not ok:
        return {"valid": False, "grade": "!", "errors": errors}

    rank = gear.get("rank", "Epic")
    enhance = 15 if level >= 90 else int(gear.get("enhance", 0))
    slot = gear.get("gear", "Weapon")
    right = slot in RIGHT_SLOTS
    gs = round(calc_fribbels_gs(enriched), 1)
    spd = next((s["value"] for s in enriched if s["type"] == "Speed"), 0)

    matches = match_builds(gear, enriched, builds, top_n=5)
    top = matches[0] if matches else None
    top_w = top["_weights"] if top else None

    reforgeable = level == 85 and gear.get("reforgeable", True)
    mc = simulate_reforge_gs(
        enriched, rank, enhance, top_build_weights=top_w,
        slot=slot, main_type=gear.get("main", {}).get("type", ""),
        roll_level=roll_level, include_reforge=reforgeable,
    ) if ok and (not recorded or level in (85, 88)) and level < 90 and (enhance < 15 or reforgeable) else None
    forecast_stage = ("reforge" if reforgeable else "enhance") if mc else None

    # Clean internal helper key before returning
    for m in matches:
        m.pop("_weights", None)

    shift = 3 if tier == "strict" else (-5 if tier == "relaxed" else 0)
    lvl_key = 90 if level >= 90 else enhance - enhance % 3
    baselines = (
        {0: 23, 3: 29, 6: 36, 9: 42, 12: 48, 15: 53, 90: 63}
        if right
        else {0: 25, 3: 31, 6: 38, 9: 45, 12: 51, 15: 56, 90: 66}
    )
    base_line = baselines.get(lvl_key, 45) + shift

    diff = gs - base_line
    speed_candidate = (
        (lvl_key == 0 and spd >= 4) or (lvl_key == 3 and spd >= 7) or
        (lvl_key == 6 and spd >= 10) or (lvl_key == 9 and spd >= 13) or
        (lvl_key == 12 and spd >= 16) or (lvl_key == 15 and spd >= 17) or
        (lvl_key == 90 and spd >= 20)
    )
    category = top["category"] if top else ("一速" if speed_candidate else "用途待定")
    forecast_diff = mc["median_gs"] - baselines[90 if reforgeable else 15] - shift if mc else None
    promising = forecast_diff is not None and forecast_diff >= 0
    if diff >= 4.5:
        grade = "S"
    elif diff >= 0:
        grade = "A"
    elif diff >= -3.5 or promising:
        grade = "B"
    elif diff >= -6.5 or speed_candidate:
        grade = "C"
    else:
        grade = "D"

    if speed_candidate and diff < 4.5:
        action = f"测速胚子 · 先试 +{lvl_key + 3}" if lvl_key < 15 else "高速备选 · 保留"
    elif lvl_key < 15 and grade in ("S", "A"):
        action = f"继续强化至 +{lvl_key + 3}" if top else "当前 GS 达标 · 保留待复核用途"
    elif lvl_key < 15 and promising:
        action = f"预测有潜力 · 试到 +{lvl_key + 3} 再复核"
    elif lvl_key == 15 and reforgeable and promising and top:
        action = "重铸预估达标 · 可考虑投入材料"
    elif lvl_key >= 15 and grade in ("S", "A"):
        action = "保留 · 作为主力候选" if top else "当前 GS 达标 · 保留待复核用途"
    elif grade in ("B", "C"):
        action = "过渡候选 · 按部位需求复核"
    else:
        action = "强化优先级低 · 清理前复核"

    result = {
        "valid": True,
        "fribbels_gs": gs,
        "grade": grade,
        "category": category,
        "action": action,
        "baseline_gs": base_line,
        "monte_carlo": mc,
        "forecast_stage": forecast_stage,
        "reforge_gain_gs": round(mc["median_gs"] - gs, 1) if enhance == 15 and forecast_stage == "reforge" else None,
        "speed_candidate": speed_candidate,
        "recommendations": matches,
    }
    if profile is not None:
        from .stopping_engine import evaluate_roi_decision

        decision = evaluate_roi_decision(gear, profile, validated=((ok, errors, enriched), roll_level))
        if decision is not None:
            result.update(roi_decision=decision, action=decision["action"])
    return result
