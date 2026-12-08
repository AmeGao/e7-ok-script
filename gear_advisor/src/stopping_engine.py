"""Enhancement policy: exact discrete speed transitions and bucketed stat Bellman DP."""

from collections import Counter, defaultdict
from functools import lru_cache
from itertools import product
from math import ceil, factorial
from typing import NamedTuple

import numpy as np

from .account_profile import GOALS, ROLE_WEIGHTS, combo_key, effective_gs, pool_key, role_for_gear
from .gs_engine import (
    FRIBBELS_WEIGHTS, LV88_ROLL_BOUNDS, RIGHT_SLOTS, ROLL_BOUNDS,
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
MAX_BUCKET = 420
POINTS = np.arange(MAX_BUCKET + 1)


def _bucket(value):
    return int(round(value / BUCKET))


@lru_cache(maxsize=384)
def _stat_table(stats, current, counts, unlock, roll_level, rank, reforge, gate, core, reward, price, synergy):
    """One backward solve; roll counters are included to price reforge increments."""
    def gain(stat, old, new, delta):
        ref = ROLL_BOUNDS[stat]["reforge"] if reforge else (0,) * 6
        return _bucket((delta + ref[new] - (ref[old] if old >= 0 else 0)) * weight_map[stat])

    weight_map = dict(stats)
    paid_gate = gate * BUCKET
    paid_core = core * BUCKET

    @lru_cache(maxsize=None)
    def step(stage, names, rolls):
        if stage == 15:
            points = POINTS * BUCKET
            reward_curve = np.where(points >= paid_core, reward[1], np.where(points >= paid_gate, reward[0], 0.))
            # The bonus is for one usable item, not a sum of two independent item values.
            reward_curve = reward_curve * synergy
            keep = reward_curve > price * _sale(stage)
            optimum = np.stack((np.where(keep, reward_curve, 0.), np.zeros_like(points),
                                np.where(keep, 0., _sale(stage)), keep & (points >= paid_gate), keep & (points >= paid_core)))
            return optimum, optimum, keep, None
        projected = np.zeros((5, len(POINTS)), dtype=float)
        if rank == "Heroic" and stage == 9 and len(names) == 3:
            choices = ((st, gain(st, -1, 0, delta), p / len(unlock)) for st in unlock
                       for delta, p in _roll_options(st, roll_level, rank))
            for stat, delta, probability in choices:
                best, *_ = step(stage + 3, names + (stat,), rolls + (0,))
                projected += probability * best[:, np.minimum(POINTS + delta, MAX_BUCKET)]
        else:
            for n, (stat, previous) in enumerate(zip(names, rolls)):
                next_counts = rolls[:n] + (previous + 1,) + rolls[n + 1:]
                best, *_ = step(stage + 3, names, next_counts)
                increments = defaultdict(float)
                for delta, p in _roll_options(stat, roll_level, rank):
                    increments[gain(stat, previous, previous + 1, delta)] += p / len(names)
                for delta, probability in increments.items():
                    projected += probability * best[:, np.minimum(POINTS + delta, MAX_BUCKET)]
        projected[1] += STEP_COST[stage]
        keep = projected[0] - price * (projected[1] - projected[2]) > price * _sale(stage) + 1e-10
        stop = np.array([0., 0., _sale(stage), 0., 0.])
        optimum = np.where(keep, projected, stop[:, None])
        if stage != current:
            return optimum, projected, keep, None
        if rank == "Heroic" and stage == 9 and len(names) == 3:
            future = [step(stage + 3, names + (stat,), rolls + (0,))[2] for stat in unlock]
        else:
            future = [step(stage + 3, names, rolls[:n] + (r+1,) + rolls[n+1:])[2] for n, r in enumerate(rolls)]
        # A line is advertised only if it works for all compatible next states.
        possible = np.flatnonzero(np.logical_and.reduce(future))
        return optimum, projected, keep, int(possible[0]) if len(possible) else None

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
    names = tuple(x["type"] for x in enriched)
    unlock = tuple(sorted(set(ROLL_BOUNDS) - set(names) - forbidden_substats(gear["gear"], gear["main"]["type"]))) if rank == "Heroic" and stage < 12 else ()
    stats = tuple((stat, round(FRIBBELS_WEIGHTS[stat] * weights.get(stat, 0.), 5)) for stat in names + unlock)
    values = [x["value"] for x in enriched]
    if histories is None:
        histories = _roll_histories(enriched, stage, roll_level, rank)
    projected = np.zeros(5)
    lines = []
    for rolls, probability in histories:
        curve, next_line = _stat_table(stats, stage, rolls, unlock, roll_level, rank, reforge,
                                       ceil(gate / BUCKET), ceil(core / BUCKET),
                                       tuple(v * multiplier for v in reward), lambda_, synergy)
        points = sum((value + (ROLL_BOUNDS[stat]["reforge"][rolled] if reforge else 0)) * weight
                     for value, (stat, weight), rolled in zip(values, stats, rolls))
        projected += probability * curve[:, min(MAX_BUCKET, _bucket(points))]
        lines.append(round(next_line * BUCKET, 1) if next_line is not None else None)
    outcome = Outcome(*map(float, projected))
    metrics = _metrics(outcome, stage, lambda_)
    return {**metrics, "p_gate": outcome.p_gate, "p_core": outcome.p_core, "stat_roi": metrics["roi"],
            "min_gs_next": max(lines) if lines and all(line is not None for line in lines) else None}


def evaluate_roi_decision(gear, profile, *, validated=None):
    level, rank, enhance = gear["level"], gear["rank"], gear["enhance"]
    if level not in (85, 88) or rank not in ("Epic", "Heroic") or not 0 <= enhance < 15 or gear.get("modified"):
        return None
    (ok, _, subs), roll_level = validated if validated is not None else _validate_with_roll_level(gear, level)
    if not ok:
        return None
    stage, category = enhance // 3 * 3, role_for_gear(gear)
    slot, set_key = gear["gear"], gear["set"]
    if set_key not in VALID_SETS:
        return None
    set_gap = profile["set_slot_gaps"][f"{set_key}|{slot}"]
    cat_gap = profile["category_slot_gaps"][f"{category}|{slot}"]
    pool = pool_key(gear)
    price = profile["pool_lambda"][pool]
    counts = profile["combo_inventory"].get(combo_key(gear), {"blanks": 0, "finished": 0})
    rare = (profile["meta"]["source"] == "gear_txt" and slot in RIGHT_SLOTS and
            counts["blanks"] <= 1 and counts["finished"] <= 4)
    gate = cat_gap["gatekeeper_gs"]
    active_set = set_gap.get("active", set_gap["demand_k"] > 0)
    if active_set:
        alpha = min(.7, max(.18, .30 + .5 * (set_gap["set_mult"] - 1)))
        gate = (1 - alpha) * gate + alpha * set_gap["set_gatekeeper"]
    core = max(gate + 4, cat_gap["core_gs"])
    multiplier = cat_gap["gap_mult"] * set_gap["set_mult"] * (1.15 if rare else 1.)
    histories = _roll_histories(subs, stage, roll_level, rank)
    if not histories:
        return None
    attr = evaluate_stat_stopping(
        gear, subs, gate=gate, core=core, category=category, lambda_=price,
        multiplier=multiplier, reward=GOALS[profile["meta"]["goal_mode"]],
        roll_level=roll_level, histories=histories,
    )
    speed_options = None
    spd = next(((i, s["value"]) for i, s in enumerate(subs) if s["type"] == "Speed"), (None, 0))
    speed_gap = profile["category_slot_gaps"][f"一速|{slot}"]
    if slot != "Boots" and (spd[1] or rank == "Heroic" and stage < 12):
        goals = (max(18, ceil(speed_gap["gatekeeper_gs"])), max(20, ceil(speed_gap["core_gs"])))
        legal = set(ROLL_BOUNDS) - {s["type"] for s in subs} - forbidden_substats(slot, gear["main"]["type"])
        unlock_chance = 1 / len(legal) if "Speed" in legal else 0.
        by_speed_rolls = defaultdict(float)
        for rolls, p in histories:
            by_speed_rolls[rolls[spd[0]] if spd[0] is not None else 0] += p
        plans = [(p, exact_speed_stopping_dp(
            stage, spd[1], rolls, level=level, rank=rank, reforgeable=gear.get("reforgeable", True),
            lambda_=price, value_multiplier=2.8 * speed_gap["gap_mult"] * (.7 + .3 * set_gap["set_mult"]),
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
            if next_stage == 15:
                reason = f"最后一档测速，目标 {speed_options['goal_speed']} 速。"
            elif line and line == possible:
                reason = f"到 {line} 速可续；低于 {line} 速就停测速。"
            elif line and possible is not None:
                reason = f"到 {line} 速可续；低于 {possible} 速停测速；中间值重新截图判断。"
            else:
                reason = "这档用来测速。强化后重新截图看是否继续。"
        else:
            line = attr["min_gs_next"]
            reason = f"成品达标率 {attr['p_gate']:.1%}。"
            if next_stage < 15:
                reason += (f"强化后参考 {line:g} 有效 GS 续强。" if line is not None
                           else "强化后重新截图看下一档。")
        code = "SPEED_CHECK" if take_speed and not dual else ("MUST_PUSH" if roi >= 1.15 * price else "CONTINUE")
    else:
        solid_base = max(calc_fribbels_gs(subs) / (4 + completed_upgrades(rank, stage)),
                         sum(min(s["value"], ROLL_BOUNDS[s["type"]]["maxR"]) * FRIBBELS_WEIGHTS[s["type"]] for s in subs) / 4)
        reset = (enhance in (6, 9, 12) and active_set and solid_base >= 6 and
                 (rare or set_gap["set_mult"] >= 1.35))
        code = "LOCK_RESET" if reset else "STOP_SELL"
        if reset:
            headline, reason = "锁定", "先停手，符合重置条件时再用重置石。"
        elif (rare or (profile["meta"]["stage_preset"] == "starter_pve" and rank == "Heroic")
              or effective_gs(gear, category) >= gate or (slot != "Boots" and spd[1] >= 18)):
            headline, reason = "保留", "可留作补位，这档不投强化石。"
        elif stage == 0:
            headline, reason = "停手", "先维持 +0，没有其他用途再分解。"
        else:
            headline, reason = "停手", f"不强 +{next_stage}，没有其他用途再出售。"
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
