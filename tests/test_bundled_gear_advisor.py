import json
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
        from app.settings_dialog import SettingsDialog
        from src.account_profile import AccountProfileManager, POOLS, build_preset_profile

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
            legacy = build_preset_profile("late_pvp", ["RTA", "GVG"], "balanced", [])
            legacy["meta"].pop("version")
            legacy["meta"].pop("pool_supply")
            legacy["meta"].update(source="gear_txt", gear_path=str(isolated_root / "old.txt"),
                                  planning_budgets=dict(zip(POOLS, (53.8, 44.1))))
            AccountProfileManager(isolated_root).save(legacy)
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
                self.assertIsNone(tab.panel._strategy_page)
                self.assertIsNone(tab.panel._inventory_page)
                tab.panel.pages.setCurrentIndex(2)
                self.assertEqual(tab.panel.pages.currentIndex(), 2)
                self.assertIs(tab.panel.pages.currentWidget(), tab.panel.inventory_page)
                self.assertEqual(tab.panel.strategy_page.pool_supply.currentData(), "normal")
                for page, index in zip(tab.panel.nav_buttons, (0, 1, 2)):
                    page.click()
                    self.assertEqual(tab.panel.pages.currentIndex(), index)
                    self.assertEqual(tab.panel.actions.currentIndex(), index)
                self.assertIs(tab.panel.pages.widget(1), tab.panel.strategy_page)
                self.assertIs(tab.panel.pages.widget(2), tab.panel.inventory_page)
                settings = SettingsDialog(tab.panel.cfg, tab.panel.updater, parent=tab.panel, embedded=True)
                try:
                    self.assertEqual([settings.tabs.tabText(i) for i in range(settings.tabs.count())],
                                     ["常规与热键", "数据底座更新", "自定义流派", "备份与回滚"])
                finally:
                    settings.deleteLater()
                rect = {"left": 0, "top": 0, "width": frame.width, "height": frame.height}
                tab.panel._toast_target_rect = lambda: rect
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
                self.assertNotIn("ROI", card.lbl_roi.text())
                self.assertIn("参考 ROI", card.roi_note.toolTip())
                self.assertEqual(tab.panel.pages.currentIndex(), 0)
                self.assertTrue(card._expanded)
                self.assertTrue(tab.panel.filter_bar.isHidden())
                self.assertTrue(tab.panel._toast.isVisible())
                self.assertIn("GS", tab.panel._toast.metrics.text())
                tab.panel.set_toast_enabled(False)
                self.assertFalse(tab.panel._toast.isVisible())

                path = isolated_root / "gear.txt"
                gear = {**card.last_gear, "id": "weapon", "ingameEquippedId": "undefined"}
                gear = {key: value for key, value in gear.items() if not key.startswith("_")}
                path.write_text(json.dumps({"items": [gear]}), encoding="utf-8")
                tab.panel.btn_strategy.click()
                tab.panel._calculate_inventory(path)
                strategy = tab.panel.strategy_page
                until = time.monotonic() + 10
                while strategy.report is None and time.monotonic() < until:
                    app.processEvents()
                    time.sleep(.02)
                self.assertIsNotNone(strategy.report, strategy.status.text())
                self.assertEqual(strategy.report["rows"][0]["id"], "weapon")
                tab.open_queue(slot="Weapon", item_id="weapon", unfinished=True)
                self.assertEqual(strategy.tabs.currentIndex(), 1)
                self.assertEqual(strategy.listing.currentRow(), 0)
                self.assertTrue(strategy.slot_buttons["Weapon"].isChecked())
                self.assertIn("副属性", strategy.detail.widget().layout().itemAt(0).widget().lbl_stats.text())
                strategy.html_button.click()
                self.assertEqual(len(list((isolated_root / "data/reports").glob("*/强化清单.html"))), 1)

                previous = strategy.report
                supply = strategy.pool_supply
                supply.setCurrentIndex(supply.findData("tight"))
                until = time.monotonic() + 10
                while strategy.report is previous and time.monotonic() < until:
                    app.processEvents()
                    time.sleep(.02)
                self.assertIsNot(strategy.report, previous, strategy.status.text())
                self.assertEqual(strategy.report["pools"][POOLS[0]]["budget"], 3.6)
                self.assertEqual(strategy.report["pools"][POOLS[1]]["budget"], 2.25)
                self.assertEqual(strategy.report["meta"]["pool_supply"], dict.fromkeys(POOLS, "tight"))
                tab.panel.btn_inventory.click()
                inventory_page = tab.panel.inventory_page
                self.assertEqual(inventory_page.model.rowCount(), 1)
                self.assertEqual(inventory_page.model.rows[0][1], strategy.report["rows"][0]["decision"])
                inventory_page.slot.setCurrentIndex(inventory_page.slot.findData("Ring"))
                self.assertEqual(inventory_page.model.rowCount(), 0)
            finally:
                tab.dispose()
