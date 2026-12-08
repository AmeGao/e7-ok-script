import sys
import tempfile
import time
import unittest
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtWidgets import QApplication

from config import config
from gear_advisor_tab import GearAdvisorTab


class BundledGearAdvisorTest(unittest.TestCase):
    def test_embedded_setup_scores_a_single_captured_item(self):
        bundle = Path(config["gear_advisor_root"])
        self.assertEqual(bundle, Path(__file__).resolve().parents[1] / "gear_advisor")
        self.assertTrue((bundle / "app" / "overlay_ui.py").is_file())
        if str(bundle) not in sys.path:
            sys.path.append(str(bundle))
        from app.main import GlobalHotkeyManager

        # Keep the offline replay independent of personal inventory and screenshots.
        frame = Image.new("RGB", (1280, 720), "#151b26")
        font = ImageFont.truetype("arial.ttf", 30)
        draw = ImageDraw.Draw(frame)
        for i, line in enumerate(("Epic Weapon", "Lv. 85   +3", "Attack 170", "Speed 8",
                                  "Attack 8%", "Crit Chance 5%", "Crit Damage 7%", "Speed Set")):
            draw.text((190, 70 + 54 * i), line, fill="white", font=font)

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            isolated_root = Path(temp)
            raw = isolated_root / "data" / "raw"
            raw.mkdir(parents=True)
            for name in ("hero_clusters_seed.json", "hero_names_zh.json", "herodata.json", "zh_hero_names.json"):
                copyfile(bundle / "data" / "raw" / name, raw / name)
            tab = GearAdvisorTab()
            with patch("gear_advisor_tab.og", SimpleNamespace(config={**config, "gear_advisor_root": str(isolated_root)})), \
                 patch.object(GlobalHotkeyManager, "reload"):
                # The real embedded tab locates app sources here, while its data starts empty.
                (isolated_root / "app").mkdir()
                copyfile(bundle / "app" / "overlay_ui.py", isolated_root / "app" / "overlay_ui.py")
                tab._build_page()
            try:
                self.assertGreater(tab.panel.library["build_count"], 0)
                self.assertFalse(tab.panel._hud.is_enabled())
                rect = {"left": 0, "top": 0, "width": frame.width, "height": frame.height}
                with patch.object(tab.capture_source, "request"):
                    tab.panel.trigger_capture()
                    tab.capture_source.captured.emit(np.asarray(frame)[:, :, ::-1].copy(), rect)
                until = time.monotonic() + 10
                while not tab.panel._cards and time.monotonic() < until:
                    app.processEvents()
                    if tab.panel.status_bar.text().startswith("单件识别未完成"):
                        break
                    time.sleep(.02)
                self.assertEqual(len(tab.panel._cards), 1, tab.panel.status_bar.text())
                card = tab.panel._cards[0]
                self.assertEqual((card.last_gear["level"], card.last_gear["enhance"]), (85, 3))
                self.assertTrue(card.last_eval["valid"])
                self.assertIn("roi_decision", card.last_eval)
            finally:
                tab.dispose()
