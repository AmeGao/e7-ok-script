"""One Nightmare run of the Ice Constellation Trial with the cleared team."""

from dataclasses import dataclass

import cv2
import numpy as np
from ok import Box
from ok.device.interaction_methods.pynput import PynputInteraction
from ok.util.process import is_admin

from constellation_common import ConstellationTask, Move


TEAM = {
    "charles": "查尔斯",
    "ray": "雷伊",
    "roana": "罗安纳",
    "senya": "小小赛娜",
}
BOSS = (1450, 421)  # The original stays on the right after the clone spawns.
ALLY = {"ray": (185, 474), "roana": (352, 384), "senya": (383, 637)}
SKILLS = {2: (1462, 865), 3: (1591, 865)}
BURN = (908, 853)
ARKY = (1180, 865)
SPECIALS = {"charles": (2, 3), "ray": (2, 3), "roana": (3,), "senya": (3,)}


@dataclass(frozen=True)
class AquinaTurn:
    hero: str
    skills: frozenset[int]
    can_burn: bool
    can_summon: bool
    needs_senya: bool


def choose_move(turn, opening=False):
    if turn.can_summon:
        return Move(0, ARKY)
    if turn.hero == "charles":
        if 3 in turn.skills:
            return Move(3, BOSS, turn.can_burn)
        if 2 in turn.skills:
            return Move(2, BOSS)
    elif turn.hero == "ray":
        if 3 in turn.skills:
            return Move(3, ALLY["ray"])
        if 2 in turn.skills:
            return Move(2, ALLY["ray"])
    elif turn.hero == "roana" and 3 in turn.skills:
        return Move(3, ALLY["roana"])
    elif turn.hero == "senya" and turn.needs_senya and 3 in turn.skills:
        return Move(3, ALLY["senya"])
    # Senya's basic attack calls Charles in for a dual attack.
    return Move(1, BOSS)


