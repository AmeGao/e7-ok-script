"""Persistent JSON configuration for the E7 Gear Advisor desktop client."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

CAPTURE_HOTKEY = "<f8>"
HUD_TOGGLE_HOTKEY = "<f7>"  # ok-script uses F9 to start or stop tasks.
DETAIL_HOTKEY = "<f10>"


def uses_alt(hotkey: str) -> bool:
    return any(part.strip(" <>") in {"alt", "alt_l", "alt_r", "alt_gr"}
               for part in hotkey.lower().split("+"))


def default_if_alt(hotkey: str, default: str) -> str:
    return default if not isinstance(hotkey, str) or not hotkey.strip() or uses_alt(hotkey) else hotkey.strip()


def display_hotkey(hotkey: str) -> str:
    return "+".join(part.strip().title() for part in hotkey.replace("<", "").replace(">", "").split("+"))


def hotkey_from_display(text: str, default: str) -> str:
    # pynput uses literal single characters and bracketed named keys.
    parts = default_if_alt(text, default).lower().split("+")
    return "+".join(part if len(part) <= 1 or part.startswith("<") else f"<{part}>"
                    for part in (value.strip() for value in parts))


@dataclass
class AppConfig:
    # Global hotkeys
    capture_hotkey: str = CAPTURE_HOTKEY
    hud_toggle_hotkey: str = HUD_TOGGLE_HOTKEY
    detail_hotkey: str = DETAIL_HOTKEY

    # Evaluation & UI preferences
    rating_tier: str = "standard"  # relaxed | standard | strict
    always_on_top: bool = True
    auto_follow_scroll: bool = True
    single_gear_toast: bool = True
    window_opacity: float = 0.96
    hero_sync_workers: int = 1
    window_pos: Optional[Dict[str, int]] = None
    account_stage: str = "late_pvp"
    target_modes: List[str] = field(default_factory=lambda: ["RTA", "GVG"])
    goal_mode: str = "balanced"
    use_roi_engine: bool = True


class ConfigManager:
    def __init__(self, project_root: Path):
        self.path = Path(project_root) / "data" / "config.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> AppConfig:
        if not self.path.exists():
            cfg = AppConfig()
            self.save(cfg)
            return cfg
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            valid_fields = set(AppConfig.__dataclass_fields__.keys())
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            for key, default in (("capture_hotkey", CAPTURE_HOTKEY),
                                 ("hud_toggle_hotkey", HUD_TOGGLE_HOTKEY),
                                 ("detail_hotkey", DETAIL_HOTKEY)):
                filtered[key] = default_if_alt(filtered.get(key, default), default)
            return AppConfig(**filtered)
        except Exception:
            return AppConfig()

    def save(self, cfg: AppConfig) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
