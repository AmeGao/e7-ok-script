import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
from ok import Box
from ok.feature.FeatureSet import FeatureSet

from constellation_rachel import BOSS, DIFFICULTY, NIGHTMARE, Move, RachelNightmare, choose_move


ROOT = Path(__file__).resolve().parents[1]


class RachelNightmareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = FeatureSet(
            False, None, 0.002, 0.002, template_folder=str(ROOT / "assets/templates")
        )

    def setUp(self):
        executor = SimpleNamespace(frame=None, feature_set=self.features, scene=None)
        self.task = RachelNightmare(executor, None)
        self.task.config = self.task.default_config.copy()
        self.task.reset_scene = Mock()
        self.task.log_info = Mock()
        self.task.screenshot = Mock()
        self.task.click_in_game = Mock()
        self.task.wait_until = Mock(side_effect=lambda condition, **kwargs: condition())

    def show(self, label, *, fixture=False):
        folder = ROOT / ("tests/fixtures" if fixture else "ok_templates")
        frame = cv2.imread(str(folder / f"rachel-{label}.png"))
        self.assertIsNotNone(frame, label)
        self.task._executor.frame = frame
        return frame

    def test_difficulty_defaults_to_nightmare_and_rejects_other_values(self):
        self.assertEqual(self.task.config[DIFFICULTY], NIGHTMARE)
        self.assertEqual(self.task.config_type[DIFFICULTY]["options"], [NIGHTMARE])
        self.assertTrue(self.task.validate(DIFFICULTY, NIGHTMARE)[0])
        self.assertFalse(self.task.validate(DIFFICULTY, "永劫")[0])

    def test_start_requires_nightmare_and_the_exact_lineup(self):
        # The right panel was still closing in the screenshot of the correct
        # lineup. Validate the heroes and the unobstructed difficulty separately.
        self.assertTrue(self.task.has_lineup(self.show("lineup")))
        self.show("wrong-lineup", fixture=True)
        self.assertEqual(self.task.read_prepare(self.task.frame, self.task.config[DIFFICULTY]), ("lineup", None))
        with self.assertRaisesRegex(RuntimeError, "阵容不匹配"):
            self.task.run()
        self.show("clear")
        with self.assertRaisesRegex(RuntimeError, "请打开深渊使者雷切尔·噩梦准备页"):
            self.task.run()
        self.task.click_in_game.assert_not_called()

    def test_readiness_cooldown_and_dim_burn(self):
        self.assertIsNone(self.task.read_scene(self.show("intro", fixture=True)))
        sez = self.task.read_scene(self.show("sez-cooldown", fixture=True))
        self.assertEqual((sez.hero, sez.skills), ("sez", frozenset()))
        chloe = self.task.read_scene(self.show("chloe-cooldown", fixture=True))
        self.assertEqual((chloe.hero, chloe.skills), ("chloe", frozenset()))
        chloe = self.task.read_scene(self.show("chloe-dim-burn", fixture=True))
        self.assertTrue(chloe.judgment)
        self.assertFalse(chloe.can_burn)
        self.assertFalse(choose_move(chloe).burn)
        self.assertEqual(self.task.read_scene(self.show("unequipped")), "unequipped")

    def test_uses_winning_moves_on_real_battle_screens(self):
        initial = self.task.read_scene(self.show("sez-first-wave", fixture=True))
        self.assertEqual(len(initial.adds), 3)
        self.assertFalse(any(add.armored for add in initial.adds))
        self.assertEqual(choose_move(initial), Move(2, BOSS, True))

        sharun = self.task.read_scene(self.show("sharun-phase-two", fixture=True))
        self.assertTrue(sharun.adds[0].armored)
        self.assertFalse(sharun.adds[0].stunned)
        self.assertEqual(choose_move(sharun), Move(1, sharun.adds[0].target, True))

        armored = self.task.read_scene(self.show("armored-adds", fixture=True))
        self.assertTrue(armored.adds[0].armored and armored.adds[0].stunned)
        self.assertEqual(choose_move(armored), Move(3, armored.adds[0].target))
        self.assertEqual(choose_move(self.task.read_scene(self.show("no-adds", fixture=True))), Move(1, BOSS))

        final = self.task.read_scene(self.show("battle-sez"))
        self.assertLess(final.boss_health, 0.10)
        self.assertEqual(choose_move(final), Move(3, final.adds[0].target, True))
        self.assertEqual(
            self.task.read_scene(self.show("other-clear-animation", fixture=True)), "CLEAR"
        )

    def test_runs_burn_skill_target_and_stops_at_clear(self):
        start = Box(1418, 861, 4, 4)
        self.show("lineup")
        self.task.require_entry = Mock(return_value=start)

        def click(box):
            xy = (box.x + 2, box.y + 2)
            if xy == (1420, 863):
                self.show("sez-first-wave", fixture=True)
            elif xy == (911, 854):
                self.show("burn-selected")
            elif xy == BOSS:
                self.show("other-clear-animation", fixture=True)

        self.task.click_in_game.side_effect = click
        self.task.run()
        self.assertEqual(
            [(args[0].x + 2, args[0].y + 2) for args, _ in self.task.click_in_game.call_args_list],
            [(1420, 863), (911, 854), (1464, 865), BOSS],
        )
        self.task.screenshot.assert_called_once_with("雷切尔噩梦_CLEAR")

    def test_one_entry_leaves_each_result_or_timeout_untouched(self):
        for end, result, error in (
            ("clear", "CLEAR", None),
            ("failed", "FAILED", "挑战失败"),
            ("intro", "停止", "不重开"),
            ("unequipped", "停止", "未配戴装备"),
        ):
            with self.subTest(end=end):
                start = Box(1418, 861, 4, 4)
                self.show("lineup")
                self.task.require_entry = Mock(return_value=start)
                self.task.click_in_game.reset_mock()
                self.task.screenshot.reset_mock()
                self.task.click_in_game.side_effect = lambda _: self.show(end, fixture=end == "intro")
                if error:
                    with self.assertRaisesRegex(RuntimeError, error):
                        self.task.run()
                else:
                    self.task.run()
                self.task.click_in_game.assert_called_once_with(start)
                self.task.screenshot.assert_called_once_with(f"雷切尔噩梦_{result}")
