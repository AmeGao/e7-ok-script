"""Unified Settings & Data Foundation Center Dialog (PySide6).

Integrates:
- Tab 1: Recognition backend, API keys, hotkey, rating tier & always-on-top
- Tab 2: Live Fribbels Hero Library sync (with progress bar & cancel), Lv60 base stats sync, external JSON import
- Tab 3: Visual CRUD for user's custom builds (preserved across auto-updates)
- Tab 4: History backups & 1-click rollback
"""

import json
import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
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
from .config import AppConfig, CAPTURE_HOTKEY, DETAIL_HOTKEY, HUD_TOGGLE_HOTKEY, display_hotkey, hotkey_from_display
from .theme import AdvisorTheme
from .ui_kit import SectionHeader, SurfaceCard
from .updater_dialog import UpdateWorker


DIALOG_QSS = """
QDialog { background: %window%; }
QWidget { color: %text%; font-family: "Microsoft YaHei UI", "PingFang SC", sans-serif; font-size: 14px; }
QTabWidget::pane { border: 1px solid %border%; border-radius: 10px; background: %surface%; padding: 8px; }
QTabBar::tab { background: %surface%; color: %text_secondary%; border: 1px solid %border%; border-bottom: none; padding: 7px 10px; margin-right: 4px; border-top-left-radius: 8px; border-top-right-radius: 8px; font-weight: 500; }
QTabBar::tab:selected { background: %control_hover%; color: %text%; border-color: %accent%; font-weight: 600; }
QTabBar::tab:hover:!selected { color: %text%; background: %control_hover%; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: %window%; border: 1px solid %border%; border-radius: 6px; padding: 5px 8px; color: %text%; min-height: 20px; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: %accent%; }
QDoubleSpinBox:disabled, QPushButton:disabled { color: %text_tertiary%; }
QPushButton { background: %separator%; border: 1px solid %border_strong%; border-radius: 10px; padding: 6px 12px; color: %text%; }
QPushButton:hover { background: %control_hover%; border-color: %accent_text%; }
QPushButton#accentBtn { background: %accent%; border: none; color: %on_accent%; font-weight: 600; }
QPushButton#accentBtn:hover { background: %accent_hover%; }
QPushButton#accentBtn:disabled { background: %separator%; color: %text_tertiary%; }
QProgressBar { border: 1px solid %border%; border-radius: 6px; background: %window%; text-align: center; min-height: 22px; color: %text%; font-size: 14px; }
QProgressBar::chunk { background: %accent%; border-radius: 5px; }
QListWidget, QPlainTextEdit { background: %window%; border: 1px solid %border%; border-radius: 8px; color: %text%; padding: 4px; }
QListWidget::item { padding: 6px 8px; border-radius: 5px; }
QListWidget::item:selected { background: %accent_soft%; color: %accent_text%; }
"""


