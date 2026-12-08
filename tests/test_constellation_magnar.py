import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
from ok.feature.FeatureSet import FeatureSet

from constellation_common import DIFFICULTY, NIGHTMARE, Move
from constellation_magnar import BOSS, BRIEG, MagnarNightmare, choose_move


ROOT = Path(__file__).resolve().parents[1]


class MagnarNightmareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = FeatureSet(
            False, None, 0.002, 0.002, template_folder=str(ROOT / "assets/templates")
        )

    def setUp(self):
        executor = SimpleNamespace(frame=None, feature_set=self.features, scene=None)
        self.task = MagnarNightmare(executor, None)
        self.task.config = self.task.default_config.copy()
        self.task.reset_scene = Mock()
        self.task.log_info = Mock()
        self.task.screenshot = Mock()
        self.task.click_in_game = Mock()
        self.task.wait_until = Mock(side_effect=lambda condition, **_: condition())

    def show(self, filename, *, fixture=False):
        folder = ROOT / ("tests/fixtures" if fixture else "ok_templates")
        frame = cv2.imread(str(folder / filename))
        self.assertIsNotNone(frame, filename)
        self.task._executor.frame = frame
        return frame

    def turn(self, filename, *, fixture=False):
        return self.task.read_scene(self.show(f"magnar-{filename}.png", fixture=fixture))

    def test_entry_only_accepts_the_nightmare_prepare_page_with_aries_and_the_ice_team(self):
        self.assertEqual(self.task.config[DIFFICULTY], NIGHTMARE)
        self.assertEqual(self.task.config_type[DIFFICULTY]["options"], [NIGHTMARE])
        self.assertFalse(self.task.validate(DIFFICULTY, "永劫")[0])

        self.show("magnar-ready.png")
        self.assertTrue(self.task.verify_start_state())
        for filename, fixture in (
            ("rachel-prepare-reference.png", False),
            ("magnar-lobby.png", True),
            ("magnar-clear.png", True),
        ):
            with self.subTest(filename=filename):
                self.show(filename, fixture=fixture)
                with self.assertRaisesRegex(RuntimeError, "请打开业火使者麦格纳·噩梦准备页"):
                    self.task.run()
        self.task.click_in_game.assert_not_called()

    def test_uses_real_skill_availability_and_fenne_heals_instead_of_fighting_minions(self):
        self.assertEqual(choose_move(self.turn("bellona")), Move(3, BOSS))
        self.assertEqual(choose_move(self.turn("bellona-cooldown", fixture=True)), Move(1, BOSS))
        self.assertEqual(choose_move(self.turn("brieg"), opening=True), Move(2, BRIEG))
        self.assertEqual(choose_move(self.turn("brieg-extra-turn", fixture=True)), Move(3, BOSS))
        self.assertEqual(choose_move(self.turn("charlotte-not-ready", fixture=True)), Move(1, BOSS))
        self.assertEqual(choose_move(self.turn("charlotte")), Move(3, BOSS))
        self.assertEqual(choose_move(self.turn("fenne")), Move(3, BOSS))
        low_health = self.turn("fenne-before-threshold", fixture=True)
        self.assertLess(low_health.boss_health, 0.45)
        self.assertGreater(low_health.health, 0)
        self.assertEqual(choose_move(low_health), Move(1, BOSS, True))
        self.assertEqual(choose_move(self.turn("fenne-s3-cooldown", fixture=True)), Move(1, BOSS))
        self.assertIsNone(self.turn("enemy-animation", fixture=True))

    def test_extra_turn_recovers_from_brieg_casting_without_a_target_prompt(self):
        turn = self.turn("brieg")
        self.task.click_in_game.side_effect = lambda _: self.turn("brieg-extra-turn", fixture=True)
        self.task.play_move(turn, choose_move(turn, opening=True))
        self.assertEqual(self.clicked_points(), [(1464, 865)])

    def clicked_points(self):
        return [(args[0].x + 2, args[0].y + 2) for args, _ in self.task.click_in_game.call_args_list]

    def test_replay_starts_once_targets_magnar_and_leaves_clear_untouched(self):
        self.show("magnar-ready.png")

        def click(box):
            if box.y + 2 == 863:
                self.turn("fenne-s3-cooldown", fixture=True)
            elif (box.x + 2, box.y + 2) == BOSS:
                self.turn("clear", fixture=True)

        self.task.click_in_game.side_effect = click
        self.task.run()
        self.assertEqual(self.clicked_points(), [(1420, 863), BOSS])
        self.task.screenshot.assert_called_once_with("麦格纳噩梦_CLEAR")

    def test_failed_unconfirmed_and_timed_out_runs_do_not_click_again(self):
        for filename, fixture, result, message in (
            ("rachel-failed.png", False, "FAILED", "挑战失败"),
            ("rachel-unequipped.png", False, "停止", "未配戴装备"),
            ("magnar-intro.png", True, "停止", "不重开"),
        ):
            with self.subTest(filename=filename):
                self.show("magnar-ready.png")
                self.task.click_in_game.reset_mock()
                self.task.screenshot.reset_mock()
                self.task.click_in_game.side_effect = lambda _: self.show(filename, fixture=fixture)
                with self.assertRaisesRegex(RuntimeError, message):
                    self.task.run()
                self.assertEqual(self.clicked_points(), [(1420, 863)])
                self.task.screenshot.assert_called_once_with(f"麦格纳噩梦_{result}")
