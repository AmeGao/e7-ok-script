"""Enhancement policy: exact discrete speed transitions and bucketed stat Bellman DP."""

from collections import Counter, defaultdict
from functools import lru_cache
from itertools import product
from math import ceil, factorial
from typing import NamedTuple

import numpy as np

from .account_profile import GOALS, PRIMARY_SET_DEMAND, ROLE_WEIGHTS, combo_key, effective_gs, pool_key, role_for_gear
from .gs_engine import (
    FLAT_STATS, FRIBBELS_WEIGHTS, LV88_ROLL_BOUNDS, RIGHT_SLOTS, ROLL_BOUNDS,
    _validate_with_roll_level, calc_fribbels_gs, completed_upgrades, forbidden_substats,
)
from .schema import VALID_SETS

STEP_COST = {0: .036, 3: .072, 6: .144, 9: .265, 12: .483}
CUM_COST = {0: 0., 3: .036, 6: .108, 9: .252, 12: .517, 15: 1.}
POWDER_RECOVERY = .50
SPEED_ROLLS = {
    (85, "Epic"): ((2, .33), (3, .33), (4, .33), (5, .01)),
    (85, "Heroic"): ((2, 1/3), (3, 1/3), (4, 1/3)),
    (88, "Epic"): ((3, .33), (4, .34), (5, .33)),
    (88, "Heroic"): ((2, 1/3), (3, 1/3), (4, 1/3)),
}
SPD_UPGRADE = tuple(ROLL_BOUNDS["Speed"]["reforge"])
SPEED_BASE_VALUE = 5.0
FIRST_SPEED_PROBE_VALUE = .12  # Share of terminal value assigned to finding a promising next state.
CONTINUE_CODES = {"MUST_PUSH", "SPEED_CHECK", "CONTINUE"}


class Outcome(NamedTuple):
    utility: float = 0.
    spent: float = 0.
    refund: float = 0.
    p_gate: float = 0.
    p_core: float = 0.

    def value(self, price):
        return self.utility - price * (self.spent - self.refund)


def _pay_for_step(options, cost):
    sums = [0.] * len(Outcome._fields)
    for p, outcome in options:
        for column, value in enumerate(outcome):
            sums[column] += p * value
    sums[1] += cost
    return Outcome(*sums)


def _sale(stage):
    return POWDER_RECOVERY * CUM_COST[stage]


def _metrics(outcome, stage, price):
    spent = max(0., outcome.spent)
    cost = max(0., spent - outcome.refund + _sale(stage))
    roi = outcome.utility / cost if cost > 1e-12 else 0.
    return {"exp_cost": cost, "gross_exp_cost": spent, "roi": roi,
            "should_continue": outcome.value(price) > price * _sale(stage) + 1e-10}


def _speed_branches(stage, speed, rolls, red, distribution, can_unlock):
    if not red and stage == 9:
        if speed or not can_unlock:
            return ((1., speed, rolls),)
        return ((1 - can_unlock, 0, 0), *((p * can_unlock, delta, 0) for delta, p in distribution))
    if not speed:
        return ((1., 0, 0),)
    hit = 1 / (3 if not red and stage < 9 else 4)
    return ((1 - hit, speed, rolls), *((p * hit, speed + delta, rolls + 1) for delta, p in distribution))


