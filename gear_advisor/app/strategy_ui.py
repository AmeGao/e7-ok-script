"""In-app enhancement queue for the account's next material budget."""

from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRect, QSignalBlocker, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QFormLayout, QGridLayout, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QStyle, QStyledItemDelegate, QTabBar, QVBoxLayout, QWidget,
)

from src.account_profile import (
    budgets_for_supply, build_profile_from_gear_txt, build_preset_profile, global_pool_supply, shortage_summary,
)
from src.roi_report import export_report, gear_label, priority_key
from src.schema import PLAY_MODES, SLOTS, SLOT_NAMES, VALID_SETS
from src.stopping_engine import CONTINUE_CODES, roi_unavailable_reason

from .advice import NO_ENHANCEMENT_ADVICE, SUPPLY_LABELS, decision_badge, supply_summary
from .ui_kit import SectionHeader, SurfaceCard, text_label

STAGE_LABELS = {
    "starter_pve": "开荒 · PVE", "mid_gvg": "发展期 · GVG",
    "late_pvp": "成熟账号 · PVP", "endgame_rta": "终局 · RTA",
}
GOAL_LABELS = {"balanced": "均衡", "breadth": "全员配齐", "ceiling": "主力拔尖"}
SUPPLY_OPTIONS = {"tight": f"{SUPPLY_LABELS['tight']}（只点极品）",
                  "normal": SUPPLY_LABELS["normal"], "ample": f"{SUPPLY_LABELS['ample']}（多试胚子）"}
QUEUE_TABS = ("推荐强化", "半成品止损")


class StrategyWorker(QThread):
    progress = Signal(int, int)

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action
        self.result = None
        self.error = ""

    def _progress(self, done, total):
        if self.isInterruptionRequested():
            raise InterruptedError
        self.progress.emit(done, total)

    def run(self):
        try:
            self.result = self.action(self._progress)
        except InterruptedError:
            pass
        except Exception as error:
            self.error = str(error)


class GearDetailPane(QScrollArea):
    def __init__(self, factory, theme, *, left_margin=6):
        super().__init__()
        self.factory = factory
        self.theme = theme
        self.left_margin = left_margin
        self.setWidgetResizable(True)
        self.setMinimumWidth(0)
        self.theme.style(self.viewport(), "background: %window%;")

    def show_gear(self, gear=None, decision=None, item=None, *, empty="选择一件装备查看详情"):
        previous = self.takeWidget()
        if previous is not None:
            previous.deleteLater()
        body = QWidget()
        body.setObjectName("advisorDetailBody")
        self.theme.style(body, "QWidget#advisorDetailBody { background: %window%; }")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(self.left_margin, 0, 4, 0)
        if gear is None:
            label = QLabel(empty)
            label.setWordWrap(True)
            self.theme.style(label, "color: %text_secondary%; padding: 16px;")
            layout.addWidget(label)
        else:
            layout.addWidget(self.factory(gear, decision, item))
        layout.addStretch()
        self.setWidget(body)



class QueueCardDelegate(QStyledItemDelegate):
    def __init__(self, theme, parent):
        super().__init__(parent)
        self.theme = theme

    def sizeHint(self, option, index):
        return QSize(230, 61)

    def paint(self, painter, option, index):
        title, action, tone, metric = index.data(Qt.ItemDataRole.UserRole)
        colors = self.theme.tokens
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = option.rect.adjusted(3, 3, -4, -3)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(colors["accent_text" if selected else "soft_border"]))
        painter.setBrush(QColor(colors["hero_card" if selected or hovered else "card"]))
        painter.drawRoundedRect(rect, 11, 11)
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors["accent"]))
            painter.drawRoundedRect(QRect(rect.left() + 1, rect.top() + 9, 3, rect.height() - 18), 1.5, 1.5)

        font = QFont(option.font)
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        badge_width = QFontMetrics(font).horizontalAdvance(action) + 15
        badge = QRect(rect.right() - badge_width - 10, rect.top() + 8, badge_width, 19)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors[f"badge_{tone}_bg"]))
        painter.drawRoundedRect(badge, 9, 9)
        painter.setPen(QColor(colors[f"badge_{tone}_text"]))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, action)

        font.setPixelSize(14)
        painter.setFont(font)
        title_rect = QRect(rect.left() + 10, rect.top() + 6, max(0, badge.left() - rect.left() - 16), 23)
        painter.setPen(QColor(colors["text"]))
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(font).elidedText(title, Qt.TextElideMode.ElideRight, title_rect.width()))
        font.setBold(False)
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QColor(colors["text_secondary"]))
        metric_rect = rect.adjusted(10, 29, -7, -3)
        painter.drawText(metric_rect, Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(font).elidedText(metric, Qt.TextElideMode.ElideRight, metric_rect.width()))
        painter.restore()


