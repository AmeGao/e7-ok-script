"""Multi-backend Epic Seven multi-gear image recognizer.

Recognizes ALL visible gear cards on a game screenshot, ordered strictly
top-to-bottom (row by row), then left-to-right.

Supports:
1. OpenAI-Compatible VLM API (Qwen-VL / Doubao / GPT-4o-mini / Ollama)
2. Gemini Vision REST API
3. Offline local RapidOCR + 2D spatial card segmentation + multilingual parser
"""

import base64
import io
import json
import re
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image

from src.gs_engine import validate_gear
from src.schema import VALID_SETS
from .grid_recognizer import detect_and_recognize_inventory_grid

VISION_MULTI_PROMPT = """你是《第七史诗》(Epic Seven)全屏装备识别器。请扫描整张截图里所有能看到属性面板的装备卡片（可能有 1 件，也可能有多件排成网格），按游戏中「从上到下（逐行）、每行从左到右」的顺序提取每一件装备，只输出一个严格的 JSON 对象，不要输出任何额外文字。

顶层格式：{"items": [ ... ]}（如果画面中没有可见副属性的装备卡片，返回 {"items": []}）

items 中每件装备的字段规范（严格使用英文枚举）：
- rank: "Epic" (红装/传说) 或 "Heroic" (紫装/英雄)
- level: 整数，通常为 85、88 或 90
- enhance: 整数 0-15（未强化为 0；若为 90 级已重铸则填 15）
- gear: "Weapon" | "Helmet" | "Armor" | "Necklace" | "Ring" | "Boots"
- set: 以下之一: SpeedSet, CriticalSet, HitSet, DestructionSet, LifestealSet, CounterSet, ResistSet, HealthSet, AttackSet, DefenseSet, ImmunitySet, UnitySet, RageSet, RevengeSet, InjurySet, PenetrationSet, TorrentSet, ProtectionSet, ReversalSet, RiposteSet, PursuitSet, WarfareSet, WeakeningSet, FervorSet
- main: {"type": 属性枚举, "value": 整数}
- substats: 数组（3或4项），每项 {"type": 属性枚举, "value": 整数}
- modified: 布尔值（若副属性旁有转换石双箭头图标则为 true，否则 false）

属性枚举（严格区分带 % 与不带 %）：
- Speed, CriticalHitChancePercent, CriticalHitDamagePercent, AttackPercent, HealthPercent, DefensePercent, EffectivenessPercent, EffectResistancePercent, Attack, Health, Defense

输出示例：
{"items":[{"rank":"Epic","level":85,"enhance":0,"gear":"Armor","set":"WeakeningSet","main":{"type":"Defense","value":60},"substats":[{"type":"HealthPercent","value":8},{"type":"Speed","value":4},{"type":"CriticalHitChancePercent","value":5},{"type":"EffectivenessPercent","value":6}],"modified":false}]}
"""

SET_ALIASES = {
    "速度": "SpeedSet", "speed": "SpeedSet",
    "暴击": "CriticalSet", "暴擊": "CriticalSet", "critical": "CriticalSet",
    "命中": "HitSet", "hit": "HitSet",
    "破灭": "DestructionSet", "破滅": "DestructionSet", "毁灭": "DestructionSet", "destruction": "DestructionSet",
    "吸血": "LifestealSet", "lifesteal": "LifestealSet",
    "反击": "CounterSet", "反擊": "CounterSet", "counter": "CounterSet",
    "抗性": "ResistSet", "抵抗": "ResistSet", "resist": "ResistSet",
    "生命": "HealthSet", "health": "HealthSet",
    "攻击": "AttackSet", "攻擊": "AttackSet", "attack": "AttackSet",
    "防御": "DefenseSet", "防禦": "DefenseSet", "defense": "DefenseSet",
    "免疫": "ImmunitySet", "immunity": "ImmunitySet",
    "夹攻": "UnitySet", "夾攻": "UnitySet", "unity": "UnitySet",
    "愤怒": "RageSet", "憤怒": "RageSet", "rage": "RageSet",
    "复仇": "RevengeSet", "復仇": "RevengeSet", "revenge": "RevengeSet",
    "伤口": "InjurySet", "傷口": "InjurySet", "injury": "InjurySet",
    "穿透": "PenetrationSet", "贯通": "PenetrationSet", "貫通": "PenetrationSet", "penetration": "PenetrationSet",
    "激流": "TorrentSet", "torrent": "TorrentSet",
    "守护": "ProtectionSet", "守護": "ProtectionSet", "保护": "ProtectionSet", "保護": "ProtectionSet", "protection": "ProtectionSet",
    "逆袭": "ReversalSet", "逆襲": "ReversalSet", "reversal": "ReversalSet",
    "回击": "RiposteSet", "回擊": "RiposteSet", "riposte": "RiposteSet",
    "追击": "PursuitSet", "追擊": "PursuitSet", "pursuit": "PursuitSet",
    "开战": "WarfareSet", "開戰": "WarfareSet", "warfare": "WarfareSet",
    "弱化": "WeakeningSet", "weakening": "WeakeningSet",
    "全力": "FervorSet", "fervor": "FervorSet",
}

