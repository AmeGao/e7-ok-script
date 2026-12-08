"""Budgeted decisions and portable reports, independent of the desktop UI."""

from collections import Counter
import csv
from html import escape
from math import isfinite, sqrt
from pathlib import Path

from .account_profile import POOLS, SLOT_NAMES, TRIAL_BUDGETS, shortage_summary
from .gs_engine import _validate_with_roll_level
from .schema import SLOTS, VALID_SETS
from .stopping_engine import CONTINUE_CODES, evaluate_roi_decision, keep_equipped, roi_scope_issue

POOL_NAMES = dict(zip(POOLS, ("装备石", "饰品石")))


def _candidates(snapshot):
    for item in snapshot["items"]:
        gear = item["gear"]
        if gear["enhance"] >= 15:
            continue
        valid = _validate_with_roll_level(gear, gear["level"]) if roi_scope_issue(gear) is None else None
        yield item, valid


def _decisions(rows, profile, progress, start=0, total=None):
    for i, (item, valid) in enumerate(rows, 1):
        if progress and (i == 1 or i % 25 == 0 or i == len(rows)):
            progress(start + i, total or len(rows))
        gear = item["gear"]
        decision = evaluate_roi_decision(gear, profile, validated=valid) if valid is not None else None
        decision = keep_equipped(decision, item.get("equipped"))
        item_id = item.get("id")
        yield {"id": item_id, "queue_id": item_id if item_id is not None else f"file:{i}",
               "owner": item.get("owner", ""), "set": gear["set"], "slot": gear["gear"],
               "main": gear["main"]["type"], "level": gear["level"], "rank": gear["rank"],
               "enhance": gear["enhance"], "gear": gear, "decision": decision}


def estimated_budgets(profile):
    return dict(zip(POOLS, TRIAL_BUDGETS[profile["meta"]["stage_preset"]]))


def _check_budgets(budgets):
    if any(not isfinite(budgets[key]) or budgets[key] < 0 for key in POOLS):
        raise ValueError("两个强化石池的预算必须是非负数（+0→+15 等价份）")


def priority_key(row):
    d = row["decision"]
    if d is None:
        return (float("inf"), 0, -row["enhance"], str(row["queue_id"]))
    return (-d["roi"], -d["surplus"], -row["enhance"], str(row["id"] or ""))


def _report(snapshot, profile, rows, budgets, budget_label):
    pools = {}
    for pool in POOLS:
        candidates = sorted((row for row in rows if row["decision"] and row["decision"]["pool"] == pool and
                             row["decision"]["code"] in CONTINUE_CODES), key=priority_key)
        chosen, waiting = [], []
        actual = 0.
        expected = 0.
        slots = Counter()
        for row in candidates:
            d = row["decision"]
            cost = d["next_cost"]
            slot_key = f"{row['set']}|{row['slot']}"
            gap = profile["set_slot_gaps"][slot_key]
            # Don't reserve an entire pool for alternates that all fill the same shortage.
            cap = max(2, round(max(0., gap["demand_k"] - gap["supply_at_meta"])) + 1)
            if len(chosen) < 30 and actual + cost <= budgets[pool] + 1e-9 and slots[slot_key] < cap:
                chosen.append(row)
                slots[slot_key] += 1
                actual += cost
                expected += d["gross_exp_cost"]
            else:
                waiting.append(row)
        pools[pool] = {"name": POOL_NAMES[pool], "budget": budgets[pool], "pool_line": profile["pool_lambda"][pool],
                       "next_spend": round(actual, 5), "future_expected_gross": round(expected, 5),
                       "selected": chosen, "waiting": waiting}
    recommended = sorted((row for pool in pools.values() for row in pool["selected"]), key=priority_key)
    counts = Counter(row["slot"] for row in recommended)
    return {"source": snapshot["source"], "meta": profile["meta"], "pools": pools, "budget_label": budget_label,
            "recommended": recommended, "slot_counts": {slot: counts[slot] for slot in SLOTS},
            "shortages": shortage_summary(profile, 10), "unsupported": sum(row["decision"] is None for row in rows),
            "rows": rows,
            "unfinished": sorted((row for row in rows if row["enhance"] > 0),
                                 key=lambda row: (not bool(row["decision"]), -row["enhance"], str(row["id"] or "")))}


def plan_inventory(snapshot, profile, budgets=None, progress=None):
    rows = list(_candidates(snapshot))
    budget_label = "手动预算" if budgets is not None else "阶段试炼预算"
    budgets = budgets if budgets is not None else estimated_budgets(profile)
    _check_budgets(budgets)
    decisions = list(_decisions(rows, profile, progress))
    return _report(snapshot, profile, decisions, budgets, budget_label)


