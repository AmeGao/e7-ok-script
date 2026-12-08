"""Identify the equipment inventory from its navigation icons, without OCR."""

from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from .grid_recognizer import REF_H, REF_W, _extract_16_9_canvas


_ANCHORS = (
    ("equipment", (26, 134, 64, 173)),
    ("helmet", (258, 81, 290, 108)),
    ("necklace", (386, 81, 418, 108)),
    ("boots", (514, 81, 547, 108)),
    ("bulk_title", (48, 12, 139, 40)),
    ("bulk_materials", (804, 68, 875, 91)),
)
_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "data" / "templates" / "inventory"
INVENTORY = "inventory"
BULK_ENHANCEMENT = "bulk_enhancement"
DETAIL_SCAN = "detail_scan"  # explicit manual scan, not an automatically tracked scene


@lru_cache(maxsize=1)
def _templates():
    templates = []
    for name, rect in _ANCHORS:
        try:
            with Image.open(_TEMPLATE_DIR / f"{name}.png") as image:
                values = np.asarray(image.convert("L"), dtype=np.float32)
        except OSError:
            return ()
        values -= values.mean()
        templates.append((rect, values / np.linalg.norm(values)))
    return tuple(templates)


def _anchor_score(canvas: Image.Image, rect, template: np.ndarray) -> float:
    left, top, right, bottom = rect
    pad = 2
    sx, sy = canvas.width / REF_W, canvas.height / REF_H
    bounds = (round((left - pad) * sx), round((top - pad) * sy),
              round((right + pad) * sx), round((bottom + pad) * sy))
    crop = canvas.crop(bounds).resize((right - left + 2 * pad, bottom - top + 2 * pad), Image.Resampling.LANCZOS)
    pixels = np.asarray(crop.convert("L"), dtype=np.float32)
    h, w = template.shape
    best = 0.0
    for y in range(2 * pad + 1):
        for x in range(2 * pad + 1):
            patch = pixels[y : y + h, x : x + w]
            centered = patch - patch.mean()
            norm = np.linalg.norm(centered)
            if norm > 0:
                best = max(best, float((centered * template).sum() / norm))
    return best


def detect_gear_scene(image: Image.Image):
    """Recognize the two supported game screens from their static controls."""
    anchors = _templates()
    if not anchors:
        return None
    canvas, _, _ = _extract_16_9_canvas(image)
    if (_anchor_score(canvas, *anchors[0]) >= 0.78
            and sum(_anchor_score(canvas, *anchor) >= 0.76 for anchor in anchors[1:4]) >= 2):
        return INVENTORY
    if all(_anchor_score(canvas, *anchor) >= 0.83 for anchor in anchors[4:]):
        return BULK_ENHANCEMENT
    return None
