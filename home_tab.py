"""The initial Epic Seven page, built through ok-script's CustomTab API."""

from pathlib import Path

from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import QApplication, QGridLayout, QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ok import og
from ok.core.events import communicate
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.kit.theme import theme as host_theme
from ok.ui.qt.widget.CustomTab import CustomTab

from gear_advisor_tab import GearAdvisorTab, host_game_status
from gear_advisor.app.config import AppConfig, display_hotkey
from gear_advisor.app.home_state import overview_data
from gear_advisor.app.theme import AdvisorTheme
from gear_advisor.app.ui_kit import SectionHeader, StatusBadge, SurfaceCard, text_label

TASKS = (
    ("FireAdventUpperOneRun", "火降临", "降临", "上级"),
    ("GigantesStageThree", "破灭的巨灵", "远征队", "阶段 3"),
    ("RachelNightmare", "深渊使者雷切尔", "星座考验", "噩梦"),
    ("MagnarNightmare", "业火使者麦格纳", "星座考验", "噩梦"),
    ("EthelNightmare", "光辉使者埃塞尔", "星座考验", "噩梦"),
    ("AquinaNightmare", "冰海使者艾勒奎纳", "星座考验", "噩梦"),
)

STAGES = {"starter_pve": "开荒", "mid_gvg": "发展期", "late_pvp": "成熟账号", "endgame_rta": "终局"}
PRIMARY = ("background: %accent%; color: %on_accent%; border: none; border-radius: 12px;"
           " padding: 7px 13px; font-size: 14px; font-weight: 650;")
SECONDARY = ("QPushButton { background: %card%; color: %text%; border: 1px solid %soft_border%; "
             "border-radius: 12px; padding: 6px 13px; font-size: 13px; }"
             "QPushButton:hover, QPushButton:focus { background: %hero_card%; border-color: %accent_text%; }")


class TaskTile(QPushButton):
    def __init__(self, theme, name, category):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"打开任务：{name}")
        self.setMinimumHeight(96)
        theme.style(self, "TaskTile { background: %card%; border: 1px solid %soft_border%; border-radius: 14px; }"
                          " TaskTile:hover { background: %hero_card%; border-color: %accent_text%; }"
                          " TaskTile:focus { border-color: %accent_text%; }")
        content = QWidget(self)
        content.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.addWidget(content)
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        row = QHBoxLayout()
        row.addWidget(text_label(theme, category, tone="text_secondary", size=12), 1)
        self.status = StatusBadge(theme, "未运行")
        row.addWidget(self.status)
        lay.addLayout(row)
        lay.addWidget(text_label(theme, name, size=16, weight=700, wrap=True))
        self.caption = text_label(theme, tone="text_secondary", size=12)
        lay.addWidget(self.caption)


