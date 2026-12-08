"""Account waterlines and the desktop workflow for one-step enhancement budgets."""

from collections import defaultdict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from src.account_profile import POOLS, SLOT_NAMES, build_profile_from_gear_txt, shortage_summary
from src.roi_report import POOL_NAMES, export_report, gear_label
from src.schema import PLAY_MODES, VALID_SETS

STRATEGY_TAB = 4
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
        except Exception as exc:
            self.error = str(exc)


class StrategyPage(QWidget):
    profileUpdated = Signal(dict)
    idle = Signal()

    def __init__(self, cfg, updater, parent=None, *, theme):
        super().__init__(parent)
        self.updater = updater
        self.profile = None
        self.manager = None
        self.job = None
        self._completed = None
        self._accept_after_calibration = None
        root = QVBoxLayout(self)
        root.setSpacing(10)
        self.settings = QGroupBox("评估目标")
        form = QFormLayout(self.settings)
        self.enabled = QCheckBox("按账号缺口给出续强与止损建议")
        self.enabled.setChecked(cfg.use_roi_engine)
        form.addRow(self.enabled)
        modes = QHBoxLayout()
        self.modes = {mode: QCheckBox(mode) for mode in PLAY_MODES}
        for check in self.modes.values():
            modes.addWidget(check)
        modes.addStretch()
        form.addRow("目标玩法", modes)
        self.goal = QComboBox()
        self.stage = QComboBox()
        for key, title in GOAL_LABELS.items():
            self.goal.addItem(title, key)
        for key, title in STAGE_LABELS.items():
            self.stage.addItem(title, key)
        form.addRow("强化偏好", self.goal)
        form.addRow("阶段预设", self.stage)
        root.addWidget(self.settings)
        self._set_preferences(cfg.account_stage, cfg.target_modes, cfg.goal_mode)

        self.active = QGroupBox("当前水线")
        current = QVBoxLayout(self.active)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        current.addWidget(self.summary)
        buttons = QHBoxLayout()
        self.import_button = QPushButton("导入 Fribbels gear.txt 自动校准")
        self.import_button.setObjectName("accentBtn")
        self.import_button.clicked.connect(self.import_profile)
        self.reset_button = QPushButton("恢复预设")
        self.reset_button.clicked.connect(self.reset_profile)
        for button in (self.import_button, self.reset_button):
            buttons.addWidget(button)
        buttons.addStretch()
        current.addLayout(buttons)
        root.addWidget(self.active)

        self.planner = QGroupBox("本轮强化清单")
        plan = QVBoxLayout(self.planner)
        self.manual = QCheckBox("按实际可用预算生成清单（+0→+15 的经验等价份）")
        plan.addWidget(self.manual)
        budgets = QHBoxLayout()
        self.budgets = {pool: QDoubleSpinBox() for pool in POOLS}
        for pool, spin in self.budgets.items():
            spin.setRange(0, 10000)
            spin.setDecimals(3)
            spin.setSingleStep(.25)
            spin.setEnabled(False)
            self.manual.toggled.connect(spin.setEnabled)
            budgets.addWidget(QLabel(POOL_NAMES[pool]))
            budgets.addWidget(spin)
        budgets.addStretch()
        plan.addLayout(budgets)
        self.report_button = QPushButton("生成当前背包 ROI 强化清单")
        self.report_button.clicked.connect(self.generate_report)
        plan.addWidget(self.report_button)
        root.addWidget(self.planner)
        self.progress = QProgressBar()
        self.progress.hide()
        root.addWidget(self.progress)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        theme.style(self.status, "color: %accent_text%;")
        root.addWidget(self.status)
        root.addStretch()

    def use_profile(self, manager, profile, error=""):
        self.manager = manager
        self.profile = profile
        meta = profile["meta"]
        self._set_preferences(meta["stage_preset"], meta["modes"], meta["goal_mode"])
        self._refresh_summary()
        if error:
            self.status.setText(error)

    def _set_preferences(self, stage, modes, goal):
        for mode, check in self.modes.items():
            check.setChecked(mode in modes)
        self.goal.setCurrentIndex(max(0, self.goal.findData(goal)))
        self.stage.setCurrentIndex(max(0, self.stage.findData(stage)))

    def preferences(self):
        return (self.stage.currentData(), [mode for mode, box in self.modes.items() if box.isChecked()],
                self.goal.currentData())

    def _refresh_summary(self):
        meta = self.profile["meta"]
        imported = meta["source"] == "gear_txt"
        basis = f"已导入 {meta['gear_count']} 件 · +15 {meta['finished_count']} 件 · 半成品 {meta['partial_count']} 件" if imported else STAGE_LABELS[meta["stage_preset"]]
        lines = [f"{basis}  |  {' / '.join(meta['modes'])} · {GOAL_LABELS[meta['goal_mode']]}",
                 "  ·  ".join(f"{POOL_NAMES[key]}池线 {self.profile['pool_lambda'][key]:.2f}" for key in POOLS)]
        if imported:
            by_set = defaultdict(list)
            for gap in shortage_summary(self.profile):
                by_set[VALID_SETS[gap["set"]], gap["band"]].append(SLOT_NAMES[gap["slot"]])
            gaps = "；".join(f"{name} {'、'.join(slots)}（{band}）" for (name, band), slots in by_set.items())
            lines.extend(["池线以库存推定，未读取实际材料余额。", f"优先补位：{gaps or '当前没有待补位短板'}"])
        else:
            lines.append("未校准背包；按阶段预设评估单件。")
        self.summary.setText("\n".join(lines))
        self.report_button.setEnabled(imported)

    def _select_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 Fribbels 装备存档", str(self.updater.root / "data"),
                                              "Fribbels 存档 (*.txt *.json);;所有文件 (*)")
        return Path(path) if path else None

    def import_profile(self):
        if not self.preferences()[1]:
            self.status.setText("至少勾选一种目标玩法。")
            return
        path = self._select_file()
        if path:
            self._calibrate(path)

    def _calibrate(self, path, after=None, *, report_only=False):
        stage, modes, goal = self.preferences()
        if not modes:
            self.status.setText("至少勾选一种目标玩法。")
            return
        budgets = {pool: spin.value() for pool, spin in self.budgets.items()} if report_only and self.manual.isChecked() else None
        builds = self.updater.load_dist()["builds"]
        self._accept_after_calibration = after

        def work(progress):
            profile, report = build_profile_from_gear_txt(path, builds, modes, goal, progress,
                                                          stage_preset=stage, budgets=budgets)
            if report_only:
                folder = self.updater.root / "data" / "reports" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                export_report(report, folder)
                return report, folder
            return profile, report

        self._start(work, self._report_complete if report_only else self._calibration_complete)

    def _start(self, work, complete):
        self._completed = complete
        self.job = StrategyWorker(work, self)
        self.job.progress.connect(self._show_progress)
        self.job.finished.connect(self._finish)
        for section in (self.settings, self.active, self.planner):
            section.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.setText("正在分析装备和两套强化石池…")
        self.job.start()

    def _show_progress(self, done, total):
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def _finish(self):
        job = self.job
        self.job = None
        self.progress.hide()
        for section in (self.settings, self.active, self.planner):
            section.setEnabled(True)
        if job.isInterruptionRequested():
            self.status.setText("已取消，保留此前生效的画像。")
        elif job.error:
            self.status.setText(f"未完成：{job.error}")
        elif job.result:
            try:
                self._completed(*job.result)
            except OSError as exc:
                self.status.setText(f"未能保存：{exc}")
        job.deleteLater()
        self.idle.emit()

    def _publish(self, profile):
        self.profile = profile
        self._refresh_summary()
        self.profileUpdated.emit(profile)

    def _calibration_complete(self, profile, report):
        self._publish(self.manager.save(profile))
        head = [gear_label(pool["selected"][0]) for pool in report["pools"].values() if pool["selected"]]
        self.status.setText("校准已生效。" + (f"  首选：{'；'.join(head)}" if head else " 当前没有满足池线的候选。"))
        if self._accept_after_calibration:
            self._accept_after_calibration()

    def reset_profile(self):
        stage, modes, goal = self.preferences()
        if not modes:
            self.status.setText("至少勾选一种目标玩法。")
            return False
        try:
            self._publish(self.manager.reset_to_preset(stage, modes, goal, self.updater.load_dist()["builds"]))
        except OSError as exc:
            self.status.setText(f"未能保存：{exc}")
            return False
        self.status.setText("已恢复阶段预设。装备库不受影响。")
        return True

    def apply_preferences(self, accepted):
        if self.job is not None:
            return
        stage, modes, goal = self.preferences()
        meta = self.profile["meta"]
        if not modes:
            self.status.setText("至少勾选一种目标玩法。")
        elif (stage, modes, goal) == (meta["stage_preset"], meta["modes"], meta["goal_mode"]):
            accepted()
        elif meta["source"] == "gear_txt":
            self._calibrate(Path(meta["gear_path"]), after=accepted)
        elif self.reset_profile():
            accepted()

    def generate_report(self):
        if self.profile["meta"]["source"] == "gear_txt":
            self._calibrate(Path(self.profile["meta"]["gear_path"]), report_only=True)

    def _report_complete(self, report, folder):
        names = " · ".join(f"{pool['name']} {len(pool['selected'])} 件" for pool in report["pools"].values())
        self.status.setText(f"已导出 HTML / Markdown · {names} · 半成品 {len(report['unfinished'])} 件\n{folder}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
