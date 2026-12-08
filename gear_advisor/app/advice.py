"""Render the decision first without changing legacy evaluation or inventory rows."""

from html import escape
import re

from src.account_profile import SLOT_NAMES
from src.schema import VALID_SETS
from src.stopping_engine import CONTINUE_CODES


def forecast_captions(gear, forecast_stage):
    if forecast_stage == "reforge":
        prefix = "+15 并重铸" if gear["enhance"] < 15 else "重铸"
        return f"{prefix}预期中位 GS", f"{prefix}冲 20+ 速概率"
    return "+15 强化预期中位 GS", "+15 冲 20+ 速概率"


def decision_headline(decision):
    return {"停手": "立刻停手（可考虑分解）", "锁定": "停手 · 锁等重置石",
            "保留": "保留（本档不投）"}.get(decision["headline"], decision["headline"])


def decision_badge(decision):
    if not decision:
        return "待校对", "warning"
    headline = decision["headline"]
    if decision["code"] == "SPEED_CHECK" or decision.get("route") == "测速" and decision["code"] in CONTINUE_CODES:
        return f"试到 +{decision['next_stage']} 测速", "speed"
    if decision["code"] in CONTINUE_CODES:
        return headline, "push"
    if decision["code"] == "LOCK_RESET":
        return "停手 · 锁等重置石", "lock"
    return ("立刻停手", "stop") if headline == "停手" else ("保留", "neutral")


def advice_copy(gear, evaluation):
    decision = evaluation.get("roi_decision")
    if decision:
        return decision_headline(decision), decision["reason"]
    if evaluation.get("roi_unavailable"):
        return "保留（本档不投）", evaluation["roi_unavailable"]

    old_action = evaluation["action"]
    step = re.search(r"\+\d+", old_action)
    if step:
        headline = f"强化到 {step[0]}"
        if gear.get("enhance", 0) >= 12:
            return headline, ""
        if old_action.startswith("测速"):
            return headline, "这档用来测速。强化后重新截图看是否继续。"
        return headline, "强化后重新截图看下一档。"
    if old_action.startswith("重铸"):
        return "保留", "已到 +15，可按面板需求考虑重铸。"
    if "保留" in old_action or old_action.startswith(("高速备选", "过渡候选")):
        return "保留", "可留作配装，这档不投强化石。"
    return "停手", "强化优先级低，不再投入材料。"


def advice_headline_html(headline):
    tone = ("success" if headline.startswith("强化到") else
            "accent_text" if "锁" in headline else "danger" if "停手" in headline else "text")
    return f"<b style='color:%{tone}%;font-size:19px;'>{escape(headline)}</b>"


def advice_detail_html(gear, evaluation):
    _, reason = advice_copy(gear, evaluation)
    parts = [f"<span style='color:%text%;font-size:14px;'>{escape(reason)}</span>"] if reason else []
    d = evaluation.get("roi_decision")
    if d:
        slot = SLOT_NAMES.get(gear.get("gear"), "")
        scarcity = " · ★孤品" if d["scarce"] else ""
        set_name = VALID_SETS.get(gear.get("set"), "")
        route = escape(f"{set_name}·{slot} {d['set_band']}{scarcity}")
        cost = f" · 预期净耗 {d['exp_cost']:.2f} 份" if d["code"] in CONTINUE_CODES else ""
        parts.append(f"<span style='color:%text_secondary%;font-size:12px;'>"
                     f"单位石 ROI {d['roi']:.2f}（池线 {d['lambda']:.2f}）{cost} · {route}</span>")
    return "<br>".join(parts)
