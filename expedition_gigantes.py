from time import monotonic

from e7_task import E7Task


class GigantesStageThree(E7Task):
    TEAM = ("gigantes_brieg", "gigantes_tamarinne", "gigantes_camilla")
    BATTLE_TIMEOUT = 600

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "破灭的巨灵"
        self.group_name = "远征队"
        self.description = (
            "从阶段 3 营地或准备页开始，自动选布里克、斐妮、塔玛林尔、卡蜜拉，"
            "打 1 场后停在结算页。"
        )

    def reset_to_start(self):
        # Only the user chooses or creates a room. Leave existing results and other rooms alone.
        self.reset_scene()

    def verify_start_state(self):
        self.require_entry()
        return True

    def require_entry(self):
        return self.expect(
            self.read_entry,
            "请先进入「破灭的巨灵」阶段 3 的营地或准备页，并关闭编队面板。",
        )

    def read_entry(self):
        frame = self.frame
        if frame is None:
            return None
        if self.is_preparation(frame):
            return "prepare", None
        if self.find_one("gigantes_lobby", frame=frame):
            button = self.find_one("gigantes_open_prepare", frame=frame)
            if button and self.is_green_button(frame, button):
                return "lobby", button
        return None

    def is_preparation(self, frame):
        return frame is not None and all(
            self.find_one(name, frame=frame) for name in ("gigantes_name", "gigantes_stage_three")
        )

    def has_lineup(self, frame):
        if frame is None:
            return False
        search = dict(frame=frame, threshold=0.78, horizontal_variance=0.012, vertical_variance=0.016)
        return all(self.find_one(hero, **search) for hero in self.TEAM) and any(
            self.find_one(pose, **search) for pose in ("gigantes_fenne", "gigantes_fenne_idle")
        )

    def expect(self, condition, message, timeout=5):
        result = self.wait_until(condition, time_out=timeout, settle_time=0)
        if not result:
            raise RuntimeError(message)
        return result

    def select_lineup(self, frame):
        if self.has_lineup(frame):
            return
        manage = self.find_one("gigantes_manage_team", frame=frame)
        if not manage:
            raise RuntimeError("未识别到「管理队伍」，未开战。")
        self.click_in_game(manage)

        def fire_tab():
            editor = self.frame
            if editor is not None and self.find_one("gigantes_roster_search", frame=editor):
                return self.find_one("gigantes_fire_tab", frame=editor)
            return None

        tab = self.expect(fire_tab, "未识别到编队面板的「火」预设，未开战。")
        self.click_in_game(tab)
        self.expect(
            lambda: self.has_lineup(self.frame),
            "「火」预设不是布里克前排＋斐妮＋塔玛林尔＋卡蜜拉；请还原该预设后重试。",
        )
        self.click_in_game(manage)

    def ready_to_fight(self):
        frame = self.frame
        if not self.is_preparation(frame) or not self.has_lineup(frame):
            return None
        button = self.find_one("gigantes_start", frame=frame)
        if button and self.is_green_button(frame, button):
            return button
        return None

    def battle_state(self):
        frame = self.frame
        if frame is None:
            return None
        if self.find_one("hero_inventory_full", frame=frame):
            return "inventory_full", None
        if all(
            self.find_one(name, frame=frame) for name in ("gigantes_result_button", "gigantes_result_attempts")
        ):
            return "result", None
        if not self.find_one(
            "gigantes_battle_damage", frame=frame, threshold=0.83, canny_lower=80, canny_higher=165
        ):
            return None
        # The four skill toggles are only present in Auto; unlike the rotating icon,
        # their position does not depend on which frame of the animation was captured.
        if self.find_one("gigantes_auto_skills", frame=frame, threshold=0.83):
            return "auto_on", None
        auto = self.find_one(
            "battle_auto_off", frame=frame, threshold=0.70, canny_lower=90, canny_higher=180
        )
        return ("auto_off", auto) if auto else None

    def play_battle(self, start):
        self.click_in_game(start)
        deadline = monotonic() + self.BATTLE_TIMEOUT
        off_since = None

        def entry_state():
            nonlocal off_since
            state = self.battle_state()
            if not state or state[0] != "auto_off":
                off_since = None
                return state
            now = monotonic()
            if off_since is None:
                off_since = now
            return state if now - off_since >= 0.65 else None

        state, auto = self.expect(entry_state, "未识别到战斗界面；已停止，不会再次入场。", 35)
        if state == "inventory_full":
            raise RuntimeError("英雄背包已满，未入场；请自行整理。")
        if state == "auto_off":
            self.click_in_game(auto)

            def auto_active():
                status = self.battle_state()
                return status if status and status[0] in ("auto_on", "result") else None

            state, _ = self.expect(auto_active, "未确认游戏内自动战斗已开启；任务已停止。", 6)
        if state != "result":
            def at_result():
                status = self.battle_state()
                return status and status[0] == "result"

            remaining = deadline - monotonic()
            if remaining <= 0:
                raise RuntimeError("战斗超时；已停止任务，不退出战斗、不重开。")
            self.expect(at_result, "战斗超时；已停止任务，不退出战斗、不重开。", remaining)

    def run(self):
        self.reset_to_start()
        try:
            entry, button = self.require_entry()
            if entry == "lobby":
                self.click_in_game(button)

            def preparation():
                frame = self.frame
                return (frame,) if self.is_preparation(frame) else None

            frame, = self.expect(preparation, "未进入「破灭的巨灵」阶段 3 准备页，未开战。")
            self.select_lineup(frame)
            start = self.expect(self.ready_to_fight, "队伍或开战按钮未就绪，未开战。")
            self.log_info("破灭的巨灵·阶段 3：开始 1 场自动战斗。")
            self.play_battle(start)
            self.screenshot("破灭的巨灵阶段3_结算")
            self.log_info("已完成 1 场，停在远征结算页。")
        except RuntimeError:
            if self.frame is not None:
                self.screenshot("破灭的巨灵阶段3_停止")
            raise
