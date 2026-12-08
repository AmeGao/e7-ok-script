import unittest
from unittest.mock import Mock, call, patch
from pathlib import Path
from types import SimpleNamespace

import cv2
from ok.feature.FeatureSet import FeatureSet

from advent_fire import BATTLE_COUNT, BATTLE_TIMEOUT, DIFFICULTY, HELL, FireAdventUpperOneRun

ROOT = Path(__file__).resolve().parents[1]


class PreparePageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = FeatureSet(
            False, None, 0.002, 0.002, template_folder=str(ROOT / "assets" / "templates")
        )

    def load_page(self, path):
        frame = cv2.imread(str(ROOT / path))
        self.assertIsNotNone(frame, path)
        task = FireAdventUpperOneRun.__new__(FireAdventUpperOneRun)
        task._executor = SimpleNamespace(frame=frame, feature_set=self.features)
        task.config = {DIFFICULTY: "上级", BATTLE_COUNT: 1, BATTLE_TIMEOUT: 300}
        return task

    def test_ready_page_selects_the_active_start_button(self):
        task = self.load_page("ok_templates/fire-upper-ready.png")
        self.assertTrue(task.verify_start_state())
        start = task.find_start("上级")
        self.assertTrue(1120 <= start.x < 1268 and 825 <= start.y < 894)

    def test_empty_teams_do_not_match_the_disabled_button_as_ready(self):
        task = self.load_page("tests/fixtures/fire-upper-empty.png")
        self.assertIsNotNone(task.find_one("start_battle"))  # Same label, different color.
        self.assertIsNone(task.find_start("上级"))
        with self.assertRaisesRegex(RuntimeError, "配好三队"):
            task.verify_start_state()

    def test_full_hero_inventory_is_an_explicit_stop(self):
        task = self.load_page("ok_templates/fire-upper-hero-inventory-full.png")
        self.assertIsNone(task.find_start("上级"))
        with self.assertRaisesRegex(RuntimeError, "英雄背包已满"):
            task.verify_start_state()

    def test_auto_switch_distinguishes_the_two_real_states(self):
        for frame, expected in (
            ("ok_templates/battle_auto_off.png", "auto_off"),
            ("ok_templates/battle_auto_on.png", "auto_on"),
        ):
            with self.subTest(frame=frame):
                task = self.load_page(frame)
                self.assertEqual(task.read_battle_state()[0], expected)
                self.assertIsNone(task.find_start("上级"))

    def test_clear_is_terminal_and_has_no_start_button(self):
        task = self.load_page("tests/fixtures/fire-upper-clear-check.png")
        self.assertEqual(task.read_battle_state()[0], "victory")
        self.assertIsNone(task.find_start("上级"))

    def test_hell_ready_frame_requires_matching_difficulty_and_saved_lineup(self):
        task = self.load_page("tests/fixtures/fire-hell-ready-check.png")
        self.assertIsNone(task.read_prepare_state("上级"))
        task.config[DIFFICULTY] = HELL
        self.assertTrue(task.verify_start_state())

        task = self.load_page("ok_templates/fire-upper-ready.png")
        self.assertIsNone(task.read_prepare_state(HELL))

        task = self.load_page("tests/fixtures/fire-hell-other-lineup.png")
        self.assertIsNotNone(task.find_start(HELL))  # The game would allow entry with this team.
        task.config[DIFFICULTY] = HELL
        task.wait_until = Mock(side_effect=lambda condition, **kwargs: condition())
        task.click_in_game = Mock()
        task.screenshot = Mock()
        with self.assertRaisesRegex(RuntimeError, "阵容与通关配置不一致"):
            task.run()
        task.click_in_game.assert_not_called()

    def test_hell_replay_automatically_enters_once_then_leaves_three_team_settlement(self):
        later = self.load_page("tests/fixtures/fire-hell-battle-auto-check.png")
        later.config[DIFFICULTY] = HELL
        self.assertEqual(later.read_battle_state()[0], "auto_on")

        task = self.load_page("tests/fixtures/fire-hell-ready-check.png")
        task.config[DIFFICULTY] = HELL
        task.click_in_game = Mock()
        task.log_info = Mock()
        task.screenshot = Mock()

        def advance(condition, **kwargs):
            # Replay the actual post-entry Auto frame and the stable victory screen.
            if task.click_in_game.called:
                path = ("ok_templates/fire-hell-battle-auto.png"
                        if kwargs["time_out"] <= 35 else "ok_templates/fire-hell-result.png")
                task._executor.frame = cv2.imread(str(ROOT / path))
                self.assertIsNotNone(task._executor.frame)
            return condition()

        task.wait_until = Mock(side_effect=advance)
        task.run()
        self.assertEqual([args[0].name for args, _ in task.click_in_game.call_args_list], ["start_battle"])
        task.screenshot.assert_called_once_with("火降临地狱级_第1场_CLEAR")
        self.assertEqual(task.read_battle_state()[0], "victory")

    def test_hell_does_not_treat_expedition_settlement_as_victory(self):
        task = self.load_page("ok_templates/gigantes-result.png")
        task.config[DIFFICULTY] = HELL
        self.assertIsNone(task.find_victory())


