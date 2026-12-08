from dataclasses import dataclass

import numpy as np
from ok import Box

from constellation_common import ConstellationTask, DIFFICULTY, NIGHTMARE, Move, health_ratio


TEAM = {"sez": "实验体赛兹", "sharun": "龙王莎伦", "tywin": "野心分子泰温", "chloe": "仆人克萝爱"}
BOSS = (1241, 329)
ADD_SLOTS = (
    (1050, 1168, 420, 522, (1090, 604)),
    (1316, 1442, 458, 549, (1382, 647)),
    (1455, 1587, 348, 453, (1520, 538)),
)
SPECIALS = {"sez": (2, 3), "tywin": (3,), "sharun": (), "chloe": (3,)}


@dataclass(frozen=True)
class Add:
    target: tuple[int, int]
    armored: bool
    stunned: bool
    sleep: int
    health: float


@dataclass(frozen=True)
class Turn:
    hero: str
    skills: frozenset[int]
    can_burn: bool
    moon_active: bool
    judgment: bool
    health: float
    boss_health: float
    adds: tuple[Add, ...]


def choose_move(turn, opening=False):
    """Use the clear's stun → kill adds rotation, adapting to resist and cooldowns."""
    hero, skills, adds = turn.hero, turn.skills, turn.adds
    burn = turn.can_burn and turn.moon_active
    if not adds:
        if 3 in skills and (hero == "chloe" or (hero == "tywin" and (opening or turn.health < 0.60))):
            return Move(3, (422, 610) if hero == "chloe" else BOSS)
        return Move(1, BOSS)

    stunned = [add for add in adds if add.stunned]
    unstunned = [add for add in adds if not add.stunned]
    # Add deaths transfer Sweet Sleep to the boss as damage. Avoid hitting
    # an armored add with ordinary damage while it still resists the stun.
    damageable = [add for add in adds if not add.armored or add.stunned]
    kill = min(damageable or adds, key=lambda add: (add.health, -add.sleep))
    control = max(unstunned or adds, key=lambda add: (add.armored, add.health))
    if hero == "sez":
        finisher = max(stunned, key=lambda add: (add.armored, add.sleep, -add.health), default=None)
        if 3 in skills and finisher and (
            finisher.armored or len(adds) == 1 or 2 not in skills or turn.judgment or turn.boss_health < 0.15
        ):
            return Move(3, finisher.target, burn)
        if 2 in skills and (len(adds) > 1 or unstunned):
            return Move(2, BOSS, burn)
        if 3 in skills and finisher:
            return Move(3, finisher.target, burn)
        return Move(1, kill.target)
    if hero == "tywin" and 3 in skills:
        return Move(3, BOSS, burn)
    if hero == "sharun":
        return Move(1, control.target if burn or unstunned else kill.target, burn)
    if hero == "chloe":
        if 3 in skills and turn.health < 0.60 and not turn.judgment:
            return Move(3, (422, 610))
        return Move(1, control.target if unstunned and not turn.judgment else kill.target, burn and turn.judgment)
    return Move(1, control.target if unstunned else kill.target)


class RachelNightmare(ConstellationTask):
    boss_name = "深渊使者雷切尔"
    result_prefix = "雷切尔"
    feature_prefix = "rachel"
    blessing_feature = "gemini_three"
    blessing_text = "双子座 3 级"
    hero_names = TEAM
    specials = SPECIALS
    choose_move = staticmethod(choose_move)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instructions = "\n".join((
            "在任务「设置」中选难度，再打开游戏里对应的暗属性雷切尔准备页，关闭编队和搜索面板。",
            "站位：野心分子泰温前排，龙王莎伦上位，实验体赛兹左位，仆人克萝爱下位。沿用通关装备和双子座 3 级。",
            "关闭游戏内自动战斗。任务会核对阵容，并按眩晕、召唤物和灵魂状态选技能；不会改阵容或装备。",
            "只入场一次；胜负都停在结算。不识别画面或超时就停止，不退出、不重开。",
        ))

    def read_adds(self, frame, armored_phase):
        found = []
        for i, (left, right, top, bottom, target) in enumerate(ADD_SLOTS):
            level = self.feature(frame, "level_90", threshold=0.79,
                                 box=Box(left, top, right - left, bottom - top))
            if not level:
                continue
            x, y = level.x, level.y
            health = health_ratio(frame[y - 1:y + 10, x + 26:x + 99])
            if not health:
                continue
            icons = Box(x - 13, y - 151, 121, 150)
            stunned = self.feature(frame, "stun", box=icons, threshold=0.82) is not None
            sleep = len(self.find_feature("rachel_sweet_sleep", frame=frame, box=icons, threshold=0.86))
            found.append(Add(target, armored_phase and i == 0, stunned, sleep, health))
        return tuple(found)

    def read_turn(self, frame, hero, skills, can_burn):
        phase_two = bool(self.feature(frame, "phase_two", threshold=0.90, horizontal_variance=0.026))
        judgment = bool(self.feature(frame, "judgment", threshold=0.80))
        # The circle is purple at 0%; the pale crescent appears as the meter fills.
        b, g, r = np.moveaxis(frame[140:235, 1505:1538].astype(np.int16), -1, 0)
        moon_active = bool(np.count_nonzero((r > 150) & (g > 140) & (r > 1.06 * b)) > 155)
        return Turn(hero, skills, can_burn, moon_active, judgment,
                    health_ratio(frame[891:901, 518:622]),
                    health_ratio(frame[55:65, 390:1083]),
                    self.read_adds(frame, phase_two))