@lru_cache(maxsize=512)
def _speed_solver(roll_level, rank, reforgeable, price, reward, goals, unlock_chance):
    distribution = SPEED_ROLLS[roll_level, rank]

    def branches(stage, speed, rolls):
        return _speed_branches(stage, speed, rolls, rank == "Epic", distribution, unlock_chance)

    @lru_cache(maxsize=None)
    def force(stage, speed, rolls):
        return _pay_for_step(((p, best(stage + 3, s, n)) for p, s, n in branches(stage, speed, rolls)),
                             STEP_COST[stage])

    @lru_cache(maxsize=None)
    def final_prob(stage, speed, rolls):
        if stage == 15:
            total = speed + (SPD_UPGRADE[rolls] if reforgeable and speed else 0)
            return float(total >= goals[0]), float(total >= goals[1])
        result = [0., 0.]
        for p, s, n in branches(stage, speed, rolls):
            a, b = final_prob(stage + 3, s, n)
            result[0] += p * a
            result[1] += p * b
        return tuple(result)

    @lru_cache(maxsize=None)
    def best(stage, speed, rolls):
        stop = Outcome(refund=_sale(stage))
        if stage < 15:
            proceed = force(stage, speed, rolls)
        else:
            a, b = final_prob(stage, speed, rolls)
            proceed = Outcome(reward[0] * (a - b) + reward[1] * b, p_gate=a, p_core=b)
        return proceed if proceed.value(price) > stop.value(price) + 1e-10 else stop

    return force, best, final_prob, branches


def _min_speed(best, stage, rolls, price, reforgeable, goals):
    if stage == 15:
        return max(1, goals[0] - (SPD_UPGRADE[rolls] if reforgeable else 0))
    return next((value for value in range(1, goals[1] + 1)
                 if best(stage, value, rolls).value(price) > price * _sale(stage) + 1e-10), None)


def _next_speed_targets(best, branches, stage, speed, rolls, price, reforgeable, goals):
    by_speed = defaultdict(set)
    for probability, value, counter in branches(stage, speed, rolls):
        if probability:
            by_speed[value].add(counter)
    yes, ambiguous = [], []
    for value, counters in sorted(by_speed.items()):
        viable = [(_min_speed(best, stage + 3, counter, price, reforgeable, goals) or float("inf")) <= value
                  for counter in counters]
        if all(viable):
            yes.append(value)
        elif any(viable):
            ambiguous.append(value)
    return yes, ambiguous


def exact_speed_stopping_dp(stage, spd_val, spd_rolls=0, *, level=85, rank="Epic",
                            reforgeable=True, lambda_=1.6, value_multiplier=1.0,
                            goals=(20, 22), unlock_chance=0., roll_level=None, _all_lines=True):
    """Exact under the supplied discrete roll table; p20/p22 are if taken to finish."""
    roll_level = roll_level or level
    reforgeable = bool(level == 85 and reforgeable)
    stage = stage // 3 * 3
    reward = (value_multiplier, 3 * value_multiplier)
    force, best, _, branches = _speed_solver(roll_level, rank, reforgeable, lambda_, reward, tuple(goals), unlock_chance)
    _, _, full_prob, _ = _speed_solver(roll_level, rank, reforgeable, lambda_, reward, (20, 22), unlock_chance)
    outcome = force(stage, spd_val, spd_rolls) if stage < 15 else best(stage, spd_val, spd_rolls)
    raw_p20, raw_p22 = full_prob(stage, spd_val, spd_rolls)
    targets, ambiguous = (_next_speed_targets(best, branches, stage, spd_val, spd_rolls, lambda_, reforgeable, goals)
                          if stage < 15 else ([], []))
    levels = (3, 6, 9, 12) if _all_lines else tuple(n for n in (stage + 3,) if n < 15)
    lines = {}
    for n in levels:
        rolls = min(completed_upgrades(rank, n), spd_rolls + max(0, completed_upgrades(rank, n) - completed_upgrades(rank, stage)))
        lines[n] = _min_speed(best, n, rolls, lambda_, reforgeable, goals)
    metrics = _metrics(outcome, stage, lambda_)
    return {**metrics, "p20": raw_p20, "p22": raw_p22, "spd_roi": metrics["roi"],
            "p_gate": outcome.p_gate, "p_core": outcome.p_core, "min_spd_by_stage": lines,
            "min_speed_next": targets[0] if targets else None, "possible_speed_next": targets + ambiguous,
            "goal_speed": goals[0]}


