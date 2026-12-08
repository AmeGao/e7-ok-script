"""Light Constellation Trial: one Nightmare run with the cleared lineup."""

from dataclasses import dataclass

import numpy as np
from ok import Box
from ok.device.interaction_methods.pynput import PynputInteraction
from ok.util.process import is_admin

from constellation_common import ConstellationTask, Move


TEAM = {
    "pyllis": "黑骑士费莉丝",
    "cartuja": "杀手卡尔图哈",
    "adin": "转学生艾庭",
    "wanda": "疑难杂症专家汪达",
}
BOSS = (1504, 442)
ADD_TARGETS = ((1207, 508), (1095, 590))
SKILL_THREE = (1595, 869)
ARKY = (1175, 874)


@dataclass(frozen=True)
class Add:
    shade: str
    layers: int
    provoked: bool
    readiness_y: int


@dataclass(frozen=True)
class EthelTurn:
    hero: str
    special_ready: bool
    adds: tuple[Add, Add]
    boss_gauge_high: bool
    arky_ready: bool


def choose_move(turn, opening=False):
    top, bottom = turn.adds
    support = turn.hero in ("pyllis", "cartuja")
    if top.shade == bottom.shade:
        # One hit flips the color only after the last layer is removed.
        index = min(range(2), key=lambda i: (
            turn.adds[i].layers,
            turn.adds[i].provoked if support else False,
            -turn.adds[i].readiness_y,
        ))
        return Move(3 if turn.hero == "pyllis" and turn.special_ready else 1, ADD_TARGETS[index])

    if turn.arky_ready:
        return Move(0, ARKY)

    if support:
        candidates = [
            i for i, add in enumerate(turn.adds)
            if not add.provoked and (add.layers == 2 or turn.boss_gauge_high or add.readiness_y >= 620)
        ]
        if candidates:
            preferred = 1 if turn.hero == "pyllis" else 0
            index = max(candidates, key=lambda i: (turn.adds[i].readiness_y, i == preferred))
            return Move(3 if turn.hero == "pyllis" and turn.special_ready else 1, ADD_TARGETS[index])

    return Move(3 if turn.special_ready and turn.hero != "pyllis" else 1, BOSS)


