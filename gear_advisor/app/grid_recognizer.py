"""Local offline 4x4 Inventory Icon-Grid Recognizer (Icon Template Matching + RapidOCR).

Upgraded capabilities:
- Aspect-ratio adaptive: works on 16:9 (720p/1080p/2K/4K), 16:10, and 21:9 ultrawide windows
- Dynamic vertical scroll-phase detection (Y_offset): accurately locks onto cards at ANY scroll position
- Strict viewport visibility filtering: ignores half-clipped top/bottom cards so they are never mis-graded as D
- Fast card visual-fingerprint cache: reuses already-recognized cards after scrolling (3-4x faster rescans)
- Outputs exact grid_viewport_norm for HUD setClipRect clipping
"""

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

from src.gs_engine import main_stat_error, validate_gear
from src.schema import VALID_SETS

# Reference 16:9 geometry measured on 1024x575 game viewport
REF_W, REF_H = 1024, 575
BASE_X0, DX = 114.0, 136.7
BASE_Y0, DY = 120.0, 103.0
CARD_W, CARD_H = 132.0, 96.0
ROW_YS = [15, 34, 50, 66, 82]  # 0=main stat, 1..4=substats
ENHANCEMENT_BADGE = (48, -4, 76, 17)
_ENHANCEMENT_RE = re.compile(r"\+\s*(1[0-5]|[1-9])\b")
_LEVEL_RE = re.compile(r"\b(85|88|90)\b")
_LEVEL_DIGIT = (17, 9, 29, 22)

# The inventory list extends to the bottom edge of the game client.
VIEW_X1, VIEW_X2 = 110.0, 668.0
VIEW_Y1, VIEW_Y2 = 115.0, float(REF_H)
BULK_X0, BULK_DX, BULK_Y0 = 11.0, 195.0, 102
BULK_ROW_YS = (15, 36, 53, 70, 86)
BULK_VIEWPORT = (9.0, 100.0, 790.0, 511.0)

# Top slot-filter tab bar centers in 1024x575
TAB_XS = [146, 210, 274, 338, 402, 466, 530]
TAB_SLOTS = [None, "Weapon", "Helmet", "Armor", "Necklace", "Ring", "Boots"]

# Circular mask for 20x20 set badge icons
_YY, _XX = np.ogrid[:20, :20]
_SET_MASK = (((_XX - 9.5) ** 2 + (_YY - 9.5) ** 2) <= 8.5 ** 2)[:, :, None]
_SET_MASK3 = np.repeat(_SET_MASK, 3, axis=2)
_SET_CORE = (_XX - 9.5) ** 2 + (_YY - 9.5) ** 2 <= 6.5 ** 2
_SET_RIM = _SET_MASK3 & ~_SET_CORE[:, :, None]


def _masked_unit(pixels: np.ndarray, mask: np.ndarray) -> np.ndarray:
    centered = (pixels - pixels[mask].mean()) * mask
    norm = np.linalg.norm(centered)
    return centered / norm if norm else centered