class OverviewHomeTab(CustomTab):
    icon = "grid"

    @property
    def name(self):
        return "概览首页"

    @property
    def add_after_default_tabs(self):
        return False

    def __init__(self):
        super().__init__()
        self.setObjectName("e7_overview")
        self.setProperty("skip_transition", True)
        self.theme = AdvisorTheme(host_theme)
        self._disposed = False
        self._columns = 0
        self._imported = False
        self._cached_overview = None
        self._overview_source = None
        self._seen = {}
        self._tiles = {}
        self._build()
        self._refresh_timer = QTimer(self, interval=700)
        self._refresh_timer.timeout.connect(self._refresh_live)
        host_theme.changed.connect(self.theme.refresh)
        communicate.task_done.connect(self._task_done)
        communicate.notification.connect(self._task_notification)
        QApplication.instance().aboutToQuit.connect(self.dispose)

    def _build(self):
        t = self.theme
        self.vBoxLayout.setContentsMargins(22, 17, 22, 22)
        self.vBoxLayout.setSpacing(13)
        hero = SurfaceCard(t, tone="hero_card")
        hero.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        hero.body.addWidget(SectionHeader(t, "第七史诗", "查看强化进度，或前往已配置的战斗。"))
        row = QHBoxLayout()
        row.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(6)
        self.connection = StatusBadge(t, "未连接游戏")
        self.waterline = text_label(t, "阶段预设 · 导入装备后校准", tone="text_secondary", wrap=True)
        left.addWidget(self.connection, 0, Qt.AlignmentFlag.AlignLeft)
        left.addWidget(self.waterline)
        left.addStretch(1)
        row.addLayout(left, 1)
        actions = QVBoxLayout()
        self.capture_button = QPushButton("识别当前装备 (F8)")
        t.style(self.capture_button, f"QPushButton {{ {PRIMARY} }} QPushButton:hover {{ background: %accent_hover%; }}")
        self.capture_button.clicked.connect(lambda: self._open_advisor(0, "capture"))
        actions.addWidget(self.capture_button)
        self.inventory_button = QPushButton("浏览装备库")
        t.style(self.inventory_button, SECONDARY)
        self.inventory_button.clicked.connect(lambda: self._open_advisor(2))
        actions.addWidget(self.inventory_button)
        for button in (self.capture_button, self.inventory_button):
            button.setMinimumWidth(168)
            button.setMinimumHeight(34)
        row.addLayout(actions)
        hero.body.addLayout(row)
        self.add_widget(hero)

        overview = self.overview_cards = QWidget()
        overview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        cards = QHBoxLayout(overview)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(10)
        account = SurfaceCard(t)
        account.body.addWidget(SectionHeader(t, "账号水线与短板", size=16))
        self.pools = text_label(t, tone="text_secondary", wrap=True)
        self.gaps = text_label(t)
        account.body.addWidget(self.pools)
        account.body.addWidget(self.gaps)
        account.body.addSpacing(12)
        account.body.addStretch(1)
        self.account_entry = QPushButton("导入 gear.txt")
        self.account_entry.setFixedHeight(32)
        t.style(self.account_entry, SECONDARY)
        self.account_entry.clicked.connect(self._open_account)
        account.open_on_click = True
        account.clicked.connect(self._open_account)
        account.body.addWidget(self.account_entry)
        cards.addWidget(account, 1)

        queue = SurfaceCard(t)
        queue.body.addWidget(SectionHeader(t, "今日待强清单", size=16))
        self.queue_count = text_label(t, "—", size=24, weight=700)
        self.queue_note = text_label(t, "生成清单后显示", tone="text_secondary")
        queue.body.addWidget(self.queue_count)
        queue.body.addWidget(self.queue_note)
        queue.body.addSpacing(12)
        queue.body.addStretch(1)
        go = QPushButton("查看待强化")
        go.setFixedHeight(32)
        t.style(go, SECONDARY)
        go.clicked.connect(lambda: self._open_advisor(1))
        queue.open_on_click = True
        queue.clicked.connect(lambda: self._open_advisor(1))
        queue.body.addWidget(go)
        cards.addWidget(queue, 1)

        assist = SurfaceCard(t)
        assist.body.addWidget(SectionHeader(t, "游戏内辅助", size=16))
        self.hud_switch = Switch()
        self.toast_switch = Switch(True)
        for title, switch in (("背包 HUD 蒙层", self.hud_switch), ("强化页决策浮条", self.toast_switch)):
            line = QHBoxLayout()
            line.addWidget(text_label(t, title, wrap=True), 1)
            switch.setAccessibleName(title)
            line.addWidget(switch)
            assist.body.addLayout(line)
        self.hud_switch.toggled.connect(lambda enabled: self._set_assist("hud", enabled))
        self.toast_switch.toggled.connect(lambda enabled: self._set_assist("toast", enabled))
        self.shortcuts = text_label(t, tone="text_secondary", size=12, wrap=True)
        assist.body.addSpacing(12)
        assist.body.addStretch(1)
        self.shortcuts.setFixedHeight(32)
        assist.body.addWidget(self.shortcuts)
        cards.addWidget(assist, 1)
        self.add_widget(overview)

        self.vBoxLayout.addSpacing(22 - self.vBoxLayout.spacing())
        self.add_widget(SectionHeader(t, "战斗任务", "点开任务检查阵容、难度与场次，再从任务页开战。", size=19))
        self._task_grid = QGridLayout()
        self._task_grid.setSpacing(9)
        for kind, name, category, difficulty in TASKS:
            tile = TaskTile(t, name, category)
            tile.caption.setText(f"{difficulty} · 1 场")
            tile.clicked.connect(lambda _, key=kind: self._open_task(key))
            self._tiles[kind] = tile
        self.addLayout(self._task_grid)
        self.vBoxLayout.addStretch(1)
        self._layout_tasks()

    def _layout_tasks(self):
        columns = 3 if self.viewport().width() >= 790 else 2
        if columns == self._columns:
            return
        self._columns = columns
        for column in range(3):
            self._task_grid.setColumnStretch(column, int(column < columns))
        for index, tile in enumerate(self._tiles.values()):
            self._task_grid.addWidget(tile, index // columns, index % columns)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_task_grid"):
            self._layout_tasks()

    def _advisor(self):
        return self.window().findChild(GearAdvisorTab)

    def _open_advisor(self, page, action=None):
        advisor = self._advisor()
        if advisor is not None:
            self.window().switch_to(advisor)
            advisor.open_view(page, action)

    def _open_account(self):
        self._open_advisor(1, None if self._imported else "import")

    def _set_assist(self, key, enabled):
        advisor = self._advisor()
        if advisor is not None:
            advisor.set_assist(key, enabled)

    def _open_task(self, key):
        if self.executor is not None and (task := self.executor.get_task_by_class_name(key)) is not None:
            self.window().show_task(task)

    def showEvent(self, event):
        super().showEvent(event)
        advisor = self._advisor()
        if advisor is not None and self._overview_source is None:
            advisor.overviewChanged.connect(self._refresh_overview)
            self._overview_source = advisor
        self._refresh_live()
        self._refresh_timer.start()
        QTimer.singleShot(0, self._refresh_overview)

    def hideEvent(self, event):
        self._refresh_timer.stop()
        super().hideEvent(event)

    def _refresh_overview(self):
        if self._disposed or not self.isVisible():
            return
        advisor = self._advisor()
        if advisor is None:
            return
        panel = advisor.panel
        root = Path(og.config["gear_advisor_root"])
        if panel:
            self._apply_overview(*overview_data(root, panel.profile, panel.current_report))
        else:
            if self._cached_overview is None:
                self._cached_overview = overview_data(root)
            self._apply_overview(*self._cached_overview)

    def _apply_overview(self, meta, pools, gaps, counts):
        stage = STAGES.get(meta.get("stage_preset", AppConfig().account_stage), "阶段预设")
        self._imported = meta.get("source") == "gear_txt"
        self.waterline.setText(f"{stage} · 已校准 {meta['gear_count']:,} 件" if self._imported else f"{stage} · 阶段预设")
        self.account_entry.setText("查看水线与短板" if self._imported else "导入 gear.txt")
        if pools:
            equipment, accessory = pools
            self.pools.setText(f"装备石池线 {equipment:.2f} · 饰品石 {accessory:.2f}")
        else:
            self.pools.setText("导入 Fribbels 存档后显示池线")
        if gaps:
            from src.account_profile import SLOT_NAMES
            from src.schema import VALID_SETS
            self.gaps.setText("\n".join(f"{VALID_SETS[g['set']]} · {SLOT_NAMES[g['slot']]}  {g['band']}" for g in gaps[:3]))
        else:
            self.gaps.setText("暂未发现主力套装缺口" if self._imported else "按目标计算账号的实际短板")
        self.queue_count.setText(f"{counts[0] + counts[1]} 件" if counts else "—")
        self.queue_note.setText(f"装备石 {counts[0]} · 饰品石 {counts[1]}\n半成品待核查 {counts[2]} 件"
                                if counts else "打开清单后生成本轮建议")
        for summary in (self.gaps, self.queue_note):
            summary.setMinimumHeight(summary.sizeHint().height())
        self.overview_cards.setMinimumHeight(self.overview_cards.sizeHint().height())

    def _refresh_live(self):
        advisor = self._advisor()
        cfg = advisor.preferences() if advisor else AppConfig()
        game = host_game_status(self.executor)
        self.connection.set_badge(f"● 已连接 · 第七史诗 ({game['width']}×{game['height']})"
                                  if game else "未连接游戏 · 打开游戏后自动连接", "push" if game else "neutral")
        with QSignalBlocker(self.hud_switch), QSignalBlocker(self.toast_switch):
            self.hud_switch.setChecked(bool(advisor and advisor.hud_enabled()))
            self.toast_switch.setChecked(cfg.single_gear_toast)
        key = display_hotkey
        self.capture_button.setText(f"识别当前装备 ({key(cfg.capture_hotkey)})")
        self.shortcuts.setText(f"{key(cfg.capture_hotkey)} 识别 · {key(cfg.hud_toggle_hotkey)} HUD · {key(cfg.detail_hotkey)} 详情")
        for kind, _, _, default in TASKS:
            tile = self._tiles[kind]
            task = self.executor.get_task_by_class_name(kind) if self.executor is not None else None
            if task is None:
                tile.setEnabled(False)
                tile.status.set_badge("不可用", "neutral")
                continue
            tile.setEnabled(True)
            from ok.ui.qt.tasks.tasks_page import start_pending
            if task.enabled and task.paused:
                label, tone = "已暂停", "warning"
            elif task.enabled and task.running:
                label, tone = "运行中", "push"
                self._seen[kind] = ("已停止", "neutral")
            elif task.enabled or start_pending(task):
                label, tone = "排队中", "lock"
            else:
                label, tone = self._seen.get(kind, ("未运行", "neutral"))
            tile.status.set_badge(label, tone)
            tile.caption.setText(f"{task.config.get('难度', default)} · {task.config.get('场次', 1)} 场")

    def _task_done(self, task):
        self._seen[type(task).__name__] = ("已结束", "push")
        if self.isVisible():
            self._refresh_live()

    def _task_notification(self, message, title=None, error=False, *_, **_options):
        if (not error and message != "Stopped") or self.executor is None:
            return
        for task in self.executor.onetime_tasks:
            if task.name == title:
                self._seen[type(task).__name__] = ("运行失败", "stop") if error else ("已停止", "neutral")
                break

    def dispose(self):
        if self._disposed:
            return
        self._disposed = True
        self._refresh_timer.stop()
        host_theme.changed.disconnect(self.theme.refresh)
        if self._overview_source is not None:
            self._overview_source.overviewChanged.disconnect(self._refresh_overview)
        communicate.task_done.disconnect(self._task_done)
        communicate.notification.disconnect(self._task_notification)