class SettingsDialog(QDialog):
    libraryUpdated = Signal(dict)

    def __init__(self, cfg: AppConfig, updater: Optional[DataFoundationUpdater] = None, initial_tab: int = 0,
                 parent=None, *, embedded=False):
        super().__init__(parent)
        self.theme = getattr(parent, "theme", None) or AdvisorTheme()
        self.cfg = cfg
        self.updater = updater
        self.embedded = embedded
        self._worker: Optional[UpdateWorker] = None
        self._dialog_result_after_update: Optional[int] = None
        self.setWindowTitle("设置与数据底座中心")
        self.resize(780, 680)
        self.theme.style(self, DIALOG_QSS)
        self._build_ui(initial_tab)
        if self.updater:
            self._refresh_db_status()

    def _build_ui(self, initial_tab: int):
        root = QVBoxLayout(self)
        root.setSpacing(10)
        root.setContentsMargins(14, 14, 14, 14)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general_tab(), "常规与热键")
        if self.updater:
            self.tabs.addTab(self._build_sync_tab(), "数据底座更新")
            self.tabs.addTab(self._build_custom_tab(), "自定义流派")
            self.tabs.addTab(self._build_backup_tab(), "备份与回滚")
        if 0 <= initial_tab < self.tabs.count():
            self.tabs.setCurrentIndex(initial_tab)
        root.addWidget(self.tabs, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Close)
        btns.button(QDialogButtonBox.StandardButton.Save).setText("保存设置")
        btns.button(QDialogButtonBox.StandardButton.Save).setObjectName("accentBtn")
        btns.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _build_general_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(12)

        tpl_root = self.updater.root / "data" / "templates" if self.updater else Path("data/templates")
        stat_cnt = len(list((tpl_root / "stats").glob("*.png"))) if (tpl_root / "stats").exists() else 0
        set_cnt = len(list((tpl_root / "sets").glob("*.png"))) if (tpl_root / "sets").exists() else 0

        engine_banner = QLabel()
        self.theme.rich(engine_banner,
            f"<b>本地离线识别引擎已就绪</b>（RapidOCR + 4×4 图标模板匹配 · 零网络延迟 / 零 API 费用）<br>"
            f"<span style='color:%text_secondary%;'>已加载模板：{stat_cnt} 个属性图标 · {set_cnt} 套套装圆标（自动兼容 4×4 背包网格与单件详情页）</span>"
        )
        engine_banner.setWordWrap(True)
        self.theme.style(engine_banner,
            "padding: 10px 12px; border-radius: 8px; background: %accent_soft%; "
            "border: 1px solid %accent_soft%; color: %accent_text%; font-size: 15px; line-height: 1.55;"
        )
        lay.addWidget(engine_banner)

        g2 = SurfaceCard(self.theme)
        g2.body.addWidget(SectionHeader(self.theme, "快捷键与评级偏好", size=16))
        form2 = QFormLayout()
        g2.body.addLayout(form2)
        form2.setSpacing(10)
        self.hotkey = QLineEdit(display_hotkey(self.cfg.capture_hotkey))
        self.hud_hotkey = QLineEdit(display_hotkey(self.cfg.hud_toggle_hotkey))
        self.detail_hotkey = QLineEdit(display_hotkey(self.cfg.detail_hotkey))
        self.tier = QComboBox()
        self.tier.addItem("过渡期（宽松）", "relaxed")
        self.tier.addItem("GVG / RTA 中后期（推荐）", "standard")
        self.tier.addItem("顶级卷王（严格）", "strict")
        t_idx = self.tier.findData(self.cfg.rating_tier)
        if t_idx >= 0:
            self.tier.setCurrentIndex(t_idx)

        self.always_on_top = QCheckBox("悬浮窗始终置顶在游戏窗口之上")
        self.always_on_top.setChecked(self.cfg.always_on_top)
        self.auto_follow = QCheckBox("装备网格滚动停稳后自动识别")
        self.auto_follow.setChecked(self.cfg.auto_follow_scroll)

        form2.addRow("全局截屏快捷键:", self.hotkey)
        form2.addRow("蒙层显隐快捷键:", self.hud_hotkey)
        form2.addRow("悬停唤起详情快捷键:", self.detail_hotkey)
        form2.addRow("评级严格档位:", self.tier)
        checks = QVBoxLayout()
        checks.setContentsMargins(0, 10, 0, 0)
        checks.setSpacing(8)
        if not self.embedded:
            checks.addWidget(self.always_on_top)
        checks.addWidget(self.auto_follow)
        self.toast_enabled = QCheckBox("单件识别后显示强化页决策浮条")
        self.toast_enabled.setChecked(self.cfg.single_gear_toast)
        checks.addWidget(self.toast_enabled)
        self.use_roi_engine = QCheckBox("实时评估采用账号强化策略")
        self.use_roi_engine.setChecked(self.cfg.use_roi_engine)
        checks.addWidget(self.use_roi_engine)
        form2.addRow("", checks)
        lay.addWidget(g2)

        note = QLabel("快捷键请避开 Alt。设置保存在本地，保存后立即生效。")
        note.setWordWrap(True)
        self.theme.style(note, "color: %text_secondary%; font-size: 14px;")
        lay.addWidget(note)
        lay.addStretch()
        return w

    def _build_sync_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        self.db_status_label = QLabel("读取数据底座状态中...")
        self.db_status_label.setWordWrap(True)
        self.theme.style(self.db_status_label,
            "padding: 10px 12px; border-radius: 8px; background: %accent_soft%; "
            "border: 1px solid %accent_soft%; color: %accent_text%; font-size: 15px; line-height: 1.5;"
        )
        lay.addWidget(self.db_status_label)

        g1 = SurfaceCard(self.theme)
        g1.body.addWidget(SectionHeader(self.theme, "Fribbels 配装同步", size=16))
        g1_lay = g1.body
        hint = QLabel("快速增量同步跳过 30 天内已入库的英雄，优先使用本地样本。默认范围为五星和常用三星、四星，填英文名可指定英雄。")
        hint.setWordWrap(True)
        self.theme.style(hint, "color: %text_secondary%; font-size: 14px;")
        g1_lay.addWidget(hint)

        r1 = QHBoxLayout()
        self.heroes_input = QLineEdit()
        self.heroes_input.setPlaceholderText("例如 Peira, ae-KARINA, Harsetti")
        self.sync_scope = QComboBox()
        self.sync_scope.addItem("快速增量同步", "incremental")
        self.sync_scope.addItem("补齐未入库", "missing")
        self.sync_scope.addItem("更新默认范围", "all")
        r1.addWidget(self.heroes_input, 1)
        r1.addWidget(self.sync_scope)
        g1_lay.addLayout(r1)

        r2 = QHBoxLayout()
        self.btn_sync_hl = QPushButton("开始同步")
        self.btn_sync_hl.setObjectName("accentBtn")
        self.btn_stop_hl = QPushButton("停止并保存已拉取")
        self.btn_stop_hl.setEnabled(False)
        self.btn_sync_hl.clicked.connect(self._on_sync_hero_library)
        self.btn_stop_hl.clicked.connect(self._on_stop_worker)
        r2.addWidget(self.btn_sync_hl)
        r2.addWidget(self.btn_stop_hl)
        r2.addStretch()
        g1_lay.addLayout(r2)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        g1_lay.addWidget(self.progress_bar)
        g1_lay.addSpacing(6)
        self.sync_status = QLabel("就绪")
        self.sync_status.setWordWrap(True)
        self.theme.style(self.sync_status, "color: %text_secondary%; font-size: 14px;")
        g1_lay.addWidget(self.sync_status)
        lay.addWidget(g1)

        g2 = SurfaceCard(self.theme)
        g2.body.addWidget(SectionHeader(self.theme, "官方白值同步 / 外部数据导入", size=16))
        g2_lay = g2.body
        base_row = QHBoxLayout()
        import_row = QHBoxLayout()
        btn_online_base = QPushButton("在线同步官方白值")
        btn_local_base = QPushButton("本地 herodata.json")
        btn_import_json = QPushButton("导入外部聚类 JSON")
        btn_rebuild = QPushButton("手动重新编译")
        btn_online_base.clicked.connect(lambda: self._on_sync_base(None))
        btn_local_base.clicked.connect(self._on_pick_local_herodata)
        btn_import_json.clicked.connect(self._on_import_json)
        btn_rebuild.clicked.connect(self._on_rebuild)
        for b in (btn_online_base, btn_local_base, btn_rebuild):
            base_row.addWidget(b)
        base_row.addStretch()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("合并导入", "merge")
        self.mode_combo.addItem("全量替换", "replace")
        import_row.addWidget(btn_import_json)
        import_row.addWidget(self.mode_combo)
        import_row.addStretch()
        g2_lay.addLayout(base_row)
        g2_lay.addLayout(import_row)
        lay.addWidget(g2)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("同步、导入和编译的日志会显示在这里。")
        self.theme.style(self.log_view, "font-family: Consolas, monospace; font-size: 14px;")
        lay.addWidget(self.log_view, 1)
        return w

    def _build_custom_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        tip = QLabel("自定义流派独立存在 data/raw/custom_builds.json，在线更新 Hero Library 时绝不会被覆盖。")
        tip.setWordWrap(True)
        self.theme.style(tip, "color: %text_secondary%; font-size: 14px;")
        lay.addWidget(tip)

        form_box = SurfaceCard(self.theme)
        form_box.body.addWidget(SectionHeader(self.theme, "新增 / 覆盖自定义流派", size=16))
        grid = QGridLayout()
        grid.setColumnMinimumWidth(2, 18)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(4, 1)
        form_box.body.addLayout(grid)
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
        grid.addWidget(QLabel("英文 ID:"), 0, 3)
        grid.addWidget(self.c_id, 0, 4)
        grid.addWidget(QLabel("主 4 件套:"), 1, 0)
        grid.addWidget(self.c_set4, 1, 1)
        grid.addWidget(QLabel("主 2 件套:"), 1, 3)
        grid.addWidget(self.c_set2, 1, 4)

        self.c_stats = {}
        defaults = [
            ("atk", "目标攻", 3500, 9000), ("hp", "目标血", 16000, 45000),
            ("def", "目标防", 1400, 4500), ("spd", "目标速", 180, 350),
            ("cr", "目标暴%", 100, 100), ("cd", "目标伤%", 280, 350),
            ("eff", "目标命%", 0, 350), ("er", "目标抗%", 0, 350),
        ]
        for idx, (k, lbl, dval, mx) in enumerate(defaults):
            r = 2 + idx // 2
            c = (idx % 2) * 3
            sp = QSpinBox()
            sp.setRange(0, mx)
            sp.setValue(dval)
            self.c_stats[k] = sp
            grid.addWidget(QLabel(lbl + ":"), r, c)
            grid.addWidget(sp, r, c + 1)

        btn_add = QPushButton("保存并立即编译入库")
        btn_add.setObjectName("accentBtn")
        btn_add.clicked.connect(self._on_add_custom)
        grid.addWidget(btn_add, 6, 0, 1, 5)
        lay.addWidget(form_box)

        self.custom_list = QListWidget()
        lay.addWidget(self.custom_list, 1)

        btn_del = QPushButton("删除选中的自定义流派")
        btn_del.clicked.connect(self._on_del_custom)
        lay.addWidget(btn_del)
        return w

    def _build_backup_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel("保留最近 15 份备份。新快照可同时恢复流派源数据和编译结果。"))
        self.backup_list = QListWidget()
        lay.addWidget(self.backup_list, 1)
        row = QHBoxLayout()
        self.rollback_button = QPushButton("回滚到选中备份")
        self.rollback_button.setObjectName("accentBtn")
        self.rollback_button.setEnabled(False)
        self.rollback_button.clicked.connect(self._on_rollback)
        self.backup_list.itemSelectionChanged.connect(
            lambda: self.rollback_button.setEnabled(bool(self.backup_list.selectedItems())))
        btn_refresh = QPushButton("刷新列表")
        btn_refresh.clicked.connect(self._refresh_db_status)
        row.addWidget(self.rollback_button)
        row.addWidget(btn_refresh)
        row.addStretch()
        lay.addLayout(row)
        return w

    def _refresh_db_status(self):
        if not self.updater:
            return
        lib = self.updater.load_dist()
        cs = self.updater.get_cache_summary()
        self.db_status_label.setText(
            f"<b>当前版本:</b> v{lib.get('version')}   ·   <b>英雄:</b> {lib.get('hero_count')}   ·   <b>流派:</b> {lib.get('build_count')}<br>"
            f"<b>更新时间:</b> {lib.get('updated_at')}   ·   <b>本地缓存:</b> {cs['cached_heroes']} 英雄   ·   <b>自定义:</b> {cs['custom_builds']} 条"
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
        self.log_view.appendPlainText(f"▶ 开始任务：{desc}")
        self.btn_sync_hl.setEnabled(False)
        self.btn_stop_hl.setEnabled(True)
        self.heroes_input.setEnabled(False)
        self.sync_scope.setEnabled(False)
        self.sync_status.setText("正在准备同步…")
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self._worker = UpdateWorker(fn)
        self._worker.progress.connect(self._on_worker_progress)
        self._worker.finished_ok.connect(self._on_worker_done)
        self._worker.failed.connect(self._on_worker_fail)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _on_worker_progress(self, cur: int, tot: int, name: str, status: str, rows: int):
        self.progress_bar.setRange(0, max(tot, 1))
        self.progress_bar.setValue(cur)
        self.progress_bar.setFormat("%v / %m 位  ·  %p%")
        wait_labels = {"pacing": "控制请求频率", "rate_limited": "接口限流", "retry_wait": "接口异常，准备重试"}
        if status == "plan":
            self.sync_status.setText(f"计划使用本地样本 {name} 位，在线拉取 {rows} 位")
            self.log_view.appendPlainText(self.sync_status.text())
        elif status == "cache_published":
            self.sync_status.setText(f"已先入库 {rows} 条本地实采流派，继续拉取剩余英雄")
            self.log_view.appendPlainText(self.sync_status.text())
            self._refresh_db_status()
            self.libraryUpdated.emit(self.updater.load_dist())
        elif status in wait_labels:
            self.sync_status.setText(f"{name} · {wait_labels[status]}，{rows} 秒后继续")
        elif status == "fetching":
            self.sync_status.setText(f"正在读取 {name} 的配装样本…")
        else:
            label = {"cache": "使用本地样本", "live": "已拉取", "no_samples": "样本不足以生成流派"}.get(status, status)
            self.sync_status.setText(f"{name} · {label}")
            self.log_view.appendPlainText(f"[{cur}/{tot}] {name} · {label}（{rows} 条样本）")

    def _on_worker_done(self, res: dict):
        if "queried" in res:
            if res.get("cancelled"):
                title = "已停止"
            elif res.get("paused"):
                title = "接口仍拒绝请求，已暂停"
            elif not res["queried"] and res.get("unknown_heroes"):
                title = "没有识别到指定的英文英雄名"
            elif not res["queried"]:
                title = "当前范围无需更新"
            else:
                title = "本轮同步完成"
            self.progress_bar.setFormat("%v / %m 位  ·  %p%")
            self.progress_bar.setRange(0, res["queried"] or 1)
            self.progress_bar.setValue(res["processed"] if res["queried"] else 1)
            self.sync_status.setText(title)
            summary = (f"已合并 {res['clusters_created']} 条实采流派，"
                       f"在线 {res['from_live']} 位，缓存 {res['from_cache']} 位，"
                       f"待拉 {res['pending']} 位，失败 {res['failed']} 位，样本不足 {res['without_clusters']} 位")
            if res.get("skipped_covered"):
                summary += f"，跳过已入库 {res['skipped_covered']} 位"
            self.log_view.appendPlainText(f"{title} · {summary}")
            if res.get("unknown_heroes"):
                self.log_view.appendPlainText("未找到的英雄名 · " + "、".join(res["unknown_heroes"]))
        else:
            self.progress_bar.setValue(100)
            self.sync_status.setText("更新完成")
            self.log_view.appendPlainText(f"✅ 更新完成: {json.dumps(res, ensure_ascii=False)}")
        self._refresh_db_status()
        cached_published = res.get("cached_clusters_published", 0)
        if res.get("published", True) and (not cached_published or res["clusters_created"] > cached_published):
            self.libraryUpdated.emit(self.updater.load_dist())

    def _on_worker_fail(self, err: str):
        self.sync_status.setText("更新失败")
        self.log_view.appendPlainText(f"❌ 更新失败: {err}")
        QMessageBox.critical(self, "更新失败", err)

    def _on_worker_finished(self):
        self.btn_sync_hl.setEnabled(True)
        self.btn_stop_hl.setEnabled(False)
        self.heroes_input.setEnabled(True)
        self.sync_scope.setEnabled(True)
        if self._dialog_result_after_update is not None:
            result = self._dialog_result_after_update
            self._dialog_result_after_update = None
            super().done(result)

    def _on_stop_worker(self):
        if self._worker and self._worker.isRunning() and not self._worker.cancel_event.is_set():
            self._worker.cancel_event.set()
            self.btn_stop_hl.setEnabled(False)
            self.sync_status.setText("正在停止并合并已拉取的样本…")

    def done(self, result: int):
        if self._worker and self._worker.isRunning():
            self._dialog_result_after_update = result
            self._on_stop_worker()
        else:
            super().done(result)

    def _on_sync_hero_library(self):
        raw = self.heroes_input.text().strip()
        heroes = [h.strip() for h in raw.replace("，", ",").replace("、", ",").split(",") if h.strip()] if raw else None
        if raw and not heroes:
            self.sync_status.setText("请输入至少一个英文英雄名")
            return
        only_missing = self.sync_scope.currentData() == "missing" and not heroes
        incremental = self.sync_scope.currentData() == "incremental" and not heroes
        scope = f"指定 {len(heroes)} 位英雄" if heroes else self.sync_scope.currentText()
        self._start_worker(
            lambda progress_callback, cancel_event: self.updater.sync_hero_library(
                only_heroes=heroes, adaptive=True, only_missing=only_missing, incremental=incremental,
                progress_callback=progress_callback, cancel_event=cancel_event,
            ),
            f"Fribbels · {scope}",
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
            self.log_view.appendPlainText(f"✅ 导入完成: heroes={lib['hero_count']}, builds={lib['build_count']}")
            self._refresh_db_status()
            self.libraryUpdated.emit(lib)
        except Exception as e:
            QMessageBox.critical(self, "导入失败", str(e))

    def _on_rebuild(self):
        try:
            lib = self.updater.rebuild()
            self.log_view.appendPlainText(f"✅ 重新编译完成: version={lib['version']}, builds={lib['build_count']}")
            self._refresh_db_status()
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
        base = {"atk": 1100, "def": 620, "hp": 5800, "spd": 110, "cr": 15, "cd": 150, "eff": 0, "er": 0}
        rec = {
            "hero_id": hid, "hero_name": hname, "aliases": [hname, hid],
            "usage_rate": 1.0, "meta_weight": 1.15,
            "set4": [self.c_set4.currentData()], "set2": [self.c_set2.currentData()],
            "base": base, "median": med,
        }
        try:
            lib = self.updater.upsert_custom_build(rec)
            self._refresh_db_status()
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
            self._refresh_db_status()
            self.libraryUpdated.emit(lib)

    def _on_rollback(self):
        selected = self.backup_list.selectedItems()
        if not selected:
            return
        try:
            name = selected[0].text().strip()
            lib = self.updater.rollback(name)
            self._refresh_db_status()
            self.libraryUpdated.emit(lib)
            detail = "已同时恢复流派源数据。" if name.startswith("snapshot_") else "旧版备份仅包含编译结果，重新编译将使用当前源数据。"
            QMessageBox.information(self, "回滚成功", f"已恢复至版本 v{lib['version']}（{lib['build_count']} 流派）。\n{detail}")
        except Exception as e:
            QMessageBox.critical(self, "回滚失败", str(e))

    def to_config(self) -> AppConfig:
        self.cfg.capture_hotkey = hotkey_from_display(self.hotkey.text(), CAPTURE_HOTKEY)
        self.cfg.hud_toggle_hotkey = hotkey_from_display(self.hud_hotkey.text(), HUD_TOGGLE_HOTKEY)
        self.cfg.detail_hotkey = hotkey_from_display(self.detail_hotkey.text(), DETAIL_HOTKEY)
        self.cfg.rating_tier = self.tier.currentData()
        self.cfg.always_on_top = self.always_on_top.isChecked()
        self.cfg.auto_follow_scroll = self.auto_follow.isChecked()
        self.cfg.single_gear_toast = self.toast_enabled.isChecked()
        self.cfg.use_roi_engine = self.use_roi_engine.isChecked()
        return self.cfg
