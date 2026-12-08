"""Desktop controls for the offline exporter and scored inventory."""

import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QProcess, QTemporaryDir, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QSplitter, QTableView, QVBoxLayout, QWidget,
)

from src.account_profile import SLOT_NAMES
from src.gs_engine import STAT_CN
from src.inventory import appearance_key, build_inventory
from src.schema import VALID_SETS
from src.stopping_engine import roi_unavailable_reason

from .advice import NO_ENHANCEMENT_ADVICE, advice_copy
from .strategy_ui import GearDetailPane


class InventoryWorker(QThread):
    progress = Signal(int, int)

    def __init__(self, source, library, tier, destination, parent):
        super().__init__(parent)
        self.source = source
        self.library = library
        self.tier = tier
        self.destination = destination
        self.inventory = None
        self.error = ""

    def _progress(self, done, total):
        if self.isInterruptionRequested():
            raise InterruptedError
        self.progress.emit(done, total)

    def run(self):
        try:
            self.inventory = build_inventory(
                self.source, self.library, self.tier, self.destination, self._progress,
            )
        except InterruptedError:
            return
        except Exception as error:
            self.error = str(error)


class GearExportDialog(QDialog):
    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.setWindowTitle("离线导出装备")
        self.setMinimumWidth(430)
        self.saved_path = None
        self._stderr = bytearray()
        self._cancelling = False
        self._temp = QTemporaryDir()
        self._control = Path(self._temp.path()) / "command"
        self._runner = QProcess(self)
        self._runner.readyReadStandardError.connect(self._read_status)
        self._runner.finished.connect(self._finished)
        self._runner.errorOccurred.connect(self._process_error)

        layout = QVBoxLayout(self)
        steps = QLabel("退出 Windows 原生版游戏，保持电脑端 UU 加速。\n"
                       "开始扫描后重新进大厅。需要保管室装备时，先打开一次保管室。")
        steps.setWordWrap(True)
        layout.addWidget(steps)
        self.status = QLabel("等待开始")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch()
        self.start_button = QPushButton("开始扫描")
        self.finish_button = QPushButton("结束并导出")
        self.cancel_button = QPushButton("取消")
        self.finish_button.setEnabled(False)
        self.start_button.clicked.connect(self._start)
        self.finish_button.clicked.connect(lambda: self._command("finish", "正在解析并保存装备…"))
        self.cancel_button.clicked.connect(self.reject)
        for button in (self.start_button, self.finish_button, self.cancel_button):
            row.addWidget(button)
        layout.addLayout(row)

        self._launcher = root / "scripts" / "uu_gear_export" / "launch.ps1"
        self._output = root / "data"
        if sys.platform != "win32" or not self._launcher.is_file() or not self._temp.isValid():
            self.status.setText("当前环境缺少 Windows 离线导出组件。可以直接导入已有存档。")
            self.start_button.setEnabled(False)

    def _start(self):
        self._control.unlink(missing_ok=True)
        self._stderr.clear()
        self.status.setText("正在启动离线扫描…")
        self.start_button.setEnabled(False)
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        args = [
            "-NoProfile", "-NonInteractive", "-File", str(self._launcher),
            "-OutputDirectory", str(self._output), "-ControlFile", str(self._control), "-JsonResult",
        ]
        if not getattr(sys, "frozen", False):
            args.extend(("-PythonPath", sys.executable))
        self._runner.start(str(powershell), args)

    def _read_status(self):
        self._stderr.extend(bytes(self._runner.readAllStandardError()))
        if "扫描已就绪" in self._stderr.decode("utf-8", errors="replace") and not self._control.exists():
            self.status.setText("扫描已就绪。现在启动游戏，进大厅后点击「结束并导出」。")
            self.finish_button.setEnabled(True)

    def _command(self, command, status):
        try:
            pending = self._control.with_suffix(".tmp")
            pending.write_text(command, encoding="ascii")
            pending.replace(self._control)
        except OSError as error:
            self.status.setText(str(error))
            return False
        self.finish_button.setEnabled(False)
        self.status.setText(status)
        return True

    def reject(self):
        if self._runner.state() == QProcess.ProcessState.NotRunning:
            super().reject()
        elif self._command("cancel", "正在结束扫描…"):
            self._cancelling = True
            self.cancel_button.setEnabled(False)

    def _process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.start_button.setEnabled(True)
            self.status.setText(self._runner.errorString())

    def _finished(self, code, _status):
        self._read_status()
        self.finish_button.setEnabled(False)
        if self._cancelling:
            super().reject()
            return
        self.start_button.setEnabled(True)
        if code == 0:
            output = bytes(self._runner.readAllStandardOutput()).decode("utf-8", errors="replace")
            try:
                self.saved_path = Path(json.loads(output)["path"])
            except (KeyError, TypeError, ValueError):
                self.status.setText("导出器没有返回文件路径，请检查 data 文件夹。")
                return
            self.accept()
        else:
            message = self._stderr.decode("utf-8", errors="replace").strip().splitlines()
            self.status.setText(message[-1] if message else f"导出失败（{code}）")


