"""Gear assessment for the standalone desktop window and the embedded ok-script page."""

import io
from html import escape
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QSignalBlocker, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QMenu,
    QStackedWidget,
    QToolButton,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.account_profile import PROFILE_VERSION, AccountProfileManager, build_preset_profile
from src.gs_engine import MAIN_STATS_BY_SLOT, STAT_CN, evaluate_gear
from src.inventory import EVALUATION_VERSION, Inventory, scoring_context
from src.schema import VALID_SETS
from src.stopping_engine import evaluate_roi_decision, keep_equipped
from src.updater import DataFoundationUpdater
from .advice import advice_copy, advice_detail_html, advice_headline_html, decision_badge, forecast_captions
from .build_labels import build_labels
from .capture import capture_region_with_rect, find_game_window_rect, is_game_window_foreground, qimage_to_png_bytes
from .config import AppConfig, ConfigManager, display_hotkey
from .home_state import save_queue_summary
from .hud_overlay import GameHudOverlay, SingleGearToastOverlay
from .inventory_scene import BULK_ENHANCEMENT, DETAIL_SCAN, detect_gear_scene
from .inventory_ui import GearExportDialog, InventoryPage, InventoryWorker
from .recognizer import recognize_all_gears_in_image
from .scroll_tracker import build_scroll_tracker
from .settings_dialog import SettingsDialog
from .strategy_ui import StrategyPage
from .theme import AdvisorTheme, embedded_theme
from .ui_kit import SectionHeader