class StrategyPage(QWidget):
    profileUpdated = Signal(dict)
    reportReady = Signal(object)

    def __init__(self, manager, profile, get_builds, detail_factory, import_gear, export_gear, *, theme):
        super().__init__()
        self.manager = manager
        self.profile = profile
        self.get_builds = get_builds
        self.source = None
        self.job = None
        self.report = None
        self._pending = False
        self._closing = False
        self._archive = None
        self._rows = ([], [])
        self._visible_rows = []
        self._slot = None
        self._pending_item_id = None
        self._debounce = QTimer(self, singleShot=True, interval=300)
        self._debounce.timeout.connect(self.refresh)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 13, 22, 12)
        root.setSpacing(9)

        self.compact_archive = SurfaceCard(theme, tone="surface_alt", margins=8)
        compact = QHBoxLayout()
        compact.setSpacing(10)
        self.archive_line = text_label(theme, tone="text_secondary", size=13)
        self.archive_line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        compact.addWidget(self.archive_line, 1)
        self.adjust_button = QPushButton("调整参数 ▾")
        self.adjust_button.setCheckable(True)
        self.adjust_button.toggled.connect(self._show_parameters)
        compact.addWidget(self.adjust_button)
        self.summary_import = QPushButton("导入 gear.txt")
        self.summary_import.clicked.connect(import_gear)
        compact.addWidget(self.summary_import)
        self.compact_archive.body.addLayout(compact)
        root.addWidget(self.compact_archive)

        self.parameters = QWidget()
        flow = QHBoxLayout(self.parameters)
        flow.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.parameters)

        archive = SurfaceCard(theme, margins=12)
        source_layout = archive.body
        source_layout.addWidget(SectionHeader(theme, "存档", size=16))
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        source_layout.addWidget(self.summary)
        self.import_button = QPushButton("导入 gear.txt")
        self.import_button.clicked.connect(import_gear)
        self.offline_export = QPushButton("离线导出")
        self.offline_export.clicked.connect(export_gear)
        self.html_button = QPushButton("导出 HTML")
        self.html_button.setEnabled(False)
        self.html_button.clicked.connect(self._export_html)
        source_layout.addWidget(self.import_button)
        tools = QHBoxLayout()
        tools.addWidget(self.offline_export)
        tools.addWidget(self.html_button)
        source_layout.addLayout(tools)
        source_layout.addStretch()
        flow.addWidget(archive, 1)

        target = SurfaceCard(theme, margins=12)
        target.body.addWidget(SectionHeader(theme, "目标", size=16))
        form = QFormLayout()
        target.body.addLayout(form)
        target.body.addStretch()
        modes = QHBoxLayout()
        self.modes = {mode: QCheckBox(mode) for mode in PLAY_MODES}
        for check in self.modes.values():
            modes.addWidget(check)
        modes.addStretch()
        form.addRow(modes)
        self.goal = QComboBox()
        self.stage = QComboBox()
        meta = profile["meta"]
        for control, labels, selected in ((self.goal, GOAL_LABELS, meta["goal_mode"]),
                                          (self.stage, STAGE_LABELS, meta["stage_preset"])):
            for key, title in labels.items():
                control.addItem(title, key)
            control.setCurrentIndex(control.findData(selected))
        for mode, check in self.modes.items():
            check.setChecked(mode in meta["modes"])
            check.toggled.connect(self._target_changed)
        form.addRow("强化偏好", self.goal)
        form.addRow("阶段预设", self.stage)
        self.pool_supply = QComboBox()
        self.pool_supply.setAccessibleName("材料宽裕度")
        for key, title in SUPPLY_OPTIONS.items():
            self.pool_supply.addItem(title, key)
        supply = global_pool_supply(meta.get("pool_supply"))
        self.pool_supply.setCurrentIndex(self.pool_supply.findData(supply))
        self.pool_supply.currentIndexChanged.connect(self._target_changed)
        form.addRow("材料宽裕度", self.pool_supply)
        flow.addWidget(target, 1)
        self.goal.currentIndexChanged.connect(self._target_changed)
        self.stage.currentIndexChanged.connect(self._target_changed)

        self.shortages = QLabel("优先补位：导入存档后显示")
        self.shortages.setWordWrap(True)
        theme.style(self.shortages, "color: %accent_text%; background: %accent_soft%; border-radius: 6px; padding: 5px 9px;")
        root.addWidget(self.shortages)
        progress_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.cancel = QPushButton("取消")
        self.cancel.clicked.connect(self._cancel)
        self.progress.hide()
        self.cancel.hide()
        progress_row.addWidget(self.progress, 1)
        progress_row.addWidget(self.cancel)
        self.update_notice = text_label(theme, tone="accent_text", size=12)
        self.update_notice.hide()
        self._notice_timer = QTimer(self, singleShot=True, interval=2000)
        self._notice_timer.timeout.connect(self.update_notice.hide)
        progress_row.addStretch()
        progress_row.addWidget(self.update_notice)
        root.addLayout(progress_row)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        theme.style(self.status, "color: %text_secondary%; font-size: 13px; padding-left: 9px;")
        self.status.hide()
        root.addWidget(self.status)

        results = QSplitter(Qt.Orientation.Horizontal)
        results.setHandleWidth(10)
        results.setChildrenCollapsible(False)
        queue = QWidget()
        queue.setMinimumWidth(300)
        left = QVBoxLayout(queue)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(7)
        self.tabs = QTabBar()
        self.tabs.setObjectName("queueTabs")
        theme.style(self.tabs, """
            QTabBar#queueTabs::tab {
                margin: 1px 2px 4px; padding: 6px 7px; border: 1px solid transparent;
                border-radius: 12px; background: %surface_alt%; color: %text_secondary%;
            }
            QTabBar#queueTabs::tab:selected {
                background: %accent_soft%; color: %accent_text%; border-color: %soft_border%; font-weight: 700;
            }
            QTabBar#queueTabs::tab:hover:!selected { color: %text%; background: %control_hover%; }
        """)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setExpanding(True)
        for title in QUEUE_TABS:
            self.tabs.addTab(title)
        self.tabs.currentChanged.connect(self._switch_queue)
        left.addWidget(self.tabs)

        filters = QGridLayout()
        filters.setSpacing(4)
        self.slot_buttons = {}
        slots = QButtonGroup(self)
        for index, slot in enumerate((None, *SLOTS)):
            button = QPushButton("全部" if slot is None else SLOT_NAMES[slot])
            button.setObjectName("queueSlot")
            button.setCheckable(True)
            button.setMinimumWidth(0)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            theme.style(button, """
                QPushButton#queueSlot {
                    border: 1px solid %soft_border%; border-radius: 12px; padding: 4px;
                    background: %surface_alt%; color: %text_secondary%; font-size: 13px;
                }
                QPushButton#queueSlot:hover { background: %control_hover%; color: %text%; }
                QPushButton#queueSlot:checked { background: %accent_soft%; color: %accent_text%; font-weight: 700; }
            """)
            slots.addButton(button)
            button.clicked.connect(lambda _checked, selected=slot: self._filter_slot(selected))
            self.slot_buttons[slot] = button
            row, col = (0, index) if index < 4 else (1, index - 3)
            filters.addWidget(button, row, col)
            filters.setColumnStretch(col, 1)
        self.slot_buttons[None].setChecked(True)
        left.addLayout(filters)

        self.listing = QListWidget()
        self.listing.setMouseTracking(True)
        self.listing.setItemDelegate(QueueCardDelegate(theme, self.listing))
        self.listing.currentRowChanged.connect(self._show_selected)
        left.addWidget(self.listing, 1)
        results.addWidget(queue)
        self.detail = GearDetailPane(detail_factory, theme, left_margin=12)
        self.detail.show_gear(empty="导入存档后，这里显示强化建议和英雄推荐")
        results.addWidget(self.detail)
        results.setStretchFactor(1, 1)
        results.setSizes([335, 515])
        root.addWidget(results, 1)
        self.set_archive(None)
        self._render_queue()

    def set_archive(self, inventory):
        previously_imported = self._archive is not None
        self._archive = inventory
        self.compact_archive.setVisible(inventory is not None)
        if inventory is None or not previously_imported:
            self.adjust_button.setChecked(False)
        self._show_parameters(self.adjust_button.isChecked())
        self._update_summary()

    def _show_parameters(self, expanded):
        self.parameters.setVisible(expanded or self._archive is None)
        self.adjust_button.setText("收起参数 ▴" if expanded else "调整参数 ▾")

    def _update_summary(self):
        if self._archive is None:
            self.summary.setText("尚未导入 Fribbels 存档")
            self.summary.setToolTip("")
            return
        snapshot = self._archive.snapshot
        source = snapshot.get("source_path", snapshot["source"])
        count = f"{len(self._archive.items):,} 件"
        meta = self.profile["meta"]
        updated = None
        if meta.get("gear_path") and Path(meta["gear_path"]) == Path(source) and meta.get("updated_at"):
            updated = datetime.fromisoformat(meta["updated_at"]).astimezone().strftime("%m-%d %H:%M")
        self.summary.setText(f"已导入 {count}\n" + (f"清单更新于 {updated}" if updated else "清单待更新"))
        self.summary.setToolTip(source)
        modes = "/".join(mode for mode, check in self.modes.items() if check.isChecked()) or "未选玩法"
        supply = supply_summary(self._selected_supply())
        self.archive_line.setText(f"{count} · {updated or '清单待更新'} · {modes} · {self.goal.currentText()} · {supply}")
        self.archive_line.setToolTip(f"{snapshot['source']}\n{self.archive_line.text()}")

    def set_source(self, path, *, replaced=False):
        self.source = Path(path)
        if replaced:
            self._set_report(None)
            self.reportReady.emit(None)
        self.refresh()

    def show_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _selected_supply(self):
        return self.pool_supply.currentData()

    def _target_changed(self):
        self._update_summary()
        self._schedule()

    def _schedule(self):
        if self.job is not None:
            self._pending = True
            self.job.requestInterruption()
        self._debounce.start()

    def refresh(self):
        self._debounce.stop()
        if self._closing:
            return
        if self.job is not None:
            self._pending = True
            self.job.requestInterruption()
            return
        self._pending = False
        modes = [mode for mode, check in self.modes.items() if check.isChecked()]
        if not modes:
            self.show_status("至少勾选一种目标玩法；当前建议保持不变。")
            return
        stage, goal = self.stage.currentData(), self.goal.currentData()
        supply = self._selected_supply()
        budgets = budgets_for_supply(stage, supply)
        builds = self.get_builds()
        path = self.source
        if path is None:
            try:
                preset = build_preset_profile(stage, modes, goal, builds, pool_supply=supply)
                preset["meta"]["planning_budgets"] = budgets
                self._publish(preset)
            except (OSError, ValueError) as error:
                self.show_status(f"未能保存目标：{error}")
            else:
                self.show_status("导入存档后可按账号库存生成清单。")
                self._updated_notice("目标已更新")
            return

        def work(progress):
            return build_profile_from_gear_txt(path, builds, modes, goal, progress,
                                               stage_preset=stage, budgets=budgets, pool_supply=supply)

        self.job = StrategyWorker(work, self)
        self.job.progress.connect(self._show_progress)
        self.job.finished.connect(self._finish)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.show_status("正在校准账号水线与强化清单…")
        self.job.start()

    def _show_progress(self, done, total):
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def _cancel(self):
        self._pending = False
        self._debounce.stop()
        if self.job is not None:
            self.job.requestInterruption()
            self.cancel.setEnabled(False)

    def shutdown(self):
        self._closing = True
        self._cancel()
        if self.job is not None:
            self.job.wait()

    def _finish(self):
        job = self.job
        self.job = None
        job.deleteLater()
        self.progress.hide()
        self.cancel.hide()
        if self._closing:
            return
        if self._pending:
            if not self._debounce.isActive():
                self.refresh()
            return
        if job.isInterruptionRequested():
            self.show_status("已取消，保留上次生效的建议。")
        elif job.error:
            self.show_status(f"清单刷新失败：{job.error}")
        elif job.result:
            profile, report = job.result
            try:
                self._publish(profile)
            except OSError as error:
                self.show_status(f"未能保存校准结果：{error}")
                return
            self._set_report(report)
            self.reportReady.emit(report)
            self._update_summary()
            self._updated_notice("已更新清单")
            self.show_status(f"{supply_summary(profile['meta']['pool_supply'])} · 推荐 {len(report['recommended'])} 件")

    def _updated_notice(self, message):
        self.update_notice.setText(message)
        self.update_notice.show()
        self._notice_timer.start()

    def _publish(self, profile):
        self.profile = self.manager.save(profile)
        self.profileUpdated.emit(self.profile)

    def _set_report(self, report):
        current = self.listing.currentRow()
        item_id = self._pending_item_id
        if item_id is None and current >= 0:
            item_id = self._visible_rows[current]["queue_id"]
        self.report = report
        self.html_button.setEnabled(bool(report))
        self._rows = (report["recommended"], sorted(report["unfinished"], key=priority_key)) if report else ([], [])
        gaps = []
        by_set = defaultdict(list)
        if report:
            for entry in report["shortages"][:3]:
                gaps.append(f"{VALID_SETS[entry['set']]} {SLOT_NAMES[entry['slot']]}（{entry['band']}）")
            speed = self.profile["category_slot_gaps"].get("一速|Helmet", {})
            if speed.get("gap", 0):
                gaps.append("一速 头盔")
            for entry in shortage_summary(self.profile, len(self.profile["set_slot_gaps"])):
                by_set[VALID_SETS[entry["set"]]].append(
                    f"{SLOT_NAMES[entry['slot']]} {entry['supply_at_meta']}/{entry['demand_k']:g}")
        self.shortages.setText("优先补位：" + (" · ".join(gaps) or
                             ("当前没有待补位短板" if report else "导入存档后显示")))
        self.shortages.setToolTip(
            "达标件数 / 目标件数<br>" +
            "<br>".join(f"<b>{name}</b>　{' · '.join(parts)}" for name, parts in by_set.items())
            if by_set else "")
        for tab, (rows, title) in enumerate(zip(self._rows, QUEUE_TABS)):
            self.tabs.setTabText(tab, f"{title} {len(rows)}")
        self._render_queue(item_id, requested=self._pending_item_id is not None)
        if report:
            self._pending_item_id = None

    def open_queue(self, slot=None, item_id=None, unfinished=False):
        self._slot = slot
        self._pending_item_id = item_id if self.report is None else None
        with QSignalBlocker(self.tabs):
            self.tabs.setCurrentIndex(int(unfinished))
        self._render_queue(item_id, requested=item_id is not None)

    def _filter_slot(self, slot):
        self._slot = slot
        self._switch_queue()

    def _switch_queue(self):
        self._pending_item_id = None
        self._render_queue()

    def _render_queue(self, item_id=None, *, requested=False):
        rows = self._rows[self.tabs.currentIndex()]
        counts = Counter(row["slot"] for row in rows)
        for slot, button in self.slot_buttons.items():
            name = "全部" if slot is None else SLOT_NAMES[slot]
            count = len(rows) if slot is None else counts[slot]
            button.setText(f"{name} {count}")
        self.slot_buttons[self._slot].setChecked(True)
        self._visible_rows = [row for row in rows if self._slot is None or row["slot"] == self._slot]
        match = None
        with QSignalBlocker(self.listing):
            self.listing.clear()
            for index, row in enumerate(self._visible_rows):
                decision = row["decision"]
                gear_title = gear_label(row)
                if not decision:
                    action, tone, metric = NO_ENHANCEMENT_ADVICE, "neutral", roi_unavailable_reason(row["gear"])
                else:
                    action, tone = decision_badge(decision)
                    if tone == "speed":
                        speed = decision["speed"]
                        metric = ("先试一档 · 没跳速就停" if speed.get("probe_only") else
                                  f"先试一档 · 冲 {speed['goal_speed']} 速")
                    elif decision["code"] in CONTINUE_CODES:
                        metric = f"达标 {decision['p_gate']:.0%}"
                        if decision["set_band"] in ("极缺", "偏紧", "少量缺口"):
                            metric += " · 补短板"
                    else:
                        metric = decision["reason"]
                item = QListWidgetItem(f"{gear_title} · {action}\n{metric}")
                item.setData(Qt.ItemDataRole.UserRole, (gear_title, action, tone, metric))
                item.setToolTip(item.text())
                self.listing.addItem(item)
                if item_id is not None and row["queue_id"] == item_id:
                    match = index
            missing_pick = requested and self.report is not None and match is None
            if match is not None:
                index = match
            else:
                index = 0 if self._visible_rows and not missing_pick else -1
            self.listing.setCurrentRow(index)
        if missing_pick:
            self.detail.show_gear(empty="这件装备不在本轮清单中，可选择同部位的其他装备。")
            return
        if match is not None:
            self.listing.scrollToItem(self.listing.item(match), QAbstractItemView.ScrollHint.PositionAtCenter)
        self._show_selected(index)

    def _show_selected(self, index):
        if index < 0:
            if self.report:
                empty = "当前部位没有候选" if self._slot else "本组没有候选"
            elif self.source is not None or self._archive is not None:
                empty = "清单生成后，这里显示装备详情"
            else:
                empty = "导入存档后，这里显示装备详情"
            self.detail.show_gear(empty=empty)
            return
        row = self._visible_rows[index]
        if row["decision"] is None:
            row = {**row, "roi_unavailable": roi_unavailable_reason(row["gear"])}
        self.detail.show_gear(row["gear"], row["decision"], row)

    def _export_html(self):
        if self.report is None:
            return
        try:
            folder = self.manager.path.parent / "reports" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            (path,) = export_report(self.report, folder, ("html",))
        except OSError as error:
            self.show_status(f"无法导出 HTML：{error}")
        else:
            self.show_status(f"已导出：{path}")
