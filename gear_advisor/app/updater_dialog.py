"""In-app Data Foundation Manager & Updater Dialog (PySide6).

Allows users to update hero_builds.json directly inside the Windows desktop client:
- Live Fribbels Hero Library sync (incremental by hero or full resumable sync) with progress bar & cancel
- Official Lv60 base stats sync (online or local Fribbels herodata.json)
- Import external cluster JSON
- Visual CRUD for custom builds (preserved across auto-updates)
- Backup listing & 1-click rollback
"""

import json
import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.schema import SET2_KEYS, SET4_KEYS, VALID_SETS
from src.updater import DataFoundationUpdater


class UpdateWorker(QThread):
    progress = Signal(int, int, str, str, int)
    log = Signal(str)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, fn: Callable, cancel_event: Optional[threading.Event] = None):
        super().__init__()
        self._fn = fn
        self.cancel_event = cancel_event or threading.Event()

    def run(self):
        try:
            res = self._fn(
                progress_callback=lambda cur, tot, name, status, rows: self.progress.emit(cur, tot, name, status, rows),
                cancel_event=self.cancel_event,
            )
            self.finished_ok.emit(res if isinstance(res, dict) else {"result": res})
        except Exception as e:
            self.failed.emit(str(e))


class UpdaterDialog(QDialog):
    libraryUpdated = Signal(dict)

    def __init__(self, updater: DataFoundationUpdater, parent=None):
        super().__init__(parent)
        self.updater = updater
        self._worker: Optional[UpdateWorker] = None
        self.setWindowTitle("数据底座管理与更新")
        self.resize(680, 560)
        self._build_ui()
        self.refresh_status()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Status summary header
        self.status_label = QLabel("加载状态中...")
        self.status_label.setStyleSheet(
            "padding: 10px 12px; border-radius: 8px; background: #1c2128; "
            "border: 1px solid #30363d; color: #e6edf3; font-size: 12px;"
        )
        root.addWidget(self.status_label)

        tabs = QTabWidget()
        tabs.addTab(self._build_sync_tab(), "在线更新与导入")
        tabs.addTab(self._build_custom_tab(), "自定义黑科技流派")
        tabs.addTab(self._build_backup_tab(), "历史备份与回滚")
        root.addWidget(tabs, 1)

    def _build_sync_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        # Group 1: Live Fribbels Hero Library
        g1 = QGroupBox("1. 同步 Fribbels Hero Library 实时全服高分样本")
        g1_lay = QVBoxLayout(g1)
        hint = QLabel("留空则拉取全部 5★ + 热门 3-4★ 英雄（自动断点缓存 7 天）；也可填英文名做精准增量更新：")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8b949e; font-size: 11px;")
        g1_lay.addWidget(hint)

        row1 = QHBoxLayout()
        self.heroes_input = QLineEdit()
        self.heroes_input.setPlaceholderText("例如: Peira, Karina, Harsetti, Navy Captain Landy（留空拉全量）")
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("合并更新（保留其他英雄）", "merge")
        self.mode_combo.addItem("全量替换", "replace")
        row1.addWidget(self.heroes_input, 1)
        row1.addWidget(self.mode_combo)
        g1_lay.addLayout(row1)

        row2 = QHBoxLayout()
        self.btn_sync_hl = QPushButton("开始拉取并自动聚类")
        self.btn_sync_hl.setStyleSheet("background: #2563eb; color: #fff; font-weight: 600; padding: 6px 14px; border-radius: 6px;")
        self.btn_stop_hl = QPushButton("停止并保存已拉取")
        self.btn_stop_hl.setEnabled(False)
        self.btn_sync_hl.clicked.connect(self._on_sync_hero_library)
        self.btn_stop_hl.clicked.connect(self._on_stop_worker)
        row2.addWidget(self.btn_sync_hl)
        row2.addWidget(self.btn_stop_hl)
        row2.addStretch()
        g1_lay.addLayout(row2)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        g1_lay.addWidget(self.progress_bar)
        lay.addWidget(g1)

        # Group 2: Base stats & external JSON import
        g2 = QGroupBox("2. 同步官方白值 / 导入外部聚类 JSON")
        g2_lay = QHBoxLayout(g2)
        btn_online_base = QPushButton("在线同步官方 Lv60 白值")
        btn_local_base = QPushButton("选择本地 herodata.json")
        btn_import_json = QPushButton("导入外部聚类 JSON")
        btn_rebuild = QPushButton("手动重新编译")
        btn_online_base.clicked.connect(lambda: self._on_sync_base(None))
        btn_local_base.clicked.connect(self._on_pick_local_herodata)
        btn_import_json.clicked.connect(self._on_import_json)
        btn_rebuild.clicked.connect(self._on_rebuild)
        for b in (btn_online_base, btn_local_base, btn_import_json, btn_rebuild):
            g2_lay.addWidget(b)
        lay.addWidget(g2)

        # Log output
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setStyleSheet("background: #0d1117; color: #c9d1d9; font-family: Consolas, monospace; font-size: 11px;")
        lay.addWidget(self.log_view, 1)
        return w

    def _build_custom_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        tip = QLabel("自定义流派独立存放在 data/raw/custom_builds.json，在线更新 Hero Library 时不会被覆盖。")
        tip.setStyleSheet("color: #8b949e; font-size: 11px;")
        lay.addWidget(tip)

        # Form to add custom build
        form_box = QGroupBox("新增 / 覆盖自定义流派")
        grid = QGridLayout(form_box)
        self.c_name = QLineEdit()
        self.c_name.setPlaceholderText("英雄中文名，如 暗肯")
        self.c_id = QLineEdit()
        self.c_id.setPlaceholderText("英文标识，如 martial_artist_ken")
        self.c_set4 = QComboBox()
        for k in sorted(SET4_KEYS):
            self.c_set4.addItem(VALID_SETS[k], k)
        self.c_set2 = QComboBox()
        for k in sorted(SET2_KEYS):
            self.c_set2.addItem(VALID_SETS[k], k)

        grid.addWidget(QLabel("英雄名:"), 0, 0)
        grid.addWidget(self.c_name, 0, 1)
        grid.addWidget(QLabel("英文 ID:"), 0, 2)
        grid.addWidget(self.c_id, 0, 3)
        grid.addWidget(QLabel("主 4 件套:"), 1, 0)
        grid.addWidget(self.c_set4, 1, 1)
        grid.addWidget(QLabel("主 2 件套:"), 1, 2)
        grid.addWidget(self.c_set2, 1, 3)

        # Target median stats spinboxes
        self.c_stats = {}
        defaults = [("atk", "目标攻", 3500, 9000), ("hp", "目标血", 16000, 45000), ("def", "目标防", 1400, 4500), ("spd", "目标速", 180, 350),
                    ("cr", "目标暴%", 100, 100), ("cd", "目标伤%", 280, 350), ("eff", "目标命%", 0, 350), ("er", "目标抗%", 0, 350)]
        for idx, (k, lbl, dval, mx) in enumerate(defaults):
            r = 2 + idx // 4
            c = (idx % 4) * 2
            sp = QSpinBox()
            sp.setRange(0, mx)
            sp.setValue(dval)
            self.c_stats[k] = sp
            grid.addWidget(QLabel(lbl + ":"), r, c)
            grid.addWidget(sp, r, c + 1)

        btn_add_custom = QPushButton("保存并立即编译入库")
        btn_add_custom.setStyleSheet("background: #166534; color: #fff; font-weight: 600; padding: 6px 12px; border-radius: 6px;")
        btn_add_custom.clicked.connect(self._on_add_custom)
        grid.addWidget(btn_add_custom, 4, 0, 1, 8)
        lay.addWidget(form_box)

        # Existing custom builds list
        self.custom_list = QListWidget()
        lay.addWidget(self.custom_list, 1)

        btn_del = QPushButton("删除选中的自定义流派")
        btn_del.clicked.connect(self._on_del_custom)
        lay.addWidget(btn_del)
        return w

    def _build_backup_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel("每次更新自动备份最近 15 个版本，更新异常时可一键回滚："))
        self.backup_list = QListWidget()
        lay.addWidget(self.backup_list, 1)
        row = QHBoxLayout()
        btn_rb = QPushButton("回滚到选中备份")
        btn_rb.clicked.connect(self._on_rollback)
        btn_refresh = QPushButton("刷新列表")
        btn_refresh.clicked.connect(self.refresh_status)
        row.addWidget(btn_rb)
        row.addWidget(btn_refresh)
        row.addStretch()
        lay.addLayout(row)
        return w

    def _append_log(self, text: str):
        self.log_view.appendPlainText(text)

    def refresh_status(self):
        lib = self.updater.load_dist()
        cs = self.updater.get_cache_summary()
        self.status_label.setText(
            f"当前版本: {lib.get('version')}   |   英雄数: {lib.get('hero_count')}   |   流派总数: {lib.get('build_count')}\n"
            f"更新时间: {lib.get('updated_at')}   |   本地 Hero Library 缓存: {cs['cached_heroes']} 英雄   |   自定义流派: {cs['custom_builds']} 条"
        )
        self.custom_list.clear()
        for c in self.updater.list_custom_builds():
            s4 = VALID_SETS.get(c["set4"][0], c["set4"][0])
            self.custom_list.addItem(f"{c.get('build_id')}  |  {c.get('hero_name')} · {s4}  |  目标面板 {c.get('median')}")
        self.backup_list.clear()
        for bname in self.updater.list_backups():
            self.backup_list.addItem(bname)

    def _start_worker(self, fn: Callable, desc: str):
        if self._worker and self._worker.isRunning():
            QMessageBox.warning(self, "正在运行", "当前已有更新任务在后台运行，请等待完成或点击停止。")
            return
        self._append_log(f"▶ 开始任务：{desc}")
        self.btn_sync_hl.setEnabled(False)
        self.btn_stop_hl.setEnabled(True)
        self.progress_bar.setValue(0)

        self._worker = UpdateWorker(fn)
        self._worker.progress.connect(self._on_worker_progress)
        self._worker.finished_ok.connect(self._on_worker_done)
        self._worker.failed.connect(self._on_worker_fail)
        self._worker.start()

    def _on_worker_progress(self, cur: int, tot: int, name: str, status: str, rows: int):
        pct = int(cur / max(tot, 1) * 100)
        self.progress_bar.setValue(pct)
        self._append_log(f"[{cur}/{tot}] {name} -> {status} ({rows} 条样本)")

    def _on_worker_done(self, res: dict):
        self.btn_sync_hl.setEnabled(True)
        self.btn_stop_hl.setEnabled(False)
        self.progress_bar.setValue(100)
        self._append_log(f"✅ 更新完成: {json.dumps(res, ensure_ascii=False)}")
        self.refresh_status()
        self.libraryUpdated.emit(self.updater.load_dist())

    def _on_worker_fail(self, err: str):
        self.btn_sync_hl.setEnabled(True)
        self.btn_stop_hl.setEnabled(False)
        self._append_log(f"❌ 更新失败: {err}")
        QMessageBox.critical(self, "更新失败", err)

    def _on_stop_worker(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel_event.set()
            self._append_log("⏸ 正在安全停止并合并已拉取的英雄...")

    def _on_sync_hero_library(self):
        raw = self.heroes_input.text().strip()
        heroes = [h.strip() for h in raw.replace("，", ",").split(",") if h.strip()] if raw else None
        mode = self.mode_combo.currentData()
        desc = f"同步 Fribbels Hero Library（{'指定 ' + str(len(heroes)) + ' 英雄' if heroes else '全量 5★+热门'} / {mode}）"
        self._start_worker(
            lambda progress_callback, cancel_event: self.updater.sync_hero_library(
                only_heroes=heroes,
                max_workers=1,
                mode=mode,
                progress_callback=progress_callback,
                cancel_event=cancel_event,
            ),
            desc,
        )

    def _on_sync_base(self, local_path: Optional[str]):
        desc = f"同步官方白值（{'本地: ' + local_path if local_path else '在线 S3'}）"
        self._start_worker(
            lambda progress_callback, cancel_event: self.updater.sync_fribbels_base_stats(local_herodata_path=local_path),
            desc,
        )

    def _on_pick_local_herodata(self):
        fp, _ = QFileDialog.getOpenFileName(self, "选择 Fribbels herodata.json", "", "JSON Files (*.json)")
        if fp:
            self._on_sync_base(fp)

    def _on_import_json(self):
        fp, _ = QFileDialog.getOpenFileName(self, "选择外部聚类 JSON", "", "JSON Files (*.json)")
        if not fp:
            return
        try:
            doc = json.loads(Path(fp).read_text(encoding="utf-8"))
            clusters = doc.get("clusters", doc if isinstance(doc, list) else [])
            lib = self.updater.import_clusters(clusters, mode=self.mode_combo.currentData())
            self._append_log(f"✅ 导入完成: heroes={lib['hero_count']}, builds={lib['build_count']}")
            self.refresh_status()
            self.libraryUpdated.emit(lib)
        except Exception as e:
            QMessageBox.critical(self, "导入失败", str(e))

    def _on_rebuild(self):
        try:
            lib = self.updater.rebuild()
            self._append_log(f"✅ 重新编译完成: version={lib['version']}, builds={lib['build_count']}")
            self.refresh_status()
            self.libraryUpdated.emit(lib)
        except Exception as e:
            QMessageBox.critical(self, "编译失败", str(e))

    def _on_add_custom(self):
        hname = self.c_name.text().strip()
        hid = self.c_id.text().strip().lower().replace(" ", "_")
        if not hname or not hid:
            QMessageBox.warning(self, "信息不完整", "请填写英雄中文名和英文 ID")
            return
        med = {k: sp.value() for k, sp in self.c_stats.items()}
        # Reasonable default Lv60 base stats (can be synced automatically via herodata.json if matching hero exists)
        base = {"atk": 1100, "def": 620, "hp": 5800, "spd": 110, "cr": 15, "cd": 150, "eff": 0, "er": 0}
        rec = {
            "hero_id": hid,
            "hero_name": hname,
            "aliases": [hname, hid],
            "usage_rate": 1.0,
            "meta_weight": 1.15,
            "set4": [self.c_set4.currentData()],
            "set2": [self.c_set2.currentData()],
            "base": base,
            "median": med,
        }
        try:
            lib = self.updater.upsert_custom_build(rec)
            self.refresh_status()
            self.libraryUpdated.emit(lib)
            QMessageBox.information(self, "保存成功", f"已将「{hname}」加入自定义流派并立即生效！")
        except Exception as e:
            QMessageBox.critical(self, "保存失败", str(e))

    def _on_del_custom(self):
        item = self.custom_list.currentItem()
        if not item:
            return
        bid = item.text().split("|", 1)[0].strip()
        ok, lib = self.updater.delete_custom_build(bid)
        if ok:
            self.refresh_status()
            self.libraryUpdated.emit(lib)

    def _on_rollback(self):
        item = self.backup_list.currentItem()
        if not item:
            QMessageBox.warning(self, "未选择", "请先在列表中选中一个历史备份文件")
            return
        try:
            lib = self.updater.rollback(item.text().strip())
            self.refresh_status()
            self.libraryUpdated.emit(lib)
            QMessageBox.information(self, "回滚成功", f"已回滚至版本 {lib['version']}（{lib['build_count']} 条流派）")
        except Exception as e:
            QMessageBox.critical(self, "回滚失败", str(e))
