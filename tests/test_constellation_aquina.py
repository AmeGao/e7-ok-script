import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
from ok.feature.FeatureSet import FeatureSet

from config import config
from constellation_aquina import ALLY, ARKY, BOSS, BURN, SKILLS, AquinaNightmare, AquinaTurn, choose_move
from constellation_common import DIFFICULTY, NIGHTMARE, Move


ROOT = Path(__file__).resolve().parents[1]


class AquinaNightmareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = FeatureSet(
            False, None, 0.002, 0.002, template_folder=str(ROOT / "assets" / "templates")
        )

    def setUp(self):
        self.task = AquinaNightmare(SimpleNamespace(feature_set=self.features, frame=None, scene=None), None)
        self.task.config = self.task.default_config.copy()
        self.task.reset_scene = Mock()
        self.task.log_info = Mock()
        self.task.screenshot = Mock()
        self.task.click_in_game = Mock()
        self.task.sleep = Mock()
        self.task.wait_until = Mock(side_effect=lambda condition, **_: condition())
        permission = patch("constellation_aquina.is_admin", return_value=True)
        self.admin = permission.start()
        self.addCleanup(permission.stop)

    def show(self, name):
        filename = f"aquina-{name}.png"
        path = ROOT / "ok_templates" / filename
        if not path.is_file():
            path = ROOT / "tests" / "fixtures" / filename
        frame = cv2.imread(str(path))
        self.assertIsNotNone(frame, name)
        self.task._executor.frame = frame
        return frame

    def turn(self, name):
        return self.task.read_scene(self.show(name))

    def clicked(self):
        return [call.args[0].center() for call in self.task.click_in_game.call_args_list]

    def test_registered_task_only_offers_nightmare_and_checks_both_prepare_layouts(self):
        self.assertIn(["constellation_aquina", "AquinaNightmare"], config["onetime_tasks"])
        self.assertEqual(self.task.group_name, "星座考验")
        self.assertEqual(self.task.config[DIFFICULTY], NIGHTMARE)
        self.assertEqual(self.task.config_type[DIFFICULTY]["options"], [NIGHTMARE])
        self.assertFalse(self.task.validate(DIFFICULTY, "永劫")[0])
        for name in ("prepare", "prepare-alt"):
            self.show(name)
            self.assertTrue(self.task.verify_start_state())

    def test_entry_rejects_wrong_blessing_teams_and_guardian_before_clicking(self):
        self.show("virgo-one")
        with self.assertRaisesRegex(RuntimeError, "处女座"):
            self.task.run()

        # Keep the validated blessing and button while exercising the lineup gate.
        wrong_heroes = self.show("wrong-team")[190:725, 235:875].copy()
        self.show("prepare")[190:725, 235:875] = wrong_heroes
        with self.assertRaisesRegex(RuntimeError, "阵容不匹配"):
            self.task.run()

        self.show("prepare")[249:342, 998:1090] = 0
        with self.assertRaisesRegex(RuntimeError, "亚卡索斯"):
            self.task.run()

        self.show("failed")
        with self.assertRaisesRegex(RuntimeError, "准备页"):
            self.task.run()

        self.show("prepare")
        self.admin.return_value = False
        with self.assertRaisesRegex(RuntimeError, "管理员权限"):
            self.task.run()
        self.task.click_in_game.assert_not_called()

    def test_waits_for_sliding_toolbar_but_accepts_the_shifted_ready_skill(self):
        self.assertIsNone(self.turn("charles-sliding"))
        self.assertEqual(choose_move(self.turn("charles-shifted")), Move(3, BOSS))
        self.assertEqual(choose_move(self.turn("charles-s2")), Move(2, BOSS))
        self.assertEqual(choose_move(self.turn("burn-ready")), Move(3, BOSS, True))
        self.assertEqual(choose_move(self.turn("charles-last")), Move(3, BOSS))
        self.assertIsNone(self.turn("animation"))

    def test_supports_cast_ally_skills_without_targeting_the_clone(self):
        self.assertEqual(choose_move(self.turn("ray")), Move(3, ALLY["ray"]))
        self.assertEqual(choose_move(self.turn("ray-cooldown")), Move(2, ALLY["ray"]))
        self.assertEqual(choose_move(self.turn("roana")), Move(3, ALLY["roana"]))
        self.assertEqual(choose_move(self.turn("senya")), Move(1, BOSS))
        self.assertEqual(choose_move(self.turn("senya-cleanse")), Move(3, ALLY["senya"]))
        self.assertEqual(choose_move(AquinaTurn("ray", frozenset({3}), False, True, False)), Move(0, ARKY))

    def test_replay_burns_charles_s3_and_stops_at_clear(self):
        self.show("prepare")

        def click(box):
            point = box.center()
            if point == (1420, 863):
                self.show("burn-ready")
            elif point == BURN:
                self.show("burn-selected")
            elif point == BOSS:
                self.show("clear")

        self.task.click_in_game.side_effect = click
        self.task.run()
        self.assertEqual(self.clicked(), [(1420, 863), BURN, SKILLS[3], BOSS])
        self.task.screenshot.assert_called_once_with("艾勒奎纳噩梦_CLEAR")

    def test_unconfirmed_burn_does_not_send_skill_or_target(self):
        self.show("prepare")
        self.task.click_in_game.side_effect = lambda _: self.show("burn-ready")
        with self.assertRaisesRegex(RuntimeError, "未确认燃烧灵魂"):
            self.task.run()
        self.assertEqual(self.clicked(), [(1420, 863), BURN])

    def test_failure_and_timeout_never_leave_the_result_or_restart(self):
        for name, suffix, message in (
            ("failed", "FAILED", "挑战失败"),
            ("animation", "停止", "不重开"),
        ):
            with self.subTest(name=name):
                self.show("prepare")
                self.task.click_in_game.reset_mock()
                self.task.screenshot.reset_mock()
                self.task.click_in_game.side_effect = lambda _: self.show(name)
                with self.assertRaisesRegex(RuntimeError, message):
                    self.task.run()
                self.assertEqual(self.clicked(), [(1420, 863)])
                self.task.screenshot.assert_called_once_with(f"艾勒奎纳噩梦_{suffix}")
