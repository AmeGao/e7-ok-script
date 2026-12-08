"""Shared controls for single-run Constellation Trial tasks."""

from dataclasses import dataclass
from time import monotonic

import cv2
import numpy as np
from ok import Box

from e7_task import E7Task


WIDTH, HEIGHT = 1668, 938
DIFFICULTY = "难度"
NIGHTMARE = "噩梦"
DIFFICULTY_HEADINGS = {NIGHTMARE: "nightmare_heading"}
SKILL_X = {1: 1334, 2: 1464, 3: 1587}


@dataclass(frozen=True)
class Move:
    skill: int
    target: tuple[int, int]
    burn: bool = False


def health_ratio(pixels):
    b, g, r = np.moveaxis(pixels.astype(np.int16), -1, 0)
    green = (g > 100) & (g > 1.20 * r) & (g > 1.30 * b)
    columns = np.flatnonzero(np.count_nonzero(green, axis=0) >= 2)
    return float(columns[-1] + 1) / green.shape[1] if len(columns) else 0.0


class ConstellationTask(E7Task):
    """One manual-control encounter, from a verified preparation page to settlement."""

    BATTLE_TIMEOUT = 720
    IDLE_TIMEOUT = 45
    OPENING_TURNS = 3

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.boss_name
        self.group_name = "星座考验"
        self.description = "按所选难度打 1 场，胜负都停在结算。"
        self.default_config[DIFFICULTY] = NIGHTMARE
        self.config_type[DIFFICULTY] = {"type": "drop_down", "options": list(DIFFICULTY_HEADINGS)}
        self.config_description[DIFFICULTY] = "目前仅支持噩梦。请在游戏里打开同难度的准备页。"

    def validate_config(self, key, value):
        if key == DIFFICULTY and (not isinstance(value, str) or value not in DIFFICULTY_HEADINGS):
            return "目前仅支持噩梦难度。"
        return super().validate_config(key, value)

    def reset_to_start(self):
        # Do not dismiss a previous result or choose a difficulty for the user.
        self.reset_scene()

    def verify_start_state(self):
        self.require_entry()
        return True

    def feature(self, frame, name, **kwargs):
        return self.find_one(f"{self.feature_prefix}_{name}", frame=frame, **kwargs)

    @staticmethod
    def reference_frame(frame):
        if frame is None:
            return None
        h, w = frame.shape[:2]
        if abs(w / h - WIDTH / HEIGHT) > 0.025:
            return None
        if (h, w) != (HEIGHT, WIDTH):
            frame = cv2.resize(frame, (WIDTH, HEIGHT), interpolation=cv2.INTER_LINEAR)
        return frame[:, :, :3]

    def read_prepare(self, frame, difficulty):
        frame = self.reference_frame(frame)
        if frame is None or not self.feature(frame, DIFFICULTY_HEADINGS[difficulty], threshold=0.87):
            return None
        button = self.feature(frame, "start", threshold=0.88)
        if not button or not self.is_green_button(frame, Box(1230, 837, 340, 57)):
            return None
        if not self.feature(frame, self.blessing_feature, threshold=0.85):
            return "blessing", None
        if not self.has_lineup(frame):
            return "lineup", None
        return "ready", self.screen_target(1420, 863)

    def has_lineup(self, frame):
        return all(self.feature(
            frame, f"slot_{hero}", threshold=0.72, horizontal_variance=0.008, vertical_variance=0.024
        ) for hero in self.hero_names)

    def require_entry(self):
        difficulty = self.config[DIFFICULTY]
        state = self.wait_until(
            lambda: self.read_prepare(self.frame, difficulty), time_out=5, settle_time=0
        )
        if not state:
            raise RuntimeError(f"请打开{self.name}·{difficulty}准备页，关闭编队及搜索面板。")
        status, button = state
        if status == "lineup":
            raise RuntimeError("站位或阵容不匹配，未入场。请按任务「使用说明」配好四人。")
        if status == "blessing":
            raise RuntimeError(f"未识别到通关配置的{self.blessing_text}，未入场。")
        return button

    def screen_target(self, x, y):
        h, w = self.frame.shape[:2]
        return Box(round(x * w / WIDTH) - 2, round(y * h / HEIGHT) - 2, 4, 4)

    def click_at(self, point):
        self.click_in_game(self.screen_target(*point))

    @staticmethod
    def skill_highlight(frame, skill, *, allow_blue=False):
        x = SKILL_X[skill]
        b, g, r = np.moveaxis(frame[791:814, x - 67:x + 68].astype(np.int16), -1, 0)
        gold = (r > 170) & (g > 135) & (b < 145) & (r > 1.2 * b) & (g > 1.2 * b)
        blue = (b > 208) & (g > 163) & (b > 1.20 * r)
        return np.count_nonzero(gold) > (215 if skill == 1 else 350) or (
            allow_blue and np.count_nonzero(blue) > 250
        )

    def read_scene(self, screenshot):
        frame = self.reference_frame(screenshot)
        if frame is None:
            return None
        # The settlement and missing-gear modal share the same artwork across trials.
        if self.find_one("rachel_clear", frame=frame, threshold=0.82):
            return "CLEAR"
        if self.find_one("rachel_failed", frame=frame, threshold=0.84):
            return "FAILED"
        if self.find_one("rachel_unequipped", frame=frame, threshold=0.89):
            return "unequipped"
        if not self.feature(frame, "battle_heading", threshold=0.89) or not self.skill_highlight(frame, 1):
            return None
        hero = next((key for key in self.hero_names if self.feature(frame, f"cast_{key}", threshold=0.85)), None)
        if hero is None:
            return None
        skills = frozenset(
            skill for skill in self.specials[hero]
            if self.feature(frame, f"{hero}_s{skill}", threshold=0.85)
            # Ready skills have a bright, saturated icon and no cooldown text.
            and self.skill_is_lit(frame, skill)
        )
        b, g, r = np.moveaxis(frame[809:847, 812:1017].astype(np.int16), -1, 0)
        lit_burn_text = np.count_nonzero((g > 145) & (b > 1.10 * g) & (g > 1.60 * r)) > 275
        can_burn = bool(lit_burn_text and self.find_one("rachel_burn", frame=frame, threshold=0.80))
        return self.read_turn(frame, hero, skills, can_burn)

    @staticmethod
    def skill_is_lit(frame, skill):
        x = SKILL_X[skill]
        center = frame[845:883, x - 34:x + 36]
        return np.count_nonzero(center.max(axis=2) >= 194) > 375

    def selection_state(self, hero, skill):
        frame = self.reference_frame(self.frame)
        if frame is None:
            return None
        if not self.feature(frame, f"cast_{hero}", threshold=0.85):
            # A skill without a target prompt may launch its animation at once.
            return "cast"
        if self.feature(frame, "battle_heading", threshold=0.89) and self.skill_highlight(
            frame, skill, allow_blue=True
        ):
            return "target"
        return None

    def play_move(self, turn, move):
        if move.burn:
            self.click_at((911, 854))

            def burn_selected():
                frame = self.reference_frame(self.frame)
                return frame is not None and self.find_one("rachel_cancel_burn", frame=frame, threshold=0.83)

            if not self.wait_until(burn_selected, time_out=2, settle_time=0):
                raise RuntimeError("未确认燃烧灵魂已选中，已停止。")
        if move.skill != 1:
            self.click_at((SKILL_X[move.skill], 865))
            selection = self.wait_until(
                lambda: self.selection_state(turn.hero, move.skill), time_out=2, settle_time=0
            )
            if selection == "cast":
                return
            if selection != "target":
                raise RuntimeError(f"未确认{self.hero_names[turn.hero]}的技能 {move.skill} 已选中，已停止。")

        self.click_at(move.target)

        def accepted():
            frame = self.reference_frame(self.frame)
            return frame is not None and (
                not self.skill_highlight(frame, move.skill, allow_blue=(move.skill != 1))
                or not self.feature(frame, f"cast_{turn.hero}", threshold=0.85)
            )

        if not self.wait_until(accepted, time_out=4, settle_time=0):
            raise RuntimeError(f"未确认{self.hero_names[turn.hero]}本回合已出手，已停止。")

    def run(self):
        difficulty = self.config[DIFFICULTY]
        challenge = f"{self.name}·{difficulty}"
        self.reset_to_start()
        try:
            button = self.require_entry()
            self.log_info(f"{challenge}：开始 1 场。")
            self.click_in_game(button)
            deadline = monotonic() + self.BATTLE_TIMEOUT
            turns = 0
            scene = None
            while (remaining := deadline - monotonic()) > 0:
                scene = self.wait_until(lambda: self.read_scene(self.frame),
                                        time_out=min(remaining, self.IDLE_TIMEOUT), settle_time=0)
                if scene == "unequipped":
                    raise RuntimeError("游戏提示有英雄未配戴装备，未确认入场。")
                if scene in ("CLEAR", "FAILED"):
                    self.screenshot(f"{self.result_prefix}{difficulty}_{scene}")
                    self.log_info(f"{challenge}：{scene}，已停在结算。")
                    break
                if scene is None:
                    break
                move = self.choose_move(scene, opening=turns < self.OPENING_TURNS)
                action = f"技能 {move.skill}" if move.skill else "召唤守护者"
                self.log_info(f"{self.hero_names[scene.hero]}：{action}{'（燃烧灵魂）' if move.burn else ''}")
                self.play_move(scene, move)
                turns += 1
        except RuntimeError:
            if self.frame is not None:
                self.screenshot(f"{self.result_prefix}{difficulty}_停止")
            raise
        if scene == "CLEAR":
            return
        if scene == "FAILED":
            raise RuntimeError("本场挑战失败，已停在结算，不重开。")
        if self.frame is not None:
            self.screenshot(f"{self.result_prefix}{difficulty}_停止")
        raise RuntimeError("超时或未识别到可操作的回合；已停止，不退出战斗、不重开。")