MODERN_QSS = """
QWidget#advisorContent {
    background: %window%;
}
QWidget {
    color: %text%;
    font-family: "Microsoft YaHei UI", "PingFang SC", sans-serif;
    font-size: 14px;
}
QFrame#topBar {
    background: %window%;
    border-bottom: 1px solid %soft_border%;
}
QPushButton#viewPill {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 14px;
    padding: 6px 11px;
    font-size: 14px;
    color: %text_secondary%;
}
QPushButton#viewPill:hover { background: %surface_alt%; color: %text%; }
QPushButton#viewPill[active="true"] {
    background: %hero_card%;
    border-color: %soft_border%;
    color: %accent_text%;
    font-weight: 700;
}
QPushButton[toolbar="true"], QPushButton#primaryBtn[toolbar="true"], QToolButton {
    font-size: 13px;
    padding: 5px 8px;
}
QPushButton:checked { border-color: %accent%; color: %accent_text%; }
QListWidget, QTableView {
    background: %surface%; alternate-background-color: %surface_alt%;
    border: 1px solid %soft_border%; border-radius: 12px; gridline-color: %soft_border%;
}
QListWidget::item { padding: 7px 9px; }
QListWidget::item:selected, QTableView::item:selected {
    background: %accent_soft%; color: %accent_text%;
}
QHeaderView::section {
    background: %surface_alt%; border: none; border-bottom: 1px solid %border%;
    color: %text_secondary%; padding: 5px; font-size: 13px;
}
QTabWidget::pane { border: none; }
QTabBar::tab { padding: 6px; background: %window%; border: none; color: %text_secondary%; font-size: 13px; }
QTabBar::tab:selected { background: %hero_card%; color: %accent_text%; border-bottom: 2px solid %accent%; }
QLineEdit, QDoubleSpinBox {
    background: %surface%; border: 1px solid %border%; border-radius: 6px; padding: 4px;
}
QPushButton {
    background: %card%;
    border: 1px solid %soft_border%;
    border-radius: 9px;
    padding: 6px 11px;
    color: %text%;
    font-weight: 500;
}
QPushButton:hover {
    background: %control_hover%;
    border-color: %accent_text%;
}
QPushButton:pressed {
    background: %control_pressed%;
}
QPushButton#primaryBtn {
    background: %accent%;
    border: none;
    color: %on_accent%;
    border-radius: 13px;
    font-weight: 700;
    padding: 6px 14px;
}
QPushButton#primaryBtn:hover {
    background: %accent_hover%;
}
QPushButton#primaryBtn:disabled {
    background: %control_hover%;
    color: %text_tertiary%;
}
QPushButton#filterPill {
    background: %surface_alt%;
    border: 1px solid %border%;
    border-radius: 13px;
    padding: 4px 10px;
    font-size: 14px;
    color: %text_secondary%;
}
QPushButton#filterPill:hover {
    color: %text%;
    border-color: %border_strong%;
}
QPushButton#filterPill[active="true"] {
    background: %accent_soft%;
    border-color: %accent%;
    color: %accent_text%;
    font-weight: 600;
}
QPushButton#miniEditBtn {
    background: transparent;
    border: 1px dashed %border_strong%;
    border-radius: 6px;
    padding: 4px 8px;
    color: %text_secondary%;
    font-size: 14px;
}
QPushButton#miniEditBtn:hover {
    border-color: %accent_text%;
    color: %text%;
}
QComboBox, QSpinBox, QDoubleSpinBox {
    background: %window%;
    border: 1px solid %border%;
    border-radius: 6px;
    padding: 3px 6px;
    min-height: 21px;
    color: %text%;
}
QComboBox:focus, QSpinBox:focus {
    border-color: %accent%;
}
QComboBox[inventoryFilter="true"], QLineEdit[inventoryFilter="true"] {
    min-height: 30px; padding-top: 0; padding-bottom: 0;
}
QScrollArea {
    border: none;
    background: transparent;
}
QSplitter::handle { background: %window%; }
QSplitter::handle:hover { background: %surface_alt%; }
QScrollBar:vertical {
    background: transparent;
    width: 7px;
    margin: 2px 0;
}
QScrollBar::handle:vertical {
    background: %border_strong%;
    border-radius: 3px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: %text_tertiary%;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""

SLOT_CN = {
    "Weapon": "武器", "Helmet": "头盔", "Armor": "铠甲",
    "Necklace": "项链", "Ring": "戒指", "Boots": "鞋子",
}

MAINS_BY_SLOT = {
    slot: [(stat, STAT_CN.get(stat, "固定值")) for stat in stats]
    for slot, stats in MAIN_STATS_BY_SLOT.items()
}

SUB_CHOICES = [("", "空")] + [(k, v) for k, v in STAT_CN.items()]

# S/A/B/C/D = 红 / 橙 / 紫 / 蓝 / 灰（异常 ! 用亮黄区分）
GRADE_STYLES = {
    "S": ("#ef4444", "#3b0d14", "#fca5a5"),
    "A": ("#f97316", "#3b1a06", "#fdba74"),
    "B": ("#a855f7", "#2a1142", "#d8b4fe"),
    "C": ("#3b82f6", "#0c2344", "#93c5fd"),
    "D": ("#64748b", "#1e2430", "#94a3b8"),
    "!": ("#facc15", "#382d06", "#fef08a"),
}


class MultiRecognizeWorker(QThread):
    done = Signal(list)
    error = Signal(str)

    def __init__(self, png_bytes: bytes, cfg: AppConfig, debug_dir: Optional[Path] = None, game_scene: Optional[str] = None):
        super().__init__()
        self._png = png_bytes
        self._cfg = cfg
        self._debug_dir = debug_dir
        self._game_scene = game_scene

    def run(self):
        try:
            items = recognize_all_gears_in_image(self._png, self._cfg, debug_dir=self._debug_dir,
                                                 game_scene=self._game_scene)
            self.done.emit(items)
        except Exception as e:
            self.error.emit(str(e))


class HeroTooltipPopup(QFrame):
    """Sleek frameless hover card showing recommendation rationale + 4x2 reference median panel."""

    def __init__(self, theme=None):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.theme = theme or AdvisorTheme()
        self.theme.style(self,
            "QFrame { background: %surface_alt%; border: 1.5px solid %accent%; border-radius: 12px; }"
            "QLabel { background: transparent; border: none; color: %text%; }"
        )
        self.setFixedWidth(420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        self.lbl = QLabel()
        self.lbl.setTextFormat(Qt.TextFormat.RichText)
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)

    def show_for_match(self, m: Dict, global_pos: QPoint):
        sub_rows = []
        for s in m["substat_breakdown"]:
            col = "%success%" if s["tier"] == "core" else ("%warning%" if s["tier"] == "ok" else "%epic%")
            tag = "核心刚需" if s["tier"] == "core" else ("可用加分" if s["tier"] == "ok" else "对该流派无用")
            sub_rows.append(
                f"<tr><td style='padding:2px 0;'><span style='color:{col};'>●</span> <b>{s['label']} {s['value']}</b></td>"
                f"<td align='right' style='color:%text_secondary%;padding:2px 0;'>{tag}</td></tr>"
            )
        md = m["median_stats"]
        source_label, panel_label, usage_label = build_labels(m)
        mod_html = (
            f"<div style='margin-top:7px;padding:6px 8px;background:%surface_alt%;border:1px solid %accent_soft%;border-radius:7px;font-size:14px;color:%accent_text%;'>💡 {m['mod_tip']}</div>"
            if m.get("mod_tip") else ""
        )
        html = f"""
        <div style='font-size:17px;font-weight:700;padding-bottom:7px;border-bottom:1px solid %separator%;'>
          {m['hero_name']} <span style='color:%accent_text%;'>· {m['display_build']}</span>
          <div style='font-size:14px;color:%text_secondary%;'>{source_label}{f' · {usage_label}' if usage_label else ''}</div>
        </div>
        <div style='margin-top:7px;color:%text_secondary%;font-size:14px;line-height:1.55;'>
          <div>{'✅' if m['in_set'] else '⚠️'} {m['set_note']}</div>
          <div style='color:%text_tertiary%;'>常用配置：{m['recommended_sets']}</div>
          <div>✅ {m['main_note']}（按整套面板推断）</div>
          <div>规则匹配 <b style='color:%text%;'>{m['match_score']} 分</b></div>
          <div>📊 专属有效率 <b style='color:%text%;'>{m['eff_ratio_pct']}%</b>（有效 GS {m['eff_gs']}）</div>
        </div>
        <div style='margin-top:7px;padding-top:7px;border-top:1px solid %separator%;'>
          <div style='font-size:14px;color:%text_secondary%;margin-bottom:3px;'>逐条副属性匹配依据</div>
          <table width='100%' cellspacing='0' cellpadding='0' style='font-size:14px;'>{''.join(sub_rows)}</table>
        </div>
        {mod_html}
        <div style='margin-top:7px;padding-top:7px;border-top:1px solid %separator%;'>
          <div style='font-size:14px;color:%text_secondary%;margin-bottom:4px;'>{panel_label}</div>
          <table width='100%' cellspacing='3' cellpadding='4' style='font-size:14px;font-family:Consolas,monospace;'>
            <tr>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>攻</span> {md['atk']}</td>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>血</span> {md['hp']/1000:.1f}k</td>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>防</span> {md['def']}</td>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>速</span> {md['spd']}</td>
            </tr>
            <tr>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>暴</span> {md['cr']}%</td>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>伤</span> {md['cd']}%</td>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>命</span> {md['eff']}%</td>
              <td style='background:%window%;border-radius:5px;'><span style='color:%text_tertiary%;'>抗</span> {md['er']}%</td>
            </tr>
          </table>
        </div>
        """
        self.theme.rich(self.lbl, html)
        self.adjustSize()

        screen = QGuiApplication.primaryScreen().availableGeometry()
        x = global_pos.x() - self.width() - 14
        if x < screen.left() + 8:
            x = global_pos.x() + 18
        if x + self.width() > screen.right() - 8:
            x = screen.right() - self.width() - 8
        y = global_pos.y() - 24
        if y + self.height() > screen.bottom() - 8:
            y = screen.bottom() - self.height() - 8
        if y < screen.top() + 8:
            y = screen.top() + 8
        self.move(x, y)
        self.show()


class HeroRowWidget(QFrame):
    def __init__(self, idx: int, match: Dict, tooltip: HeroTooltipPopup):
        super().__init__()
        self._match = match
        self._tooltip = tooltip
        self.theme = tooltip.theme
        self.theme.style(self,
            "QFrame { background: %surface_alt%; border: 1px solid %border%; border-radius: 8px; }"
            "QFrame:hover { border-color: %accent%; background: %accent_soft%; }"
            "QLabel { border: none; background: transparent; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 6, 10, 6)
        lay.setSpacing(8)

        score_col = "%success%" if match["match_score"] >= 88 else ("%accent_text%" if match["match_score"] >= 78 else "%warning%")
        rank_badge = QLabel(str(idx))
        rank_badge.setFixedSize(24, 24)
        rank_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.theme.style(rank_badge, f"background: %control_hover%; color: {score_col}; border-radius: 5px; font-weight: 700; font-family: Consolas; font-size: 14px;")

        set_pill = " <span style='background:%accent_soft%;color:%accent_text%;font-size:13px;padding:1px 5px;border-radius:4px;'>套装吻合</span>" if match["in_set"] else ""
        left = QLabel()
        self.theme.rich(left,
            f"<b style='color:%text%;'>{match['hero_name']}</b> "
            f"<span style='color:%text_secondary%;'>· {match['display_build']}</span>{set_pill}"
            f"<br><span style='color:%text_secondary%;font-size:13px;'>{build_labels(match)[0]}</span>"
        )
        left.setWordWrap(True)
        right = QLabel()
        self.theme.rich(right, f"<span style='color:%text_secondary%;'>规则匹配</span> <b style='color:{score_col};font-family:Consolas;font-size:16px;'>{match['match_score']} 分</b>")

        lay.addWidget(rank_badge)
        lay.addWidget(left, 1)
        lay.addWidget(right)

    def enterEvent(self, event):
        self._tooltip.show_for_match(self._match, QCursor.pos())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._tooltip.hide()
        super().leaveEvent(event)


class CollapsibleGearCard(QFrame):
    """Sleek collapsible card for a single gear piece in the multi-gear list."""
    gradeChanged = Signal()
    hoverChanged = Signal(object)  # emits index (int) or None

    def __init__(self, index: int, gear: Dict, get_builds_fn, get_tier_fn, tooltip: HeroTooltipPopup,
                 inventory_lookup=None, get_profile_fn=None, live_detail=False,
                 saved_gear=None, saved_item=None, saved_decision=None):
        super().__init__()
        self.index = index
        self._get_builds = get_builds_fn
        self._get_tier = get_tier_fn
        self._tooltip = tooltip
        self.theme = tooltip.theme
        self._inventory_lookup = inventory_lookup
        self._get_profile = get_profile_fn
        self._live_detail = live_detail
        self._saved_gear = saved_gear
        self._saved_item = saved_item
        self._saved_decision = saved_decision
        self.inventory_item = None
        self._expanded = False
        self.current_grade = "D"
        self.current_gs = 0.0
        self.current_exp_gs: Optional[float] = None
        self.last_eval: Dict = {}
        self.last_gear: Dict = {}
        self._reforgeable = True
        self.norm_rect = gear.get("_norm_rect")
        self.viewport_rect = gear.get("_viewport_rect")
        self.grid_pos = gear.get("_grid_pos")

        self.setObjectName("gearAccordionCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Header: [Thumbnail 36x36] + [Title Row + Subline Row]
        self.header = QFrame()
        self.header.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        if self._saved_gear is None:
            self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme.style(self.header, "QFrame { background: transparent; border: none; } QLabel { background: transparent; border: none; }")
        h_outer = QHBoxLayout(self.header)
        h_outer.setContentsMargins(15, 12, 15, 10)
        h_outer.setSpacing(9)

        # Real equipment icon thumbnail cropped from screenshot (if available)
        self.lbl_thumb = QLabel()
        self.lbl_thumb.setFixedSize(36, 36)
        self.lbl_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb_bytes = gear.get("_thumb_png")
        if thumb_bytes:
            pm = QPixmap()
            pm.loadFromData(thumb_bytes, "PNG")
            self.lbl_thumb.setPixmap(pm.scaled(36, 36, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.theme.style(self.lbl_thumb, "border: 1px solid %border_strong%; border-radius: 6px; background: %window%;")
        else:
            slot_char = SLOT_CN.get(gear.get("gear", "Weapon"), "装")[0]
            self.lbl_thumb.setText(slot_char)
            self.theme.style(self.lbl_thumb, "border: 1px solid %border%; border-radius: 6px; background: %surface_alt%; color: %text_secondary%; font-weight: 700; font-size: 16px;")
        h_outer.addWidget(self.lbl_thumb)

        h_lay = QVBoxLayout()
        h_lay.setContentsMargins(0, 0, 0, 0)
        h_lay.setSpacing(4)

        r1 = QHBoxLayout()
        r1.setSpacing(6)
        self.lbl_arrow = QLabel("›")
        self.lbl_arrow.setFixedWidth(14)
        self.theme.style(self.lbl_arrow, "color: %text_secondary%; font-size: 15px;")

        pos_txt = f"#{index} · {self.grid_pos['row']}行{self.grid_pos['col']}列" if self.grid_pos else f"#{index}"
        self.lbl_idx = QLabel(pos_txt)
        self.theme.style(self.lbl_idx,
            "background: %accent_soft%; color: %accent_text%; border: 1px solid %accent_soft%; "
            "border-radius: 4px; padding: 1px 5px; font-family: Consolas; font-size: 13px; font-weight: 600;"
        )

        self.lbl_grade_pill = QLabel("S")
        self.lbl_grade_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_title = QLabel()
        self.lbl_title.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_title.setWordWrap(True)
        self.theme.style(self.lbl_title, "font-size: 17px;")

        self.lbl_gs = QLabel()
        self.lbl_gs.setTextFormat(Qt.TextFormat.RichText)

        r1.addWidget(self.lbl_arrow)
        r1.addWidget(self.lbl_idx)
        r1.addWidget(self.lbl_grade_pill)
        r1.addWidget(self.lbl_title, 1)
        r1.addWidget(self.lbl_gs)
        h_lay.addLayout(r1)

        self.lbl_subline = QLabel()
        self.lbl_subline.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_subline.setWordWrap(True)
        self.theme.style(self.lbl_subline, "color: %text_secondary%; font-size: 14px;")
        h_lay.addWidget(self.lbl_subline)
        h_outer.addLayout(h_lay, 1)

        if self._saved_gear is None:
            self.header.mousePressEvent = self._on_header_click
        outer.addWidget(self.header)

        # Collapsible Body (collapsed by default)
        self.body = QWidget()
        self.body.setVisible(False)
        self.theme.style(self.body, "background: transparent;")
        b_lay = QVBoxLayout(self.body)
        b_lay.setContentsMargins(15, 4, 15, 16)
        b_lay.setSpacing(14)
        b_lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Subtle divider
        div = QFrame()
        div.setFixedHeight(1)
        self.theme.style(div, "background: %separator%; border: none;")
        b_lay.addWidget(div)

        # Dual Monte Carlo Metric Tiles
        self.mc_wrap = QWidget()
        mc_row = QHBoxLayout(self.mc_wrap)
        mc_row.setContentsMargins(0, 0, 0, 0)
        mc_row.setSpacing(8)

        tile1 = QFrame()
        self.theme.style(tile1, "QFrame { background: %surface_alt%; border: 1px solid %border%; border-radius: 8px; } QLabel { border: none; background: transparent; }")
        t1_lay = QVBoxLayout(tile1)
        t1_lay.setContentsMargins(10, 7, 10, 7)
        t1_lay.setSpacing(2)
        self.lbl_mc_gs_caption = QLabel()
        self.lbl_mc_gs_caption.setWordWrap(True)
        self.theme.style(self.lbl_mc_gs_caption, "color: %text_secondary%; font-size: 13px;")
        self.lbl_mc_gs = QLabel("--")
        self.lbl_mc_gs.setWordWrap(True)
        self.lbl_mc_gs.setTextFormat(Qt.TextFormat.RichText)
        t1_lay.addWidget(self.lbl_mc_gs_caption)
        t1_lay.addWidget(self.lbl_mc_gs)

        tile2 = QFrame()
        self.theme.style(tile2, "QFrame { background: %surface_alt%; border: 1px solid %border%; border-radius: 8px; } QLabel { border: none; background: transparent; }")
        t2_lay = QVBoxLayout(tile2)
        t2_lay.setContentsMargins(10, 7, 10, 7)
        t2_lay.setSpacing(2)
        self.lbl_mc_spd_caption = QLabel()
        self.lbl_mc_spd_caption.setWordWrap(True)
        self.theme.style(self.lbl_mc_spd_caption, "color: %text_secondary%; font-size: 13px;")
        self.lbl_mc_spd = QLabel("--")
        self.theme.style(self.lbl_mc_spd, "font-family: Consolas; font-size: 18px; font-weight: 700; color: %text%;")
        t2_lay.addWidget(self.lbl_mc_spd_caption)
        t2_lay.addWidget(self.lbl_mc_spd)

        mc_row.addWidget(tile1, 3)
        mc_row.addWidget(tile2, 2)
        self.lbl_roi = QLabel()
        self.lbl_roi.setWordWrap(True)
        self.theme.style(self.lbl_roi, "padding: 1px 0; background: transparent;")
        b_lay.addWidget(self.lbl_roi)
        self.lbl_stats = QLabel()
        self.lbl_stats.setWordWrap(True)
        self.theme.style(self.lbl_stats, "color: %text_secondary%; font-size: 14px;")
        b_lay.addWidget(self.lbl_stats)
        b_lay.addWidget(self.mc_wrap)

        # Validation error strip (only shown when invalid)
        self.lbl_err = QLabel()
        self.lbl_err.setWordWrap(True)
        self.lbl_err.setVisible(False)
        self.theme.style(self.lbl_err, "padding: 7px 9px; border-radius: 7px; background: %danger_soft%; border: 1px solid %danger%; color: %danger%; font-size: 14px;")
        b_lay.addWidget(self.lbl_err)

        # Heroes section
        hero_hdr = QLabel("推荐适用英雄（Top 5 · 悬停看逐条依据）")
        hero_hdr.setWordWrap(True)
        self.theme.style(hero_hdr, "color: %text_secondary%; font-size: 14px; font-weight: 600;")
        heroes = QVBoxLayout()
        heroes.setSpacing(7)
        heroes.addWidget(hero_hdr)
        self.hero_list_lay = QVBoxLayout()
        self.hero_list_lay.setSpacing(5)
        heroes.addLayout(self.hero_list_lay)
        b_lay.addLayout(heroes)

        # Nested collapsible Quick-Edit toggle (keeps card super clean!)
        self.btn_edit_toggle = QPushButton("校对词条")
        self.btn_edit_toggle.setObjectName("miniEditBtn")
        self.btn_edit_toggle.clicked.connect(self._toggle_edit_box)
        b_lay.addWidget(self.btn_edit_toggle)

        self.edit_box = QFrame()
        self.edit_box.setVisible(False)
        self.theme.style(self.edit_box, "QFrame { background: %surface_alt%; border: 1px solid %border%; border-radius: 8px; } QLabel { border: none; background: transparent; }")
        eb_lay = QVBoxLayout(self.edit_box)
        eb_lay.setContentsMargins(9, 8, 9, 9)
        eb_lay.setSpacing(6)

        e_head = QHBoxLayout()
        e_head.addWidget(QLabel("修改下方任意数值即时重算"))
        self.chk_mod = QCheckBox("已打转换石")
        self.chk_mod.stateChanged.connect(self.re_evaluate)
        e_head.addStretch()
        e_head.addWidget(self.chk_mod)
        eb_lay.addLayout(e_head)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(4)
        self.cb_rank = QComboBox()
        self.cb_rank.addItem("红", "Epic")
        self.cb_rank.addItem("紫", "Heroic")
        self.cb_set = QComboBox()
        for k, v in VALID_SETS.items():
            self.cb_set.addItem(v, k)
        self.cb_slot = QComboBox()
        for k, v in SLOT_CN.items():
            self.cb_slot.addItem(v, k)
        self.cb_main = QComboBox()
        self.cb_level = QComboBox()
        for level in (85, 88, 90):
            self.cb_level.addItem(f"{level}级", level)
        self.cb_enh = QComboBox()
        for enhance in range(16):
            self.cb_enh.addItem(f"+{enhance}", enhance)
        for cb in (self.cb_rank, self.cb_set, self.cb_slot, self.cb_level, self.cb_enh):
            meta_row.addWidget(cb)
        eb_lay.addLayout(meta_row)
        main_row = QHBoxLayout()
        main_row.addWidget(QLabel("主属性"))
        main_row.addWidget(self.cb_main, 1)
        self.sp_main = QSpinBox()
        self.sp_main.setRange(0, 99999)
        main_row.addWidget(self.sp_main, 1)
        eb_lay.addLayout(main_row)

        sub_grid = QGridLayout()
        sub_grid.setSpacing(5)
        self.sub_combos: List[QComboBox] = []
        self.sub_spins: List[QSpinBox] = []
        for i in range(4):
            sc = QComboBox()
            for k, v in SUB_CHOICES:
                sc.addItem(v, k)
            sp = QSpinBox()
            sp.setRange(0, 1500)
            sc.currentIndexChanged.connect(self.re_evaluate)
            sp.valueChanged.connect(self.re_evaluate)
            self.sub_combos.append(sc)
            self.sub_spins.append(sp)
            sub_grid.addWidget(sc, i // 2, (i % 2) * 2)
            sub_grid.addWidget(sp, i // 2, (i % 2) * 2 + 1)
        eb_lay.addLayout(sub_grid)
        b_lay.addWidget(self.edit_box)
        self.roi_note = QLabel("计算参考")
        self.theme.style(self.roi_note, "color: %text_secondary%; font-size: 12px;")
        b_lay.addWidget(self.roi_note, 0, Qt.AlignmentFlag.AlignLeft)
        outer.addWidget(self.body)

        self.cb_slot.currentIndexChanged.connect(self._refresh_main_options)
        self.cb_level.currentIndexChanged.connect(self._refresh_enhancement_options)
        self.sp_main.valueChanged.connect(self.re_evaluate)
        for cb in (self.cb_rank, self.cb_set, self.cb_main, self.cb_enh):
            cb.currentIndexChanged.connect(self.re_evaluate)

        self.load_gear(gear)

    def enterEvent(self, event):
        self.hoverChanged.emit(self.index)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hoverChanged.emit(None)
        super().leaveEvent(event)

    def _on_header_click(self, event):
        self.set_expanded(not self._expanded)

    def _toggle_edit_box(self):
        vis = not self.edit_box.isVisible()
        self.edit_box.setVisible(vis)
        self.btn_edit_toggle.setText("收起校对" if vis else "校对词条")

    def set_expanded(self, expanded: bool):
        self._expanded = expanded
        self.body.setVisible(expanded)
        self.lbl_arrow.setText("v" if expanded else "›")

    def _refresh_main_options(self):
        slot = self.cb_slot.currentData()
        cur = self.cb_main.currentData()
        self.cb_main.blockSignals(True)
        self.cb_main.clear()
        for k, v in MAINS_BY_SLOT.get(slot, []):
            self.cb_main.addItem(v, k)
        idx = self.cb_main.findData(cur)
        if idx >= 0:
            self.cb_main.setCurrentIndex(idx)
        self.cb_main.blockSignals(False)
        self.re_evaluate()

    @staticmethod
    def _set_combo(cb: QComboBox, val):
        idx = cb.findData(val)
        if idx >= 0:
            cb.setCurrentIndex(idx)

    def _refresh_enhancement_options(self):
        is_reforged = self.cb_level.currentData() == 90
        if is_reforged:
            self.cb_enh.blockSignals(True)
            self._set_combo(self.cb_enh, 15)
            self.cb_enh.blockSignals(False)
        self.cb_enh.setEnabled(not is_reforged)
        self.re_evaluate()

    def load_gear(self, gear: Dict):
        self._screenshot_gear = gear
        widgets = [self.cb_rank, self.cb_set, self.cb_slot, self.cb_main, self.cb_level, self.cb_enh,
                   self.sp_main, self.chk_mod] + self.sub_combos + self.sub_spins
        for w in widgets:
            w.blockSignals(True)

        self._set_combo(self.cb_rank, gear.get("rank", "Epic"))
        self._set_combo(self.cb_set, gear.get("set", "SpeedSet"))
        self._set_combo(self.cb_slot, gear.get("gear", "Weapon"))
        self.cb_main.clear()
        for k, v in MAINS_BY_SLOT.get(self.cb_slot.currentData(), []):
            self.cb_main.addItem(v, k)
        main = gear.get("main") or {}
        main_type = main.get("type", "")
        if self.cb_main.findData(main_type) < 0:
            self.cb_main.insertItem(0, STAT_CN.get(main_type, main_type) or "待校对", main_type)
        self._set_combo(self.cb_main, main_type)
        self.sp_main.setValue(int(main.get("value", 0)))
        level = int(gear.get("level", 85))
        self._recognized_level = level
        self._possible_levels = gear.get("_level_candidates", ())
        self._set_combo(self.cb_level, level)
        self._set_combo(self.cb_enh, 15 if level == 90 else int(gear.get("enhance", 0)))
        self._reforgeable = gear.get("reforgeable", True)
        self.chk_mod.setChecked(bool(gear.get("modified", False)))

        subs = gear.get("substats", [])
        for i in range(4):
            if i < len(subs):
                self._set_combo(self.sub_combos[i], subs[i]["type"])
                self.sub_spins[i].setValue(int(subs[i]["value"]))
            else:
                self.sub_combos[i].setCurrentIndex(0)
                self.sub_spins[i].setValue(0)

        for w in widgets:
            w.blockSignals(False)
        self._screenshot_values = self.current_gear()
        self._refresh_enhancement_options()

    def current_gear(self) -> Dict:
        enh_v = int(self.cb_enh.currentData())
        level = int(self.cb_level.currentData())
        slot = self.cb_slot.currentData()
        main_type = self.cb_main.currentData() or ""
        subs = []
        for i in range(4):
            k = self.sub_combos[i].currentData()
            v = self.sub_spins[i].value()
            if k and v > 0:
                subs.append({"type": k, "value": v})
        return {
            "rank": self.cb_rank.currentData(),
            "level": level,
            "enhance": 15 if level == 90 else enh_v,
            "set": self.cb_set.currentData(),
            "gear": slot,
            "main": {"type": main_type, "value": self.sp_main.value()},
            "modified": self.chk_mod.isChecked(),
            "reforgeable": self._reforgeable,
            "substats": subs,
        }

    def re_evaluate(self):
        gear = self.current_gear()
        profile = self._get_profile() if self._get_profile else None
        self.inventory_item = None
        if self._saved_gear is not None:
            gear = self._saved_gear
            self.inventory_item = self._saved_item
            res = (dict(self._saved_item["evaluation"]) if self._saved_item and "evaluation" in self._saved_item
                   else evaluate_gear(gear, self._get_builds(), tier=self._get_tier(), recorded=True))
            if self._saved_decision and res["valid"]:
                res.update(roi_decision=self._saved_decision, action=self._saved_decision["action"])
            elif gear["enhance"] < 15 and res["valid"]:
                if reason := (self._saved_item or {}).get("roi_unavailable"):
                    res["roi_unavailable"] = reason
                else:
                    res["roi_pending"] = True
            self.btn_edit_toggle.hide()
        elif self._inventory_lookup:
            observed = dict(gear)
            if gear["level"] == self._recognized_level:
                observed["_level_candidates"] = self._possible_levels
            if gear == self._screenshot_values:
                observed["_set_score"] = self._screenshot_gear.get("_set_score")
            self.inventory_item, issue = self._inventory_lookup(observed)
            if self.inventory_item:
                res = dict(self.inventory_item["evaluation"])
                decision = evaluate_roi_decision(self.inventory_item["gear"], profile) if profile and res["valid"] else None
                if decision:
                    decision = keep_equipped(decision, self.inventory_item.get("owner"))
                    res.update(roi_decision=decision, action=decision["action"])
            elif self._live_detail and not observed.get("_level_candidates"):
                # A manually requested detail is evaluated from what the
                # game shows now; matching a saved ID is optional.
                res = evaluate_gear(gear, self._get_builds(), tier=self._get_tier(), profile=profile)
            else:
                res = {"valid": False, "grade": "!", "errors": [issue]}
        else:
            if self._screenshot_gear.get("_roi_source_complete") is False:
                profile = None
            res = evaluate_gear(gear, self._get_builds(), tier=self._get_tier(), profile=profile)
        recovered_set = bool(self.inventory_item and self.inventory_item["gear"]["set"] != gear["set"])
        if recovered_set:
            gear = dict(gear, set=self.inventory_item["gear"]["set"])
        self.last_gear = gear
        self.last_eval = res
        stats = [gear["main"], *gear["substats"]]
        labels = [f"{STAT_CN.get(stat['type'], stat['type'])} {stat['value']:g}" for stat in stats if stat["type"]]
        stat_line = "主属性 " + escape(labels[0]) if labels and gear["main"]["type"] else "主属性待确认"
        sub_lines = labels[1:] if gear["main"]["type"] else labels
        if sub_lines:
            stat_line += "<br>副属性 " + escape(" · ".join(sub_lines))
        self.lbl_stats.setText(stat_line)
        self.lbl_stats.setVisible(bool(labels))
        detail = advice_detail_html(gear, res) if res.get("valid") else ""
        self.theme.rich(self.lbl_roi, detail)
        self.lbl_roi.setVisible(bool(detail))
        decision = res.get("roi_decision") if res.get("valid") else None
        self.roi_note.setVisible(bool(decision))
        self.roi_note.setToolTip(f"参考 ROI {decision['roi']:.2f}" if decision else "")

        rank_cn = "红" if gear["rank"] == "Epic" else "紫"
        rank_col = "%epic%" if gear["rank"] == "Epic" else "%heroic%"
        set_cn = VALID_SETS.get(gear["set"], gear["set"])
        slot_cn = SLOT_CN.get(gear["gear"], gear["gear"])
        lvl_txt = f"{gear['level']}级 +{gear['enhance']}"

        while self.hero_list_lay.count():
            item = self.hero_list_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not res.get("valid"):
            if self._possible_levels and gear["level"] == self._recognized_level:
                levels = "/".join(str(level) for level in self._possible_levels)
                res["errors"] = [f"等级待确认，词条可在 {levels} 级成立", *res["errors"]]
                lvl_txt = f"等级待确认 +{gear['enhance']}"
            self.current_grade = res["grade"]
            self.current_gs = 0.0
            self.current_exp_gs = None
            accent, bg, fg = GRADE_STYLES["!"]
            self._apply_card_theme(accent, bg, fg, "异常")
            self.theme.rich(self.lbl_title, f"<span style='color:{rank_col};font-weight:700;'>● {rank_cn}</span> · <b>{set_cn}</b> · {slot_cn} <span style='color:%text_tertiary%;'>({lvl_txt})</span>")
            self.theme.rich(self.lbl_gs, "<span style='color:%text_tertiary%;'>--</span>")
            err_msg = "；".join(res.get("errors", ["校验失败"]))
            self.theme.rich(self.lbl_subline, f"<span style='color:%danger%;'>{err_msg}</span>")
            self.mc_wrap.setVisible(False)
            self.lbl_err.setText(f"规则校验未通过：{err_msg}")
            self.lbl_err.setVisible(True)
            self.edit_box.setVisible(self._saved_gear is None)
            self.btn_edit_toggle.setText("收起校对")
            self.gradeChanged.emit()
            return

        grade = res["grade"]
        self.current_grade = grade
        self.current_gs = res["fribbels_gs"]
        mc = res.get("monte_carlo")
        self.current_exp_gs = mc["median_gs"] if mc else None
        accent, bg, fg = GRADE_STYLES.get(grade, GRADE_STYLES["D"])
        self._apply_card_theme(accent, bg, fg, f"{grade}级")
        self.lbl_err.setVisible(False)

        self.theme.rich(self.lbl_title,
            f"<span style='color:{rank_col};font-weight:700;'>● {rank_cn}</span> · "
            f"<b style='color:%text%;'>{set_cn}</b> · {slot_cn} "
            f"<span style='color:%text_secondary%;'>({lvl_txt})</span>"
        )
        self.theme.rich(self.lbl_gs,
            f"<span style='font-family:Consolas;font-size:20px;font-weight:700;color:%text%;'>{res['fribbels_gs']}</span>"
            f"<span style='font-size:13px;color:%text_secondary%;'> GS</span>"
        )

        recs = res.get("recommendations", [])
        top_txt = f"<b style='color:%text%;'>{recs[0]['hero_name']}</b> · 规则匹配 {recs[0]['match_score']} 分" if recs else "暂无高适配流派"
        source = " · 装备库校正套装" if recovered_set else (" · 装备库" if self.inventory_item else "")
        headline, _ = advice_copy(gear, res)
        if res.get("roi_decision"):
            label, tone = decision_badge(res["roi_decision"])
            headline_html = f"<b style='color:%badge_{tone}_text%;font-size:19px;'>{escape(label)}</b>"
        else:
            headline_html = advice_headline_html(headline)
        if not res.get("roi_decision") and self._saved_gear is None:
            headline_html += f" · {top_txt}{source}"
        self.theme.rich(self.lbl_subline, headline_html)

        if self._saved_gear is not None:
            self.lbl_idx.hide()
            self.lbl_arrow.hide()

        if mc:
            self.mc_wrap.setVisible(True)
            gs_caption, speed_caption = forecast_captions(gear, res["forecast_stage"])
            self.lbl_mc_gs_caption.setText(gs_caption)
            self.lbl_mc_spd_caption.setText(speed_caption)
            eff_html = f" <span style='color:%text_secondary%;font-size:13px;'>(有效 {mc['median_eff_gs']})</span>" if "median_eff_gs" in mc else ""
            gain = res.get("reforge_gain_gs")
            gain_html = f" <span style='color:%success%;font-size:13px;'>（预计 +{gain:g} GS）</span>" if gain is not None else ""
            self.theme.rich(self.lbl_mc_gs,
                f"<b style='font-family:Consolas;font-size:18px;color:%text%;'>{mc['median_gs']}</b> "
                f"<span style='color:%text_secondary%;font-family:Consolas;font-size:14px;'>[{mc['p25_gs']}-{mc['p75_gs']}]</span>{gain_html}{eff_html}"
            )
            self.lbl_mc_spd.setText(f"{mc['prob_spd_20']}%")
        else:
            self.mc_wrap.setVisible(False)

        if not recs:
            empty = QLabel("当前流派库中暂无高适配英雄")
            self.theme.style(empty, "color: %text_secondary%; padding: 6px; font-size: 14px;")
            self.hero_list_lay.addWidget(empty)
        else:
            for idx, m in enumerate(recs, 1):
                self.hero_list_lay.addWidget(HeroRowWidget(idx, m, self._tooltip))
        self.gradeChanged.emit()

    def _apply_card_theme(self, accent: str, pill_bg: str, pill_fg: str, pill_text: str):
        self.theme.style(self,
            f"QFrame#gearAccordionCard {{ background: %card%; border: 1px solid %soft_border%; border-left: 3px solid {accent}; border-radius: 14px; }}"
            f"QFrame#gearAccordionCard:hover {{ border-color: %border_strong%; border-left-color: {accent}; }}"
        )
        self.lbl_grade_pill.setText(pill_text)
        pill_bg, pill_fg = self.theme.grade_pill(accent, pill_bg, pill_fg)
        self.theme.style(self.lbl_grade_pill,
            f"background: {pill_bg}; color: {pill_fg}; border: 1px solid {accent}; "
            f"border-radius: 5px; padding: 2px 7px; font-weight: 700; font-size: 14px;"
        )


class MainOverlayWindow(QMainWindow):
    minimizedToTray = Signal()
    hotkeysChanged = Signal(str, str, str)
    detailRequested = Signal()
    overviewChanged = Signal()

    def __init__(self, project_root: Path, parent=None, *, frame_source=None):
        super().__init__(parent)
        self.theme = AdvisorTheme(embedded_theme() if frame_source is not None else None)
        if self.theme.host:
            self.theme.host.changed.connect(self._refresh_theme)
        self._frame_source = frame_source
        self.root = Path(project_root)
        self.cfg_mgr = ConfigManager(self.root)
        self.cfg = self.cfg_mgr.load()
        self.updater = DataFoundationUpdater(self.root)
        self.library = self.updater.load_dist()
        self.profile_manager = AccountProfileManager(self.root)
        self._profile_error = ""
        try:
            self.profile = self.profile_manager.load() or self._preset_profile()
        except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
            self.profile = self._preset_profile()
            self._profile_error = f"画像读取失败，当前使用阶段预设：{exc}"
        self._inventory_path = self.root / "data" / "inventory_scores.json"
        self._inventory = None
        self._inventory_job = None
        self._inventory_replaced = False
        self._inventory_error = ""
        self._inventory_context = scoring_context(self.library, self.cfg.rating_tier)
        try:
            if self._inventory_path.is_file():
                self._inventory = Inventory.load(self._inventory_path)
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            pass
        source = self._source_from_cache()
        meta = self.profile["meta"]
        if meta.get("version") != PROFILE_VERSION:
            self.profile = build_preset_profile(meta["stage_preset"], meta["modes"], meta["goal_mode"],
                                                self.library["builds"], pool_supply=meta.get("pool_supply"))
            if meta.get("version") in (2, 3) and "planning_budgets" in meta:
                self.profile["meta"]["planning_budgets"] = meta["planning_budgets"]
            if source is None and meta["source"] == "gear_txt":
                self._profile_error = "找不到原始存档，暂用阶段预设。重新导入 gear.txt 可刷新清单。"
        self._rec_worker: Optional[MultiRecognizeWorker] = None
        self._tooltip = HeroTooltipPopup(self.theme)
        self._hud = GameHudOverlay(
            exclude_rect_fn=self._visible_frame_geometry,
            detail_hotkey=self.cfg.detail_hotkey,
        )
        self._hud.openDetailRequested.connect(self.focus_gear_detail)
        self._hud.closeRequested.connect(self.toggle_hud)
        self._toast = SingleGearToastOverlay(self._toast_target_rect, exclude_rect_fn=self._toast_excluded_geometry)
        self._detail_capture_rect = None
        self._tracker = build_scroll_tracker(self, frame_source=frame_source)
        self._tracker.scrollStarted.connect(self._on_game_scene_changed)
        self._tracker.settledForRescan.connect(self._silent_incremental_rescan)
        self._tracker.inventoryLeft.connect(self._on_inventory_left)
        self._last_capture_rect: Optional[Dict[str, int]] = None
        self._last_viewport_norm: Optional[Dict[str, float]] = None
        self._game_scene: Optional[str] = None
        self._capture_pending = False
        self._pending_detail_capture = False
        self._silent_scan_active = False
        self._silent_scan_retried = False
        self._force_quit = False
        self._cards: List[CollapsibleGearCard] = []
        self._cards_are_recognized = False
        self._active_filter = "all"
        self._planning_source = source
        self._strategy_page = None
        self._inventory_page = None
        self.current_report = None
        self._planning_timer = QTimer(self, singleShot=True, interval=100)
        self._planning_timer.timeout.connect(self._ensure_planning)

        if frame_source is None:
            self.setWindowTitle("E7 Gear Advisor")
            self.setMinimumWidth(660)
            self.resize(1000, 740)
            self._apply_window_flags()
        else:
            self.setWindowFlags(Qt.WindowType.Widget)
            frame_source.captured.connect(self._on_host_frame)
            frame_source.failed.connect(self._on_host_capture_error)
        self.theme.style(self, MODERN_QSS)
        self._build_ui()
        if frame_source is None:
            self._load_demo_list()
        else:
            self._populate_cards([], "")
        self.btn_inventory.setText(f"装备库  {len(self._inventory.items) if self._inventory else 0}")

    @property
    def strategy_page(self):
        self._ensure_planning()
        return self._strategy_page

    @property
    def inventory_page(self):
        self._ensure_planning()
        return self._inventory_page

    def _ensure_planning(self):
        if self._strategy_page is not None or self._force_quit:
            return
        self._planning_timer.stop()
        selected = self.pages.currentIndex()
        self._strategy_page = StrategyPage(
            self.profile_manager, self.profile, lambda: self.library["builds"], self._detail_card,
            self.import_gear, self.export_gear, theme=self.theme)
        self._strategy_page.profileUpdated.connect(self._on_profile_updated)
        self._strategy_page.reportReady.connect(self._report_changed)
        self.btn_refresh.clicked.connect(self._strategy_page.refresh)
        self._inventory_page = InventoryPage(self._detail_card, theme=self.theme)
        with QSignalBlocker(self.pages):
            for placeholder in self._planning_placeholders:
                self.pages.removeWidget(placeholder)
                placeholder.deleteLater()
            self.pages.addWidget(self._strategy_page)
            self.pages.addWidget(self._inventory_page)
            self.pages.setCurrentIndex(selected)
        self._planning_placeholders = ()
        source = self._planning_source
        self._refresh_inventory(source)
        inventory = self._inventory if self._inventory_context_matches() else None
        self._strategy_page.set_archive(inventory)
        self._inventory_page.set_inventory(inventory)
        if source and self._inventory_job is None:
            if self._inventory is None:
                self._calculate_inventory(source)
            else:
                self._strategy_page.set_source(source)
        elif self._inventory is not None and not self._inventory_context_matches() and self._inventory_job is None:
            self._strategy_page.show_status("找不到原始存档。重新导入 gear.txt 可修正穿戴记录。")
        elif self._profile_error:
            self._strategy_page.show_status(self._profile_error)

    def _refresh_theme(self):
        self.theme.refresh()
        for card in self.findChildren(CollapsibleGearCard):
            grade = card.current_grade
            card._apply_card_theme(*GRADE_STYLES[grade], "异常" if grade == "!" else f"{grade}级")

    def _preset_profile(self):
        try:
            return build_preset_profile(self.cfg.account_stage, self.cfg.target_modes, self.cfg.goal_mode,
                                        self.library.get("builds", []))
        except (AttributeError, TypeError, ValueError):
            defaults = AppConfig()
            return build_preset_profile(defaults.account_stage, defaults.target_modes, defaults.goal_mode,
                                        self.library.get("builds", []))

    def _active_profile(self):
        return self.profile if self.cfg.use_roi_engine else None

    def _on_profile_updated(self, profile):
        self.profile = profile
        self._profile_error = ""
        meta = profile["meta"]
        self.cfg.account_stage, self.cfg.target_modes, self.cfg.goal_mode = (
            meta["stage_preset"], meta["modes"], meta["goal_mode"])
        self.cfg_mgr.save(self.cfg)
        for card in self._cards:
            card.re_evaluate()
        self._sync_hud()
        self.overviewChanged.emit()

    def _source_from_cache(self):
        meta = self.profile["meta"]
        if self._inventory is None:
            paths = (meta.get("gear_path"),)
        else:
            snapshot = self._inventory.snapshot
            name = snapshot.get("source", "")
            profile_path = meta.get("gear_path")
            paths = (snapshot.get("source_path"), self.root / "data" / Path(name).name,
                     profile_path if profile_path and Path(profile_path).name == name else None)
        return next((Path(path) for path in paths if path and Path(path).is_file()), None)

    def _inventory_context_matches(self):
        return self._inventory is not None and self._inventory.context == self._inventory_context

    def _detail_card(self, gear, decision, item):
        card = CollapsibleGearCard(1, gear, lambda: self.library["builds"],
                                   lambda: self.cfg.rating_tier, self._tooltip,
                                   saved_gear=gear, saved_item=item, saved_decision=decision)
        card.set_expanded(True)
        return card

    def _report_changed(self, report):
        self.current_report = report
        save_queue_summary(self.root, report)
        self.inventory_page.set_report(report)
        count = len(report["recommended"]) if report else 0
        self.btn_strategy.setText(f"强化清单  {count}")
        self.overviewChanged.emit()

    def open_queue(self, *, slot=None, item_id=None, unfinished=False):
        self.pages.setCurrentIndex(1)
        self.strategy_page.open_queue(slot=slot, item_id=item_id, unfinished=unfinished)

    def _visible_frame_geometry(self):
        window = self.window()
        return window.frameGeometry() if window.isVisible() and not window.isMinimized() else None

    def moveEvent(self, event):
        super().moveEvent(event)
        self._hud.refresh_main_window_overlap()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'btn_more'):
            self._update_capture_toolbar()
        self._hud.refresh_main_window_overlap()

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "_planning_timer") and self._strategy_page is None:
            self._planning_timer.start()
        self._hud.refresh_main_window_overlap()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._hud.refresh_main_window_overlap()

    def _apply_window_flags(self):
        flags = Qt.WindowType.Window
        if self.cfg.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setWindowOpacity(self.cfg.window_opacity)

    def _build_ui(self):
        central = QWidget()
        central.setObjectName("advisorContent")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(0)
        root.setContentsMargins(0, 0, 0, 0)

        top_bar = QFrame()
        top_bar.setObjectName("topBar")
        nav = QHBoxLayout(top_bar)
        nav.setContentsMargins(22, 9, 22, 9)
        nav.setSpacing(6)

        self.pages = QStackedWidget()
        self.nav_buttons = []
        for index, name in enumerate(("实时评估", "强化清单  0", "装备库  0")):
            button = QPushButton(name)
            button.setObjectName("viewPill")
            button.clicked.connect(lambda checked=False, page=index: self.pages.setCurrentIndex(page))
            nav.addWidget(button)
            self.nav_buttons.append(button)
        self.btn_strategy, self.btn_inventory = self.nav_buttons[1:]
        nav.addStretch(1)

        self.actions = QStackedWidget()
        self.btn_cap = QPushButton()
        self.btn_cap.setObjectName("primaryBtn")
        self.btn_cap.clicked.connect(self.trigger_capture)
        self.btn_list_capture = QPushButton("扫装备列表")
        self.btn_list_capture.setToolTip("识别背包或批量强化界面里的可见装备卡片")
        self.btn_list_capture.clicked.connect(self.trigger_list_capture)
        self.btn_hud = QPushButton()
        self.btn_hud.clicked.connect(self._toggle_hud)
        self.btn_paste = QPushButton("粘贴图片")
        self.btn_paste.clicked.connect(self.recognize_clipboard)
        self.btn_more = QToolButton()
        self.btn_more.setText("更多")
        self.btn_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.btn_more)
        self._scan_action = menu.addAction("扫装备列表", self.trigger_list_capture)
        self._hud_action = menu.addAction("HUD", self._toggle_hud)
        menu.addAction("粘贴图片", self.recognize_clipboard)
        self.btn_more.setMenu(menu)
        live_actions = QWidget()
        row = QHBoxLayout(live_actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        for button in (self.btn_cap, self.btn_list_capture, self.btn_hud, self.btn_paste, self.btn_more):
            button.setProperty("toolbar", True)
            row.addWidget(button)
        self.actions.addWidget(live_actions)
        self.btn_refresh = QPushButton("刷新清单")
        self.btn_import_gear = QPushButton("导入 gear.txt")
        self.btn_import_gear.clicked.connect(self.import_gear)
        for action in (self.btn_refresh, self.btn_import_gear):
            action.setObjectName("primaryBtn")
            action.setProperty("toolbar", True)
            area = QWidget()
            layout = QHBoxLayout(area)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addStretch()
            layout.addWidget(action)
            self.actions.addWidget(area)
        self.btn_settings = QPushButton("热键与流派库")
        self.btn_settings.setProperty("toolbar", True)
        self.btn_settings.setToolTip("评估设置与数据底座更新")
        self.btn_settings.clicked.connect(lambda: self.open_settings_dialog(initial_tab=0))
        nav.addWidget(self.btn_settings)
        root.addWidget(top_bar)
        heading = QWidget()
        heading_layout = QVBoxLayout(heading)
        heading_layout.setContentsMargins(22, 14, 22, 0)
        self.page_header = SectionHeader(self.theme, "", action=self.actions)
        heading_layout.addWidget(self.page_header)
        root.addWidget(heading)

        body = QWidget()
        b_lay = QVBoxLayout(body)
        b_lay.setContentsMargins(22, 13, 22, 12)
        b_lay.setSpacing(9)

        self.filter_bar = QWidget()
        filters = QHBoxLayout(self.filter_bar)
        filters.setContentsMargins(0, 0, 0, 0)
        self.filter_labels = {"all": "全部", "keep": "建议强化", "warn": "观望", "drop": "建议清理"}
        self.filter_btns = {}
        for key, label in self.filter_labels.items():
            button = QPushButton(label)
            button.setObjectName("filterPill")
            button.clicked.connect(lambda _, k=key: self._set_filter(k))
            self.filter_btns[key] = button
            filters.addWidget(button)
        filters.addStretch()
        self.btn_toggle_all = QPushButton("全部展开")
        self.btn_toggle_all.clicked.connect(self._toggle_all_cards)
        filters.addWidget(self.btn_toggle_all)
        self.filter_bar.hide()
        b_lay.addWidget(self.filter_bar)

        self.status_bar = QLabel()
        self.status_bar.setWordWrap(True)
        self.theme.style(self.status_bar, "color: %text_secondary%; font-size: 14px;")
        b_lay.addWidget(self.status_bar)

        self.empty_capture = QLabel()
        self.empty_capture.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_capture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_capture.setWordWrap(True)
        self.theme.style(self.empty_capture, "color: %text_secondary%; font-size: 14px;")
        b_lay.addWidget(self.empty_capture, 1)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.list_container = QWidget()
        self.theme.style(self.list_container, "background: transparent;")
        self.list_lay = QVBoxLayout(self.list_container)
        self.list_lay.setContentsMargins(0, 0, 4, 0)
        self.list_lay.setSpacing(8)
        self.list_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.list_lay.addStretch()
        self.scroll.setWidget(self.list_container)
        b_lay.addWidget(self.scroll, 1)

        self.pages.addWidget(body)
        self._planning_placeholders = (QWidget(), QWidget())
        for placeholder in self._planning_placeholders:
            self.pages.addWidget(placeholder)
        self.pages.currentChanged.connect(self._change_page)
        root.addWidget(self.pages, 1)
        self._change_page(0)
        self._refresh_capture_labels()
        self._update_capture_toolbar()

    def _change_page(self, index):
        if index in (1, 2):
            self._ensure_planning()
        titles = (
            ("实时评估", "识别当前装备，按下一档建议操作。"),
            ("强化清单", "先选值得投石的装备，只安排下一档。"),
            ("装备库", "按部位、套装或强化阶段筛选；选中装备查看下一档。"),
        )
        if 0 <= index < len(titles):
            self.page_header.set_copy(*titles[index])
        self.actions.setCurrentIndex(index)
        for page, button in enumerate(self.nav_buttons):
            button.setProperty("active", index == page)
            button.style().unpolish(button)
            button.style().polish(button)

    def _update_capture_toolbar(self):
        compact = self.width() < 850
        for button in (self.btn_list_capture, self.btn_hud, self.btn_paste):
            button.setVisible(not compact)
        self.btn_more.setVisible(compact)

    def _refresh_capture_labels(self):
        capture_key = display_hotkey(self.cfg.capture_hotkey)
        self.btn_cap.setText(f"识别单件 ({capture_key})")
        self.btn_cap.setToolTip("打开装备详情或单件强化页后识别当前装备")
        enabled = self._hud.is_enabled()
        hud_key = display_hotkey(self.cfg.hud_toggle_hotkey)
        self.btn_hud.setText(f"HUD ({hud_key})")
        self.btn_hud.setToolTip(f"HUD 已{'开启' if enabled else '关闭'} · 点击切换")
        self.btn_hud.setCheckable(True)
        self.btn_hud.setChecked(enabled)
        self._hud_action.setText(f"{'关闭' if enabled else '开启'} HUD ({hud_key})")

    def _update_inventory_buttons(self):
        busy = self._inventory_job is not None
        for button in (self.strategy_page.offline_export, self.strategy_page.import_button,
                       self.strategy_page.summary_import, self.btn_import_gear):
            button.setEnabled(not busy)
        count = len(self._inventory.items) if self._inventory else 0
        self.btn_inventory.setText(f"装备库  {count}")

    def export_gear(self):
        if self._inventory_job is not None:
            return
        dialog = GearExportDialog(self.root, self)
        if dialog.exec() and dialog.saved_path is not None:
            self._calculate_inventory(dialog.saved_path, replaced=True)

    def import_gear(self):
        if self._inventory_job is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "导入 Fribbels 装备存档", str(self.root / "data"),
            "Fribbels 存档 (*.txt *.json);;所有文件 (*)",
        )
        if filename:
            self._calculate_inventory(Path(filename), replaced=True)

    def _calculate_inventory(self, source, *, replaced=False):
        self._ensure_planning()
        if self._inventory_job is not None:
            return
        self._inventory_error = ""
        self._inventory_replaced = replaced
        self._inventory_job = InventoryWorker(
            source, self.library, self.cfg.rating_tier, self._inventory_path, self,
        )
        self._inventory_job.progress.connect(self._inventory_progress)
        self._inventory_job.finished.connect(self._inventory_finished)
        self._update_inventory_buttons()
        self.strategy_page.show_status("正在读取存档与评估装备库…")
        self.inventory_page.info.setText("正在读取存档与评估装备库…")
        self._inventory_job.start()

    def _inventory_progress(self, done, total):
        self.strategy_page.show_status(f"正在计算装备库评分 · {done} / {total}")
        self.inventory_page.info.setText(f"正在计算装备库评分 · {done} / {total}")

    def _inventory_finished(self):
        job = self._inventory_job
        replaced = self._inventory_replaced
        self._inventory_job = None
        job.deleteLater()
        if self._force_quit:
            return
        if job.error:
            self._inventory_error = job.error
            self._update_inventory_buttons()
            self.strategy_page.show_status(f"装备库计算失败：{job.error}")
            self.inventory_page.info.setText(f"装备库计算失败：{job.error}")
            return
        self._inventory = job.inventory
        self.inventory_page.set_inventory(self._inventory)
        self.strategy_page.set_archive(self._inventory)
        self._refresh_inventory()
        if self._inventory_job is not None:
            return
        if self._cards_are_recognized:
            for card in self._cards:
                card._inventory_lookup = self._lookup_inventory
                card.re_evaluate()
        total = len(self._inventory.items)
        valid = sum(item["evaluation"]["valid"] for item in self._inventory.items)
        if self._cards:
            self._set_capture_status(f"装备库已评分 {valid} / {total} 件 · {self._inventory.snapshot['hero_count']} 条英雄记录")
        if isinstance(job.source, Path):
            self.strategy_page.set_source(job.source, replaced=replaced)
        elif self.strategy_page.job is None:
            self.strategy_page.show_status("")

    def _refresh_inventory(self, source=None):
        self._inventory_context = scoring_context(self.library, self.cfg.rating_tier)
        if self._inventory is not None and self._inventory.context != self._inventory_context:
            source = source or self._source_from_cache()
            if self._inventory.snapshot.get("evaluation_version") != EVALUATION_VERSION:
                if source is not None:
                    self._calculate_inventory(source)
            else:
                self._calculate_inventory(self._inventory.snapshot)
        self._update_inventory_buttons()

    def _lookup_inventory(self, gear):
        if self._inventory is None:
            return None, "装备库正在计算" if not self._inventory_error else "装备库评分失败，请重新导入"
        if self._inventory_error and self._inventory.context != self._inventory_context:
            return None, "装备库评分失败，请重新导入"
        return self._inventory.lookup(gear, self._inventory_context)

    def _set_filter(self, key: str):
        self._active_filter = key
        for k, btn in self.filter_btns.items():
            btn.setProperty("active", k == key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._apply_filter_visibility()

    def _apply_filter_visibility(self):
        counts = dict.fromkeys(self.filter_btns, 0)
        for card in self._cards:
            evaluation = card.last_eval
            headline = advice_copy(card.last_gear, evaluation)[0] if evaluation.get("valid") else ""
            key = ("keep" if headline.startswith("强化到") else
                   "drop" if "停手" in headline and "锁" not in headline else "warn")
            counts[key] += 1
            card.setVisible(self._active_filter in ("all", key))
        counts["all"] = len(self._cards)
        for key, button in self.filter_btns.items():
            button.setText(f"{self.filter_labels[key]} {counts[key]}")
        self.filter_bar.setVisible(len(self._cards) > 1)

    def _clear_cards(self):
        self._cards.clear()
        while self.list_lay.count():
            item = self.list_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.list_lay.addStretch()
        self.btn_toggle_all.setText("全部展开")

    def _populate_cards(self, gears: List[Dict], status_msg: str, *, recognized=False):
        self._clear_cards()
        self._cards_are_recognized = recognized
        use_inventory = recognized and (self._inventory is not None or self._inventory_job is not None)
        stretch = self.list_lay.takeAt(self.list_lay.count() - 1)
        if gears:
            for idx, g in enumerate(gears, 1):
                card = CollapsibleGearCard(
                    index=idx,
                    gear=g,
                    get_builds_fn=lambda: self.library.get("builds", []),
                    get_tier_fn=lambda: self.cfg.rating_tier,
                    tooltip=self._tooltip,
                    inventory_lookup=self._lookup_inventory if use_inventory else None,
                    get_profile_fn=self._active_profile,
                    live_detail=recognized and len(gears) == 1 and g.get("_roi_source_complete") is True,
                )
                card.gradeChanged.connect(self._on_card_grade_changed)
                card.hoverChanged.connect(self._hud.set_highlight)
                card.set_expanded(len(gears) == 1)
                self._cards.append(card)
                self.list_lay.addWidget(card)
        if stretch:
            self.list_lay.addItem(stretch)
        self._set_filter("all")
        self._sync_hud()
        if use_inventory and self._game_scene != DETAIL_SCAN:
            matched = sum(card.inventory_item is not None for card in self._cards)
            status_msg += f" · 装备库匹配 {matched} / {len(gears)}"
        self._set_capture_status(status_msg)

    def _set_capture_status(self, message):
        has_cards = bool(self._cards)
        self.status_bar.setText(message)
        self.status_bar.setVisible(has_cards and bool(message))
        self.scroll.setVisible(has_cards)
        self.empty_capture.setVisible(not has_cards)
        if not has_cards:
            self.empty_capture.setText(message or
                "打开装备详情或单件强化页，再点「识别单件」。\n整屏背包或批量强化请用「扫装备列表」。")

    def _on_card_grade_changed(self):
        self._apply_filter_visibility()
        self._sync_hud()

    def _sync_hud(self):
        hud_items = [
            {
                "index": c.index,
                "grade": c.current_grade,
                "gs": c.current_gs,
                "exp_gs": c.current_exp_gs,
                "norm_rect": c.norm_rect,
                "grid_pos": c.grid_pos,
                "gear": c.last_gear,
                "eval": c.last_eval,
            }
            for c in self._cards
            if c.norm_rect
        ]
        vp = next((c.viewport_rect for c in self._cards if c.viewport_rect), None)
        self._last_viewport_norm = vp
        rect = self._last_capture_rect if self._game_scene else None
        self._hud.update_overlay(rect, hud_items, viewport_norm=vp)

        # Follow inventory wheel and drag gestures while the HUD is enabled.
        if self.cfg.auto_follow_scroll and self._hud.is_enabled() and rect and vp:
            self._tracker.start_tracking(rect, vp, self._game_scene)
        else:
            self._tracker.stop_tracking()

    def _on_game_scene_changed(self):
        # Hide labels while gear cards are moving under them.
        if not self._scan_in_progress():
            self._hud.hide_all()

    def _on_inventory_left(self):
        self._game_scene = None
        self._hud.update_overlay(None, [])

    def _scan_in_progress(self) -> bool:
        return self._capture_pending or (self._rec_worker is not None and self._rec_worker.isRunning())

    def _silent_incremental_rescan(self):
        if self._scan_in_progress():
            return
        if not self._hud.is_enabled():
            return
        self._tracker.set_paused(True)
        self._silent_scan_active = True
        self._silent_scan_retried = False
        self._capture_pending = True
        self._hud.hide_all()
        QApplication.processEvents()
        QTimer.singleShot(80, self._do_silent_capture)

    def _do_silent_capture(self):
        if self._force_quit:
            return
        if not self._hud.is_enabled():
            self._finish_silent_scan()
            return
        if self._frame_source is not None:
            self._frame_source.request()
            return
        self._capture_pending = False
        try:
            frame = self._capture_game()
        except Exception:
            frame = None
        if frame is None:
            self._on_inventory_left()
            self._finish_silent_scan()
            return
        png, game_rect = frame
        self._run_recognition(png, silent=True, game_rect=game_rect)

    def _finish_silent_scan(self):
        self._capture_pending = False
        self._silent_scan_active = False
        self._tracker.set_paused(False)

    def hud_enabled(self):
        return self._hud.is_enabled()

    def toggle_hud(self):
        self.set_hud_enabled(not self.hud_enabled())

    def set_hud_enabled(self, nxt):
        if nxt == self.hud_enabled():
            return
        needs_refresh = nxt and not self._scan_in_progress() and self._last_capture_rect is not None
        if needs_refresh:
            self._hud.update_overlay(None, [])
        self._hud.set_enabled(nxt)
        self._refresh_capture_labels()
        if nxt:
            self.theme.style(self.btn_hud, "background: %accent_soft%; border-color: %accent%; color: %accent_text%; font-weight: 600;")
            if needs_refresh:
                self._silent_incremental_rescan()
        else:
            self._tracker.stop_tracking()
            self.theme.style(self.btn_hud, "")

    def _toggle_hud(self):
        self.toggle_hud()

    def _load_demo_list(self):
        demo = [
            {
                "rank": "Epic", "level": 85, "enhance": 0, "set": "LifestealSet",
                "gear": "Necklace", "main": {"type": "CriticalHitDamagePercent", "value": 13},
                "substats": [
                    {"type": "EffectResistancePercent", "value": 7},
                    {"type": "AttackPercent", "value": 8},
                    {"type": "HealthPercent", "value": 7},
                    {"type": "DefensePercent", "value": 6},
                ],
            },
            {
                "rank": "Epic", "level": 85, "enhance": 0, "set": "WeakeningSet",
                "gear": "Armor", "main": {"type": "Defense", "value": 60},
                "substats": [
                    {"type": "HealthPercent", "value": 8},
                    {"type": "Speed", "value": 4},
                    {"type": "CriticalHitChancePercent", "value": 5},
                    {"type": "EffectivenessPercent", "value": 6},
                ],
            },
        ]
        self._populate_cards(demo, "示例预览 · 打开装备详情或单件强化页，再点「识别单件」")

    def _toggle_all_cards(self):
        visible_cards = [c for c in self._cards if c.isVisible()]
        if not visible_cards:
            return
        any_collapsed = any(not c._expanded for c in visible_cards)
        for c in visible_cards:
            c.set_expanded(any_collapsed)
        self.btn_toggle_all.setText("全部折叠" if any_collapsed else "全部展开")

    def set_toast_enabled(self, enabled):
        self.cfg.single_gear_toast = enabled
        self.cfg_mgr.save(self.cfg)
        if not enabled:
            self._toast.hide()

    def _toast_target_rect(self):
        if self._frame_source is not None:
            if self._frame_source.is_game_foreground() or self.window().isActiveWindow():
                return self._frame_source.game_rect()
        elif is_game_window_foreground() or self.isActiveWindow():
            return find_game_window_rect()
        return None

    def _toast_excluded_geometry(self):
        if self.window().isActiveWindow():
            return self._visible_frame_geometry()
        return None

    def _present_detail_toast(self, gear, evaluation):
        if self.cfg.single_gear_toast and self._detail_capture_rect is not None:
            if rect := self._toast_target_rect():
                self._toast.present(rect, gear, evaluation)

    def trigger_capture(self):
        self._start_capture(detail=True)

    def trigger_list_capture(self):
        self._start_capture(detail=False)

    def _set_capture_buttons_enabled(self, enabled):
        self.btn_cap.setEnabled(enabled)
        self.btn_list_capture.setEnabled(enabled)
        self._scan_action.setEnabled(enabled)

    def _start_capture(self, *, detail):
        self.pages.setCurrentIndex(0)
        if self._scan_in_progress():
            return
        self._capture_pending = True
        self._detail_capture_rect = None
        if self._frame_source is None or not detail:
            self._toast.hide()
        self._pending_detail_capture = detail
        self._silent_scan_active = False
        self._tracker.stop_tracking()
        self._hud.hide_all()
        self._set_capture_buttons_enabled(False)
        if self._frame_source is not None:
            self._set_capture_status("正在获取游戏窗口画面…")
            self._frame_source.request()
            return
        was_visible = self.isVisible()
        if was_visible:
            self.hide()
        QApplication.processEvents()
        QTimer.singleShot(140, lambda: self._do_capture_after_hide(was_visible, detail=detail))

    def _capture_game(self, *, detail=False):
        game_rect = find_game_window_rect()
        if game_rect is None:
            return None
        png, rect = capture_region_with_rect(region=game_rect, auto_game_window=False)
        with Image.open(io.BytesIO(png)) as image:
            scene = DETAIL_SCAN if detail else detect_gear_scene(image)
            if scene is None:
                return None
        self._detail_capture_rect = rect if detail else None
        self._last_capture_rect = None if detail else rect
        self._game_scene = scene
        return png, self._last_capture_rect

    def _do_capture_after_hide(self, restore_visible: bool, *, detail=False):
        if self._force_quit:
            return
        self._capture_pending = False
        try:
            frame = self._capture_game(detail=detail)
        except Exception as e:
            if restore_visible:
                self.show()
            self._set_capture_buttons_enabled(True)
            QMessageBox.critical(self, "截屏失败", str(e))
            return
        if restore_visible:
            self.show()
            self.raise_()
        if frame is None:
            self._on_inventory_left()
            self._set_capture_buttons_enabled(True)
            if detail:
                self._populate_cards([], "请保持游戏窗口可见，再识别单件装备")
            else:
                self._set_capture_status("请打开背包装备栏或批量强化界面再识别")
            return
        png, game_rect = frame
        self._run_recognition(png, silent=False, game_rect=game_rect)

    def _on_host_frame(self, frame, rect):
        self._capture_pending = False
        if self._force_quit:
            return
        silent = self._silent_scan_active
        if silent and not self._hud.is_enabled():
            self._finish_silent_scan()
            return
        image = Image.fromarray(frame[:, :, :3][:, :, ::-1])
        self._game_scene = DETAIL_SCAN if not silent and self._pending_detail_capture else detect_gear_scene(image)
        self._detail_capture_rect = rect if self._game_scene == DETAIL_SCAN else None
        self._last_capture_rect = rect if self._game_scene not in (None, DETAIL_SCAN) else None
        if self._game_scene is None:
            self._on_host_capture_error("请打开背包装备栏或批量强化界面再识别")
            return
        png = io.BytesIO()
        image.save(png, format="PNG")
        self._run_recognition(png.getvalue(), silent=silent, game_rect=self._last_capture_rect)

    def _on_host_capture_error(self, message):
        self._capture_pending = False
        if self._force_quit:
            return
        if self._silent_scan_active:
            self._silent_scan_active = False
            self._on_inventory_left()
            self._tracker.stop_tracking()
        else:
            self._set_capture_buttons_enabled(True)
            if self._pending_detail_capture:
                self._toast.hide()
                self._populate_cards([], message)
            else:
                self._set_capture_status(message)

    def recognize_clipboard(self):
        self.pages.setCurrentIndex(0)
        if self._scan_in_progress():
            return
        cb = QGuiApplication.clipboard()
        img = cb.image()
        if img.isNull():
            self._set_capture_status("剪贴板没有图片。先复制一张截图，再点「粘贴图片」。")
            return
        self._silent_scan_active = False
        self._tracker.stop_tracking()
        self._last_capture_rect = None
        self._game_scene = None
        self._detail_capture_rect = None
        self._toast.hide()
        self._hud.hide_all()
        self._run_recognition(qimage_to_png_bytes(img), silent=False)

    def focus_gear_detail(self, index: int):
        """Wake main window from tray, collapse other cards, expand #index and scroll right to it."""
        if self._frame_source is not None:
            self.detailRequested.emit()
        else:
            self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()
        self.pages.setCurrentIndex(0)
        self._set_filter("all")
        target = None
        for c in self._cards:
            is_target = (c.index == index)
            c.set_expanded(is_target)
            if is_target:
                target = c
        self.btn_toggle_all.setText("全部展开")
        if target is not None:
            QTimer.singleShot(30, lambda: self.scroll.ensureWidgetVisible(target, 0, 24))

    def open_hovered_detail(self):
        self._hud.open_current_hovered_detail()

    def changeEvent(self, event):
        if self._frame_source is None and event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            # Minimize directly to system tray while keeping the game HUD & scroll tracker alive!
            QTimer.singleShot(0, self._hide_to_tray)
        super().changeEvent(event)

    def _hide_to_tray(self):
        self.hide()
        self.minimizedToTray.emit()

    def closeEvent(self, event):
        if self._force_quit:
            self._tracker.stop_tracking()
            self._hud.hide_all()
            self._tooltip.hide()
            event.accept()
            super().closeEvent(event)
        else:
            # Close button minimizes to tray so game HUD keeps working smoothly
            event.ignore()
            self._hide_to_tray()

    def force_quit(self):
        if self._force_quit:
            return
        self._force_quit = True
        if self._frame_source is not None:
            self._frame_source.dispose()
        self._tracker.dispose()
        self._hud.hide_all()
        self._tooltip.hide()
        if self._rec_worker is not None:
            self._rec_worker.wait()
        if self._inventory_job is not None:
            self._inventory_job.requestInterruption()
            self._inventory_job.wait()
        self._planning_timer.stop()
        if self._strategy_page is not None:
            self._strategy_page.shutdown()
        self._toast.hide()
        self._toast.deleteLater()
        self.close()
        self._hud.deleteLater()
        self._tooltip.deleteLater()

    def _run_recognition(self, png_bytes: bytes, silent: bool = False, game_rect: Optional[Dict[str, int]] = None):
        if self._scan_in_progress():
            return
        if not silent:
            self._set_capture_status("正在识别当前装备…" if self._game_scene == DETAIL_SCAN else "正在识别当前画面中的装备…")
            self._set_capture_buttons_enabled(False)
        debug_dir = self.root / "data" if self._frame_source is None else None
        self._rec_worker = MultiRecognizeWorker(png_bytes, self.cfg, debug_dir=debug_dir,
                                               game_scene=self._game_scene if game_rect is not None
                                               or self._game_scene == DETAIL_SCAN else None)
        self._rec_worker.done.connect(self._on_rec_done)
        self._rec_worker.error.connect(self._on_rec_error)
        if game_rect is not None:
            self._hud.begin_recognition(game_rect)
        self._rec_worker.start()

    def _on_rec_done(self, items: List[Tuple[Dict, bool, List[str]]]):
        self._hud.end_recognition()
        if self._force_quit:
            return
        was_silent = self._silent_scan_active
        use_inventory = self._inventory is not None or self._inventory_job is not None
        invalid_count = sum(
            not valid and (not use_inventory or self._lookup_inventory(gear)[0] is None)
            for gear, valid, _ in items
        )
        # The game can briefly show its own gear detail over the grid after
        # release. A batch of invalid cards warrants one more clean capture.
        if (was_silent and not self._silent_scan_retried and self._hud.is_enabled()
                and invalid_count >= 2 and invalid_count * 3 >= len(items)):
            self._silent_scan_retried = True
            self._capture_pending = True
            QTimer.singleShot(360, self._do_silent_capture)
            return
        self._set_capture_buttons_enabled(True)
        self._silent_scan_active = False
        gears = [g for g, _, _ in items]
        if was_silent and not gears:
            # User navigated away from inventory -> keep HUD cleanly hidden
            self._hud.hide_all()
            self._tracker.set_paused(False)
            return
        if not was_silent and self._frame_source is None and self._game_scene != DETAIL_SCAN:
            self.show()
            self.raise_()
        status = f"已识别 {len(gears)} 件装备，{invalid_count} 件待校对" if invalid_count else f"已识别 {len(gears)} 件装备"
        if self._game_scene == BULK_ENHANCEMENT:
            status += "（批量强化）"
        elif self._game_scene == DETAIL_SCAN:
            status += "（单件）"
        elif self._game_scene:
            follow = self.cfg.auto_follow_scroll and self._hud.is_enabled()
            status += f"（滚动自动跟随已{'开启' if follow else '关闭'}）"
        self._populate_cards(gears, status, recognized=True)
        if not was_silent and self._game_scene == DETAIL_SCAN:
            if len(self._cards) == 1:
                card = self._cards[0]
                card.set_expanded(True)
                self._present_detail_toast(card.last_gear, card.last_eval)
            else:
                self._present_detail_toast({}, {"valid": False, "errors": ["请打开一件装备的详情或强化页。"]})

    def _on_rec_error(self, err: str):
        self._hud.end_recognition()
        if self._force_quit:
            return
        self._set_capture_buttons_enabled(True)
        was_silent = self._silent_scan_active
        self._silent_scan_active = False
        if was_silent:
            self._hud.hide_all()
            self._tracker.set_paused(False)
            return
        if self._game_scene == DETAIL_SCAN:
            self._populate_cards([], f"单件识别未完成：{err}")
            self._present_detail_toast({}, {"valid": False, "errors": ["请在单件详情或强化页重新识别。"]})
        elif self._frame_source is not None:
            self._set_capture_status(f"识图失败：{err}")
        else:
            self._set_capture_status("❌ 识图失败")
            QMessageBox.warning(self, "识图失败", err)

    def _on_library_updated(self, new_lib: Dict):
        self.library = new_lib
        meta = self.profile["meta"]
        if meta["source"] == "preset":
            self.profile = build_preset_profile(meta["stage_preset"], meta["modes"], meta["goal_mode"],
                                                new_lib["builds"], pool_supply=meta.get("pool_supply"))
        else:
            source = self._source_from_cache()
            if source:
                self.strategy_page.set_source(source)
        self._refresh_inventory()
        for c in self._cards:
            c.re_evaluate()
        if self._inventory_job is None:
            self._set_capture_status(f"✅ 数据底座已热更新至 v{new_lib.get('version')} 并重算全部列表")

    def open_settings_dialog(self, initial_tab: int = 0):
        if self._frame_source is None:
            dlg = SettingsDialog(self.cfg, updater=self.updater, initial_tab=initial_tab, parent=self)
        else:
            dlg = SettingsDialog(self.cfg, updater=self.updater, initial_tab=initial_tab, parent=self, embedded=True)
        dlg.libraryUpdated.connect(self._on_library_updated)
        if dlg.exec():
            old_hotkeys = (self.cfg.capture_hotkey, self.cfg.hud_toggle_hotkey, self.cfg.detail_hotkey)
            self.cfg = dlg.to_config()
            self.cfg_mgr.save(self.cfg)
            if not self.cfg.single_gear_toast:
                self._toast.hide()
            hotkeys = (self.cfg.capture_hotkey, self.cfg.hud_toggle_hotkey, self.cfg.detail_hotkey)
            if hotkeys != old_hotkeys:
                self.hotkeysChanged.emit(*hotkeys)
            self._refresh_capture_labels()
            self._hud.set_detail_hotkey(self.cfg.detail_hotkey)
            if self._frame_source is None:
                self._apply_window_flags()
                self.show()
            self._refresh_inventory()
            for c in self._cards:
                c.re_evaluate()

    def open_updater_dialog(self):
        self.open_settings_dialog(initial_tab=1)