class EthelNightmare(ConstellationTask):
    boss_name = "光辉使者埃塞尔"
    result_prefix = "埃塞尔"
    feature_prefix = "ethel"
    blessing_feature = "sagittarius_four"
    blessing_text = "射手座 Ⅳ级"
    hero_names = TEAM
    choose_move = staticmethod(choose_move)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instructions = "\n".join((
            "用管理员权限打开 ok-script。在游戏里打开光属性「光辉使者埃塞尔（噩梦）」准备页，关闭编队面板和游戏内自动战斗。",
            "站位：黑骑士费莉丝前排、杀手卡尔图哈上位、转学生艾庭左位、疑难杂症专家汪达下位。",
            "沿用通关装备、射手座 Ⅳ级和守护者亚卡索斯。任务优先维持两只召唤物一黑一白；可输出时，艾庭和汪达优先用三技能打首领。",
            "只入场一次，胜负都停在结算；超时不退出、不重开。任务运行时请勿操作游戏窗口。",
        ))

    def feature(self, frame, name, **kwargs):
        if name in ("nightmare_heading", "sagittarius_four", "start", "arky_selected"):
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
            raise RuntimeError("光关需要前台鼠标输入，请以管理员权限重新打开 ok-script，未入场。")
        super().run()

    def battle_hero(self, frame):
        if not self.feature(frame, "battle_heading", threshold=0.84):
            return None
        return next((hero for hero in TEAM if self.feature(frame, f"cast_{hero}", threshold=0.84)), None)

    def read_add(self, frame, dx, dy):
        level_box = Box(1201 + dx, 372 + dy, 37, 36)
        if dark := self.feature(frame, "level_dark", box=level_box, threshold=0.87):
            level, shade = dark, "dark"
        elif light := self.feature(frame, "level_light", box=level_box, threshold=0.87):
            level, shade = light, "light"
        else:
            return None

        # Both badges and buff strips move with their add. The dark add has
        # one extra icon to the left of the layer count.
        x = level.x + (37 if shade == "dark" else 1)
        y = level.y - 37
        layer_box = Box(x - 6, y - 5, 38, 37)
        one = self.feature(frame, "layer_one", box=layer_box, threshold=0.88)
        two = self.feature(frame, "layer_two", box=layer_box, threshold=0.88)
        if one is None and two is None:
            return None
        if two is None or (one is not None and one.confidence > two.confidence):
            count, badge = 1, one
        else:
            count, badge = 2, two
        provoked = bool(self.feature(
            frame, "provoke", threshold=0.82, box=Box(badge.x + 32, badge.y - 5, 39, 35)
        ))
        upcoming = self.feature(frame, f"cr_{shade}", threshold=0.72, box=Box(13, 180, 53, 615))
        return Add(shade, count, provoked, upcoming.y + upcoming.height // 2 if upcoming else 0)

    def arky_ready(self, frame):
        return bool(self.feature(frame, "arky_ready", threshold=0.86))

    def special_ready(self, frame, hero):
        # The small shared '回合' label vetoes S3 even if the surrounding
        # art is bright. The interior match excludes the animated border.
        if self.feature(frame, "cooldown", threshold=0.68, use_gray_scale=True):
            return False
        return bool(self.feature(frame, f"{hero}_s3", threshold=0.82))

    def read_scene(self, screenshot):
        frame = self.reference_frame(screenshot)
        if frame is None:
            return None
        if self.feature(frame, "clear", threshold=0.83) or self.find_one("rachel_clear", frame=frame, threshold=0.82):
            return "CLEAR"
        if self.feature(frame, "failed", threshold=0.83) or self.find_one("rachel_failed", frame=frame, threshold=0.84):
            return "FAILED"
        if self.find_one("rachel_unequipped", frame=frame, threshold=0.89):
            return "unequipped"
        if not self.skill_highlight(frame, 1) or self.find_one("battle_auto_on", frame=frame, threshold=0.88):
            return None
        hero = self.battle_hero(frame)
        if hero is None:
            return None
        top, bottom = self.read_add(frame, 0, 0), self.read_add(frame, -141, 109)
        if top is None or bottom is None:
            return None
        b, g, r = np.moveaxis(frame[143:216, 1508:1620], -1, 0)
        gauge_high = bool(np.mean((r > 172) & (g > 165) & (b < 205)) > 0.60)
        return EthelTurn(hero, self.special_ready(frame, hero), (top, bottom), gauge_high, self.arky_ready(frame))

    def click_at(self, point):
        # Keep the preparation button on the project's normal interaction backend.
        self.executor.check_enabled()
        window = self.executor.device_manager.hwnd_window
        if not window.is_foreground():
            window.bring_to_front()
        if not window.is_foreground():
            raise RuntimeError("游戏窗口不在前台，未发送点击。")
        mouse = PynputInteraction(self.executor.interaction.capture, window)
        mouse.click(*self.screen_target(*point).center(), move_back=True, down_time=0.085)
        self.reset_scene()

    def selection_state(self, hero, skill):
        frame = self.reference_frame(self.frame)
        return frame is not None and self.battle_hero(frame) == hero and self.skill_highlight(
            frame, skill, allow_blue=True
        )

    def play_move(self, turn, move):
        if move.skill == 0:
            self.click_at(ARKY)

            def consumed():
                frame = self.reference_frame(self.frame)
                return frame is not None and not self.arky_ready(frame)

            if not self.wait_until(consumed, time_out=4, settle_time=0):
                raise RuntimeError("未确认亚卡索斯已施放，已停止。")
        else:
            if move.skill == 3:
                self.click_at(SKILL_THREE)
                if not self.wait_until(lambda: self.selection_state(turn.hero, 3), time_out=2, settle_time=0):
                    raise RuntimeError(f"未确认{TEAM[turn.hero]}的三技能已选中，已停止。")
            self.click_at(move.target)

            def accepted():
                frame = self.reference_frame(self.frame)
                return frame is not None and (
                    not self.skill_highlight(frame, move.skill, allow_blue=(move.skill == 3))
                    or self.battle_hero(frame) != turn.hero
                )

            if not self.wait_until(accepted, time_out=4, settle_time=0):
                raise RuntimeError(f"未确认{TEAM[turn.hero]}本回合已出手，已停止。")
        self.sleep(0.38)