def calibrate_inventory(snapshot, profile, progress=None, *, budgets=None):
    """Three damped fixed-point estimates, then evaluate against the resulting lines."""
    rows = list(_candidates(snapshot))
    budget_label = "手动预算" if budgets is not None else "阶段试炼预算"
    budgets = budgets if budgets is not None else estimated_budgets(profile)
    _check_budgets(budgets)
    profile["meta"]["planning_budgets"] = budgets
    profile_prior = dict(profile["pool_lambda"])
    trial = estimated_budgets(profile)
    total = max(1, 4 * len(rows))
    for iteration in range(3):
        spending = Counter()
        opportunities = Counter()
        eligible = Counter()
        for row in _decisions(rows, profile, progress, iteration * len(rows), total):
            d = row["decision"]
            if d is None:
                continue
            pool = d["pool"]
            opportunities[pool] += 1
            if d["code"] in CONTINUE_CODES:
                spending[pool] += d["gross_exp_cost"]
                eligible[pool] += 1
        for pool in POOLS:
            if not opportunities[pool]:
                continue
            prior = profile["pool_lambda"][pool]
            ratio = (spending[pool] + .025) / (budgets[pool] + .025)
            if budgets[pool] >= trial[pool]:
                # Many of these first rolls will stop early. Don't raise the
                # line on a short queue merely because the survivors cost more.
                ratio = min(ratio, max(.65, (eligible[pool] + 1) / 23))
            # Damping and bounds prevent empty or overstocked accounts from
            # swinging between buy-everything and buy-nothing in the next round.
            profile["pool_lambda"][pool] = round(max(profile_prior[pool] * .65,
                min(12., prior * max(.76, min(1.40, sqrt(ratio))))), 4)
    decisions = list(_decisions(rows, profile, progress, 3 * len(rows), total))
    return _report(snapshot, profile, decisions, budgets, budget_label)


def gear_label(row):
    return f"{VALID_SETS.get(row['set'], row['set'])} · {SLOT_NAMES.get(row['slot'], row['slot'])} · {row['level']}级 +{row['enhance']}"


def _row_fields(row, *, deferred=False):
    d = row["decision"] or {}
    action = d.get("action", "词条不全或超出模型，先保留")
    if deferred:
        action = f"本轮先停 · 有余量再{d['headline']}"
    cost = d["exp_cost"] if d.get("code") in CONTINUE_CODES and not deferred else "—"
    return (row["id"] if row["id"] is not None else "—", gear_label(row), row["owner"] or "—",
            d.get("roi", "—"), cost, action)


def report_lines(report, *, limit=None):
    lines = [f"# 强化清单 · {report['source']}", "",
             f"{report['budget_label']}。预算单位：将一件 Lv85 装备从 +0 强到 +15 的经验等价量。",
             "清单只安排下一档。停手表示本档不再投材料，装备是否出售另看配装用途。",
             ""]
    sections = []
    for pool in report["pools"].values():
        title = f"{pool['name']} · 池线 {pool['pool_line']:g} · 本轮 {pool['next_spend']:g}/{pool['budget']:g} 份"
        sections.append((title, pool["selected"][:limit], False))
        if pool["waiting"]:
            sections.append((f"{pool['name']}暂缓（预算或同部位候选已满）", pool["waiting"][:limit], True))
    sections.append(("现存半成品", report["unfinished"][:limit], False))
    for title, rows, deferred in sections:
        lines.extend([f"## {title}", "", "| 编号 | 装备 | 穿戴 | ROI | 预期净耗 | 行动 |",
                      "| --- | --- | --- | ---: | ---: | --- |"])
        lines.extend("| " + " | ".join(str(x).replace("|", "\\|").replace("\n", " ") for x in _row_fields(row, deferred=deferred)) + " |"
                     for row in rows)
        if not rows:
            lines.append("| — | 本组没有候选 | — | — | — | — |")
        lines.append("")
    return lines


def export_report(report, folder, formats=("md", "html")):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for fmt in formats:
        path = folder / f"强化清单.{fmt}"
        if fmt == "md":
            path.write_text("\n".join(report_lines(report)), encoding="utf-8")
        elif fmt == "csv":
            with path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(("清单", "编号", "装备", "穿戴", "ROI", "预期净耗", "行动"))
                for pool in report["pools"].values():
                    for key, name in (("selected", "本轮"), ("waiting", "暂缓")):
                        writer.writerows((f"{pool['name']} {name}", *_row_fields(row, deferred=key == "waiting"))
                                         for row in pool[key])
                writer.writerows(("半成品", *_row_fields(row)) for row in report["unfinished"])
        elif fmt == "html":
            lines = report_lines(report)
            body = ["<h1>" + escape(lines[0][2:]) + "</h1>"]
            in_table = False
            for line in lines[1:]:
                if line.startswith("|"):
                    if not in_table:
                        body.append("<table>")
                        in_table = True
                    values = line[1:-1].replace("\\|", "∣").split("|")
                    if not all(set(value.strip()) <= set("-:") for value in values):
                        tag = "th" if values[0].strip() == "编号" else "td"
                        body.append("<tr>" + "".join(f"<{tag}>{escape(value.strip())}</{tag}>" for value in values) + "</tr>")
                else:
                    if in_table:
                        body.append("</table>")
                        in_table = False
                    if line.startswith("## "):
                        body.append(f"<h2>{escape(line[3:])}</h2>")
                    elif line:
                        body.append(f"<p>{escape(line)}</p>")
            if in_table:
                body.append("</table>")
            path.write_text("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>强化清单</title>
<style>body{font:16px/1.6 system-ui,sans-serif;margin:40px auto;max-width:1100px;padding:0 24px;color:#16243d;background:#f5f7fb}
h1{font-size:2rem}h2{margin:2.2em 0 .5em}table{width:100%;border-collapse:collapse;text-align:left;background:white}
th,td{padding:8px 12px;border-bottom:1px solid #dbe3ed}th{background:#e7effa}td:last-child{min-width:17em}</style>""" +
                            "\n".join(body) + "</html>", encoding="utf-8")
        else:
            raise ValueError(f"不支持的导出格式：{fmt}")
        paths.append(path)
    return paths