SLOT_ALIASES = {
    "武器": "Weapon", "weapon": "Weapon", "剑": "Weapon", "劍": "Weapon",
    "头盔": "Helmet", "頭盔": "Helmet", "头": "Helmet", "helmet": "Helmet", "helm": "Helmet",
    "铠甲": "Armor", "鎧甲": "Armor", "盔甲": "Armor", "护甲": "Armor", "armor": "Armor",
    "项链": "Necklace", "項鍊": "Necklace", "項鏈": "Necklace", "necklace": "Necklace",
    "戒指": "Ring", "ring": "Ring",
    "鞋子": "Boots", "靴": "Boots", "boots": "Boots", "boot": "Boots",
}

STAT_ALIASES = [
    (("暴击伤害", "暴擊傷害", "爆伤", "爆傷", "critical hit damage", "crit damage"), "CriticalHitDamagePercent", True),
    (("暴击率", "暴擊率", "暴击几率", "暴擊機率", "critical hit chance", "crit chance"), "CriticalHitChancePercent", True),
    (("效果命中", "effectiveness"), "EffectivenessPercent", True),
    (("效果抗性", "效果抵抗", "effect resistance"), "EffectResistancePercent", True),
    (("速度", "speed"), "Speed", False),
    (("攻击力", "攻擊力", "攻击", "攻擊", "attack"), "Attack", None),
    (("生命值", "生命力", "生命", "health"), "Health", None),
    (("防御力", "防禦力", "防御", "防禦", "defense"), "Defense", None),
]


