"""Build the account's gear supply, demand and enhancement opportunity costs."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from math import ceil, isfinite
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile

from .gs_engine import FLAT_STATS, FRIBBELS_WEIGHTS, MAIN_STATS_BY_SLOT, RIGHT_SLOTS, calc_fribbels_gs
from .schema import DEFAULT_MODES, PLAY_MODES, SET2_KEYS, SET4_KEYS, VALID_CATEGORIES, VALID_SETS

SLOTS = tuple(MAIN_STATS_BY_SLOT)
PROFILE_VERSION = 3
STAGES = {
    # finished GS floor, effective GS floor, account scope, equipment/accessory opportunity cost
    "starter_pve": (52., 50., 14, .75, .95),
    "mid_gvg": (58., 52., 32, 1.15, 1.50),
    "late_pvp": (64., 54., 55, 1.60, 2.00),
    "endgame_rta": (69., 57., 80, 2.05, 2.55),
}
SPEED_SUPPLY_TARGETS = {"starter_pve": 16, "mid_gvg": 18, "late_pvp": 20, "endgame_rta": 20}
GOALS = {"balanced": (1., 3.), "breadth": (1.35, 2.8), "ceiling": (.75, 3.4)}
POOLS = ("equipment_charm_lambda", "accessory_charm_lambda")
PVE_ONLY_SETS = {"RageSet", "UnitySet"}
SLOT_NAMES = dict(zip(SLOTS, ("武器", "头盔", "铠甲", "项链", "戒指", "鞋子")))

ATK = "AttackPercent"
HP = "HealthPercent"
DEF = "DefensePercent"
CR = "CriticalHitChancePercent"
CD = "CriticalHitDamagePercent"
EFF = "EffectivenessPercent"
ER = "EffectResistancePercent"
ROLE_WEIGHTS = {
    "纯输出": {ATK: 1., CR: 1., CD: 1., "Speed": .85},
    "肉C / 斗士": {HP: 1., DEF: .95, CR: 1., CD: 1., "Speed": .70, ATK: .35},
    "纯肉坦克": {HP: 1., DEF: 1., "Speed": .75, ER: .35},
    "高抗肉辅": {HP: .90, DEF: .90, ER: 1., "Speed": .85},
    "控场辅助": {HP: .65, DEF: .65, EFF: 1., "Speed": 1.},
    "特化输出": {ATK: 1., CD: .95, DEF: .75, EFF: .75, "Speed": .85},
    "一速": {"Speed": 1.},
}
for weights in ROLE_WEIGHTS.values():
    for percent, flat in ((ATK, "Attack"), (HP, "Health"), (DEF, "Defense")):
        if percent in weights:
            weights[flat] = weights[percent] * .55


def preferences(stage, modes, goal):
    modes = {mode.strip().upper() for mode in modes}
    if stage not in STAGES or goal not in GOALS or not modes or not modes.issubset(PLAY_MODES):
        raise ValueError("请选择有效账号阶段、目标玩法和强化偏好")
    return stage, [mode for mode in PLAY_MODES if mode in modes], goal


def role_for_gear(gear):
    """Assign one attribute lane by actual stats; speed supply is counted separately."""
    stats = {stat["type"]: stat["value"] for stat in gear["substats"]}
    # A main stat gives the piece a role, but does not add to substat GS.
    main = gear["main"]["type"]
    if main in ROLE_STATS:
        stats[main] = max(stats.get(main, 0), 10)
    atk = stats.get(ATK, 0) + stats.get("Attack", 0) * FRIBBELS_WEIGHTS["Attack"] * .55
    bulk = stats.get(HP, 0) + stats.get(DEF, 0)
    bulk += (stats.get("Health", 0) * FRIBBELS_WEIGHTS["Health"] +
             stats.get("Defense", 0) * FRIBBELS_WEIGHTS["Defense"]) * .55
    crit = stats.get(CR, 0) > 0 and stats.get(CD, 0) > 0
    if crit:
        offense = sum(stats.get(stat, 0) * FRIBBELS_WEIGHTS[stat] for stat in (CR, CD))
        return "肉C / 斗士" if main in (HP, DEF) or bulk >= 1.20 * offense else "纯输出"
    if stats.get(ER, 0) >= 5 and stats.get(ER, 0) >= stats.get(EFF, 0) and bulk >= 4:
        return "高抗肉辅"
    if stats.get(EFF, 0) >= 5 and (stats.get("Speed", 0) >= 3 or atk < 10):
        return "控场辅助"
    if (stats.get(CD, 0) and not stats.get(CR, 0)) or (atk >= 7 and atk > bulk):
        return "特化输出"
    return "纯肉坦克" if bulk or stats.get(ER, 0) else "纯输出"


ROLE_STATS = {ATK, HP, DEF, CR, CD, EFF, ER}


def effective_gs(gear, category):
    weights = ROLE_WEIGHTS[category]
    return sum(s["value"] * FRIBBELS_WEIGHTS.get(s["type"], 0) * weights.get(s["type"], 0) for s in gear["substats"])


def combo_key(gear):
    return "|".join((gear["gear"], gear["set"], gear["main"]["type"]))


def pool_key(gear):
    return POOLS[int(gear["gear"] in ("Necklace", "Ring"))]


def _name(value):
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


def _hero_groups(builds, modes, hero_rows):
    groups = defaultdict(list)
    for build in builds:
        if set(build.get("modes", DEFAULT_MODES)).intersection(modes):
            groups[build["hero_id"]].append(build)
    names = {_name(alias) for hero in hero_rows
             for alias in (hero.get("name"), hero.get("heroId"), hero.get("code"))
             if alias}
    owned = [group for group in groups.values() if any(
        _name(alias) in names
        for b in group for alias in [b["hero_id"], b.get("hero_name"), *b.get("aliases", ())])]
    return (owned or list(groups.values())), len(owned)


def _demand(groups, count, modes):
    categories, sets, benchmarks = Counter(), Counter(), defaultdict(list)
    set_users = Counter()
    # Normalize alternatives to one hero. A 3-way list of backup sets is not 3 jobs.
    factor = count / max(1, len(groups))
    for group in groups:
        alternatives = set()
        usage = sum(b.get("usage_rate", 1.) for b in group)
        for build in group:
            share = build.get("usage_rate", 1.) / usage
            category = build["category"]
            categories[category] += share * factor
            total = sum(min(1, ROLE_WEIGHTS[category].get(stat, 0)) * value
                        for stat, value in build.get("net_investment_gs", {}).items())
            if total:
                benchmarks[category].append(total / 6)
            for key, set_size, valid in (("set4", 4, SET4_KEYS), ("set2", 2, SET2_KEYS)):
                options = set(build.get("sets", {}).get(key, ())) & valid
                if "PVE" not in modes:
                    options -= PVE_ONLY_SETS
                for option in options:
                    sets[option] += share * factor * set_size / (6 * len(options))
                alternatives.update(options)
        set_users.update(alternatives)
    return categories, sets, benchmarks, set_users


def _line(values, demand, baseline, *, min_rank=1):
    """The weakest item among the targeted slots, not the highest GS in the account."""
    ranked = sorted(values, reverse=True)
    kth = max(min_rank, ceil(demand))
    guard = ranked[kth - 1] if len(ranked) >= kth else baseline - min(4, (kth - len(ranked)) * 1.25)
    core = ranked[max(0, ceil(kth / 3) - 1)] if len(ranked) >= kth else baseline + 5
    return round(max(baseline - 6, guard), 1), round(max(guard + 4, baseline + 3, core), 1)


def _shape_profile(stage, modes, goal, builds, snapshot=None):
    stage, modes, goal = preferences(stage, modes, goal)
    raw_floor, role_baseline, scope, equip, accessory = STAGES[stage]
    speed_target = SPEED_SUPPLY_TARGETS[stage]
    mature = speed_target == 20
    min_speed_target = min(SPEED_SUPPLY_TARGETS.values())
    rows = snapshot["items"] if snapshot is not None else ()
    finished = sum(row["gear"]["enhance"] == 15 for row in rows)
    hero_rows = snapshot.get("hero_rows", ()) if snapshot is not None else ()
    groups, owned_count = _hero_groups(builds, modes, hero_rows)
    scope = max(scope, min(round(scope * 1.6), finished // 18))
    scope = max(1, round(scope * {"balanced": 1., "breadth": 1.20, "ceiling": .75}[goal]))
    if owned_count:
        scope = min(owned_count, scope)
    demand, set_demand, benchmarks, set_users = _demand(groups, scope, modes)
    role_supply, set_supply = defaultdict(list), defaultdict(list)
    combos = defaultdict(lambda: {"finished": 0, "blanks": 0})
    blanks = sum(row["gear"]["enhance"] == 0 for row in rows)
    for row in rows:
        gear = row["gear"]
        if gear["gear"] not in SLOTS or gear["set"] not in VALID_SETS:
            continue
        is_finished = gear["enhance"] == 15
        if is_finished:
            combos[combo_key(gear)]["finished"] += 1
            if (len(gear["substats"]) != 4 or len({s["type"] for s in gear["substats"]}) != 4
                    or any(s["type"] not in FRIBBELS_WEIGHTS or s["value"] <= 0 for s in gear["substats"])):
                continue
            role = role_for_gear(gear)
            value = effective_gs(gear, role)
            slot = gear["gear"]
            if slot not in RIGHT_SLOTS or gear["main"]["type"] not in FLAT_STATS:
                role_supply[role, slot].append(value)
                set_supply[gear["set"], slot].append((calc_fribbels_gs(gear["substats"]), value))
            if slot != "Boots":
                speed = next((s["value"] for s in gear["substats"] if s["type"] == "Speed"), 0)
                if speed >= min_speed_target:
                    role_supply["一速", slot].append(speed)
        elif gear["enhance"] == 0:
            combos[combo_key(gear)]["blanks"] += 1
    categories = {}
    sets = {}
    for slot in SLOTS:
        for role in sorted(VALID_CATEGORIES):
            speed = role == "一速"
            k = round(demand[role], 2) if not (speed and slot == "Boots") else 0
            role_floor = speed_target if speed else role_baseline
            observed = benchmarks.get(role)
            community = round(max(role_floor, min(role_floor + 7, median(observed))), 1) if observed and not speed else role_floor
            values = role_supply[role, slot]
            line_floor = max(18, role_floor) if speed else role_floor
            guard, core = _line(values, k, line_floor, min_rank=3) if snapshot is not None and k else (line_floor, line_floor + 5)
            supplied = sum(value >= community for value in values)
            gap = max(0., k - supplied)
            if speed:
                guard = max(line_floor, guard)
                # Replenish 20-speed supply before chasing an upgrade target.
                if mature and snapshot is not None and gap:
                    core = guard + 2
                else:
                    core = max(22., guard + 2, core - 1)
            mult = 1. if snapshot is None or not k else .85 + .45 * min(1., gap / k)
            categories[f"{role}|{slot}"] = {
                "demand_k": k, "meta_gs": community, "supply_at_meta": supplied,
                "supply_at_18_speed": sum(v >= 18 for v in values) if speed else 0,
                "supply_at_20_speed": sum(v >= 20 for v in values) if speed else 0,
                "gap": round(gap, 2), "gatekeeper_gs": round(guard, 1), "core_gs": round(core, 1),
                "gap_mult": round(mult, 3), "metric": "speed" if speed else "effective_gs",
            }
        for set_key in VALID_SETS:
            k = round(set_demand[set_key], 2)
            # Keep a spare for shared needs of at least one piece. Fractional
            # alternatives can be tracked, but don't get a two-piece target.
            shared_need = (k >= .5 and set_users[set_key] >= 2 or
                           mature and k >= .2 and set_users[set_key] >= 4)
            if shared_need and mature and k >= 1.:
                k = max(k, 2.)
            available = set_supply[set_key, slot]
            supplied = sum(gs >= raw_floor for gs, _ in available)
            coverage = supplied / k if k else None
            # A fractional alternative on a single community build is not
            # enough demand to justify chasing an otherwise niche set.
            active = k >= 1. or shared_need or (k > 0 and set_key in PVE_ONLY_SETS and "PVE" in modes)
            if not k:
                mult, band = .84, "非目标套装"
            elif not active:
                mult, band = .88, "非主力套装"
            elif snapshot is None:
                mult, band = 1., "预设"
            elif k < 1. and not supplied:
                mult, band = 1.15, "少量缺口"
            elif coverage < .35:
                mult, band = 1.65 - .30 * (coverage / .35), "极缺"
            elif coverage < .85:
                mult, band = 1.35 - .27 * ((coverage - .35) / .50), "偏紧"
            elif coverage <= 1.25:
                mult, band = 1., "均衡"
            else:
                mult, band = max(.72, .90 - .08 * (coverage - 1.25)), "溢出"
            set_gate = _line([value for _, value in available], k, role_baseline, min_rank=2)[0] if active and snapshot is not None else role_baseline
            sets[f"{set_key}|{slot}"] = {
                "demand_k": k, "supply_at_meta": supplied, "coverage": round(coverage, 3) if coverage is not None else None,
                "set_gatekeeper": round(set_gate, 1), "set_mult": round(mult, 3), "band": band, "active": active,
            }
    return {
        "meta": {"version": PROFILE_VERSION, "source": "gear_txt" if snapshot is not None else "preset",
                 "modes": modes, "goal_mode": goal,
                 "stage_preset": stage, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "gear_count": len(rows), "finished_count": finished, "blank_count": blanks,
                 "partial_count": len(rows) - finished - blanks, "matched_heroes": owned_count,
                 "target_hero_count": scope, "budget_basis": "阶段试炼窗口；不是实际材料余额"},
        "category_slot_gaps": categories, "set_slot_gaps": sets, "combo_inventory": dict(combos),
        "pool_lambda": dict(zip(POOLS, (equip, accessory))),
    }


def build_preset_profile(stage_preset, modes, goal_mode, builds):
    return _shape_profile(stage_preset, modes, goal_mode, builds)


def shortage_summary(profile, limit=5):
    entries = ((key.split("|"), value) for key, value in profile["set_slot_gaps"].items()
               if value.get("active", value["demand_k"] > 0) and value["demand_k"] > value["supply_at_meta"])
    ranked = sorted(entries, key=lambda entry: (
        -(entry[1]["demand_k"] - entry[1]["supply_at_meta"]), -entry[1]["set_mult"], entry[0]))
    return [{"set": keys[0], "slot": keys[1], **value} for keys, value in ranked[:limit]]


def build_profile_from_gear_txt(gear_txt_path, builds, modes, goal_mode, progress_cb=None, *,
                                stage_preset="late_pvp", budgets=None):
    from .inventory import read_fribbels
    from .roi_report import calibrate_inventory
    path = Path(gear_txt_path)
    snapshot = read_fribbels(path, include_hero_context=True)
    profile = _shape_profile(stage_preset, modes, goal_mode, builds, snapshot)
    profile["meta"]["gear_path"] = str(path.resolve())
    report = calibrate_inventory(snapshot, profile, progress_cb, budgets=budgets)
    return profile, report


class AccountProfileManager:
    def __init__(self, project_root):
        self.path = Path(project_root) / "data" / "account_profile.json"

    def load(self):
        if not self.path.exists():
            return None
        result = json.loads(self.path.read_text(encoding="utf-8"))
        meta = result["meta"]
        preferences(meta["stage_preset"], meta["modes"], meta["goal_mode"])
        if meta["source"] not in ("preset", "gear_txt") or any(
                not isfinite(result["pool_lambda"][key]) or result["pool_lambda"][key] <= 0 for key in POOLS):
            raise ValueError("强化画像来源或池线不合法")
        for field in ("category_slot_gaps", "set_slot_gaps", "combo_inventory"):
            if not isinstance(result[field], dict):
                raise ValueError(f"强化画像字段无效：{field}")
        if meta["source"] == "gear_txt" and not isinstance(meta["gear_path"], str):
            raise ValueError("强化画像缺少 Fribbels 存档路径")
        for slot in SLOTS:
            for role in VALID_CATEGORIES:
                line = result["category_slot_gaps"][f"{role}|{slot}"]
                if not all(isfinite(line[key]) for key in ("gatekeeper_gs", "core_gs", "gap_mult")):
                    raise ValueError("流派水线数据无效")
            for set_key in VALID_SETS:
                line = result["set_slot_gaps"][f"{set_key}|{slot}"]
                if not all(isfinite(line[key]) for key in ("set_gatekeeper", "set_mult", "demand_k", "supply_at_meta")):
                    raise ValueError("套装水线数据无效")
        return result

    def save(self, profile):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.path.parent, mode="w", encoding="utf-8", delete=False) as f:
            temporary_path = Path(f.name)
            json.dump(profile, f, ensure_ascii=False, indent=2)
        try:
            temporary_path.replace(self.path)
        finally:
            temporary_path.unlink(missing_ok=True)
        return profile

    def reset_to_preset(self, stage_preset, modes, goal_mode, builds):
        return self.save(build_preset_profile(stage_preset, modes, goal_mode, builds))
