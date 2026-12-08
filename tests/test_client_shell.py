import json
import os
import re
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEventLoop, QRect, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QHBoxLayout, QStackedWidget, QWidget

from app_shell import ClientShell
from config import config
from gear_advisor_tab import GearAdvisorTab, OkGearCapture
from home_tab import OverviewHomeTab, SurfaceCard
from ok.ui.qt.kit.navigation import NavigationView
from ok.ui.qt.kit.theme import Theme, ThemeManager

BUNDLE = Path(config["gear_advisor_root"])
if str(BUNDLE) not in sys.path:
    sys.path.append(str(BUNDLE))

from app.advice import advice_copy, forecast_captions
from app.config import AppConfig
from app.home_state import overview_data, save_queue_summary
from app.hud_overlay import SingleGearToastOverlay, single_gear_toast_copy
from app.inventory_ui import InventoryPage
from app.overlay_ui import MODERN_QSS, MainOverlayWindow
from app.settings_dialog import SettingsDialog
from app.strategy_ui import StrategyPage
from app.theme import AdvisorTheme, SEMANTIC_TONES
from src.account_profile import AccountProfileManager, POOLS, build_preset_profile, pool_key
from src.roi_report import _report
from src.schema import SLOTS
from src.updater import DataFoundationUpdater


def process_for(milliseconds):
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def queue_row(gear, roi, *, code="CONTINUE"):
    return {"id": gear["id"], "queue_id": gear["id"], "gear": gear, "slot": gear["gear"],
            "set": gear["set"], "level": gear["level"], "enhance": gear["enhance"],
            "decision": {"code": code, "pool": pool_key(gear), "roi": roi, "surplus": 1,
                         "next_cost": .07, "gross_exp_cost": .1, "headline": "强化到 +6",
                         "action": "强化到 +6", "reason": "属性达标，试下一档。",
                         "p_gate": .8, "set_band": "均衡"}}


def queue_report(profile, rows):
    return _report({"source": "gear.txt"}, profile, rows, dict.fromkeys(POOLS, 5.), "阶段试炼预算")


class ShellHarness(QWidget):
    def __init__(self, home, advisor):
        super().__init__()
        self.navigation = NavigationView()
        self.pages = QStackedWidget()
        layout = QHBoxLayout(self)
        layout.addWidget(self.navigation)
        layout.addWidget(self.pages)
        self.tasks_page = QWidget()
        self.tasks_page.setObjectName("tasks")
        self.navigation.add_section("run", "运行")
        self.navigation.add_section("game", "游戏")
        for tab, name, section in ((home, home.name, "game"), (self.tasks_page, "任务", "run"),
                                   (advisor, advisor.name, "game")):
            self.pages.addWidget(tab)
            self.navigation.add_item(tab.objectName(), name, "grid", section)
        self.show_task = Mock()
        self.switch_to(self.tasks_page)

    def switch_to(self, page):
        self.pages.setCurrentWidget(page)
        self.navigation.set_current(page.objectName())


class ClientShellTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_home_state_and_shortcut_navigation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = build_preset_profile("late_pvp", ["RTA"], "balanced", [], pool_supply={POOLS[1]: "tight"})
            profile["meta"].update(source="gear_txt", gear_path=str(root / "gear.txt"), gear_count=2629)
            profile["set_slot_gaps"]["SpeedSet|Helmet"].update(demand_k=6, supply_at_meta=1,
                                                              active=True, primary=True, band="极缺")
            AccountProfileManager(root).save(profile)
            rows = [queue_row({"id": tag, "gear": slot, "set": "SpeedSet", "level": 85, "enhance": 3}, priority)
                    for tag, slot, priority in (("a", "Weapon", 2), ("b", "Helmet", 3),
                                                ("c", "Ring", 5), ("d", "Boots", 1))]
            report = queue_report(profile, rows)
            save_queue_summary(root, report)
            meta, gaps, summary = overview_data(root)
            self.assertEqual((meta["gear_count"], gaps[0]["slot"], summary["total"]), (2629, "Helmet", 4))
            self.assertEqual(tuple(summary["slot_counts"]), SLOTS)
            self.assertEqual([pick["id"] for pick in summary["top_picks"]], ["c", "b", "a"])

            game = SimpleNamespace(exists=True, pos_valid=True, real_width=1920, real_height=1080,
                                   get_capture_origin=lambda: (0, 0))
            task = SimpleNamespace(name="火降临", config={"难度": "地狱", "场次": 2},
                                   running=True, enabled=True, paused=False)
            executor = SimpleNamespace(device_manager=SimpleNamespace(hwnd_window=game),
                                       get_task_by_class_name=lambda key: task if key == "FireAdventUpperOneRun" else None)
            fake = SimpleNamespace(config={"gear_advisor_root": tmp})
            with patch("home_tab.og", fake), patch("gear_advisor_tab.og", fake), \
                 patch("app.hotkeys.GlobalHotkeyManager.reload"):
                home, advisor = OverviewHomeTab(), GearAdvisorTab()
                home.executor = advisor.executor = executor
                host = ShellHarness(home, advisor)
                self.addCleanup(host.deleteLater)
                try:
                    ClientShell(None).on_show_main_window(host)
                    self.assertIs(host.pages.currentWidget(), home)
                    run_entry = host.navigation.item("tasks")
                    home_entry = host.navigation.item(home.objectName())
                    section = run_entry.parentWidget().layout()
                    self.assertGreater(section.indexOf(run_entry), section.indexOf(home_entry))
                    host.show()
                    self.app.processEvents()
                    self.assertIsNone(advisor.panel)
                    self.assertIn("1920×1080", home.connection.text())
                    self.assertIn("2,629", home.waterline.text())
                    self.assertIn("速度套 · 头盔", home.gaps.text())
                    self.assertEqual(home.material_supply.text(), "材料宽裕度：紧缺")
                    self.assertIn("待核查 4 件", home.unfinished_entry.text())
                    self.assertEqual([button.pick["id"] for button in home.top_picks], ["c", "b", "a"])
                    self.assertEqual(home.queue_slots["Ring"].text(), "戒指 1 件")
                    self.assertTrue(home.queue_slots["Armor"].property("quiet"))
                    clickable = [card for card in home.findChildren(SurfaceCard) if card.open_on_click]
                    self.assertEqual(len(clickable), 1)
                    self.assertTrue(all(card.cursor().shape() == Qt.CursorShape.PointingHandCursor for card in clickable))
                    tile = home._tiles["FireAdventUpperOneRun"]
                    self.assertEqual(tile.status.text(), "运行中")
                    self.assertEqual(tile.caption.text(), "地狱 · 2 场")
                    tile.click()
                    host.show_task.assert_called_once_with(task)
                    with patch.object(advisor, "open_view") as open_view:
                        home.inventory_button.click()
                        self.assertIs(host.pages.currentWidget(), advisor)
                        open_view.assert_called_once_with(2, None)
                    for button, target in (
                        (home.top_picks[0], ("Ring", "c", False)),
                        (home.queue_slots["Armor"], ("Armor", None, False)),
                        (home.unfinished_entry, (None, None, True)),
                        (home.all_queue_entry, (None, None, False)),
                    ):
                        host.switch_to(home)
                        with patch.object(advisor, "open_queue") as open_queue:
                            button.click()
                            self.assertIs(host.pages.currentWidget(), advisor)
                            open_queue.assert_called_once_with(slot=target[0], item_id=target[1], unfinished=target[2])
                    host.switch_to(home)
                    home.toast_switch.click()
                    self.assertFalse(advisor.preferences().single_gear_toast)
                    home.hud_switch.click()
                    self.assertTrue(advisor.hud_enabled())
                    self.assertIsNone(advisor.panel)
                    host.navigation.remove_item("tasks")
                    ClientShell(None).on_show_main_window(host)
                    self.assertIs(host.pages.currentWidget(), home)
                finally:
                    home.dispose()
                    advisor.dispose()
                    host.close()

    def test_home_dispose_disconnects_theme_once(self):
        host_theme = ThemeManager()
        with patch("home_tab.host_theme", host_theme), patch("home_tab.AdvisorTheme.refresh", autospec=True) as refresh:
            home = OverviewHomeTab()
            self.addCleanup(home.deleteLater)
            home._refresh_timer.start()
            host_theme.changed.emit()
            refresh.assert_called_once_with(home.theme)
            home.dispose()
            home.dispose()
            self.assertTrue(home._disposed)
            self.assertFalse(home._refresh_timer.isActive())
            host_theme.changed.emit()
            refresh.assert_called_once_with(home.theme)

    def test_global_material_selector_rebases_on_stage_and_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "gear.txt"
            gear = {"id": "one", "gear": "Weapon", "set": "SpeedSet", "rank": "Epic", "level": 85,
                    "enhance": 0, "main": {"type": "Attack", "value": 100},
                    "substats": [{"type": stat, "value": value} for stat, value in (
                        ("AttackPercent", 8), ("CriticalHitChancePercent", 5),
                        ("CriticalHitDamagePercent", 7), ("Speed", 4))]}
            modified = {**gear, "id": "modified", "enhance": 3, "modified": True}
            source.write_text(json.dumps({"items": [gear, modified]}), encoding="utf-8")
            manager = AccountProfileManager(root)
            profile = build_preset_profile("late_pvp", ["RTA"], "balanced", [])
            # An old numeric budget must not masquerade as a new user-selected supply level.
            profile["meta"]["pool_supply"] = dict(zip(POOLS, ("ample", "tight")))
            profile["meta"]["planning_budgets"] = dict(zip(POOLS, (2., 20.)))
            manager.save(profile)
            page = StrategyPage(manager, manager.load(), list, lambda *_: QWidget(), Mock(), Mock(), theme=AdvisorTheme())
            self.addCleanup(page.deleteLater)
            choice = page.pool_supply
            try:
                self.assertEqual(choice.currentData(), "tight")
                choice.setCurrentIndex(choice.findData("ample"))
                page.set_source(source)
                self.assertTrue(page.job.wait(5000))
                self.app.processEvents()
                self.assertEqual(manager.load()["meta"]["planning_budgets"], dict(zip(POOLS, (14.4, 9.))))
                page.stage.setCurrentIndex(page.stage.findData("endgame_rta"))
                page.refresh()
                self.assertTrue(page.job.wait(5000))
                self.app.processEvents()
                saved = manager.load()["meta"]
                self.assertEqual(saved["pool_supply"], dict.fromkeys(POOLS, "ample"))
                self.assertEqual(saved["planning_budgets"], dict(zip(POOLS, (18., 10.8))))
                self.assertIn("材料宽裕度：充裕 · 推荐", page.status.text())
                self.assertNotIn("净耗", page.listing.item(0).text())
                page.open_queue(unfinished=True)
                self.assertIn("不提供强化建议\n已使用转换石", page.listing.item(0).text())
            finally:
                page.shutdown()

    def test_queue_slot_filter_and_pending_pick_keep_roi_order(self):
        profile = build_preset_profile("late_pvp", ["RTA"], "balanced", [])
        rows = [queue_row({"id": tag, "gear": slot, "set": "SpeedSet", "level": 85, "enhance": stage}, roi, code=code)
                for tag, slot, stage, roi, code in (
                    ("weapon-a", "Weapon", 3, 2, "CONTINUE"),
                    ("weapon-b", "Weapon", 3, 4, "CONTINUE"),
                    ("weapon-c", "Weapon", 12, 3, "STOP_SELL"),
                    ("helmet", "Helmet", 0, 6, "CONTINUE"),
                    ("ring", "Ring", 6, 5, "CONTINUE"),
                )]
        detail = Mock(side_effect=lambda *_: QWidget())
        page = StrategyPage(Mock(), profile, list, detail, Mock(), Mock(), theme=AdvisorTheme())
        self.addCleanup(page.deleteLater)
        page.open_queue(slot="Weapon", item_id="weapon-a")
        page._set_report(queue_report(profile, rows))
        self.assertEqual(page.tabs.count(), 2)
        self.assertEqual(tuple(page.slot_buttons), (None, *SLOTS))
        self.assertEqual(page.slot_buttons["Weapon"].text(), "武器 2")
        self.assertEqual([row["queue_id"] for row in page._visible_rows], ["weapon-b", "weapon-a"])
        self.assertEqual(page.listing.currentRow(), 1)
        self.assertEqual(detail.call_args.args[2]["queue_id"], "weapon-a")
        page.tabs.setCurrentIndex(1)
        self.assertEqual(page.slot_buttons["Weapon"].text(), "武器 3")
        self.assertEqual([row["queue_id"] for row in page._visible_rows], ["weapon-b", "weapon-c", "weapon-a"])
        page.slot_buttons["Ring"].click()
        self.assertEqual([row["queue_id"] for row in page._visible_rows], ["ring"])
        page.slot_buttons[None].click()
        self.assertEqual([row["queue_id"] for row in page._visible_rows], ["ring", "weapon-b", "weapon-c", "weapon-a"])
        page.open_queue()
        self.assertEqual([row["queue_id"] for row in page._visible_rows], ["helmet", "ring", "weapon-b", "weapon-a"])
        expected = (
            {"Weapon": ["weapon-b", "weapon-a"], "Helmet": ["helmet"], "Ring": ["ring"]},
            {"Weapon": ["weapon-b", "weapon-c", "weapon-a"], "Ring": ["ring"]},
        )
        for tab, slots in enumerate(expected):
            page.tabs.setCurrentIndex(tab)
            for slot in SLOTS:
                with self.subTest(tab=tab, slot=slot):
                    page.slot_buttons[slot].click()
                    self.assertTrue(page.slot_buttons[slot].isChecked())
                    self.assertEqual([row["queue_id"] for row in page._visible_rows], slots.get(slot, []))
        page.open_queue(slot="Weapon", item_id="no-longer-recommended")
        self.assertEqual(page.listing.currentRow(), -1)
        self.assertIn("不在本轮清单中", page.detail.widget().layout().itemAt(0).widget().text())

    def test_inventory_shows_why_an_item_has_no_enhancement_advice(self):
        factory = Mock(side_effect=lambda *_: QWidget())
        page = InventoryPage(factory, theme=AdvisorTheme())
        self.addCleanup(page.deleteLater)
        gear = {"gear": "Weapon", "set": "SpeedSet", "level": 75, "rank": "Epic", "enhance": 0}
        items = [
            {"id": "a", "owner": "", "gear": gear, "evaluation": {"valid": True, "fribbels_gs": 20}},
            {"id": "b", "owner": "", "gear": {**gear, "level": 85, "modified": True},
             "evaluation": {"valid": True, "fribbels_gs": 19}},
            {"id": "c", "owner": "", "gear": {**gear, "level": 85, "rank": "Rare"},
             "evaluation": {"valid": True, "fribbels_gs": 18}},
        ]
        page.set_inventory(SimpleNamespace(items=items, snapshot={"source": "gear.txt"}))
        self.assertEqual(page.model.index(0, 6).data(), "待评估")
        page.set_report({"rows": [{**item, "decision": None} for item in items]})
        self.assertEqual(page.model.index(0, 6).data(), "不提供强化建议")
        self.assertEqual(page.model.index(0, 7).data(), "75 级（仅支持 85/88 级）")
        self.assertEqual(page.model.index(1, 7).data(), "已使用转换石")
        self.assertEqual(page.model.index(2, 7).data(), "蓝装（仅支持红装和紫装）")
        detail = advice_copy(gear, factory.call_args.args[2])
        self.assertEqual(detail, (page.model.index(0, 6).data(), page.model.index(0, 7).data()))
        self.assertEqual(advice_copy(gear, {"roi_pending": True})[0], "待评估")

    def test_local_gui_disables_automatic_shortcuts_before_start(self):
        from ok.util.GlobalConfig import CREATE_DESKTOP_SHORTCUT, CREATE_START_MENU_SHORTCUT
        from ok.util.shortcut import create_app_shortcut

        options = {CREATE_DESKTOP_SHORTCUT: True, CREATE_START_MENU_SHORTCUT: True}
        launcher = BUNDLE.parent / "start_gui.py"
        with patch.dict(os.environ), patch("ok.OK") as runtime_factory:
            os.environ.pop("OK_DISABLE_PYAPPIFY", None)
            runtime = runtime_factory.return_value
            runtime.global_config.get_config.return_value = options
            runtime.start.side_effect = lambda: create_app_shortcut(options)
            with patch("ok.util.shortcut.threading.Thread") as shortcut_thread:
                runpy.run_path(str(launcher), run_name="__main__")
                runtime.start.assert_called_once()
                shortcut_thread.assert_not_called()
            self.assertEqual(os.environ["OK_DISABLE_PYAPPIFY"], "1")
        self.assertEqual(options, {CREATE_DESKTOP_SHORTCUT: False, CREATE_START_MENU_SHORTCUT: False})

    def test_forecast_copy_distinguishes_enhance_and_reforge(self):
        self.assertEqual(forecast_captions({"enhance": 12}, "reforge"),
                         ("+15 并重铸预期中位 GS", "+15 并重铸冲 20+ 速概率"))
        self.assertEqual(forecast_captions({"enhance": 15}, "reforge"),
                         ("重铸预期中位 GS", "重铸冲 20+ 速概率"))
        self.assertEqual(forecast_captions({"enhance": 12}, "enhance"),
                         ("+15 强化预期中位 GS", "+15 冲 20+ 速概率"))

    def test_settings_hotkeys_round_trip_and_rollback_needs_selection(self):
        updater = Mock()
        updater.load_dist.return_value = {}
        updater.get_cache_summary.return_value = {"cached_heroes": 0, "custom_builds": 0}
        updater.list_custom_builds.return_value = []
        updater.list_backups.return_value = ["snapshot_example"]
        updater.root = BUNDLE
        dialog = SettingsDialog(AppConfig(), updater, embedded=True)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual([box.text() for box in (dialog.hotkey, dialog.hud_hotkey, dialog.detail_hotkey)],
                         ["F8", "F7", "F10"])
        dialog.hotkey.setText("Ctrl + F8")
        dialog.hud_hotkey.setText("<f7>")
        cfg = dialog.to_config()
        self.assertEqual((cfg.capture_hotkey, cfg.hud_toggle_hotkey, cfg.detail_hotkey),
                         ("<ctrl>+<f8>", "<f7>", "<f10>"))
        self.assertFalse(dialog.rollback_button.isEnabled())
        dialog.backup_list.setCurrentRow(0)
        self.assertTrue(dialog.rollback_button.isEnabled())
        dialog.backup_list.clearSelection()
        self.assertFalse(dialog.rollback_button.isEnabled())

    def test_startup_rescoring_keeps_queue_until_new_report_or_reimport(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "gear.txt"
            gear = {"id": "one", "gear": "Weapon", "set": "SpeedSet", "rank": "Epic", "level": 85,
                    "enhance": 0, "main": {"type": "Attack", "value": 100},
                    "substats": [{"type": stat, "value": value} for stat, value in (
                        ("AttackPercent", 8), ("CriticalHitChancePercent", 5),
                        ("CriticalHitDamagePercent", 7), ("Speed", 4))]}
            source.write_text(json.dumps({"items": [gear]}), encoding="utf-8")
            profile = build_preset_profile("late_pvp", ["RTA"], "balanced", [])
            profile["meta"].update(source="gear_txt", gear_path=str(source), gear_count=1,
                                   updated_at="2026-12-07T01:00:00+00:00")
            AccountProfileManager(root).save(profile)
            cache = root / "data" / "queue_summary.json"
            cache.write_text(json.dumps({"updated_at": profile["meta"]["updated_at"], "counts": [1, 0, 0]}),
                             encoding="utf-8")
            previous = cache.read_bytes()

            # Pause only the calibration; use the actual startup inventory worker.
            with patch.object(DataFoundationUpdater, "load_dist", return_value={"builds": []}), \
                 patch.object(StrategyPage, "refresh", autospec=True):
                panel = MainOverlayWindow(root, frame_source=OkGearCapture(None))
                try:
                    self.assertTrue(panel.status_bar.isHidden())
                    self.assertFalse(panel.empty_capture.isHidden())
                    panel._set_capture_status("游戏未连接")
                    self.assertTrue(panel.status_bar.isHidden())
                    self.assertEqual(panel.empty_capture.text(), "游戏未连接")
                    panel._ensure_planning()
                    self.assertFalse(panel.strategy_page.parameters.isHidden())
                    self.assertTrue(panel.strategy_page.compact_archive.isHidden())
                    self.assertIsNotNone(panel._inventory_job)
                    self.assertTrue(panel._inventory_job.wait(5000))
                    self.app.processEvents()
                    self.assertEqual(panel.strategy_page.source, source)
                    self.assertTrue(panel.strategy_page.parameters.isHidden())
                    self.assertFalse(panel.strategy_page.compact_archive.isHidden())
                    self.assertRegex(panel.strategy_page.archive_line.text(), r"^1 件 · \d{2}-\d{2} \d{2}:\d{2}")
                    panel.strategy_page.adjust_button.click()
                    self.assertFalse(panel.strategy_page.parameters.isHidden())
                    panel.strategy_page.adjust_button.click()
                    self.assertTrue(panel.strategy_page.parameters.isHidden())
                    self.assertEqual(panel.inventory_page.table.currentIndex().row(), 0)
                    self.assertEqual(len(panel.inventory_page.detail.widget().layout().itemAt(0).widget().last_gear["substats"]), 4)
                    panel.inventory_page.keyword.setText("不存在的套装")
                    self.assertFalse(panel.inventory_page.table.currentIndex().isValid())
                    panel.inventory_page.keyword.clear()
                    self.assertEqual(panel.inventory_page.table.currentIndex().row(), 0)
                    self.assertIsNone(panel.current_report)
                    self.assertEqual(cache.read_bytes(), previous)
                    self.assertEqual(overview_data(root, panel.profile, panel.current_report)[-1],
                                     {"total": 1, "unfinished": 0, "slot_counts": None, "top_picks": []})
                finally:
                    panel.force_quit()
                    panel.deleteLater()
                self.assertEqual(cache.read_bytes(), previous)

                panel = MainOverlayWindow(root, frame_source=OkGearCapture(None))
                try:
                    panel._ensure_planning()
                    self.assertEqual(cache.read_bytes(), previous)
                    updated = {**profile, "meta": {**profile["meta"], "updated_at": "2026-12-08T01:00:00+00:00"}}
                    panel.strategy_page._publish(updated)
                    panel.strategy_page.reportReady.emit(queue_report(updated, [queue_row({**gear, "enhance": 3}, 2)]))
                    snapshot = json.loads(cache.read_text(encoding="utf-8"))
                    self.assertEqual((snapshot["updated_at"], snapshot["total"], snapshot["unfinished"]),
                                     (updated["meta"]["updated_at"], 1, 1))
                    self.assertEqual(snapshot["slot_counts"]["Weapon"], 1)
                    self.assertEqual(snapshot["top_picks"][0]["id"], "one")
                    panel.strategy_page.set_source(source, replaced=True)
                    self.assertIsNone(panel.current_report)
                    self.assertFalse(cache.exists())
                finally:
                    panel.force_quit()
                    panel.deleteLater()

    def test_toast_skips_foreground_overlap_but_allows_other_screen(self):
        game = {"left": 0, "top": 0, "width": 1280, "height": 720}
        client_bounds = QRect(0, 0, 1280, 720)
        window = SimpleNamespace(isActiveWindow=lambda: True)
        panel = SimpleNamespace(window=lambda: window, _visible_frame_geometry=lambda: client_bounds)
        toast = SingleGearToastOverlay(lambda: game,
                                       exclude_rect_fn=lambda: MainOverlayWindow._toast_excluded_geometry(panel))
        evaluation = {"valid": False, "errors": ["强化等级待确认"]}
        try:
            toast.present(game, {}, evaluation)
            self.assertFalse(toast.isVisible())
            client_bounds.moveLeft(1500)
            toast.present(game, {}, evaluation)
            self.assertTrue(toast.isVisible())
            client_bounds.moveLeft(0)
            toast._reposition()
            self.assertFalse(toast.isVisible())
            window.isActiveWindow = lambda: False
            toast.present(game, {}, evaluation)
            self.assertTrue(toast.isVisible())
        finally:
            toast.close()
            toast.deleteLater()

    def test_toast_formats_roi_and_validation_and_restarts_its_timeout(self):
        gear = {"enhance": 0}
        evaluation = {"valid": True, "fribbels_gs": 29., "roi_decision": {
            "code": "SPEED_CHECK", "headline": "强化到 +3", "reason": "到 8 速可续，否则停。", "next_stage": 3, "roi": 2.83,
        }}
        self.assertEqual(single_gear_toast_copy(gear, evaluation),
                         ("试到 +3 测速", "到 8 速可续，否则停。", "GS 29.0 · ROI 2.83", "speed"))
        error = {"valid": False, "errors": ["强化等级待确认"]}
        self.assertEqual(single_gear_toast_copy(gear, error),
                         ("请校对装备", "强化等级待确认", "校验异常", "warning"))
        rect = {"left": 0, "top": 0, "width": 1280, "height": 720}
        toast = SingleGearToastOverlay(duration_ms=180, fade_ms=15)
        try:
            self.assertTrue(toast.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(toast.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            toast.present(rect, gear, evaluation)
            handle = int(toast.winId())
            process_for(100)
            toast.present(rect, gear, error)
            self.assertEqual(int(toast.winId()), handle)
            self.assertEqual(toast.badge.text(), "请校对装备")
            process_for(100)
            self.assertTrue(toast.isVisible())
            process_for(170)
            self.assertFalse(toast.isVisible())
        finally:
            toast.close()
            toast.deleteLater()

    def test_light_dark_theme_resolves_and_semantic_badges_have_contrast(self):
        def luminance(color):
            rgb = (QColor(color).redF(), QColor(color).greenF(), QColor(color).blueF())
            linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in rgb]
            return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))

        host_theme = ThemeManager()
        theme = AdvisorTheme(host_theme)
        surfaces = []
        for mode in (Theme.LIGHT, Theme.DARK):
            host_theme.set_theme(mode)
            theme.refresh()
            surfaces.append(theme.tokens["card"])
            self.assertNotRegex(theme.render(MODERN_QSS), re.compile(r"%[a-z_]+%"))
            for tone in SEMANTIC_TONES:
                contrast = sorted(luminance(theme.tokens[f"badge_{tone}_{kind}"]) for kind in ("text", "bg"))
                self.assertGreaterEqual((contrast[1] + .05) / (contrast[0] + .05), 4.5)
        self.assertNotEqual(*surfaces)