def extract_json_object(text: str) -> Dict:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*([\{\[].*?[\}\]])\s*```", cleaned, re.DOTALL | re.IGNORECASE)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    obj = json.loads(cleaned)
    if isinstance(obj, list):
        return {"items": obj}
    return obj


def normalize_gear_dict(raw: Dict) -> Dict:
    rank_raw = str(raw.get("rank", "Epic")).lower()
    rank = "Heroic" if ("hero" in rank_raw or "紫" in rank_raw or "英雄" in rank_raw) else "Epic"

    level = int(raw.get("level", 85) or 85)
    enhance = int(raw.get("enhance", 0) or 0)
    if level >= 90:
        enhance = 15

    slot_raw = str(raw.get("gear", "Weapon"))
    slot = slot_raw if slot_raw in ("Weapon", "Helmet", "Armor", "Necklace", "Ring", "Boots") else "Weapon"
    for k, v in SLOT_ALIASES.items():
        if k in slot_raw.lower():
            slot = v
            break

    set_raw = str(raw.get("set", "SpeedSet"))
    gset = set_raw if set_raw in VALID_SETS else "SpeedSet"
    if set_raw not in VALID_SETS:
        low = set_raw.lower()
        for k, v in SET_ALIASES.items():
            if k in low:
                gset = v
                break

    main_obj = raw.get("main") or {}
    main_type = str(main_obj.get("type", ""))
    if not main_type:
        main_type = {"Weapon": "Attack", "Helmet": "Health", "Armor": "Defense"}.get(slot, "AttackPercent")
    main_val = int(round(float(main_obj.get("value", 0) or 0)))

    subs = []
    for s in raw.get("substats", []) or []:
        st = str(s.get("type", ""))
        val = int(round(float(s.get("value", 0) or 0)))
        if st and val > 0:
            subs.append({"type": st, "value": val})

    out = {
        "rank": rank,
        "level": level,
        "enhance": enhance,
        "gear": slot,
        "set": gset,
        "main": {"type": main_type, "value": main_val},
        "substats": subs[:4],
        "modified": bool(raw.get("modified", False)),
    }
    for meta_k in ("_grid_pos", "_norm_rect", "_viewport_rect", "_thumb_png", "_set_score", "_level_candidates"):
        if meta_k in raw:
            out[meta_k] = raw[meta_k]
    return out


def _match_stat_name_only(text: str) -> Optional[Tuple[str, Optional[bool]]]:
    low = text.lower().strip()
    if any(
        bad in low
        for bad in (
            "增加", "提升", "提高", "发生", "發生", "回合", "伤害量", "傷害量",
            "免疫", "反击", "反擊", "吸血", "穿透", "护盾", "護盾", "套装", "套裝",
            "评分", "評分", "分数", "分數", "score", "increase", "grant", "when ", "set",
        )
    ):
        return None
    for kws, base_type, always_pct in STAT_ALIASES:
        if any(kw in low for kw in kws):
            return base_type, always_pct
    return None


def _match_pure_number(text: str) -> Optional[Tuple[int, bool]]:
    s = text.strip().replace(",", "").replace(" ", "")
    m = re.fullmatch(r"\+?(\d+)\s*(%)?", s)
    if not m:
        return None
    return int(m.group(1)), bool(m.group(2))


def _match_stat_line(line: str, *, current_value=False) -> Optional[Tuple[str, int]]:
    low = line.lower().strip()
    if current_value:
        # The native enhancement panel annotates stat names with their roll count.
        low = re.sub(r"\s*\(\s*[1-5]\s*\)", "", low)
    name_hit = _match_stat_name_only(low)
    if not name_hit:
        return None
    base_type, always_pct = name_hit
    matches = list(re.finditer(r"(\d+)\s*(%)?", low))
    if not matches:
        return None
    # The enhancement interface can show current and projected values in one row.
    m = matches[0] if current_value else matches[-1]
    val = int(m.group(1))
    has_pct = bool(m.group(2))
    if always_pct is True:
        return base_type, val
    if always_pct is False:
        return base_type, val
    return (f"{base_type}Percent" if has_pct else base_type), val


def _extract_box_geom(ocr_result: List) -> List[Dict]:
    boxes = []
    for idx, item in enumerate(ocr_result or []):
        if not item or len(item) < 2:
            continue
        bbox, text = item[0], str(item[1]).strip()
        if not text:
            continue
        if isinstance(bbox, (list, tuple)) and len(bbox) >= 4 and isinstance(bbox[0], (list, tuple)):
            xs = [float(pt[0]) for pt in bbox]
            ys = [float(pt[1]) for pt in bbox]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            boxes.append({
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "xm": (x1 + x2) / 2.0, "ym": (y1 + y2) / 2.0,
                "h": max(12.0, y2 - y1), "text": text, "raw": item,
            })
        else:
            y = idx * 30.0
            boxes.append({
                "x1": 0.0, "y1": y, "x2": 100.0, "y2": y + 20.0,
                "xm": 50.0, "ym": y + 10.0, "h": 20.0, "text": text, "raw": item,
            })
    return boxes


def merge_ocr_boxes_to_rows(ocr_result: List) -> List[str]:
    """Merge OCR boxes sitting on the same horizontal row (left-to-right) within a single card."""
    boxes = _extract_box_geom(ocr_result)
    if not boxes:
        return []

    boxes.sort(key=lambda b: (b["ym"], b["x1"]))
    rows: List[List[Dict]] = []
    for b in boxes:
        if not rows:
            rows.append([b])
            continue
        cur = rows[-1]
        avg_y = sum(x["ym"] for x in cur) / len(cur)
        avg_h = sum(x["h"] for x in cur) / len(cur)
        if abs(b["ym"] - avg_y) <= max(14.0, avg_h * 0.68):
            cur.append(b)
        else:
            rows.append([b])

    out: List[str] = []
    for r in rows:
        r.sort(key=lambda x: x["x1"])
        out.append(" ".join(x["text"] for x in r))
    return out


def _is_boundary_box(text: str) -> bool:
    ll = text.lower()
    if any(kw in ll for kw in ("效果命中", "效果抗性", "效果抵抗", "effectiveness", "effect resistance")):
        return False
    return any(k in ll for k in ("评分", "評分", "分数", "分數", "score", "套装", "套裝", "传说", "傳說", "英雄", "epic", "heroic"))


def segment_ocr_boxes_into_cards(ocr_result: List) -> List[Tuple[Tuple[float, float], List[str]]]:
    """Segment a full-screen RapidOCR result into individual gear cards ordered top-to-bottom, left-to-right.

    Returns list of ((row_y, col_x), merged_rows_for_card).
    """
    boxes = _extract_box_geom(ocr_result)
    if not boxes:
        return []

    max_x = max(b["x2"] for b in boxes)
    avg_h = sum(b["h"] for b in boxes) / len(boxes)

    # 1. Find all stat-name candidate boxes across the entire screen
    stat_boxes = [b for b in boxes if _match_stat_name_only(b["text"]) is not None]
    if not stat_boxes:
        return [((0.0, 0.0), merge_ocr_boxes_to_rows(ocr_result))]

    # 2. Cluster stat-name boxes by x1 into distinct card columns
    stat_boxes.sort(key=lambda b: b["x1"])
    col_tol = max(48.0, min(110.0, max_x * 0.045))
    columns: List[List[Dict]] = []
    for sb in stat_boxes:
        if not columns:
            columns.append([sb])
            continue
        col_x = sum(c["x1"] for c in columns[-1]) / len(columns[-1])
        if abs(sb["x1"] - col_x) <= col_tol:
            columns[-1].append(sb)
        else:
            columns.append([sb])

    # Keep columns that have at least 2 stat lines (ignores stray single-word UI labels)
    valid_cols = [c for c in columns if len(c) >= 2]
    if not valid_cols:
        return [((0.0, 0.0), merge_ocr_boxes_to_rows(ocr_result))]

    col_xs = [sum(c["x1"] for c in col) / len(col) for col in valid_cols]
    # Estimate horizontal width of one card column
    if len(col_xs) >= 2:
        gaps = [col_xs[i + 1] - col_xs[i] for i in range(len(col_xs) - 1)]
        est_card_w = min(gaps)
    else:
        est_card_w = max(480.0, max_x - col_xs[0] + 40.0)

    col_slices: List[Tuple[float, float]] = []
    for i, cx in enumerate(col_xs):
        left = (cx - 65.0) if i == 0 else max(cx - 65.0, (col_xs[i - 1] + cx) / 2.0)
        right = (col_xs[i + 1] - 35.0) if i + 1 < len(col_xs) else (cx + est_card_w - 25.0)
        col_slices.append((max(0.0, left), right))

    # 3. Within each column, split stat boxes vertically into individual gear cards
    raw_cards: List[Tuple[float, float, float, float, List[Dict]]] = []
    for col_idx, col_stats in enumerate(valid_cols):
        c_left, c_right = col_slices[col_idx]
        col_all_boxes = [b for b in boxes if c_left <= b["xm"] <= c_right]
        boundary_ys = sorted(b["ym"] for b in col_all_boxes if _is_boundary_box(b["text"]))

        col_stats.sort(key=lambda b: b["y1"])
        groups: List[List[Dict]] = []
        for sb in col_stats:
            if not groups:
                groups.append([sb])
                continue
            prev = groups[-1][-1]
            vgap = sb["y1"] - prev["y2"]
            has_boundary_between = any(prev["y2"] < by < sb["y1"] for by in boundary_ys)
            if vgap > max(72.0, avg_h * 3.1) or has_boundary_between or len(groups[-1]) >= 5:
                groups.append([sb])
            else:
                groups[-1].append(sb)

        # Keep groups with >= 2 stat lines (at least 1 main + 1 sub)
        groups = [g for g in groups if len(g) >= 2]
        for g_idx, g in enumerate(groups):
            g_top = g[0]["y1"]
            g_bot = g[-1]["y2"]
            # Expand vertically to include card header (rank/slot/level) & footer (score/set)
            header_pad = max(140.0, avg_h * 6.5)
            footer_pad = max(120.0, avg_h * 5.5)
            prev_bot = groups[g_idx - 1][-1]["y2"] if g_idx > 0 else 0.0
            next_top = groups[g_idx + 1][0]["y1"] if g_idx + 1 < len(groups) else 1e9

            y_min = max(0.0, g_top - header_pad, (prev_bot + g_top) / 2.0 if g_idx > 0 else 0.0)
            y_max = min(g_bot + footer_pad, (g_bot + next_top) / 2.0 if g_idx + 1 < len(groups) else g_bot + footer_pad)

            card_boxes = [b["raw"] for b in col_all_boxes if y_min <= b["ym"] <= y_max]
            raw_cards.append((g_top, c_left, g_bot - g_top, c_right - c_left, card_boxes))

    if not raw_cards:
        return [((0.0, 0.0), merge_ocr_boxes_to_rows(ocr_result))]

    # 4. Sort cards strictly top-to-bottom (row bands), then left-to-right
    avg_card_h = sum(c[2] for c in raw_cards) / len(raw_cards)
    row_tol = max(85.0, avg_card_h * 0.65)
    raw_cards.sort(key=lambda c: c[0])
    card_rows: List[List[Tuple]] = []
    for card in raw_cards:
        if not card_rows:
            card_rows.append([card])
            continue
        row_y = sum(c[0] for c in card_rows[-1]) / len(card_rows[-1])
        if abs(card[0] - row_y) <= row_tol:
            card_rows[-1].append(card)
        else:
            card_rows.append([card])

    ordered_results: List[Tuple[Tuple[float, float], List[str]]] = []
    for crow in card_rows:
        crow.sort(key=lambda c: c[1])  # left-to-right
        for c in crow:
            ordered_results.append(((c[0], c[1]), merge_ocr_boxes_to_rows(c[4])))
    return ordered_results


def parse_ocr_lines_to_gear(lines: List[str], *, detail=False) -> Dict:
    if detail:
        lines = [unicodedata.normalize("NFKC", line) for line in lines]
    header_end = next((i for i, line in enumerate(lines)
                       if _match_stat_line(line) or any(line.strip().lower() in aliases
                                                       for aliases, _, _ in STAT_ALIASES)), len(lines)) if detail else len(lines)
    header = lines[:header_end]
    full_text = "\n".join(header)
    low_full = full_text.lower()

    rank = "Heroic" if any(k in low_full for k in ("英雄", "heroic")) else "Epic"
    quality_read = any(k in low_full for k in ("传说", "傳說", "英雄", "epic", "heroic"))

    level = 85
    m_lv = re.search(r"(?:lv\.?\s*|(?:等级|等級)\s*|(?<![+\d])\b)(85|88|90)\b(?!\s*%)", low_full)
    if m_lv:
        level = int(m_lv.group(1))

    enhance = 15 if level >= 90 else 0
    enhancement_header = full_text
    if detail:
        # Skip titles such as “强化至 +9”; the short badge or the Lv row holds the current level.
        badge = next((line for line in header if re.match(r"^\s*\+\s*\d", line)), None)
        if badge is not None:
            enhancement_header = badge
    m_enh = re.search(r"\+\s*(1[0-5]|[0-9])\b", enhancement_header)
    if m_enh:
        enhance = int(m_enh.group(1))

    slot = "Weapon"
    found_slot = False
    for kw, st in sorted(SLOT_ALIASES.items(), key=lambda pair: -len(pair[0])):
        if kw in low_full:
            slot = st
            found_slot = True
            break

    gset = "SpeedSet"
    found_set = False
    for line in lines:
        ll = line.lower()
        if any(marker in ll for marker in ("套装", "套裝", "套", "set")):
            for kw, sname in SET_ALIASES.items():
                if kw in ll:
                    gset = sname
                    found_set = True
                    break
        if found_set:
            break

    parsed_stats: List[Tuple[str, int]] = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        ll = line.lower()
        is_footer = (
            any(skip in ll for skip in ("评分", "評分", "分数", "分數", "score", "套装", "套裝", " set", "件套"))
            and not any(kw in ll for kw in ("效果命中", "效果抗性", "效果抵抗", "effectiveness", "effect resistance"))
        )
        if is_footer:
            if len(parsed_stats) >= 2:
                break
            i += 1
            continue

        hit = _match_stat_line(line, current_value=detail)
        if hit:
            parsed_stats.append(hit)
            i += 1
            continue

        name_only = _match_stat_name_only(line)
        if name_only and i + 1 < len(lines):
            num_only = _match_pure_number(lines[i + 1])
            if num_only:
                base_type, always_pct = name_only
                val, has_pct = num_only
                st_type = base_type if always_pct is not None else (f"{base_type}Percent" if has_pct else base_type)
                parsed_stats.append((st_type, val))
                i += 2
                continue
        i += 1

    main_stat = {"type": {"Weapon": "Attack", "Helmet": "Health", "Armor": "Defense"}.get(slot, "AttackPercent"), "value": 0}
    substats: List[Dict] = []
    if parsed_stats:
        main_stat = {"type": parsed_stats[0][0], "value": parsed_stats[0][1]}
        for st, val in parsed_stats[1:5]:
            substats.append({"type": st, "value": val})

    gear = normalize_gear_dict({
        "rank": rank,
        "level": level,
        "enhance": enhance,
        "gear": slot,
        "set": gset,
        "main": main_stat,
        "substats": substats,
        "modified": False,
    })
    # A legal set of rolls doesn't guarantee the text OCR read the header.
    gear["_roi_source_complete"] = bool(found_set and found_slot and m_lv and (m_enh or level == 90) and quality_read)
    return gear


def _extract_items_list(parsed_obj: Dict) -> List[Dict]:
    if "items" in parsed_obj and isinstance(parsed_obj["items"], list):
        return [normalize_gear_dict(x) for x in parsed_obj["items"] if isinstance(x, dict)]
    if "substats" in parsed_obj:
        return [normalize_gear_dict(parsed_obj)]
    return []


def recognize_all_with_openai_vlm(png_bytes: bytes, api_base_url: str, api_key: str, model_name: str, timeout: int = 35) -> List[Dict]:
    if not api_key:
        raise ValueError("请先在「设置」中填写视觉模型的 API Key（或切换为本地 RapidOCR）")
    b64 = base64.b64encode(png_bytes).decode("ascii")
    url = api_base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model_name,
        "temperature": 0.0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": VISION_MULTI_PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "E7GearAdvisor/2.3",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as he:
        detail = he.read().decode("utf-8", errors="ignore")[:300]
        raise RuntimeError(f"视觉接口返回 HTTP {he.code}: {detail}") from he
    content = data["choices"][0]["message"]["content"]
    return _extract_items_list(extract_json_object(content))


def recognize_all_with_gemini_vlm(png_bytes: bytes, api_key: str, model_name: str = "gemini-2.5-flash", timeout: int = 35) -> List[Dict]:
    if not api_key:
        raise ValueError("请先在「设置」中填写 Gemini API Key")
    b64 = base64.b64encode(png_bytes).decode("ascii")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": VISION_MULTI_PROMPT},
                    {"inline_data": {"mime_type": "image/png", "data": b64}},
                ]
            }
        ],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as he:
        detail = he.read().decode("utf-8", errors="ignore")[:300]
        raise RuntimeError(f"Gemini 接口返回 HTTP {he.code}: {detail}") from he
    content = data["candidates"][0]["content"]["parts"][0]["text"]
    return _extract_items_list(extract_json_object(content))


def recognize_all_with_rapidocr(png_bytes: bytes, debug_log_path=None, templates_dir: Optional[Path] = None,
                                game_scene: Optional[str] = None) -> List[Dict]:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as e:
        raise RuntimeError("本地离线 OCR 需要安装：pip install rapidocr-onnxruntime") from e
    ocr = RapidOCR()

    # Priority 1: Try Epic Seven 4x4 Inventory Icon-Grid recognizer (reads all 16 icon+number cards!)
    if templates_dir is None:
        templates_dir = Path(__file__).resolve().parent.parent / "data" / "templates"
    from .inventory_scene import BULK_ENHANCEMENT, DETAIL_SCAN
    if game_scene != DETAIL_SCAN:
        grid_gears = detect_and_recognize_inventory_grid(
            png_bytes,
            templates_dir=templates_dir,
            ocr_engine=ocr,
            debug_log_path=debug_log_path,
            bulk_enhancement=game_scene == BULK_ENHANCEMENT,
        )
        if grid_gears:
            return [normalize_gear_dict(g) for g in grid_gears]
        if game_scene is not None:
            return []

    # Priority 2: Fallback to text-based 2D multi-card OCR (detail popups / forge / comparison screens)
    result, _ = ocr(png_bytes)
    if not result:
        raise RuntimeError("本地 OCR 未识别到文字，请确认游戏窗口已打开且装备属性面板可见")

    if game_scene == DETAIL_SCAN:
        result = _read_enhancement_panel(png_bytes, result, ocr)
    cards = segment_ocr_boxes_into_cards(result)
    gears: List[Dict] = []
    debug_lines: List[str] = []
    for idx, ((cy, cx), rows) in enumerate(cards, 1):
        debug_lines.append(f"=== Card #{idx} (y={int(cy)}, x={int(cx)}) ===")
        debug_lines.extend(rows)
        g = parse_ocr_lines_to_gear(rows, detail=game_scene == DETAIL_SCAN)
        card_header_found = any(
            any(rank in row.lower() for rank in ("传说", "傳說", "英雄", "epic", "heroic"))
            and any(slot in row.lower() for slot in SLOT_ALIASES if len(slot) > 1)
            for row in rows
        )
        if g.get("substats") or card_header_found:
            gears.append(g)

    if debug_log_path:
        try:
            debug_log_path.write_text("\n".join(debug_lines), encoding="utf-8")
        except Exception:
            pass
    if game_scene == DETAIL_SCAN:
        # Background grid cards may appear behind a popup; incomplete
        # fragments should not prevent reading the one identifiable panel.
        gears = [gear for gear in gears if gear["_roi_source_complete"]]
        if len(gears) > 1:
            raise ValueError("画面有多件完整装备。请关闭对比，只留一件详情；整屏识别请用「扫装备列表」。")
        if not gears:
            raise ValueError("未读到完整的单件装备。请打开装备详情或单件强化页，让等级、强化值、词条和套装可见。")
    return gears


def _read_enhancement_panel(png_bytes, boxes, ocr):
    """The single-item enhancement screen puts current stats to the left of the preview."""
    titles = [box for box in _extract_box_geom(boxes)
              if re.sub(r"\s+", "", box["text"].casefold()) in ("强化装备", "強化裝備", "enhanceequipment")]
    if not titles:
        return boxes
    with Image.open(io.BytesIO(png_bytes)) as frame:
        w, h = frame.size
        if not any(box["x1"] < w * .20 and box["y1"] < h * .13 for box in titles):
            return boxes
        panel = frame.crop((round(w * .020), round(h * .105), round(w * .302), round(h * .700)))
        buffer = io.BytesIO()
        panel.save(buffer, format="PNG")
    result, _ = ocr(buffer.getvalue())
    return result


def recognize_all_gears_in_image(png_bytes: bytes, cfg=None, debug_dir=None,
                                 game_scene: Optional[str] = None) -> List[Tuple[Dict, bool, List[str]]]:
    """Recognize ALL visible gear cards on screen locally (4x4 icon-grid + text OCR fallback)."""
    if debug_dir:
        try:
            debug_dir.mkdir(parents=True, exist_ok=True)
            (debug_dir / "last_capture.png").write_bytes(png_bytes)
        except Exception:
            pass
    debug_log = (debug_dir / "last_ocr_cards.txt") if debug_dir else None

    gears = recognize_all_with_rapidocr(png_bytes, debug_log_path=debug_log, game_scene=game_scene)
    results: List[Tuple[Dict, bool, List[str]]] = []
    for g in gears:
        ok, errs, _ = validate_gear(g)
        results.append((g, ok, errs))
    return results


# Backwards-compatible single-gear wrapper
def recognize_gear_image(png_bytes: bytes, cfg, debug_dir=None) -> Tuple[Dict, bool, List[str]]:
    items = recognize_all_gears_in_image(png_bytes, cfg, debug_dir=debug_dir)
    if not items:
        raise RuntimeError("当前画面未识别到带副属性的装备卡片（注意：纯小图标网格无副属性文字无法直接识别）")
    return items[0]
