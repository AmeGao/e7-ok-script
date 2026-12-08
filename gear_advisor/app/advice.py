"""Render the decision first without changing legacy evaluation or inventory rows."""

from html import escape
import re

from src.account_profile import SLOT_NAMES
from src.stopping_engine import CONTINUE_CODES


def advice_copy(gear, evaluation):
    decision = evaluation.get("roi_decision")
    if decision:
        return decision["headline"], decision["reason"]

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
    tone = ("success" if headline.startswith("强化到") else "danger" if headline == "停手"
            else "accent_text" if headline == "锁定" else "text")
    return f"<b style='color:%{tone}%;font-size:16px;'>{escape(headline)}</b>"


def advice_detail_html(gear, evaluation):
    _, reason = advice_copy(gear, evaluation)
    parts = [escape(reason)] if reason else []
    d = evaluation.get("roi_decision")
    if d:
        slot = SLOT_NAMES.get(gear.get("gear"), "")
        scarcity = " · ★孤品" if d["scarce"] else ""
        route = escape(f"{d['route']}·{slot} {d['set_band']}{scarcity}")
        cost = f" · 预期净耗 {d['exp_cost']:.2f} 份" if d["code"] in CONTINUE_CODES else ""
        parts.append(f"单位石 ROI <b>{d['roi']:.2f}</b>（池线 {d['lambda']:.2f}）{cost} · {route}")
    return "<br>".join(parts)
