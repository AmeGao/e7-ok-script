"""Desktop controls for the offline exporter and scored inventory."""

import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QProcess, QTemporaryDir, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from src.inventory import build_inventory
from src.schema import VALID_SETS

from .advice import advice_copy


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


def show_inventory(inventory, slots, parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle("装备库")
    dialog.resize(950, 600)
    layout = QVBoxLayout(dialog)
    info = QLabel(f"{len(inventory.items)} 件装备 · {inventory.snapshot['hero_count']} 条英雄记录 · {inventory.snapshot['source']}")
    info.setTextFormat(Qt.TextFormat.PlainText)
    layout.addWidget(info)
    headers = ("部位", "套装", "等级", "强化", "评级", "GS", "穿戴英雄", "基础建议")
    table = QTableWidget(len(inventory.items), len(headers), dialog)
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.verticalHeader().hide()
    table.horizontalHeader().setStretchLastSection(True)
    for row, item in enumerate(inventory.items):
        gear, evaluation = item["gear"], item["evaluation"]
        advice = (advice_copy(gear, evaluation)[0] if evaluation["valid"]
                  else "校对词条")
        cells = (
            slots.get(gear["gear"], "未知"), VALID_SETS.get(gear["set"], "未知"),
            gear["level"], gear["enhance"], evaluation["grade"], evaluation.get("fribbels_gs", "—"),
            item["owner"] or "—", advice,
        )
        for column, value in enumerate(cells):
            cell = QTableWidgetItem()
            cell.setData(Qt.ItemDataRole.DisplayRole, value)
            table.setItem(row, column, cell)
    table.setSortingEnabled(True)
    table.sortItems(5, Qt.SortOrder.DescendingOrder)
    table.resizeColumnsToContents()
    layout.addWidget(table)
    dialog.exec()