class InventoryPage(QWidget):
    def __init__(self, detail_factory, *, theme):
        super().__init__()
        self.inventory = None
        self.report = None
        self._decisions = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 13, 22, 12)
        root.setSpacing(9)
        filters = QHBoxLayout()
        self.slot = QComboBox()
        self.set_filter = QComboBox()
        self.stage = QComboBox()
        for control, title, options in (
            (self.slot, "全部部位", SLOT_NAMES.items()),
            (self.set_filter, "全部套装", VALID_SETS.items()),
            (self.stage, "全部强化阶段", ((0, "+0 胚子"), (1, "+1～+14 半成品"), (2, "+15 成品"))),
        ):
            control.addItem(title)
            control.setProperty("inventoryFilter", True)
            control.setMinimumHeight(32)
            for key, label in options:
                control.addItem(label, key)
            control.currentIndexChanged.connect(self._filter)
            filters.addWidget(control)
        self.keyword = QLineEdit(placeholderText="搜索套装、词条或穿戴英雄")
        self.keyword.setProperty("inventoryFilter", True)
        self.keyword.setMinimumHeight(32)
        self.keyword.textChanged.connect(self._filter)
        filters.addWidget(self.keyword, 1)
        root.addLayout(filters)

        self.info = QLabel()
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        theme.style(self.info, "color: %text_secondary%; font-size: 13px;")
        root.addWidget(self.info)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(10)
        splitter.setChildrenCollapsible(False)
        self.table = QTableView()
        theme.style(self.table, "QTableView::item { padding: 0 4px; }")
        self.model = InventoryTable(self)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(4, Qt.SortOrder.DescendingOrder)
        self.table.setAlternatingRowColors(True)
        vertical = self.table.verticalHeader()
        vertical.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vertical.setDefaultSectionSize(34)
        vertical.hide()
        header = self.table.horizontalHeader()
        header.setFixedHeight(34)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for column, width in ((2, 50), (3, 50), (4, 54), (6, 124)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(column, width)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(5, 96)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.table.selectionModel().currentRowChanged.connect(self._select)
        splitter.addWidget(self.table)
        self.detail = GearDetailPane(detail_factory, theme)
        splitter.addWidget(self.detail)
        splitter.setSizes([330, 340])
        root.addWidget(splitter, 1)
        self.model.modelReset.connect(self._select_first)
        self._filter()

    @staticmethod
    def _key(item):
        if item["id"] is not None:
            return str(item["id"])
        return (appearance_key(item["gear"]), item["owner"])

    def set_inventory(self, inventory):
        self.inventory = inventory
        self._filter()

    def set_report(self, report):
        self.report = report
        self._decisions = {self._key(row): row["decision"] for row in report["rows"]} if report else {}
        self._filter()

    def _filter(self):
        source = self.inventory.items if self.inventory is not None else []
        slot = self.slot.currentData()
        gear_set = self.set_filter.currentData()
        stage = self.stage.currentData()
        keyword = self.keyword.text().strip().casefold()
        rows = []
        for item in source:
            gear = item["gear"]
            level = gear["enhance"]
            if ((slot is not None and slot != gear["gear"]) or
                (gear_set is not None and gear_set != gear["set"]) or
                (stage is not None and stage != (0 if level == 0 else 2 if level == 15 else 1))):
                continue
            set_name = VALID_SETS.get(gear["set"], gear["set"])
            slot_name = SLOT_NAMES.get(gear["gear"], gear["gear"])
            if keyword:
                stats = [gear["main"], *gear["substats"]]
                names = " ".join(STAT_CN.get(stat["type"], stat["type"]) for stat in stats)
                searchable = f"{set_name} {slot_name} {names} {item['owner']} {gear['set']} +{level}"
                if keyword not in searchable.casefold():
                    continue
            evaluation = item["evaluation"]
            key = self._key(item) if self.report else None
            decision = self._decisions.get(key)
            if decision:
                headline = {"停手": "立刻停手"}.get(decision["headline"], decision["headline"])
                reason = decision["reason"]
            elif not evaluation["valid"]:
                headline, reason = "校对词条", "存档词条不符合当前模型"
            elif level >= 15:
                headline, reason = advice_copy(gear, evaluation)
                if headline == "停手":
                    headline = "立刻停手"
            elif key in self._decisions:
                headline, reason = NO_ENHANCEMENT_ADVICE, roi_unavailable_reason(gear)
                item = {**item, "roi_unavailable": reason}
            else:
                headline, reason = "待评估", "在强化清单刷新后查看下档建议"
            cells = (slot_name, set_name, gear["level"], level, evaluation.get("fribbels_gs", 0),
                     item["owner"] or "—", headline, reason or "—")
            rows.append((item, decision, cells))
        self.model.replace(rows)
        if self.inventory is None:
            self.info.setText("尚无装备。可导入 Fribbels 存档查看并筛选。")
        else:
            self.info.setText(f"显示 {len(rows)} / {len(source)} 件 · {self.inventory.snapshot['source']}")

    def _select_first(self):
        if self.model.rowCount():
            self.table.setCurrentIndex(self.model.index(0, 0))
        else:
            self.detail.show_gear(empty="当前筛选没有装备")

    def _select(self, current, previous):
        if current.isValid():
            item, decision, _ = self.model.rows[current.row()]
            self.detail.show_gear(item["gear"], decision, item)


class InventoryTable(QAbstractTableModel):
    headers = ("部位", "套装", "等级", "强化", "GS", "穿戴英雄", "本档结论", "下档建议")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.order = (4, Qt.SortOrder.DescendingOrder)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        column = index.column()
        value = self.rows[index.row()][2][column]
        if role == Qt.ItemDataRole.DisplayRole:
            return ("—" if column == 4 and value == 0 else f"+{value}" if column == 3 else value)
        if role == Qt.ItemDataRole.ToolTipRole:
            return str(value)
        if role == Qt.ItemDataRole.TextAlignmentRole and 2 <= column <= 4:
            return Qt.AlignmentFlag.AlignCenter
        return None

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if column >= 0:
            self.order = (column, order)
            self.replace(self.rows)

    def replace(self, rows):
        column, order = self.order
        self.beginResetModel()
        self.rows = sorted(rows, key=lambda row: row[2][column], reverse=order == Qt.SortOrder.DescendingOrder)
        self.endResetModel()
