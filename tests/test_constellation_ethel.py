import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
from ok.feature.FeatureSet import FeatureSet

from config import config
from constellation_common import DIFFICULTY, NIGHTMARE, Move
from constellation_ethel import ADD_TARGETS, ARKY, BOSS, SKILL_THREE, EthelNightmare, choose_move


ROOT = Path(__file__).resolve().parents[1]


class EthelNightmareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = FeatureSet(
            False, None, 0.002, 0.002, template_folder=str(ROOT / "assets" / "templates")
        )

    def setUp(self):
        self.task = EthelNightmare(SimpleNamespace(feature_set=self.features, frame=None, scene=None), None)
        self.task.config = self.task.default_config.copy()
        self.task.reset_scene = Mock()
        self.task.log_info = Mock()
        self.task.screenshot = Mock()
        self.task.click_in_game = Mock()
        self.task.click_at = lambda point: self.task.click_in_game(self.task.screen_target(*point))
        self.task.sleep = Mock()
        self.task.wait_until = Mock(side_effect=lambda condition, **_: condition())
        admin = patch("constellation_ethel.is_admin", return_value=True)
        self.admin = admin.start()
        self.addCleanup(admin.stop)

    def show(self, name):
        filename = f"ethel-{name}.png"
        source = ROOT / "ok_templates" / filename
        if not source.is_file():
            source = ROOT / "tests" / "fixtures" / filename
        frame = cv2.imread(str(source))
        self.assertIsNotNone(frame, name)
        self.task._executor.frame = frame
        return frame

    def turn(self, name):
        return self.task.read_scene(self.show(name))

    def clicked_points(self):
        return [args[0].center() for args, _ in self.task.click_in_game.call_args_list]

    def test_app_registers_the_light_task_and_supports_only_nightmare(self):
        self.assertIn(["constellation_ethel", "EthelNightmare"], config["onetime_tasks"])
        self.assertEqual(self.task.group_name, "星座考验")
        self.assertEqual(self.task.config[DIFFICULTY], NIGHTMARE)
        self.assertEqual(self.task.config_type[DIFFICULTY]["options"], [NIGHTMARE])
        self.assertFalse(self.task.validate(DIFFICULTY, "永劫")[0])

    def test_prepare_verifies_blessing_lineup_and_guardian(self):
        for name in ("ready", "ready-alternate"):
            self.show(name)
            self.assertTrue(self.task.verify_start_state())
        self.show("sagittarius-two")
        with self.assertRaisesRegex(RuntimeError, "射手座"):
            self.task.run()

        # Isolate the lineup gate while keeping the validated rank and guardian.
        wrong_team = self.show("wrong-team")[195:695, 100:745].copy()
        self.show("ready")[195:695, 100:745] = wrong_team
        with self.assertRaisesRegex(RuntimeError, "阵容不匹配"):
            self.task.run()

        self.show("ready")[249:332, 990:1090] = 0
        with self.assertRaisesRegex(RuntimeError, "守护者亚卡索斯"):
            self.task.run()

        self.show("clear")
        with self.assertRaisesRegex(RuntimeError, "准备页"):
            self.task.run()
        self.task.click_in_game.assert_not_called()

    def test_without_admin_it_will_not_start_a_battle(self):
        self.show("ready")
        self.admin.return_value = False
        with self.assertRaisesRegex(RuntimeError, "管理员权限"):
            self.task.run()
        self.task.click_in_game.assert_not_called()

    def test_reads_color_layers_provoke_and_skill_readiness_from_game_frames(self):
        opening = self.turn("pyllis-opening")
        self.assertEqual([(a.shade, a.layers, a.provoked) for a in opening.adds],
                         [("light", 2, False), ("dark", 2, False)])
        self.assertEqual(choose_move(opening), Move(3, ADD_TARGETS[1]))
        self.assertEqual(choose_move(self.turn("cartuja")), Move(3, BOSS))
        self.assertEqual(choose_move(self.turn("adin-ready")), Move(3, BOSS))
        self.assertEqual(choose_move(self.turn("wanda-mixed")), Move(3, BOSS))
        self.assertEqual(choose_move(self.turn("wanda-same")), Move(1, ADD_TARGETS[0]))
        self.assertEqual(choose_move(self.turn("wanda-cooldown")), Move(1, BOSS))
        self.assertEqual(choose_move(self.turn("pyllis-cooldown")), Move(1, BOSS))
        self.assertEqual(choose_move(self.turn("arky-ready")), Move(0, ARKY))
        self.assertIsNone(self.turn("animation"))
        self.assertFalse(self.task.arky_ready(self.task.frame))

    def test_replay_starts_once_casts_adin_s3_and_stops_at_clear(self):
        self.show("ready")

        def click(box):
            if box.center() == (1420, 863):
                self.show("adin-ready")
            elif box.center() == BOSS:
                self.show("clear")

        self.task.click_in_game.side_effect = click
        self.task.selection_state = Mock(return_value=True)
        self.task.run()
        self.task.selection_state.assert_called_once_with("adin", 3)
        self.assertEqual(self.clicked_points(), [(1420, 863), SKILL_THREE, BOSS])
        self.task.screenshot.assert_called_once_with("埃塞尔噩梦_CLEAR")

    def test_will_not_click_a_target_when_s3_selection_is_unconfirmed(self):
        self.show("ready")
        self.task.click_in_game.side_effect = lambda _: self.show("adin-ready")
        with self.assertRaisesRegex(RuntimeError, "三技能已选中"):
            self.task.run()
        self.assertEqual(self.clicked_points(), [(1420, 863), SKILL_THREE])

    def test_failure_and_timeout_do_not_restart_or_click_settlement(self):
        for name, suffix, message in (
            ("failed", "FAILED", "挑战失败"),
            ("animation", "停止", "不重开"),
        ):
            with self.subTest(name=name):
                self.show("ready")
                self.task.click_in_game.reset_mock()
                self.task.screenshot.reset_mock()
                self.task.click_in_game.side_effect = lambda _: self.show(name)
                with self.assertRaisesRegex(RuntimeError, message):
                    self.task.run()
                self.assertEqual(self.clicked_points(), [(1420, 863)])
                self.task.screenshot.assert_called_once_with(f"埃塞尔噩梦_{suffix}")