def _first_speed_probe(speed, level, roll_level, reforgeable, target, value):
    """Value just one +3 roll, without assigning it a finished-gear payout."""
    distribution = SPEED_ROLLS[roll_level, "Epic"]
    low, high = distribution[0][0], distribution[-1][0]
    max_remaining = 4 * high + (SPD_UPGRADE[5] if level == 85 and reforgeable else 0)
    # Count above-minimum speed rolls that still have a path to the target.
    chance = sum(p for delta, p in distribution if delta > low and speed + delta + max_remaining >= target) / 4
    return chance * value * FIRST_SPEED_PROBE_VALUE / STEP_COST[0]


@lru_cache(maxsize=4096)
def _roll_options(stat, roll_level, rank):
    if stat == "Speed":
        return SPEED_ROLLS[roll_level, rank]
    if roll_level == 88:
        low, _, high, _ = LV88_ROLL_BOUNDS[stat]
        if stat == "CriticalHitChancePercent":
            low = max(low, 4)
        return tuple((roll, 1 / (high - low + 1)) for roll in range(low, high + 1))
    dist = ROLL_BOUNDS[stat]["dist"]
    return tuple((roll, count / len(dist)) for roll, count in Counter(dist).items())


@lru_cache(maxsize=8192)
def _sum_chance(stat, total, rolls, level, rank):
    """Likelihood of observed legal totals under the model for an unmodified item."""
    if rolls == 0:
        return next((p for value, p in _roll_options(stat, level, rank) if value == total), 0.)
    return sum(p * _sum_chance(stat, total - value, rolls - 1, level, rank)
               for value, p in _roll_options(stat, level, rank) if total > value)


def _roll_histories(subs, stage, roll_level, rank):
    u = completed_upgrades(rank, stage)
    options = [rolls for rolls in product(*(range(x["min_rolls"], x["max_rolls"] + 1) for x in subs))
               if sum(rolls) == u]
    # Before the Heroic unlock, the fourth line cannot have received any early rolls.
    if rank == "Heroic" and stage == 12:
        # The source usually preserves the fourth line's order. Do not infer its
        # identity from position when the import/recognizer has reordered lines.
        options = [rolls for rolls in options if 0 in rolls]
    likelihoods = []
    for rolls in options:
        weight = float(factorial(u))
        for stat, n in zip(subs, rolls):
            weight *= _sum_chance(stat["type"], stat["value"], n, roll_level, rank) / factorial(n)
        likelihoods.append(weight)
    total = sum(likelihoods)
    if total:
        return [(rolls, p / total) for rolls, p in zip(options, likelihoods) if p]
    # Event gear can pass the separate validator while lying outside an
    # empirical roll distribution. All still-feasible histories remain possible.
    return [(rolls, 1 / len(options)) for rolls in options]


# Use half-GS buckets; keep the exact Fribbels formula in the owning evaluator.
BUCKET = .5


def _bucket(value):
    return int(round(value / BUCKET))


@lru_cache(maxsize=4096)
def _stat_gains(stat, weight, old, new, roll_level, rank, reforge):
    increments = defaultdict(float)
    ref = ROLL_BOUNDS[stat]["reforge"] if reforge else (0,) * 6
    extra = ref[new] - (ref[old] if old >= 0 else 0)
    for delta, chance in _roll_options(stat, roll_level, rank):
        increments[_bucket((delta + extra) * weight)] += chance
    return tuple(increments.items())


@lru_cache(maxsize=4096)
def _stat_transition(gains, core):
    deltas, probabilities = zip(*gains)
    grid = np.arange(core + 1, dtype=np.intp)[:, None] + deltas
    return np.minimum(grid, core), np.array(probabilities)


