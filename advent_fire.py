from time import monotonic

from e7_task import E7Task


DIFFICULTY = "难度"
BATTLE_COUNT = "场次"
BATTLE_TIMEOUT = "超时（秒）"
HELL = "地狱级"
DIFFICULTY_FEATURES = {"上级": "fire_advent_upper", HELL: "fire_hell_difficulty"}
VICTORY_FEATURES = {
    "上级": ("victory_settlement",),
    HELL: ("fire_hell_result_loot", "fire_hell_result_team_three", "fire_hell_result_button"),
}
HELL_TEAMS = (
    (("莱娅", "laia"), ("武斗家肯恩", "ken")),
    (("克莱莉莎", "clarissa"), ("支配者莉莉亚斯", "lilias"), ("银光海啸和英", "hwayoung")),
    (("史瑞杰思", "straze"), ("沙漠宝石巴萨尔", "basar"), ("里安娜路西艾拉", "twins")),
)
HELL_AUTO_SKILLS = "fire_hell_auto_skill_toggles"


class FireAdventUpperOneRun(E7Task):
    """Fire Advent entry point. Retain the registered class ID and settings file."""

    auto_features = ("battle_auto_on", "battle_auto_off")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "火降临"
        self.group_name = "降临"
        self.description = "支持上级和地狱级。从准备页自动战斗，最后一场停在结算。"
        self.instructions = "\n".join((
            "在游戏里打开与任务设置一致的关卡准备页，配好三队并关闭编队面板。",
            "地狱级实测阵容：按「上位／前排／下位」放置，左位留空。",
            *(
                f"{number}队：" + "／".join(hero for hero, _ in team)
                + ("／留空（只上两人）" if number == 1 else "")
                for number, team in enumerate(HELL_TEAMS, 1)
            ),
            "任务会核对地狱级阵容，不会替你更换队伍或装备。",
        ))
        self.default_config.update({DIFFICULTY: "上级", BATTLE_COUNT: 1, BATTLE_TIMEOUT: 300})
        self.config_type.update({
            DIFFICULTY: {"type": "drop_down", "options": list(DIFFICULTY_FEATURES)},
            BATTLE_COUNT: {"min": 1},
            BATTLE_TIMEOUT: {"min": 1},
        })
        self.config_description.update({
            DIFFICULTY: "须与游戏准备页一致。地狱级会核对「使用说明」里的三队。",
            BATTLE_COUNT: "只有上一场胜利并回到同一关卡准备页，才开始下一场。",
            BATTLE_TIMEOUT: "每场从入场后计时；超时只停止任务，不重开。",
        })

    def validate_config(self, key, value):
        if key == DIFFICULTY and value not in DIFFICULTY_FEATURES:
            return "只支持上级和地狱级。"
        if key in (BATTLE_COUNT, BATTLE_TIMEOUT) and (type(value) is not int or value < 1):
            return f"{key}须为大于 0 的整数。"
        return super().validate_config(key, value)

    def reset_to_start(self):
        # Recovery never presses Back or restarts a fight. The user prepares the entry page.
        self.reset_scene()

    def verify_start_state(self):
        self.require_start(self.read_prepare_state(self.config[DIFFICULTY]), self.config[DIFFICULTY])
        return True

    def read_prepare_state(self, difficulty):
        frame = self.frame
        if frame is None:
            return None
        if box := self.find_one("hero_inventory_full", frame=frame):
            return "inventory_full", box
        if box := self.find_start(difficulty, frame=frame):
            if difficulty == HELL and not self.has_hell_lineup(frame):
                return "wrong_lineup", None
            return "ready", box
        return None

    def has_hell_lineup(self, frame):
        slots = [f"fire_hell_{slug}" for team in HELL_TEAMS for _, slug in team]
        slots.extend(("fire_hell_team1_empty_left", "fire_hell_team1_empty_lower"))
        return all(self.find_one(slot, frame=frame) for slot in slots)

    @staticmethod
    def require_start(state, difficulty, *, first_battle=True):
        if state is None:
            if first_battle:
                raise RuntimeError(f"请停在暴走的火之传递者·{difficulty}准备页，配好三队。")
            raise RuntimeError(f"等待火降临{difficulty}准备页超时，未开始下一场。")
        if state[0] == "inventory_full":
            raise RuntimeError("英雄背包已满，未入场；请自行整理。")
        if state[0] == "wrong_lineup":
            raise RuntimeError("地狱级阵容与通关配置不一致，未入场。请按任务「使用说明」配好三队。")
        return state[1]

    def find_victory(self, frame=None):
        if frame is None:
            frame = self.frame
        if frame is None:
            return None
        for feature in VICTORY_FEATURES[self.config[DIFFICULTY]]:
            result = self.find_one(feature, frame=frame)
            if result is None:
                return None
        return result

    def read_battle_state(self):
        # Match all features against the same frame so transitions cannot combine stale states.
        frame = self.frame
        if frame is None:
            return None
        if box := self.find_one("hero_inventory_full", frame=frame):
            return "inventory_full", box
        if box := self.find_victory(frame):
            return "victory", box
        if self.config[DIFFICULTY] == HELL and (
            box := self.find_one(HELL_AUTO_SKILLS, frame=frame, threshold=0.85)
        ):
            # Skill toggles stay visible when the Auto icon rotates through a different angle.
            return "auto_on", box
        for feature in self.auto_features:
            box = self.find_one(feature, frame=frame, threshold=0.70, canny_lower=90, canny_higher=180)
            if box:
                return "auto_on" if feature == "battle_auto_on" else "auto_off", box
        return None

    def wait_in_battle(self, condition, deadline, *, phase_limit=None):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise RuntimeError("战斗超时；已停止任务，不重开。")
        wait_time = remaining if phase_limit is None else min(remaining, phase_limit)
        result = self.wait_until(condition, time_out=wait_time, settle_time=0)
        if monotonic() >= deadline:
            raise RuntimeError("战斗超时；已停止任务，不重开。")
        return result

    def wait_for_entry(self, deadline):
        manual_since = None

        def confirm_state():
            nonlocal manual_since
            state = self.read_battle_state()
            if not state or state[0] != "auto_off":
                manual_since = None
                return state
            # The active icon rotates through the same angle as the stationary icon.
            # Only switch auto on if the manual icon stays still across multiple frames.
            now = monotonic()
            if manual_since is None:
                manual_since = now
            if now - manual_since >= 0.65:
                return state
            return None

        return self.wait_in_battle(confirm_state, deadline, phase_limit=35)

    def play_battle(self, start, timeout):
        self.click_in_game(start)
        deadline = monotonic() + timeout
        entry = self.wait_for_entry(deadline)
        if not entry:
            raise RuntimeError("未识别到战斗界面；任务已停止，不会再次入场。")
        state, box = entry
        if state == "inventory_full":
            raise RuntimeError("英雄背包已满，未入场；请自行整理。")
        if state == "auto_off":
            self.click_in_game(box)
            auto = self.wait_in_battle(self.auto_or_victory, deadline, phase_limit=6)
            if not auto:
                raise RuntimeError("未能确认游戏内自动战斗已开启；任务已停止。")
            state, _ = auto
        if state != "victory" and not self.wait_in_battle(self.find_victory, deadline):
            raise RuntimeError("没有识别到胜利结算；已停止，请查看游戏当前画面。")

    def run(self):
        difficulty = self.config[DIFFICULTY]
        count = self.config[BATTLE_COUNT]
        timeout = self.config[BATTLE_TIMEOUT]
        try:
            for number in range(1, count + 1):
                first_battle = number == 1
                if not first_battle:
                    self.log_info(f"已完成 {number - 1}/{count} 场；等待返回同一关卡准备页。")
                state = self.wait_until(
                    lambda: self.read_prepare_state(difficulty),
                    time_out=4 if first_battle else 45,
                    settle_time=0,
                )
                start = self.require_start(state, difficulty, first_battle=first_battle)
                if first_battle:
                    features = self.auto_features + VICTORY_FEATURES[difficulty]
                    if difficulty == HELL:
                        features += (HELL_AUTO_SKILLS,)
                    missing = [name for name in features if self.get_feature_by_name(name) is None]
                    if missing:
                        raise RuntimeError("缺少实机战斗识别素材，未入场：" + "、".join(missing))
                self.log_info(f"火降临{difficulty}：第 {number}/{count} 场。")
                self.play_battle(start, timeout)
                self.screenshot(f"火降临{difficulty}_第{number}场_CLEAR")
            self.log_info(f"已完成 {count} 场，停在最后一场结算。")
        except RuntimeError:
            if self.frame is not None:
                self.screenshot(f"火降临{difficulty}_停止")
            raise

    def find_start(self, difficulty, *, frame=None):
        if frame is None:
            frame = self.frame
        if frame is None or not all(
            self.find_one(name, frame=frame)
            for name in ("fire_advent_heading", DIFFICULTY_FEATURES[difficulty])
        ):
            return None
        start = self.find_one("start_battle", frame=frame)
        if start is None:
            return None
        return start if self.is_green_button(frame, start) else None

    def auto_or_victory(self):
        state = self.read_battle_state()
        if state and state[0] in ("auto_on", "victory"):
            return state
        return None