class AquinaNightmare(ConstellationTask):
    boss_name = "冰海使者艾勒奎纳"
    result_prefix = "艾勒奎纳"
    feature_prefix = "aquina"
    blessing_feature = "virgo_two"
    blessing_text = "处女座 Ⅱ级"
    hero_names = TEAM
    choose_move = staticmethod(choose_move)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instructions = "\n".join((
            "以管理员权限启动 ok-script。在游戏里打开「冰海使者艾勒奎纳（噩梦）」准备页，关闭编队面板和游戏内自动战斗。",
            "选「水」预设：查尔斯前排、罗安纳上位、雷伊左位、小小赛娜下位；四人都是木属性。",
            "沿用通关装备、处女座 Ⅱ级和守护者亚卡索斯。查尔斯用三技能维持反击、可燃魂时延长反击；其他回合用已就绪的二技能输出。",
            "雷伊提供免疫和护盾，罗安纳与小小赛娜负责续航。分身出现后仍打右侧本体。",
            "只打一场，胜负都停在结算；超时不退出、不重开。运行时请勿操作游戏窗口。",
        ))

    def feature(self, frame, name, **kwargs):
        if name in ("nightmare_heading", "virgo_two", "start", "arky_selected"):
            kwargs.setdefault("horizontal_variance", 0.010)
            kwargs.setdefault("vertical_variance", 0.010)
        return super().feature(frame, name, **kwargs)

    def require_entry(self):
        button = super().require_entry()
        frame = self.reference_frame(self.frame)
        if frame is None or not self.feature(frame, "arky_selected", threshold=0.85):
            raise RuntimeError("未识别到守护者亚卡索斯，未入场。")
        return button

    def run(self):
        if not is_admin():
            raise RuntimeError("水关需要前台鼠标输入，请以管理员权限重新打开 ok-script，未入场。")
        super().run()

    def click_in_game(self, box):
        self.executor.check_enabled()
        window = self.executor.device_manager.hwnd_window
        if not window.is_foreground():
            window.bring_to_front()
            self.sleep(0.22)
        if not window.is_foreground():
            raise RuntimeError("游戏窗口不在前台，未发送点击。")
        mouse = PynputInteraction(self.executor.interaction.capture, window)
        mouse.click(*box.center(), move_back=True, down_time=0.085)
        self.reset_scene()

    def result(self, frame):
        if self.feature(frame, "clear", threshold=0.81) or self.find_one(
            "ethel_clear", frame=frame, threshold=0.79
        ):
            return "CLEAR"
        if self.feature(frame, "failed", threshold=0.81) or self.find_one(
            "ethel_failed", frame=frame, threshold=0.77
        ):
            return "FAILED"
        if self.find_one("rachel_unequipped", frame=frame, threshold=0.89):
            return "unequipped"
        return None

    def battle_hero(self, frame):
        if not self.feature(frame, "battle_heading", threshold=0.86):
            return None
        return next((name for name in TEAM if self.feature(frame, f"cast_{name}", threshold=0.87)), None)

    def cooldown(self, frame, skill):
        x, _ = SKILLS[skill]
        return bool(self.find_one(
            "ethel_cooldown", frame=frame, box=Box(x - 21, 847, 55, 33),
            threshold=0.64, use_gray_scale=True,
        ))

    def is_ready(self, frame, hero, skill):
        return not self.cooldown(frame, skill) and bool(self.feature(
            frame, f"{hero}_s{skill}", threshold=0.76,
            horizontal_variance=0.003, vertical_variance=0.002,
        ))

    def read_scene(self, screenshot):
        frame = self.reference_frame(screenshot)
        if frame is None:
            return None
        if result := self.result(frame):
            return result
        if not self.skill_highlight(frame, 1) or self.find_one("battle_auto_on", frame=frame, threshold=0.88):
            return None
        hero = self.battle_hero(frame)
        if hero is None or not self.feature(frame, f"{hero}_s1", threshold=0.71):
            return None

        skills = frozenset(skill for skill in SPECIALS[hero] if self.is_ready(frame, hero, skill))
        # S1 is visible first. Require the S3 button or its cooldown label to
        # have reached its slot so that a sliding toolbar never forces S1.
        if 3 not in skills and not self.cooldown(frame, 3) and not self.feature(
            frame, f"{hero}_s3_rim", threshold=0.58,
            horizontal_variance=0.003, vertical_variance=0.002,
        ):
            return None

        return AquinaTurn(
            hero=hero,
            skills=skills,
            can_burn=hero == "charles" and 3 in skills and bool(self.feature(
                frame, "burn_ready", threshold=0.72
            )),
            can_summon=self.can_summon(frame),
            needs_senya=hero == "senya" and self.needs_senya(frame),
        )

    @staticmethod
    def needs_senya(frame):
        b, g, r = cv2.split(frame[452:500, 338:447])
        if np.count_nonzero((r > 156) & (g < 89) & (b < 95)) > 45:
            return True
        for y in (330, 369, 367, 338, 395):
            b, g, r = np.moveaxis(frame[y:y+9, 539:617].astype(np.int16), -1, 0)
            green = (g > 100) & (g > 1.15*r) & (g > 1.3*b)
            columns = np.count_nonzero(np.count_nonzero(green, axis=0) >= 3)
            if columns >= 12:
                if columns / 78 < 0.65:
                    return True
                break
        b, g, r = np.moveaxis(frame[888:898, 518:624].astype(np.int16), -1, 0)
        green = (g > 100) & (g > 1.15*r) & (g > 1.3*b)
        hp = np.count_nonzero(np.count_nonzero(green, axis=0) >= 3) / 106
        return 0 < hp < 0.61

    def arky_ready(self, frame):
        return bool(self.find_one("ethel_arky_ready", frame=frame, threshold=0.83))

    def can_summon(self, frame):
        if not self.arky_ready(frame):
            return False
        tens = 0
        for x in (683, 740, 795, 851, 907):
            b, g, r = cv2.split(frame[839:878, x-15:x+16])
            tens += int(np.count_nonzero((b > 177) & (g > 108) & (r < 154)) > 200)
        # Keep one Soulburn in reserve, unless the next wave will remove souls
        # anyway or Arky can help finish the boss.
        greens = cv2.inRange(frame[50:67, 394:1081], (0, 92, 50), (120, 255, 229))
        hp = round(np.count_nonzero(np.count_nonzero(greens, axis=0) >= 7) / 6.87)
        return tens >= 4 or (tens >= 3 and (70 < hp <= 74 or 40 < hp <= 44 or hp < 14))

    def play_move(self, turn, move):
        if move.skill == 0:
            self.click_at(ARKY)
            self.sleep(0.8)

            def consumed():
                frame = self.reference_frame(self.frame)
                return frame is not None and (
                    self.result(frame) or (self.feature(frame, "battle_heading", threshold=0.86)
                                           and not self.arky_ready(frame))
                )

            if not self.wait_until(consumed, time_out=9, settle_time=0.4):
                raise RuntimeError("未确认亚卡索斯已施放，已停止。")
            return

        if move.burn:
            self.click_at(BURN)

            def burn_selected():
                frame = self.reference_frame(self.frame)
                return frame is not None and self.battle_hero(frame) == turn.hero and self.feature(
                    frame, "burn_cancel", threshold=0.70
                )

            if not self.wait_until(burn_selected, time_out=2, settle_time=0):
                raise RuntimeError("未确认燃烧灵魂已选中，已停止。")

        if move.skill != 1:
            self.click_at(SKILLS[move.skill])

            def target_prompt():
                frame = self.reference_frame(self.frame)
                return frame is not None and self.battle_hero(frame) == turn.hero and self.skill_highlight(
                    frame, move.skill, allow_blue=True
                )

            if not self.wait_until(target_prompt, time_out=2, settle_time=0):
                raise RuntimeError(f"未确认{TEAM[turn.hero]}的技能 {move.skill} 已选中，已停止。")

        self.click_at(move.target)

        def accepted():
            frame = self.reference_frame(self.frame)
            return frame is not None and (
                self.result(frame)
                or self.battle_hero(frame) != turn.hero
                or not self.skill_highlight(frame, move.skill, allow_blue=(move.skill != 1))
            )

        if not self.wait_until(accepted, time_out=4, settle_time=0):
            raise RuntimeError(f"未确认{TEAM[turn.hero]}本回合已出手，已停止。")
        self.sleep(0.45)