def _set_features(rgb: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    gray = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    chroma = rgb - rgb.mean(axis=2, keepdims=True)
    return _masked_unit(gray, _SET_CORE), _masked_unit(chroma, _SET_RIM)


class GridIconTemplates:
    def __init__(self, templates_dir: Path):
        self.stat_tpls: Dict[str, np.ndarray] = {}
        self.set_tpls: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        self.level_tpls: Dict[int, np.ndarray] = {}
        stat_dir = templates_dir / "stats"
        set_dir = templates_dir / "sets"

        if stat_dir.exists():
            for p in stat_dir.glob("*.png"):
                arr = np.array(Image.open(p).convert("L").resize((16, 16), Image.Resampling.BILINEAR), dtype=float)
                arr -= arr.mean()
                n = np.linalg.norm(arr)
                if n > 1e-6:
                    self.stat_tpls[p.stem] = arr / n

        if set_dir.exists():
            for p in set_dir.glob("*.png"):
                if p.stem.split(".", 1)[0] not in VALID_SETS:
                    continue
                with Image.open(p) as image:
                    arr = np.asarray(image.convert("RGB").resize((20, 20), Image.Resampling.BILINEAR), dtype=np.float32)
                core, rim = _set_features(arr)
                if core.any():
                    self.set_tpls[p.stem] = (core, rim)

        for level in (85, 88, 90):
            path = templates_dir / "levels" / f"{level}.png"
            if path.exists():
                with Image.open(path) as image:
                    patch = np.asarray(image.convert("L"), dtype=np.float32) / 255.0
                if patch.shape == (13, 12) and patch.any():
                    self.level_tpls[level] = patch / np.linalg.norm(patch)

    def ready(self) -> bool:
        return len(self.stat_tpls) >= 6


def _match_level_digit(
    ref_rgb: np.ndarray, cx: int, cy: int, templates: Dict[int, np.ndarray], *, focused: bool = False,
) -> Tuple[Optional[int], bool]:
    if len(templates) < 3:
        return None, False
    # The lock overlaps the tens digit. Its white pixels also disappear when
    # isolating the gold text, so only compare the units digit.
    x1, y1, x2, y2 = _LEVEL_DIGIT
    if focused:
        # Restrict the retry to the numeral itself. Ornate equipment can add
        # gold pixels beside or just below it and drown out the wider match.
        columns, rows = slice(3, 9), slice(2, 10)
        x1, x2, y1, y2 = x1 + columns.start, x1 + columns.stop, y1 + rows.start, y1 + rows.stop
        cropped = {level: template[rows, columns] for level, template in templates.items()}
        templates = {level: patch / np.linalg.norm(patch) for level, patch in cropped.items() if patch.any()}
        if len(templates) < 3:
            return None, False
    scores = dict.fromkeys(templates, 0.0)
    for dx in range(-2, 3):
        for dy in range(-2, 3):
            patch = ref_rgb[cy + y1 + dy:cy + y2 + dy, cx + x1 + dx:cx + x2 + dx]
            red, green, blue = patch.astype(np.float32).transpose(2, 0, 1)
            gold = np.clip((np.minimum(red, green) - blue - 17) / 82, 0, 1)
            gold *= np.clip((green - 100) / 55, 0, 1)
            if not focused:
                gold[:, :2] = 0
            norm = np.linalg.norm(gold)
            if norm < 1:
                continue
            unit = gold / norm
            for level, template in templates.items():
                score = float((unit * template).sum()) - 0.015 * (abs(dx) + abs(dy))
                scores[level] = max(scores[level], score)
    best, runner_up = sorted(scores, key=scores.get, reverse=True)[:2]
    margin = scores[best] - scores[runner_up]
    if scores[best] >= 0.76 and margin >= 0.015:
        return best, margin >= (0.035 if focused else 0.04)
    return None, False


def _compatible_card_levels(gear: Dict) -> Tuple[int, ...]:
    return tuple(level for level in (85, 88, 90)
                 if (level != 90 or gear["enhance"] == 15) and validate_gear({**gear, "level": level})[0])


def _is_purple_card(ref_rgb: np.ndarray, cx: int, cy: int) -> bool:
    # Sample the background above the equipment art, between the two badges.
    red, green, blue = ref_rgb[cy + 5:cy + 15, cx + 28:cx + 47].astype(np.int16).transpose(2, 0, 1)
    magenta = (red - green > 20) & (blue - green > 25) & (blue >= 0.45 * red)
    return float(magenta.mean()) >= 0.28


_CARD_ROWS = slice(4, 92)
_CARD_COLS = slice(4, 128)
_STAT_ROWS = slice(8 - 4, 90 - 4)
_STAT_COLS = slice(74 - 4, 128 - 4)
_BADGE_ROWS = slice(46 - 4, 66 - 4)
_BADGE_COLS = slice(49 - 4, 69 - 4)
_ROW_BANDS = tuple(slice(y - 7 - 8, y + 8 - 8) for y in ROW_YS)
_ALIGNMENTS = ((0, 0), (0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (-1, 1), (1, -1), (1, 1))


@dataclass(frozen=True)
class CardFingerprint:
    # Native pixels of the normalized grid, with a one-pixel alignment margin.
    pixels: np.ndarray

    def aligned(self, dx: int = 0, dy: int = 0) -> np.ndarray:
        return self.pixels[1 + dy : 89 + dy, 1 + dx : 125 + dx]

    @staticmethod
    def thumbnail(card: np.ndarray) -> np.ndarray:
        return card[:42, :69]


class CardVisualCache:
    """Reuse validated cards from the previous scan only."""

    def __init__(self, max_entries: int = 80):
        self.max_entries = max_entries
        self._entries: Tuple[Tuple[CardFingerprint, Dict], ...] = ()

    @staticmethod
    def make_fingerprint(ref_gray: np.ndarray, cx: int, cy: int) -> CardFingerprint:
        patch = ref_gray[cy + _CARD_ROWS.start - 1 : cy + _CARD_ROWS.stop + 1,
                         cx + _CARD_COLS.start - 1 : cx + _CARD_COLS.stop + 1]
        return CardFingerprint(np.ascontiguousarray(patch, dtype=np.uint8))

    def lookup(self, fp: CardFingerprint, slot: Optional[str] = None) -> Optional[Dict]:
        best_mad = float("inf")
        best_gear = None
        if fp.pixels.shape != (90, 126):
            return None
        cards = [fp.aligned(dx, dy) for dx, dy in _ALIGNMENTS]
        thumbnails = np.stack([fp.thumbnail(card) for card in cards])
        for cached_fp, gear in self._entries:
            if slot is not None and gear["gear"] != slot:
                continue
            cached = cached_fp.aligned()
            # Reject candidates whose thumbnail alone exceeds the entire card's error budget.
            thumb_diff = np.abs(np.subtract(thumbnails, fp.thumbnail(cached), dtype=np.int16))
            candidates = np.flatnonzero(thumb_diff.sum(axis=(1, 2)) <= cached.size * 1.8)
            for idx in candidates:
                diff = np.abs(np.subtract(cards[idx], cached, dtype=np.int16))
                mad = diff.mean()
                if mad > 1.8 or mad >= best_mad:
                    continue
                if mad == 0:
                    return dict(gear)
                if diff[_BADGE_ROWS, _BADGE_COLS].mean() > 2.5:
                    continue
                stats = diff[_STAT_ROWS, _STAT_COLS]
                # A changed digit can affect only a few bright pixels in an otherwise identical row.
                rows = (stats[band] for band in _ROW_BANDS)
                changed_row = any(row.mean() > 1.8 or np.count_nonzero(row > 40) >= 3 for row in rows)
                if changed_row or np.percentile(stats, 98) > 15.0:
                    continue
                best_mad, best_gear = mad, gear
        return dict(best_gear) if best_gear is not None else None

    def replace_frame(self, entries: List[Tuple[CardFingerprint, Dict]]) -> None:
        valid_entries = [
            (fp, {k: v for k, v in gear.items() if k not in ("_grid_pos", "_norm_rect", "_viewport_rect")})
            for fp, gear in entries
            if fp.pixels.shape == (90, 126) and gear.get("main", {}).get("value", 0) > 0 and validate_gear(gear)[0]
        ]
        self._entries = tuple(valid_entries[-self.max_entries :])


_GLOBAL_CARD_CACHE = CardVisualCache(max_entries=96)


def _extract_16_9_canvas(raw_im: Image.Image) -> Tuple[Image.Image, int, int]:
    """Normalize arbitrary window aspect ratios (16:9, titlebar, 21:9 ultrawide, 16:10) to a 16:9 inner canvas.
    Returns (canvas_16_9_im, left_offset_px, top_offset_px).
    """
    w, h = raw_im.size
    left_off = 0
    top_off = 0

    # 1. Strip Windows title bar if image is slightly taller than 16:9
    expected_h = int(round(w * 9.0 / 16.0))
    extra_h = h - expected_h
    if 18 <= extra_h <= 50:
        top_strip = np.array(raw_im.crop((0, 0, w, extra_h)).convert("RGB"))
        if top_strip.mean() > 140 or top_strip.std() < 35:
            raw_im = raw_im.crop((0, extra_h, w, h))
            top_off += extra_h
            w, h = raw_im.size

    # 2. If ultrawide (aspect > 1.83, e.g. 21:9), crop centered 16:9 UI region
    aspect = w / max(1.0, float(h))
    if aspect > 1.83:
        target_w = int(round(h * (REF_W / REF_H)))
        left_off = max(0, (w - target_w) // 2)
        raw_im = raw_im.crop((left_off, 0, left_off + target_w, h))
    elif aspect < 1.72:
        # 16:10 or taller window: E7 centers UI vertically inside letterbox
        target_h = int(round(w * (REF_H / REF_W)))
        if h > target_h + 10:
            dy = (h - target_h) // 2
            top_off += dy
            raw_im = raw_im.crop((0, dy, w, dy + target_h))

    return raw_im, left_off, top_off


def _match_stat_icon(
    ref_gray: np.ndarray,
    cx: int,
    cy: int,
    row_idx: int,
    stat_tpls: Dict[str, np.ndarray],
    shift_range: Tuple[int, ...] = (-2, -1, 0, 1, 2),
    row_ys=ROW_YS,
) -> Tuple[Optional[str], float]:
    y0 = cy + row_ys[row_idx]
    h_img, w_img = ref_gray.shape
    if y0 - 10 < 0 or y0 + 10 >= h_img or cx + 96 >= w_img or cx + 76 < 0:
        return None, 0.0
    center = ref_gray[y0 - 7 : y0 + 7, cx + 79 : cx + 93]
    if center.max() < 48 or (center.max() - center.min()) < 35:
        return None, 0.0

    best_k, best_s = None, -1.0
    for dy in shift_range:
        for dx in shift_range:
            p = ref_gray[y0 - 8 + dy : y0 + 8 + dy, cx + 78 + dx : cx + 94 + dx]
            if p.shape != (16, 16):
                continue
            p0 = p - p.mean()
            n = np.linalg.norm(p0)
            if n < 1e-6:
                continue
            pn = p0 / n
            for k, tpl in stat_tpls.items():
                s = float((pn * tpl).sum())
                if s > best_s:
                    best_s, best_k = s, k
    if best_s < 0.56:
        return None, best_s
    return best_k, best_s


def detect_grid_alignment(ref_gray: np.ndarray, stat_tpls: Dict[str, np.ndarray]) -> Tuple[float, float, List[int]]:
    """Auto-detect exact (x0, y_phase) for arbitrary scroll position & slight aspect shifts.

    Scans one vertical card period DY (~103px) to find the exact Y phase of complete rows
    inside [VIEW_Y1..VIEW_Y2], then refines X0 locally.
    Returns (best_x0, best_y0_phase, list_of_complete_row_ys).
    """
    def score_y_phase(x0: float, phase: float) -> Tuple[float, List[int]]:
        row_ys = []
        y = VIEW_Y1 + phase
        while y + CARD_H <= VIEW_Y2:
            row_ys.append(int(round(y)))
            y += DY
        if not row_ys:
            return 0.0, []
        total = 0.0
        # Probe first 2 complete rows across all 4 cols (main stat + sub1 icon)
        probe_rows = row_ys[:2]
        for cy in probe_rows:
            for c in range(4):
                cx = int(round(x0 + c * DX))
                _, s0 = _match_stat_icon(ref_gray, cx, cy, 0, stat_tpls, shift_range=(0,))
                if s0 >= 0.58:
                    total += s0
                    # Main stats have white icons and values. Substat glyphs
                    # can match the same templates, but are drawn in grey.
                    stat_y = cy + ROW_YS[0]
                    band = ref_gray[stat_y - 6 : stat_y + 7, cx + 78 : cx + 130]
                    total += min(np.count_nonzero(band >= 190) / 40.0, 1.0)
                    _, s1 = _match_stat_icon(ref_gray, cx, cy, 1, stat_tpls, shift_range=(0,))
                    if s1 >= 0.56:
                        total += s1 * 0.7
        return total, row_ys

    # First check default un-scrolled alignment (phase ≈ 5 -> y = 120) as fast anchor
    best_phase = BASE_Y0 - VIEW_Y1
    best_score, best_rows = score_y_phase(BASE_X0, best_phase)

    # A one-pixel template peak can fall between coarse samples when the grid
    # stops between rows. Search the entire period before refining X.
    for ph in range(int(round(DY))):
        sc, rys = score_y_phase(BASE_X0, float(ph))
        if sc > best_score:
            best_score, best_phase, best_rows = sc, float(ph), rys

    # Fine 1px refinement around best_phase and BASE_X0 (-12..+12)
    fine_phase = best_phase
    fine_x0 = BASE_X0
    for dx0 in (-12, -8, -4, 0, 4, 8, 12):
        for dph in (-2, -1, 0, 1, 2):
            ph = (best_phase + dph) % DY
            sc, rys = score_y_phase(BASE_X0 + dx0, ph)
            if sc > best_score:
                best_score, fine_phase, fine_x0, best_rows = sc, ph, BASE_X0 + dx0, rys

    # 1px X refinement
    for dx1 in (-2, -1, 0, 1, 2):
        sc, rys = score_y_phase(fine_x0 + dx1, fine_phase)
        if sc > best_score:
            best_score, fine_x0, best_rows = sc, fine_x0 + dx1, rys

    return fine_x0, fine_phase, best_rows


def _match_set_icon(
    ref_rgb: np.ndarray, cx: int, cy: int, set_tpls: Dict[str, Tuple[np.ndarray, np.ndarray]],
) -> Tuple[str, float]:
    if not set_tpls:
        return "SpeedSet", 0.0
    h_img, w_img, _ = ref_rgb.shape
    best_k, best_s = "SpeedSet", -1.0
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            y1, x1 = cy + 46 + dy, cx + 49 + dx
            if y1 < 0 or x1 < 0 or y1 + 20 > h_img or x1 + 20 > w_img:
                continue
            patch = ref_rgb[y1 : y1 + 20, x1 : x1 + 20].astype(np.float32)
            core, rim = _set_features(patch)
            if not core.any():
                continue
            for k, (tpl_core, tpl_rim) in set_tpls.items():
                s = float(0.75 * (core * tpl_core).sum() + 0.25 * (rim * tpl_rim).sum())
                if s > best_s:
                    best_s, best_k = s, k.split(".", 1)[0]
    return best_k, best_s


def _detect_active_slot_tab(ref_rgb: np.ndarray) -> Optional[str]:
    best_i, best_blue = 0, -999.0
    for i, tx in enumerate(TAB_XS):
        patch = ref_rgb[84:108, tx - 24 : tx + 24].astype(float)
        blue_score = float((patch[:, :, 2] - patch[:, :, 0]).mean())
        if blue_score > best_blue:
            best_blue = blue_score
            best_i = i
    if best_blue > 20.0:
        return TAB_SLOTS[best_i]
    return None


def _parse_num_token(text: str) -> Optional[Tuple[int, bool]]:
    s = text.strip().replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1").replace(",", "").replace(" ", "")
    # The grid OCR can merge an icon with its number and read the whole box
    # upside down (e.g. "%9 0" for 6% or "09" for 60). Let the isolated crop retry.
    m = re.fullmatch(r"[^0-9%]*([1-9][0-9]*)(%)?", s)
    if not m:
        return None
    return int(m.group(1)), bool(m.group(2))


def _resolve_stat_type(base_key: str, has_pct: bool, val: int, is_main: bool) -> str:
    if base_key in ("Speed", "CriticalHitChancePercent", "CriticalHitDamagePercent", "EffectivenessPercent", "EffectResistancePercent"):
        return base_key
    if has_pct:
        return f"{base_key}Percent"
    if not is_main and val <= 55:
        if base_key == "Health":
            return "HealthPercent"
        if base_key == "Attack" and val < 28:
            return "AttackPercent"
        if base_key == "Defense" and val < 24:
            return "DefensePercent"
    return base_key


def _infer_slot(active_tab: Optional[str], main_type: str) -> str:
    if active_tab:
        return active_tab
    if main_type in ("CriticalHitChancePercent", "CriticalHitDamagePercent"):
        return "Necklace"
    if main_type in ("EffectivenessPercent", "EffectResistancePercent"):
        return "Ring"
    if main_type == "Speed":
        return "Boots"
    if main_type == "Attack":
        return "Weapon"
    if main_type == "Health":
        return "Helmet"
    if main_type == "Defense":
        return "Armor"
    return "Ring"


def detect_and_recognize_inventory_grid(
    png_bytes: bytes,
    templates_dir: Path,
    ocr_engine=None,
    debug_log_path: Optional[Path] = None,
    use_cache: bool = True,
    bulk_enhancement: bool = False,
) -> Optional[List[Dict]]:
    """Recognize all COMPLETE visible cards in Epic Seven's 4x4 inventory grid at any scroll offset.

    Half-clipped boundary rows are intentionally skipped so they are never mis-graded.
    Returns None if the screenshot is NOT the 4x4 inventory grid.
    """
    tpls = GridIconTemplates(templates_dir)
    if not tpls.ready():
        if use_cache:
            _GLOBAL_CARD_CACHE.replace_frame([])
        return None

    raw_im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    full_w, full_h = raw_im.size
    im_orig, left_off, top_off = _extract_16_9_canvas(raw_im)
    orig_w, orig_h = im_orig.size
    im_ref = im_orig.resize((REF_W, REF_H), Image.Resampling.LANCZOS)
    ref_rgb = np.array(im_ref)
    ref_gray = ref_rgb.mean(axis=2)

    # 1. Dynamically detect current scroll phase Y_offset and X0 alignment!
    if bulk_enhancement:
        x0_det, column_step, y_phase = BULK_X0, BULK_DX, 0.0
        complete_row_ys = [round(BULK_Y0 + i * DY) for i in range(4)]
        stat_rows = BULK_ROW_YS
        vx1, vy1, vx2, vy2 = BULK_VIEWPORT
    else:
        x0_det, y_phase, complete_row_ys = detect_grid_alignment(ref_gray, tpls.stat_tpls)
        column_step, stat_rows = DX, ROW_YS
        vx1, vy1, vx2, vy2 = VIEW_X1, VIEW_Y1, VIEW_X2, VIEW_Y2
    if not complete_row_ys:
        if use_cache:
            _GLOBAL_CARD_CACHE.replace_frame([])
        return None

    # 2. Probe all complete rows x 4 cols for stat icons
    detected_cells = []
    for r_idx, cy in enumerate(complete_row_ys):
        for c_idx in range(4):
            cx = int(round(x0_det + c_idx * column_step))
            main_k, main_s = _match_stat_icon(ref_gray, cx, cy, 0, tpls.stat_tpls, row_ys=stat_rows)
            if not main_k or main_s < 0.60:
                continue
            sub_icons = []
            for si in range(1, 5):
                sk, ss = _match_stat_icon(ref_gray, cx, cy, si, tpls.stat_tpls, row_ys=stat_rows)
                # Bulk slots display a lock where the fourth substat will unlock.
                if sk and (not bulk_enhancement or ss >= 0.64):
                    sub_icons.append((si, sk, ss))
            if len(sub_icons) >= 2:
                detected_cells.append((r_idx, c_idx, cx, cy, main_k, sub_icons))

    if len(detected_cells) < (1 if bulk_enhancement else 3):
        if use_cache:
            _GLOBAL_CARD_CACHE.replace_frame([])
        return None

    sx = orig_w / REF_W
    sy = orig_h / REF_H

    # Normalized grid viewport rect in full image coordinates (for HUD setClipRect!)
    grid_viewport_norm = {
        "x": (left_off + vx1 * sx) / full_w,
        "y": (top_off + vy1 * sy) / full_h,
        "w": ((vx2 - vx1) * sx) / full_w,
        "h": ((vy2 - vy1) * sy) / full_h,
    }

    # 3. Look up all cards before publishing any entries from the current scan.
    active_tab = None if bulk_enhancement else _detect_active_slot_tab(ref_rgb)
    cached_hits: Dict[Tuple[int, int], Dict] = {}
    need_ocr_cells = []
    cell_fps: Dict[Tuple[int, int], CardFingerprint] = {}
    next_frame = []

    for cell in detected_cells:
        r_idx, c_idx, cx, cy, _, _ = cell
        hit = None
        if use_cache:
            fp = CardVisualCache.make_fingerprint(ref_gray, cx, cy)
            cell_fps[(r_idx, c_idx)] = fp
            hit = _GLOBAL_CARD_CACHE.lookup(fp, slot=active_tab)
        if hit is not None:
            cached_hits[(r_idx, c_idx)] = hit
        else:
            need_ocr_cells.append(cell)

    ocr_tokens: List[Tuple[float, float, str]] = []
    if need_ocr_cells:
        if ocr_engine is None:
            from rapidocr_onnxruntime import RapidOCR
            ocr_engine = RapidOCR()

        # Crop tightly around ONLY the cells that actually need OCR (saves 60-75% OCR time after scroll!)
        min_cx = min(c[2] for c in need_ocr_cells)
        max_cx = max(c[2] for c in need_ocr_cells) + CARD_W
        min_cy = min(c[3] for c in need_ocr_cells)
        max_cy = max(c[3] for c in need_ocr_cells) + CARD_H
        rx1, ry1 = max(0.0, min_cx - 4), max(0.0, min_cy - 4)
        rx2, ry2 = min(float(REF_W), max_cx + 4), min(float(REF_H), max_cy + 4)

        gx1, gy1 = int(round(rx1 * sx)), int(round(ry1 * sy))
        gx2, gy2 = int(round(rx2 * sx)), int(round(ry2 * sy))
        grid_crop = im_orig.crop((gx1, gy1, gx2, gy2))
        scale_up = max(1.5, min(2.5, 1300.0 / max(grid_crop.width, 1)))
        up_w, up_h = int(round(grid_crop.width * scale_up)), int(round(grid_crop.height * scale_up))
        grid_up = grid_crop.resize((up_w, up_h), Image.Resampling.BICUBIC)
        buf = io.BytesIO()
        grid_up.save(buf, format="PNG")
        ocr_res, _ = ocr_engine(buf.getvalue())

        for item in (ocr_res or []):
            if not item or len(item) < 2:
                continue
            bbox, text = item[0], str(item[1]).strip()
            if not text:
                continue
            xs = [pt[0] for pt in bbox]
            ys = [pt[1] for pt in bbox]
            rx = (sum(xs) / len(xs)) / scale_up / sx + rx1
            ry = (sum(ys) / len(ys)) / scale_up / sy + ry1
            ocr_tokens.append((rx, ry, text))

    def _micro_ocr_crop(left: int, top: int, right: int, bottom: int, *, numbers_only: bool = False):
        if ocr_engine is None:
            return []
        patch = im_orig.crop((round(left * sx), round(top * sy), round(right * sx), round(bottom * sy)))
        pw, ph = patch.size
        big = patch.resize((pw * 3, ph * 3), Image.Resampling.BICUBIC)
        padded = Image.new("RGB", (big.width + 24, big.height + 24), (10, 10, 14))
        if numbers_only:
            gray = np.asarray(big.convert("L"), dtype=np.float32)
            high = max(100, np.percentile(gray, 98))
            big = Image.fromarray(np.uint8(np.clip((gray - 45) / (high - 45), 0, 1) * 255))
        padded.paste(big, (12, 12))
        b2 = io.BytesIO()
        padded.save(b2, format="PNG")
        res2, _ = ocr_engine(b2.getvalue())
        return [(item[0], str(item[1]).strip()) for item in (res2 or []) if item and len(item) >= 2]

    def _micro_ocr_number(cx: int, cy: int, row_idx: int) -> Optional[Tuple[int, bool]]:
        y_ref = cy + stat_rows[row_idx]
        tokens = _micro_ocr_crop(cx + 93, y_ref - 9, cx + 132, y_ref + 9)
        if not any(_parse_num_token(token) for _, token in tokens):
            tokens = _micro_ocr_crop(cx + 94, y_ref - 8, cx + 131, y_ref + 8, numbers_only=True)
        for index, (box, token) in enumerate(tokens):
            parsed = _parse_num_token(token)
            if parsed:
                # A percent glyph may be its own box. Other boxes in this
                # crop can be UI icons and must not be appended as digits.
                if index + 1 < len(tokens):
                    next_box, next_token = tokens[index + 1]
                    if next_token == "%":
                        return parsed[0], True
                    if (box and next_box and re.fullmatch(r"[1-9]", token)
                            and re.fullmatch(r"[0-9]%?", next_token)):
                        left, right = min(p[0] for p in box), max(p[0] for p in box)
                        next_left = min(p[0] for p in next_box)
                        if left < next_left <= right:
                            return _parse_num_token(token + next_token)
                return parsed
        return None

    gears: List[Dict] = []
    debug_lines: List[str] = [
        f"Grid aligned: x0={x0_det:.1f}, y_phase={y_phase:.1f}, rows={complete_row_ys}, "
        f"cards={len(detected_cells)} (cache={len(cached_hits)}, ocr={len(need_ocr_cells)}), tab={active_tab}"
    ]

    for r_idx, c_idx, cx, cy, main_k, sub_icons in detected_cells:
        norm_rect = {
            "x": (left_off + cx * sx) / full_w,
            "y": (top_off + cy * sy) / full_h,
            "w": (CARD_W * sx) / full_w,
            "h": (CARD_H * sy) / full_h,
        }

        if (r_idx, c_idx) in cached_hits:
            g = cached_hits[(r_idx, c_idx)]
            g["_grid_pos"] = {"row": r_idx + 1, "col": c_idx + 1}
            g["_norm_rect"] = norm_rect
            g["_viewport_rect"] = grid_viewport_norm
            gears.append(g)
            next_frame.append((cell_fps[(r_idx, c_idx)], g))
            debug_lines.append(f"r{r_idx}c{c_idx}: [CACHE HIT] {g['rank']} Lv{g['level']} +{g['enhance']} {g['set']} {g['gear']} "
                               f"main={g['main']['type']}:{g['main']['value']} subs={[(s['type'], s['value']) for s in g['substats']]}")
            continue

        card_tokens = [(tx, ty, txt) for tx, ty, txt in ocr_tokens if (cx - 2 <= tx <= cx + 135 and cy - 2 <= ty <= cy + 96)]
        ocr_level, enhance = None, 0
        for tx, ty, txt in card_tokens:
            if cx <= tx <= cx + 30 and cy <= ty <= cy + 26:
                match = _LEVEL_RE.search(txt)
                if match:
                    ocr_level = int(match.group(1))
            if cx + 34 <= tx <= cx + 76 and cy - 2 <= ty <= cy + 23:
                m_en = _ENHANCEMENT_RE.search(txt)
                if m_en:
                    enhance = int(m_en.group(1))
        level_digit, confident_level = _match_level_digit(ref_rgb, cx, cy, tpls.level_tpls)
        level = (level_digit if confident_level else ocr_level) or 85
        if level >= 90:
            enhance = 15
        enhance_retry = False
        if not enhance:
            x1, y1, x2, y2 = ENHANCEMENT_BADGE
            badge = ref_rgb[cy + y1 : cy + y2, cx + x1 : cx + x2].astype(np.int16)
            red, green, blue = badge.transpose(2, 0, 1)
            orange = (red > 160) & (green > 65) & (red - green >= 30) & (green - blue >= 30)
            if orange.mean() >= 0.20:
                for _, txt in _micro_ocr_crop(cx + x1, cy + y1, cx + x2, cy + y2):
                    match = _ENHANCEMENT_RE.search(txt)
                    if match:
                        enhance = int(match.group(1))
                        enhance_retry = True
                        break

        grid_ocr_rows = set()

        def get_row_val(row_idx: int) -> Optional[Tuple[int, bool]]:
            target_y = cy + stat_rows[row_idx]
            cands = [(abs(ty - target_y), txt) for tx, ty, txt in card_tokens if tx >= cx + 88 and abs(ty - target_y) <= 8.5]
            cands.sort(key=lambda x: x[0])
            for _, txt in cands:
                parsed = _parse_num_token(txt)
                if parsed:
                    grid_ocr_rows.add(row_idx)
                    return parsed
            return _micro_ocr_number(cx, cy, row_idx)

        # In bulk slots the main value can be merged with the nearby padlock.
        main_parsed = _micro_ocr_number(cx, cy, 0) if bulk_enhancement else None
        if main_parsed is None:
            main_parsed = get_row_val(0)
        main_val, main_pct = main_parsed if main_parsed else (0, False)
        main_type = _resolve_stat_type(main_k, main_pct, main_val, is_main=True)
        slot = _infer_slot(active_tab, main_type)
        main_retry = None
        if 0 in grid_ocr_rows and main_stat_error(slot, {"type": main_type, "value": main_val}, level, enhance):
            number = _micro_ocr_number(cx, cy, 0)
            if number:
                value, percent = number
                stat_type = _resolve_stat_type(main_k, percent, value, is_main=True)
                candidate_slot = _infer_slot(active_tab, stat_type)
                if not main_stat_error(candidate_slot, {"type": stat_type, "value": value}, level, enhance):
                    main_retry = (main_val, value)
                    main_val, main_type, slot = value, stat_type, candidate_slot

        substats = []
        substat_rows = []
        for si, sk, _ in sub_icons:
            sp = get_row_val(si)
            if sp:
                sv, spct = sp
                st_type = _resolve_stat_type(sk, spct, sv, is_main=False)
                if sv > 0:
                    substats.append({"type": st_type, "value": sv})
                    substat_rows.append((si, sk))

        set_name, set_score = _match_set_icon(ref_rgb, cx, cy, tpls.set_tpls)
        rank = "Heroic" if (enhance >= 12 or len(sub_icons) < 4) and _is_purple_card(ref_rgb, cx, cy) else "Epic"

        tx1 = max(0, int(round((cx + 5) * sx)))
        ty1 = max(0, int(round((cy + 5) * sy)))
        tx2 = min(orig_w, int(round((cx + 71) * sx)))
        ty2 = min(orig_h, int(round((cy + 71) * sy)))
        thumb_buf = io.BytesIO()
        im_orig.crop((tx1, ty1, tx2, ty2)).resize((40, 40), Image.Resampling.LANCZOS).save(thumb_buf, format="PNG")

        g = {
            "rank": rank,
            "level": level,
            "enhance": enhance,
            "gear": slot,
            "set": set_name,
            "main": {"type": main_type, "value": main_val},
            "substats": substats,
            "modified": False,
            "_grid_pos": {"row": r_idx + 1, "col": c_idx + 1},
            "_norm_rect": norm_rect,
            "_viewport_rect": grid_viewport_norm,
            "_thumb_png": thumb_buf.getvalue(),
            "_set_score": set_score,
        }
        valid, _, checked_substats = validate_gear(g)
        reread = []
        if not valid:
            checked = {(stat["type"], stat["value"]) for stat in checked_substats}
            for (row, base_type), stat in zip(substat_rows, substats):
                original = (stat["type"], stat["value"])
                if original in checked:
                    checked.remove(original)
                elif row in grid_ocr_rows:
                    number = _micro_ocr_number(cx, cy, row)
                    if number:
                        value, percent = number
                        stat_type = _resolve_stat_type(base_type, percent, value, is_main=False)
                        stat.update(type=stat_type, value=value)
                        reread.append((original, (stat_type, value)))
            if reread:
                valid = validate_gear(g)[0]

        level_retry = ""
        if not valid:
            candidates = _compatible_card_levels(g)
            if len(candidates) == 1 and not confident_level:
                level = candidates[0]
                level_retry = f"level_rules={level} "
            elif candidates:
                focused_level, strong = _match_level_digit(ref_rgb, cx, cy, tpls.level_tpls, focused=True)
                if strong and focused_level in candidates and not (confident_level and ocr_level == level):
                    level = focused_level
                    level_retry = f"level_closeup={level} "
                else:
                    g["_level_candidates"] = candidates
                    level_retry = f"level_uncertain={candidates} "
            g["level"] = level
        if use_cache:
            next_frame.append((cell_fps[(r_idx, c_idx)], g))
        gears.append(g)
        reread_log = f"enhance_retry=+{enhance} " if enhance_retry else ""
        if level_retry:
            reread_log += level_retry
        elif level_digit == level and level_digit != ocr_level:
            reread_log += f"level_badge={level_digit} "
        if main_retry:
            reread_log += f"main_retry={main_retry} "
        if reread:
            reread_log += f"local_retry={reread} "
        debug_lines.append(
            f"r{r_idx}c{c_idx}: {rank} Lv{level} +{enhance} {set_name}({set_score:.2f}) {slot} "
            f"{reread_log}main={main_type}:{main_val} subs={[(s['type'], s['value']) for s in substats]}"
        )

    if use_cache:
        _GLOBAL_CARD_CACHE.replace_frame(next_frame)

    if debug_log_path:
        try:
            debug_log_path.write_text("\n".join(debug_lines), encoding="utf-8")
        except Exception:
            pass
    return gears