@lru_cache(maxsize=384)
def _stat_table(stats, current, counts, unlock, roll_level, rank, reforge, gate, core, reward, price, synergy):
    """One backward solve; roll counters are included to price reforge increments."""
    weight_map = dict(stats)
    # Once above the core line, more GS cannot alter a decision.
    points = np.arange(core + 1)
    at_gate, at_core = points >= gate, points >= core
    reward_curve = np.where(at_core, reward[1], np.where(at_gate, reward[0], 0.)) * synergy
    terminal_keep = reward_curve > price * _sale(15)
    terminal = np.stack((np.where(terminal_keep, reward_curve, 0.), np.zeros_like(points),
                         np.where(terminal_keep, 0., _sale(15)), terminal_keep & at_gate,
                         terminal_keep & at_core))
    no_keep = np.zeros(len(points), dtype=bool)

    @lru_cache(maxsize=None)
    def step(stage, names, rolls):
        if stage == 15:
            return terminal, terminal, terminal_keep, None
        stop = np.array([0., 0., _sale(stage), 0., 0.])[:, None]
        # If even guaranteed core gear cannot repay all remaining material,
        # stopping dominates every path. The root's forced roll is still priced.
        if stage != current and reward[1] * synergy <= price * (1 - _sale(stage)):
            return np.broadcast_to(stop, terminal.shape), None, no_keep, None
        projected = np.zeros((5, len(points)), dtype=float)
        if rank == "Heroic" and stage == 9 and len(names) == 3:
            children = ((stat, -1, names + (stat,), rolls + (0,)) for stat in unlock)
            n_options = len(unlock)
        else:
            children = ((stat, prev, names, rolls[:i] + (prev + 1,) + rolls[i + 1:])
                        for i, (stat, prev) in enumerate(zip(names, rolls)))
            n_options = len(names)
        for stat, previous, next_names, next_counts in children:
            best, *_ = step(stage + 3, next_names, next_counts)
            gains = _stat_gains(stat, weight_map[stat], previous, previous + 1, roll_level, rank, reforge)
            if len(gains) == 1 and gains[0][0] == 0:
                projected += best
            else:
                lookup, probability = _stat_transition(gains, core)
                projected += best[:, lookup] @ probability
        projected /= n_options
        projected[1] += STEP_COST[stage]
        keep = projected[0] - price * (projected[1] - projected[2]) > price * _sale(stage) + 1e-10
        optimum = np.where(keep, projected, stop)
        if stage != current:
            return optimum, projected, keep, None
        if rank == "Heroic" and stage == 9 and len(names) == 3:
            future = [step(stage + 3, names + (stat,), rolls + (0,))[2] for stat in unlock]
        else:
            future = [step(stage + 3, names, rolls[:n] + (r+1,) + rolls[n+1:])[2] for n, r in enumerate(rolls)]
        # A line is advertised only if it works for all compatible next states.
        safe = np.flatnonzero(np.logical_and.reduce(future))
        possible = np.flatnonzero(np.logical_or.reduce(future))
        return optimum, projected, keep, (int(safe[0]) if len(safe) else None,
                                           int(possible[0]) if len(possible) else None)

    names = tuple(stat for stat, _ in stats if stat not in unlock)
    result = step(current, names, counts)
    step.cache_clear()
    return result[1], result[3]


def evaluate_stat_stopping(gear, enriched, *, gate, core, category, lambda_, reward=(1., 3.),
                           multiplier=1., roll_level=None, synergy=1., histories=None):
    stage = gear["enhance"] // 3 * 3
    rank = gear["rank"]
    roll_level = roll_level or gear["level"]
    reforge = gear["level"] == 85 and gear.get("reforgeable", True)
    weights = ROLE_WEIGHTS[category]
    order = sorted(range(len(enriched)), key=lambda i: enriched[i]["type"])
    names = tuple(enriched[i]["type"] for i in order)
    unlock = tuple(sorted(set(ROLL_BOUNDS) - set(names) - forbidden_substats(gear["gear"], gear["main"]["type"]))) if rank == "Heroic" and stage < 12 else ()
    stats = tuple((stat, round(FRIBBELS_WEIGHTS[stat] * weights.get(stat, 0.), 5)) for stat in names + unlock)
    values = [enriched[i]["value"] for i in order]
    if histories is None:
        histories = _roll_histories(enriched, stage, roll_level, rank)
    projected = np.zeros(5)
    safe_lines, possible_lines = [], []
    for history, probability in histories:
        rolls = tuple(history[i] for i in order)
        curve, (safe, possible) = _stat_table(stats, stage, rolls, unlock, roll_level, rank, reforge,
                                             ceil(gate / BUCKET), ceil(core / BUCKET),
                                             tuple(v * multiplier for v in reward), lambda_, synergy)
        points = sum((value + (ROLL_BOUNDS[stat]["reforge"][rolled] if reforge else 0)) * weight
                     for value, (stat, weight), rolled in zip(values, stats, rolls))
        projected += probability * curve[:, min(curve.shape[1] - 1, _bucket(points))]
        safe_lines.append(safe)
        if possible is not None:
            possible_lines.append(possible)
    outcome = Outcome(*map(float, projected))
    metrics = _metrics(outcome, stage, lambda_)
    return {**metrics, "p_gate": outcome.p_gate, "p_core": outcome.p_core, "stat_roi": metrics["roi"],
            "min_gs_next": max(safe_lines) * BUCKET if safe_lines and None not in safe_lines else None,
            "min_possible_gs_next": min(possible_lines) * BUCKET if possible_lines else None}


