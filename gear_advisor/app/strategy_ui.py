"""In-app enhancement queue for the account's next material budget."""

from collections import defaultdict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QListWidget, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QTabWidget, QVBoxLayout, QWidget,
)

from src.account_profile import POOLS, SLOT_NAMES, build_profile_from_gear_txt, build_preset_profile, shortage_summary
from src.roi_report import POOL_NAMES, estimated_budgets, export_report, gear_label
from src.schema import PLAY_MODES, VALID_SETS

from .advice import decision_headline

STAGE_LABELS = {
    "starter_pve": "开荒 · PVE", "mid_gvg": "发展期 · GVG",
    "late_pvp": "成熟账号 · PVP", "endgame_rta": "终局 · RTA",
}
GOAL_LABELS = {"balanced": "均衡", "breadth": "全员配齐", "ceiling": "主力拔尖"}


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
    def __init__(self, factory, theme):
        super().__init__()
        self.factory = factory
        self.theme = theme
        self.setWidgetResizable(True)
        self.setMinimumWidth(0)

    def show_gear(self, gear=None, decision=None, item=None, *, empty="选择一件装备查看详情"):
        previous = self.takeWidget()
        if previous is not None:
            previous.deleteLater()
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(6, 0, 4, 0)
        if gear is None:
            label = QLabel(empty)
            label.setWordWrap(True)
            self.theme.style(label, "color: %text_secondary%; padding: 16px;")
            layout.addWidget(label)
        else:
            layout.addWidget(self.factory(gear, decision, item))
        layout.addStretch()
        self.setWidget(body)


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
        self._rows = []
        self._debounce = QTimer(self, singleShot=True, interval=300)
        self._debounce.timeout.connect(self.refresh)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        flow = QHBoxLayout()
        root.addLayout(flow)

        archive = QGroupBox("存档")
        source_layout = QVBoxLayout(archive)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        source_layout.addWidget(self.summary)
        self.import_button = QPushButton("导入 gear.txt")
        self.import_button.clicked.connect(import_gear)
        self.offline_export = QPushButton("离线导出")
        self.offline_export.clicked.connect(export_gear)
        source_layout.addWidget(self.import_button)
        source_layout.addWidget(self.offline_export)
        source_layout.addStretch()
        flow.addWidget(archive, 1)

        target = QGroupBox("目标")
        form = QFormLayout(target)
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
        flow.addWidget(target, 1)

        budget = QGroupBox("预算")
        form = QFormLayout(budget)
        note = QLabel("填可把几件装备强到 +15 的材料量")
        note.setWordWrap(True)
        tooltip = "1 份 = 将一件 Lv85 装备从 +0 强到 +15 的经验。半份填 0.5；两类材料分开计算。"
        note.setToolTip(tooltip)
        form.addRow(note)
        self.budgets = {pool: QDoubleSpinBox() for pool in POOLS}
        for pool, spin in self.budgets.items():
            spin.setRange(0, 10000)
            spin.setDecimals(2)
            spin.setSingleStep(.25)
            spin.setKeyboardTracking(False)
            spin.setToolTip(tooltip)
            form.addRow(POOL_NAMES[pool], spin)
        defaults = estimated_budgets(profile)
        for pool, spin in self.budgets.items():
            spin.setValue(meta.get("planning_budgets", defaults)[pool])
            spin.valueChanged.connect(self._schedule)
        self.html_button = QPushButton("导出 HTML")
        self.html_button.setEnabled(False)
        self.html_button.clicked.connect(self._export_html)
        self.reset_budget = QPushButton("用阶段预算")
        self.reset_budget.clicked.connect(self._reset_budgets)
        tools = QHBoxLayout()
        tools.addWidget(self.reset_budget)
        tools.addWidget(self.html_button)
        form.addRow(tools)
        flow.addWidget(budget, 1)
        self.goal.currentIndexChanged.connect(self._target_changed)
        self.stage.currentIndexChanged.connect(self._stage_changed)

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
        root.addLayout(progress_row)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        theme.style(self.status, "color: %text_secondary%; font-size: 13px;")
        self.status.hide()
        root.addWidget(self.status)

        results = QSplitter(Qt.Orientation.Horizontal)
        self.tabs = QTabWidget()
        self.lists = []
        for title in ("装备石必点", "饰品石必点", "半成品止损"):
            listing = QListWidget()
            listing.currentRowChanged.connect(self._show_selected)
            self.lists.append(listing)
            self.tabs.addTab(listing, title)
        self.tabs.currentChanged.connect(self._select_first)
        results.addWidget(self.tabs)
        self.detail = GearDetailPane(detail_factory, theme)
        self.detail.show_gear(empty="导入存档后，这里显示强化建议和英雄推荐")
        results.addWidget(self.detail)
        results.setStretchFactor(1, 1)
        results.setSizes([360, 490])
        root.addWidget(results, 1)
        self.set_archive(None)

    def set_archive(self, inventory):
        if inventory is None:
            self.summary.setText("尚未导入 Fribbels 存档")
        else:
            snap = inventory.snapshot
            self.summary.setText(f"已导入 {len(inventory.items)} 件\n{snap['source']}")
            self.summary.setToolTip(snap.get("source_path", snap["source"]))
        self._update_summary()

    def _update_summary(self):
        meta = self.profile["meta"]
        if not self.report or not self.source or not meta.get("updated_at"):
            return
        updated = datetime.fromisoformat(meta["updated_at"]).astimezone().strftime("%m-%d %H:%M")
        self.summary.setText(f"已导入 {meta['gear_count']} 件\n清单更新于 {updated}")
        self.summary.setToolTip(str(self.source))

    def set_source(self, path, *, replaced=False):
        path = Path(path)
        if path != self.source or replaced:
            self.source = path
            self.report = None
            self.reportReady.emit(None)
            self._set_report(None)
        self.refresh()

    def show_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _stage_changed(self):
        self._reset_budgets()

    def _reset_budgets(self):
        selected = {"meta": {"stage_preset": self.stage.currentData()}}
        for pool, value in estimated_budgets(selected).items():
            self.budgets[pool].setValue(value)
        self._schedule()

    def _target_changed(self):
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
        budgets = {pool: spin.value() for pool, spin in self.budgets.items()}
        builds = self.get_builds()
        path = self.source
        if path is None:
            try:
                preset = build_preset_profile(stage, modes, goal, builds)
                preset["meta"]["planning_budgets"] = budgets
                self._publish(preset)
            except (OSError, ValueError) as error:
                self.show_status(f"未能保存目标：{error}")
            else:
                self.show_status("目标已生效。导入存档后可按账号库存生成清单。")
            return

        def work(progress):
            return build_profile_from_gear_txt(path, builds, modes, goal, progress,
                                               stage_preset=stage, budgets=budgets)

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
            self.show_status(" · ".join(
                f"{pool['name']}池线 {pool['pool_line']:.2f} / 下档用量 {pool['next_spend']:g} 份"
                for pool in report["pools"].values()))

    def _publish(self, profile):
        self.profile = self.manager.save(profile)
        self.profileUpdated.emit(self.profile)

    def _set_report(self, report):
        self.report = report
        self.html_button.setEnabled(bool(report))
        self._rows = ([report["pools"][pool]["selected"] for pool in POOLS] +
                      [report["unfinished"]]) if report else [[], [], []]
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
        for tab, (listing, rows, title) in enumerate(zip(self.lists, self._rows,
                                      ("装备石必点", "饰品石必点", "半成品止损"))):
            listing.blockSignals(True)
            listing.clear()
            for row in rows:
                decision = row["decision"]
                label = (f"{decision_headline(decision)} · ROI {decision['roi']:.2f}"
                         if decision else "保留 · 词条不完整或超出模型")
                listing.addItem(f"{gear_label(row)}\n{label}")
            listing.blockSignals(False)
            self.tabs.setTabText(tab, f"{title} {len(rows)}" if report else title)
        self._select_first(self.tabs.currentIndex())

    def _select_first(self, tab):
        listing = self.lists[tab]
        if listing.count() and listing.currentRow() < 0:
            listing.setCurrentRow(0)
        else:
            self._show_selected(listing.currentRow())

    def _show_selected(self, index):
        if not self._rows or index < 0:
            self.detail.show_gear(empty="本组没有候选" if self.report else "导入存档后，这里显示装备详情")
            return
        row = self._rows[self.tabs.currentIndex()][index]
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