class RunSettingsTest(unittest.TestCase):
    def setUp(self):
        self.task = FireAdventUpperOneRun(SimpleNamespace(scene=None, frame=None), None)
        self.task.config = dict(self.task.default_config)
        self.start = object()
        self.task.read_prepare_state = Mock(return_value=("ready", self.start))
        self.task.wait_until = Mock(side_effect=lambda condition, **kwargs: condition())
        self.task.get_feature_by_name = Mock(return_value=object())
        self.task.click_in_game = Mock()
        self.task.wait_for_entry = Mock(return_value=("victory", object()))
        self.task.log_info = Mock()
        self.task.screenshot = Mock()

    def test_defaults_run_one_battle_and_leave_clear_alone(self):
        self.assertEqual(self.task.group_name, "降临")
        self.assertEqual(self.task.name, "火降临")
        self.assertEqual(self.task.config_type[DIFFICULTY]["options"], ["上级", HELL])
        self.assertEqual(self.task.config[DIFFICULTY], "上级")
        self.assertEqual(self.task.config[BATTLE_TIMEOUT], 300)
        self.task.run()
        self.task.click_in_game.assert_called_once_with(self.start)
        self.task.read_prepare_state.assert_called_once_with("上级")
        self.task.screenshot.assert_called_once_with("火降临上级_第1场_CLEAR")

    def test_each_additional_battle_requires_the_same_prepare_page(self):
        self.task.config[BATTLE_COUNT] = 2
        self.task.run()
        self.assertEqual(self.task.read_prepare_state.call_args_list, [call("上级"), call("上级")])
        self.assertEqual(self.task.click_in_game.call_args_list, [call(self.start), call(self.start)])
        self.assertEqual(self.task.screenshot.call_count, 2)

        self.task.read_prepare_state.side_effect = [("ready", self.start), None]
        self.task.click_in_game.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "未开始下一场"):
            self.task.run()
        self.task.click_in_game.assert_called_once_with(self.start)

    def test_timeout_uses_the_configured_budget_and_never_starts_another_battle(self):
        self.task.config.update({BATTLE_COUNT: 2, BATTLE_TIMEOUT: 12})
        self.task.wait_for_entry = FireAdventUpperOneRun.wait_for_entry.__get__(self.task)
        self.task.read_battle_state = Mock(return_value=("auto_on", object()))
        now = iter((100, 100, 100, 100, 112))
        with patch("advent_fire.monotonic", side_effect=lambda: next(now)):
            with self.assertRaisesRegex(RuntimeError, "超时.*不重开"):
                self.task.run()
        self.task.click_in_game.assert_called_once_with(self.start)
        self.assertEqual(self.task.wait_until.call_args_list[-1].kwargs["time_out"], 12)

    def test_rejects_unavailable_difficulty_and_non_positive_parameters(self):
        for key, value in ((DIFFICULTY, "炼狱级"), (BATTLE_COUNT, 0), (BATTLE_TIMEOUT, -1)):
            with self.subTest(key=key, value=value):
                valid, message = self.task.validate(key, value)
                self.assertFalse(valid)
                self.assertTrue(message)