def roi_scope_issue(gear):
    level, rank, enhance = gear["level"], gear["rank"], gear["enhance"]
    if level not in (85, 88):
        return f"非 85/88 级（当前 {level} 级）"
    if rank not in ("Epic", "Heroic"):
        label = {"Rare": "蓝装", "Good": "绿装", "Normal": "白装"}.get(rank, rank)
        return f"只支持红装和紫装（当前 {label}）"
    if not 0 <= enhance < 15:
        return "没有可评估的下一档强化"
    if gear.get("modified"):
        return "已打转换石"
    if gear["set"] not in VALID_SETS:
        return "套装未识别"
    return None


def roi_unavailable_reason(gear):
    """Explain a missing decision after this item has been evaluated."""
    issue = roi_scope_issue(gear)
    if issue is None:
        (ok, errors, _), _ = _validate_with_roll_level(gear, gear["level"])
        issue = "现有词条无法还原强化跳点" if ok else f"词条校验未通过：{errors[0]}"
    return f"{issue}，不参与 ROI 排期"


def evaluate_roi_decision(gear, profile, *, validated=None):
    if roi_scope_issue(gear) is not None:
        return None
    level, rank, enhance = gear["level"], gear["rank"], gear["enhance"]
    (ok, _, subs), roll_level = validated if validated is not None else _validate_with_roll_level(gear, level)
    if not ok:
        return None
    stage, category = enhance // 3 * 3, role_for_gear(gear)
    slot, set_key = gear["gear"], gear["set"]
    set_gap = profile["set_slot_gaps"][f"{set_key}|{slot}"]
    cat_gap = profile["category_slot_gaps"][f"{category}|{slot}"]
    pool = pool_key(gear)
    price = profile["pool_lambda"][pool]
    counts = profile["combo_inventory"].get(combo_key(gear), {"blanks": 0, "finished": 0})
    rare = (profile["meta"]["source"] == "gear_txt" and slot in RIGHT_SLOTS and
            counts["blanks"] <= 1 and counts["finished"] <= 4)
    gate = cat_gap["gatekeeper_gs"]
    active_set = set_gap.get("active", set_gap["demand_k"] > 0)
    if set_gap.get("primary", set_gap["demand_k"] >= PRIMARY_SET_DEMAND):
        alpha = min(.7, max(.18, .30 + .5 * (set_gap["set_mult"] - 1)))
        gate = (1 - alpha) * gate + alpha * set_gap["set_gatekeeper"]
    core = max(gate + 4, cat_gap["core_gs"])
    multiplier = cat_gap["gap_mult"] * set_gap["set_mult"] * (1.15 if rare else 1.)
    flat_right = slot in RIGHT_SLOTS and gear["main"]["type"] in FLAT_STATS
    spd = next(((i, s["value"]) for i, s in enumerate(subs) if s["type"] == "Speed"), (None, 0))
    can_test_speed = slot != "Boots" and (spd[1] or rank == "Heroic" and stage < 12)
    histories = _roll_histories(subs, stage, roll_level, rank) if not flat_right or can_test_speed else ()
    if not histories and (not flat_right or can_test_speed):
        return None
    attr = {"stat_roi": 0., "should_continue": False, "p_gate": 0., "p_core": 0., "exp_cost": 0.,
            "gross_exp_cost": 0., "min_gs_next": None, "min_possible_gs_next": None} if flat_right else evaluate_stat_stopping(
        gear, subs, gate=gate, core=core, category=category, lambda_=price,
        multiplier=multiplier, reward=GOALS[profile["meta"]["goal_mode"]],
        roll_level=roll_level, histories=histories,
    )
    speed_options = None
    speed_gap = profile["category_slot_gaps"][f"一速|{slot}"]
    if can_test_speed:
        gate_spd = ceil(speed_gap["gatekeeper_gs"])
        # Once the rolling replacement line itself exceeds the core reference,
        # a roll below that replacement line must not earn either payout.
        goals = (gate_spd, max(gate_spd, ceil(speed_gap["core_gs"])))
        speed_value = SPEED_BASE_VALUE * speed_gap["gap_mult"] * (.7 + .3 * set_gap["set_mult"])
        legal = set(ROLL_BOUNDS) - {s["type"] for s in subs} - forbidden_substats(slot, gear["main"]["type"])
        unlock_chance = 1 / len(legal) if "Speed" in legal else 0.
        by_speed_rolls = defaultdict(float)
        for rolls, p in histories:
            by_speed_rolls[rolls[spd[0]] if spd[0] is not None else 0] += p
        plans = [(p, exact_speed_stopping_dp(
            stage, spd[1], rolls, level=level, rank=rank, reforgeable=gear.get("reforgeable", True),
            lambda_=price, value_multiplier=speed_value,
            goals=goals, unlock_chance=unlock_chance, roll_level=roll_level, _all_lines=False,
        )) for rolls, p in by_speed_rolls.items()]
        speed_options = {key: sum(p * option[key] for p, option in plans)
                         for key in ("p20", "p22", "p_gate", "p_core", "exp_cost", "gross_exp_cost")}
        utility = sum(p * option["spd_roi"] * option["exp_cost"] for p, option in plans)
        cost = speed_options["exp_cost"]
        targets = [d["min_speed_next"] for _, d in plans]
        safe_line = max(targets) if targets and all(target is not None for target in targets) else None
        possible = {speed for _, d in plans for speed in d["possible_speed_next"]}
        speed_options.update(spd_roi=utility / cost if cost else 0.,
                             should_continue=utility > price * cost + 1e-10,
                             min_speed_next=safe_line,
                             min_possible_speed_next=min(possible) if possible else None,
                             goal_speed=goals[0])
        if (not speed_options["should_continue"] and enhance == 0 and rank == "Epic"
                and spd[1] == 5 and speed_gap["demand_k"]):
            probe_roi = _first_speed_probe(
                spd[1], level, roll_level, gear.get("reforgeable", True), goals[1], speed_value)
            if probe_roi > price:
                speed_options.update(spd_roi=probe_roi, should_continue=True, exp_cost=STEP_COST[0],
                                     gross_exp_cost=STEP_COST[0], p_gate=0., p_core=0.,
                                     min_speed_next=None, min_possible_speed_next=None, probe_only=True)
    dual = bool(attr["should_continue"] and speed_options and speed_options["should_continue"])
    take_speed = bool(speed_options and speed_options["should_continue"] and
                      (not attr["should_continue"] or speed_options["spd_roi"] > attr["stat_roi"]))
    chosen = speed_options if take_speed else attr
    roi = chosen["spd_roi"] if take_speed else attr["stat_roi"]
    if dual:
        roi *= 1.08  # Flexibility premium, not a second payout for the same roll.
    label = "测速" if take_speed else category
    next_stage = stage + 3
    if chosen["should_continue"]:
        headline = f"强化到 +{next_stage}"
        if dual:
            reason = ("速度和属性都值得投入最后一档。" if next_stage == 15
                      else "速度、属性都有潜力。强化后重新截图看下一档。")
        elif take_speed:
            line = speed_options["min_speed_next"]
            possible = speed_options["min_possible_speed_next"]
            if speed_options.get("probe_only"):
                reason = f"只试到 +3，冲 {goals[1]} 速；没跳速度就停，跳了再识别。"
            elif next_stage == 15:
                reason = f"最后一档测速，目标 {speed_options['goal_speed']} 速。"
            elif line and line == possible:
                reason = f"到 {line} 速可续；低于 {line} 速就停测速。"
            elif line and possible is not None:
                reason = f"到 {line} 速可续；低于 {possible} 速停测速；中间值重新截图判断。"
            else:
                reason = "这档用来测速。强化后重新截图看是否继续。"
        else:
            line = attr["min_gs_next"]
            possible = attr["min_possible_gs_next"]
            reason = f"成品达标率 {attr['p_gate']:.1%}"
            if set_gap["band"] in ("极缺", "偏紧"):
                reason += f" · {VALID_SETS[set_key]}缺口部位"
            reason += "。"
            if next_stage < 15:
                if line is not None and line == possible:
                    reason += f"到 +{next_stage} 后，≥{line:g} 有效 GS 可续，否则停。"
                elif line is not None:
                    reason += f"到 +{next_stage} 后，≥{line:g} 有效 GS 可续，<{possible:g} 就停；中间值重新识别。"
                elif possible is not None:
                    reason += f"到 +{next_stage} 后，<{possible:g} 有效 GS 就停，否则重新识别。"
                else:
                    reason += "强化后重新截图看下一档。"
        code = "SPEED_CHECK" if take_speed and not dual else ("MUST_PUSH" if roi >= 1.15 * price else "CONTINUE")
    else:
        solid_base = max(calc_fribbels_gs(subs) / (4 + completed_upgrades(rank, stage)),
                         sum(min(s["value"], ROLL_BOUNDS[s["type"]]["maxR"]) * FRIBBELS_WEIGHTS[s["type"]] for s in subs) / 4)
        reset = (not flat_right and enhance in (6, 9, 12) and active_set and solid_base >= 6 and
                 (rare or set_gap["set_mult"] >= 1.35))
        code = "LOCK_RESET" if reset else "STOP_SELL"
        if flat_right and (slot == "Boots" or spd[1] < 18):
            headline, reason = "停手", ("固定主属性鞋不值得再投石。" if slot == "Boots"
                                         else "固定主属性只考虑测速，当前测速收益不足。")
        elif reset:
            headline, reason = "锁定", "先停手，符合重置条件时再用重置石。"
        elif (rare or (profile["meta"]["stage_preset"] == "starter_pve" and rank == "Heroic")
              or effective_gs(gear, category) >= gate or (slot != "Boots" and spd[1] >= 18)):
            headline, reason = "保留", "可留作补位，这档不投强化石。"
        elif stage == 0:
            headline, reason = "停手", "先维持 +0，把材料留给更有潜力的胚子。"
        else:
            headline, reason = "停手", f"续强不如开新胚划算，不投 +{next_stage}。"
    return {
        "code": code, "action": f"{headline} · {reason}", "headline": headline, "reason": reason,
        "category": category, "route": label, "dual": dual,
        "pool": pool, "lambda": round(price, 4), "roi": round(roi, 4), "next_stage": next_stage,
        "next_cost": STEP_COST[stage], "exp_cost": round(chosen["exp_cost"], 5),
        "gross_exp_cost": round(chosen["gross_exp_cost"], 5),
        "surplus": round((roi - price) * chosen["exp_cost"], 6),
        "p_gate": round(chosen["p_gate"], 6), "p_core": round(chosen["p_core"], 6),
        "gatekeeper_gs": round(gate, 1), "core_gs": round(core, 1), "scarce": rare, "set_band": set_gap["band"],
        "stat": attr, "speed": speed_options,
    }


def keep_equipped(decision, equipped):
    if equipped and decision and decision["code"] == "STOP_SELL":
        reason = "正在穿戴，这档不投强化石。"
        return dict(decision, headline="保留", reason=reason, action=f"保留 · {reason}")
    return decision
