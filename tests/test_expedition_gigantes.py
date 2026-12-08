import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
from ok.feature.FeatureSet import FeatureSet

from expedition_gigantes import GigantesStageThree


ROOT = Path(__file__).resolve().parents[1]


class GigantesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = FeatureSet(
            False, None, 0.002, 0.002, template_folder=str(ROOT / "assets/templates")
        )

    def setUp(self):
        self.task = GigantesStageThree.__new__(GigantesStageThree)
        self.task._executor = SimpleNamespace(frame=None, feature_set=self.features)
        self.task.reset_scene = Mock()
        self.task.log_info = Mock()
        self.task.screenshot = Mock()
        self.task.click_in_game = Mock()
        self.task.wait_until = Mock(side_effect=lambda condition, **kwargs: condition())

    def show(self, filename, *, fixtures=False):
        folder = ROOT / ("tests/fixtures" if fixtures else "ok_templates")
        frame = cv2.imread(str(folder / filename))
        self.assertIsNotNone(frame, filename)
        self.task._executor.frame = frame
        return frame

    def test_recognizes_alternate_capture_of_each_needed_battle_state(self):
        self.show("gigantes-prepare-alt.png")
        self.assertIsNotNone(self.task.ready_to_fight())
        self.show("gigantes-battle-auto-alt.png", fixtures=True)
        self.assertEqual(self.task.battle_state(), ("auto_on", None))
        self.assertIsNone(self.task.read_entry())
        self.show("gigantes-result.png")
        self.assertEqual(self.task.battle_state(), ("result", None))
        self.assertIsNone(self.task.read_entry())

    def test_other_levels_and_previous_result_do_not_start_a_battle(self):
        for filename in ("fire-upper-ready.png", "gigantes-result.png"):
            with self.subTest(filename=filename):
                self.show(filename)
                with self.assertRaisesRegex(RuntimeError, "请先进入"):
                    self.task.run()
        self.task.click_in_game.assert_not_called()

    def test_selects_fire_preset_without_editing_roster(self):
        prep = self.show("gigantes-stage3-prepare.png")
        # The first lineup is wrong; all editor and return transitions use real captures.
        has_lineup = self.task.has_lineup
        self.task.has_lineup = lambda frame: frame is not prep and has_lineup(frame)
        clicks = {
            "gigantes_manage_team": iter((
                ("gigantes-team-editor.png", False),
                ("gigantes-prepare-alt.png", False),
            )),
            "gigantes_fire_tab": iter((("gigantes-editor-fire.png", True),)),
        }

        def click(box):
            path, fixtures = next(clicks[box.name])
            self.show(path, fixtures=fixtures)

        self.task.click_in_game.side_effect = click
        self.task.select_lineup(prep)
        self.assertEqual(
            [args[0].name for args, _ in self.task.click_in_game.call_args_list],
            ["gigantes_manage_team", "gigantes_fire_tab", "gigantes_manage_team"],
        )
        self.assertIsNotNone(self.task.ready_to_fight())

    def test_unrecognized_preset_stops_before_fighting(self):
        prep = self.show("gigantes-stage3-prepare.png")
        has_lineup = self.task.has_lineup
        self.task.has_lineup = lambda frame: frame is not prep and has_lineup(frame)
        self.task.click_in_game.side_effect = lambda _: self.show("gigantes-team-editor.png")
        with self.assertRaisesRegex(RuntimeError, "请还原该预设"):
            self.task.run()
        self.assertEqual(
            [args[0].name for args, _ in self.task.click_in_game.call_args_list],
            ["gigantes_manage_team", "gigantes_fire_tab"],
        )

    def test_camp_to_one_battle_and_stops_on_result(self):
        self.show("gigantes-stage3-camp.png")
        self.task.click_in_game.side_effect = lambda box: self.show({
            "gigantes_open_prepare": "gigantes-stage3-prepare.png",
            "gigantes_start": "gigantes-battle-auto.png",
        }[box.name])

        def wait(condition, *, time_out, settle_time):
            result = condition()
            if not result and time_out > 35:
                self.show("gigantes-result.png")
                return condition()
            return result

        self.task.wait_until.side_effect = wait
        self.task.run()
        self.assertEqual(
            [args[0].name for args, _ in self.task.click_in_game.call_args_list],
            ["gigantes_open_prepare", "gigantes_start"],
        )
        self.task.screenshot.assert_called_once_with("破灭的巨灵阶段3_结算")

    def test_timeout_does_not_exit_or_reenter_battle(self):
        self.show("gigantes-stage3-prepare.png")
        self.task.click_in_game.side_effect = lambda _: self.show("gigantes-battle-auto.png")
        with self.assertRaisesRegex(RuntimeError, "超时.*不重开"):
            self.task.run()
        self.assertEqual(
            [args[0].name for args, _ in self.task.click_in_game.call_args_list],
            ["gigantes_start"],
        )
