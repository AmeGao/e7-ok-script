"""Fire Constellation Trial: Nightmare Magnar, using the recorded Ice lineup."""

from dataclasses import dataclass

import numpy as np

from constellation_common import ConstellationTask, Move, health_ratio


TEAM = {
    "brieg": "布里克",
    "fenne": "斐妮",
    "charlotte": "暑假夏绿蒂",
    "bellona": "海边的维尔萝娜",
}
SPECIALS = {"brieg": (2, 3), "fenne": (3,), "charlotte": (3,), "bellona": (3,)}
BOSS = (1534, 359)
BRIEG = (568, 472)


@dataclass(frozen=True)
class MagnarTurn:
    hero: str
    skills: frozenset[int]
    can_burn: bool
    health: float
    boss_health: float


def choose_move(turn, opening=False):
    if turn.hero == "brieg":
        # Early protection and the extra turn let Brieg apply Defense Break
        # immediately afterward. Later, refresh it when hurt or waiting on S3.
        if 2 in turn.skills and (opening or 3 not in turn.skills or 0 < turn.health < 0.66):
            return Move(2, BRIEG)
        if 3 in turn.skills:
            return Move(3, BOSS)
    elif 3 in turn.skills:
        return Move(3, BOSS)
    if turn.hero == "fenne":
        # Soulburn augments the S1 heal; it isn't Magnar's energy mechanic.
        burn = turn.can_burn and (0 < turn.health < 0.58 or turn.boss_health < 0.48)
        return Move(1, BOSS, burn)
    return Move(1, BOSS)


class MagnarNightmare(ConstellationTask):
    OPENING_TURNS = 4
    boss_name = "业火使者麦格纳"
    result_prefix = "麦格纳"
    feature_prefix = "magnar"
    blessing_feature = "aries_two"
    blessing_text = "白羊座 Ⅱ级"
    hero_names = TEAM
    specials = SPECIALS
    choose_move = staticmethod(choose_move)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instructions = "\n".join((
            "打开火属性「业火使者麦格纳（噩梦）」准备页，关闭编队面板和游戏内自动战斗。",
            "站位：布里克前排、斐妮后排（左位）、暑假夏绿蒂上位、海边的维尔萝娜下位。沿用通关装备和白羊座 Ⅱ级。",
            "任务会核对难度和阵容，集中打麦格纳。布里克破甲与补盾，斐妮主攻兼治疗。",
            "只入场一次，胜负都停在结算；超时不退出、不重开。",
        ))

    def read_turn(self, frame, hero, skills, can_burn):
        if hero == "charlotte" and 3 in skills:
            # A cooldown-free icon alone is not sufficient: the skill spends
            # all of her Fighting Spirit. The red gauge ends here at 100.
            b, g, r = np.moveaxis(frame[900:911, 606:617].astype(np.int16), -1, 0)
            if np.count_nonzero((r > 100) & (r > 2 * g + 10) & (r > 1.7 * b)) < 26:
                skills = skills - {3}
        health_rows = slice(890, 901) if hero == "fenne" else slice(880, 892)
        return MagnarTurn(
            hero, skills, can_burn,
            health_ratio(frame[health_rows, 518:622]),
            health_ratio(frame[54:67, 390:1083]),
        )

    def selection_state(self, hero, skill):
        state = super().selection_state(hero, skill)
        if state is not None or (hero, skill) != ("brieg", 2):
            return state
        frame = self.reference_frame(self.frame)
        if frame is not None and self.feature(frame, "battle_heading", threshold=0.89) and (
            self.feature(frame, "cast_brieg", threshold=0.85) and self.skill_highlight(frame, 1)
            and not self.feature(frame, "brieg_s2", threshold=0.82)
        ):
            # The buff may cast without an ally prompt and return to Brieg
            # immediately. S2 entering cooldown distinguishes that extra turn.
            return "cast"
        return None
