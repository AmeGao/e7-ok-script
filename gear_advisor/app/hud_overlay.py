"""Click-through transparent HUD overlay drawn directly over the Epic Seven game window.

- Base HUD stays super clean: subtle colored card outline + bottom-left compact pill ([S 29→71])
  covering only the game's original dark bottom score bar (never blocking icons or 5 stat rows!)
- Hovering the mouse over ANY card right on the game screen pops up a click-through rich detail card
  (expected GS range, 20+ spd prob, action advice, Top 3 heroes, Top 1 substat breakdown & 4x2 median panel)
- The HUD canvas is mouse click-through. A separate window receives clicks on the close button.
"""

import sys
import time
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QPoint, QPropertyAnimation, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QFont, QGuiApplication, QPainter, QPen, QRegion
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from src.schema import VALID_SETS
from .build_labels import build_labels
from .config import DETAIL_HOTKEY, display_hotkey
from .advice import advice_copy, advice_detail_html, advice_headline_html, decision_badge, forecast_captions
from .theme import AdvisorTheme
from .ui_kit import StatusBadge, text_label

SLOT_CN = {
    "Weapon": "武器", "Helmet": "头盔", "Armor": "铠甲",
    "Necklace": "项链", "Ring": "戒指", "Boots": "鞋子",
}

# S/A/B/C/D = 红 / 橙 / 紫 / 蓝 / 灰（异常 ! 用亮黄区分）
GRADE_HUD_COLORS = {
    "S": ("#ef4444", "#3b0d14", "#fca5a5"),
    "A": ("#f97316", "#3b1a06", "#fdba74"),
    "B": ("#a855f7", "#2a1142", "#d8b4fe"),
    "C": ("#3b82f6", "#0c2344", "#93c5fd"),
    "D": ("#64748b", "#141821", "#94a3b8"),
    "!": ("#facc15", "#382d06", "#fef08a"),
}


def hud_clip_region(hud_rect: QRect, viewport: Optional[Dict[str, float]], main_rect: Optional[QRect]) -> QRegion:
    """Build a HUD-local paint region from the viewport and the visible main window frame."""
    full_rect = QRect(QPoint(), hud_rect.size())
    region = QRegion(full_rect)
    if viewport is not None:
        w, h = full_rect.width(), full_rect.height()
        viewport_rect = QRectF(viewport["x"] * w, viewport["y"] * h,
                               viewport["w"] * w, viewport["h"] * h).toAlignedRect()
        region = region.intersected(QRegion(viewport_rect))
    if main_rect is not None:
        local_rect = main_rect.translated(-hud_rect.x(), -hud_rect.y())
        region = region.subtracted(QRegion(local_rect))
    return region


def _apply_win32_click_through(widget: QWidget) -> None:
    """Apply Win32 styles for a click-through overlay that does not take focus."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = int(widget.winId())
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_NOACTIVATE = 0x08000000
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
    except Exception:
        pass


OVERLAY_FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)


def physical_game_rect(rect):
    for screen in QGuiApplication.screens():
        geo = screen.geometry()
        ratio = screen.devicePixelRatio()
        physical = QRect(geo.topLeft(), geo.size() * ratio)
        if physical.contains(rect["left"] + 10, rect["top"] + 10):
            return QRect(geo.left() + round((rect["left"] - geo.left()) / ratio),
                         geo.top() + round((rect["top"] - geo.top()) / ratio),
                         round(rect["width"] / ratio), round(rect["height"] / ratio))
    return QRect(rect["left"], rect["top"], rect["width"], rect["height"])


def single_gear_toast_copy(gear, evaluation):
    if not evaluation.get("valid"):
        errors = evaluation.get("errors") or ()
        return "请校对装备", errors[0] if errors else "打开评估页核对识别到的词条。", "校验异常", "warning"
    decision = evaluation.get("roi_decision")
    headline, reason = advice_copy(gear, evaluation)
    label, tone = decision_badge(decision) if decision else (headline, "push" if headline.startswith("强化") else "neutral")
    score = evaluation.get("fribbels_gs")
    metric = f"GS {score:.1f}" if score is not None else ""
    if decision:
        metric += f" · ROI {decision['roi']:.2f}"
    return label, reason or "本档按当前建议处理。", metric, tone


class SingleGearToastOverlay(QWidget):
    """A short-lived read-only decision; a new result updates the existing HWND."""

    def __init__(self, follow_rect=None, *, exclude_rect_fn=None, duration_ms=6000, fade_ms=160):
        super().__init__(None, OVERLAY_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._follow_rect = follow_rect
        self._exclude_rect_fn = exclude_rect_fn
        self._duration_ms = duration_ms
        theme = AdvisorTheme()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        surface = QFrame()
        surface.setObjectName("singleGearToast")
        surface.setStyleSheet("QFrame#singleGearToast { background: rgba(23, 30, 47, 236); "
                              "border: 1px solid #56637d; border-radius: 14px; }")
        row = QHBoxLayout(surface)
        row.setContentsMargins(13, 9, 13, 9)
        row.setSpacing(12)
        self.badge = StatusBadge(theme)
        self.reason = text_label(theme, size=14, wrap=True)
        self.reason.setMinimumWidth(40)
        self.metrics = text_label(theme, size=12, tone="text_secondary")
        row.addWidget(self.badge)
        row.addWidget(self.reason, 1)
        row.addWidget(self.metrics)
        outer.addWidget(surface)
        self.opacity = QGraphicsOpacityEffect(surface, opacity=1.)
        surface.setGraphicsEffect(self.opacity)
        self._fade = QPropertyAnimation(self.opacity, b"opacity", self)
        self._fade.setDuration(fade_ms)
        self._fade.setEndValue(0.)
        self._fade.finished.connect(self.hide)
        self._expiry = QTimer(self, singleShot=True)
        self._expiry.timeout.connect(self._expire)
        self._follow = QTimer(self, interval=160)
        self._follow.timeout.connect(self._reposition)

    def present(self, rect, gear, evaluation):
        label, reason, metrics, tone = single_gear_toast_copy(gear, evaluation)
        self.badge.set_badge(label, tone)
        self.reason.setText(reason)
        self.metrics.setText(metrics)
        self._fade.stop()
        self.opacity.setOpacity(1.)
        if not self._place(rect):
            return
        if not self.isVisible():
            self.show()
        self._expiry.start(self._duration_ms)
        if self._follow_rect:
            self._follow.start()

    def _place(self, rect):
        game = physical_game_rect(rect)
        width = min(810, max(370, game.width() - 42))
        width = min(width, game.width())
        height = max(47, self.layout().heightForWidth(width))
        bounds = QRect(game.center().x() - width // 2, game.top() + max(42, round(.13 * game.height())),
                       width, height)
        excluded = self._exclude_rect_fn() if self._exclude_rect_fn else None
        if excluded is not None and excluded.intersects(bounds):
            self.hide()
            return False
        self.setGeometry(bounds)
        return True

    def _reposition(self):
        rect = self._follow_rect()
        if rect:
            self._place(rect)
        else:
            self.hide()

    def _expire(self):
        self._fade.setStartValue(1.)
        self._fade.start()

    def showEvent(self, event):
        super().showEvent(event)
        _apply_win32_click_through(self)

    def hideEvent(self, event):
        self._follow.stop()
        self._expiry.stop()
        self._fade.stop()
        super().hideEvent(event)


class GameCardHoverPopup(QFrame):
    """A read-only floating detail; the existing detail hotkey opens the full card."""

    def __init__(self, detail_hotkey: str = DETAIL_HOTKEY, parent: Optional[QWidget] = None):
        super().__init__(
            parent,
            OVERLAY_FLAGS,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._detail_hotkey = detail_hotkey
        self.theme = AdvisorTheme()

        self.setStyleSheet(
            "QFrame { background: #121824; border: 1.5px solid #3b82f6; border-radius: 12px; }"
            "QLabel { background: transparent; border: none; color: #e2e8f0; }"
        )
        self.setMinimumWidth(360)
        self.setMaximumWidth(400)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(13, 12, 13, 11)
        lay.setSpacing(8)
        self.lbl = QLabel()
        self.lbl.setTextFormat(Qt.TextFormat.RichText)
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)

        self.hotkey_hint = text_label(self.theme, tone="text_secondary")
        lay.addWidget(self.hotkey_hint)
        self.set_detail_hotkey(detail_hotkey)

    def set_detail_hotkey(self, hk: str):
        self._detail_hotkey = hk
        self.hotkey_hint.setText(f"{display_hotkey(hk)}  在主窗口查看完整详情")

    def showEvent(self, event):
        super().showEvent(event)
        _apply_win32_click_through(self)

    def show_for_card(self, item: Dict, card_global_rect: QRect):
        gear = item.get("gear") or {}
        res = item.get("eval") or {}
        idx = item.get("index", 0)
        gp = item.get("grid_pos")
        pos_str = f"{gp['row']}行{gp['col']}列" if gp else f"#{idx}"

        rank_cn = "红" if gear.get("rank") == "Epic" else "紫"
        rank_col = "#f87171" if gear.get("rank") == "Epic" else "#c084fc"
        set_cn = VALID_SETS.get(gear.get("set", ""), gear.get("set", ""))
        slot_cn = SLOT_CN.get(gear.get("gear", ""), gear.get("gear", ""))
        lvl_txt = f"{gear.get('level', 85)}级 +{gear.get('enhance', 0)}"

        if not res.get("valid"):
            errs = "；".join(res.get("errors", ["校验异常"]))
            html = (
                f"<div style='font-size:13px;font-weight:700;color:{GRADE_HUD_COLORS['!'][0]};'>! #{idx} ({pos_str}) · 数值校验异常</div>"
                f"<div style='margin-top:6px;font-size:11px;color:#e2e8f0;'>⚠️ {errs}</div>"
                f"<div style='margin-top:6px;font-size:11px;color:#94a3b8;'>可在右侧列表展开该卡片进行 1 秒微调</div>"
            )
        else:
            grade = res["grade"]
            headline, _ = advice_copy(gear, res)
            detail = advice_detail_html(gear, res)
            detail_html = f"<div style='margin-top:4px;font-size:12px;color:#cbd5e1;'>{detail}</div>" if detail else ""
            border_hex, bg_hex, fg_hex = GRADE_HUD_COLORS.get(grade, GRADE_HUD_COLORS["D"])
            mc = res.get("monte_carlo")
            if mc:
                gs_caption, speed_caption = forecast_captions(gear, res["forecast_stage"])
                eff_s = f" · 有效 {mc['median_eff_gs']}" if "median_eff_gs" in mc else ""
                gain = res.get("reforge_gain_gs")
                gain_s = f" · 预计 +{gain:g} GS" if gain is not None else ""
                mc_html = (
                    f"<table width='100%' cellspacing='4' cellpadding='6' style='margin-top:7px;font-size:12px;font-family:Consolas,monospace;'><tr>"
                    f"<td style='background:#0b0e14;border-radius:6px;'><span style='color:#64748b;font-size:11px;'>{gs_caption}</span><br>"
                    f"<b style='font-size:15px;color:#f8fafc;'>{mc['median_gs']} GS</b> <span style='color:#94a3b8;'>[{mc['p25_gs']}-{mc['p75_gs']}{eff_s}]{gain_s}</span></td>"
                    f"<td style='background:#0b0e14;border-radius:6px;' width='40%'><span style='color:#64748b;font-size:11px;'>{speed_caption}</span><br>"
                    f"<b style='font-size:15px;color:#fcd34d;'>{mc['prob_spd_20']}%</b></td>"
                    f"</tr></table>"
                )
            else:
                mc_html = "<div style='margin-top:6px;font-size:12px;color:#64748b;'>已满级（无后续强化模拟）</div>"

            recs = res.get("recommendations", [])
            if recs:
                hero_lines = []
                for r_i, m in enumerate(recs[:3], 1):
                    sc_col = "#4ade80" if m["match_score"] >= 88 else ("#60a5fa" if m["match_score"] >= 78 else "#facc15")
                    in_s = " <span style='color:#93c5fd;'>[吻合]</span>" if m["in_set"] else ""
                    hero_lines.append(
                        f"<tr><td style='padding:2px 0;'><b>{r_i}. {m['hero_name']}</b> "
                        f"<span style='color:#94a3b8;'>· {m['display_build']}</span>{in_s}"
                        f"<br><span style='color:#94a3b8;font-size:10px;'>{build_labels(m)[0]}</span></td>"
                        f"<td align='right' style='font-family:Consolas;font-weight:700;color:{sc_col};'>规则匹配 {m['match_score']} 分</td></tr>"
                    )
                top = recs[0]
                sub_tags = []
                for s in top["substat_breakdown"]:
                    col = "#4ade80" if s["tier"] == "core" else ("#facc15" if s["tier"] == "ok" else "#f87171")
                    sub_tags.append(f"<span style='color:{col};'>●</span> {s['label']}{s['value']}")
                md = top["median_stats"]
                _, panel_label, usage_label = build_labels(top)
                mod_html = (
                    f"<div style='margin-top:6px;padding:5px 8px;background:#0b1120;border-radius:5px;font-size:12px;color:#bfdbfe;'>💡 {top['mod_tip']}</div>"
                    if top.get("mod_tip") else ""
                )
                heroes_html = f"""
                <div style='margin-top:8px;padding-top:8px;border-top:1px solid #222c3f;'>
                  <div style='font-size:12px;color:#94a3b8;margin-bottom:4px;'>推荐适用英雄（Top 3）</div>
                  <table width='100%' cellspacing='0' cellpadding='0' style='font-size:12px;'>{''.join(hero_lines)}</table>
                  <div style='margin-top:6px;font-size:12px;color:#cbd5e1;'>Top1 词条：{' &nbsp; '.join(sub_tags)}</div>
                  {mod_html}
                  <div style='margin-top:6px;font-size:11px;color:#94a3b8;font-family:Consolas;'>
                    {panel_label}{f' · {usage_label}' if usage_label else ''}<br>
                    攻{md['atk']} · 血{md['hp']/1000:.1f}k · 防{md['def']} · 速{md['spd']} · 暴{md['cr']}% · 伤{md['cd']}% · 命{md['eff']}% · 抗{md['er']}%
                  </div>
                </div>
                """
            else:
                heroes_html = "<div style='margin-top:8px;padding-top:8px;border-top:1px solid #222c3f;font-size:12px;color:#64748b;'>暂无高适配流派</div>"

            html = f"""
            <div style='font-size:14px;font-weight:700;padding-bottom:7px;border-bottom:1px solid #222c3f;'>
              <span style='background:{bg_hex};color:{fg_hex};border:1px solid {border_hex};padding:1px 7px;border-radius:5px;font-size:12px;'>{grade}级</span>
              &nbsp;<span style='color:{rank_col};'>{rank_cn}</span> · {set_cn} · {slot_cn} ({lvl_txt})
              <span style='float:right;font-family:Consolas;color:#f8fafc;'>{res['fribbels_gs']} GS</span>
            </div>
            <div style='margin-top:6px;font-size:12px;color:#93c5fd;'>
              {advice_headline_html(headline)}
            </div>
            {detail_html}
            {mc_html}
            {heroes_html}
            """

        self.theme.rich(self.lbl, html)
        hint_sz = self.sizeHint()
        pw = max(360, min(400, hint_sz.width()))
        ph = hint_sz.height()

        card_screen = QGuiApplication.screenAt(card_global_rect.center()) or QGuiApplication.primaryScreen()
        screen = card_screen.availableGeometry()
        x = card_global_rect.right() + 12
        if x + pw > screen.right() - 8:
            x = card_global_rect.left() - pw - 12
        if x < screen.left() + 8:
            x = screen.left() + 8
        y = card_global_rect.top() - 8
        if y + ph > screen.bottom() - 8:
            y = screen.bottom() - ph - 8
        if y < screen.top() + 8:
            y = screen.top() + 8

        self.setGeometry(x, y, pw, ph)
        if not self.isVisible():
            self.show()
        self.raise_()


class GameHudOverlay(QWidget):
    openDetailRequested = Signal(int)
    closeRequested = Signal()

    def __init__(self, exclude_rect_fn: Optional[Callable[[], Optional[QRect]]] = None, detail_hotkey: str = DETAIL_HOTKEY):
        super().__init__(
            None,
            OVERLAY_FLAGS,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._exclude_rect_fn = exclude_rect_fn
        self._items: List[Dict] = []
        self._viewport_norm: Optional[Dict[str, float]] = None
        self._list_highlight_idx: Optional[int] = None
        self._cursor_hover_idx: Optional[int] = None
        self._hover_leave_ts: float = 0.0
        self._enabled = False
        self._recognizing = False
        self._hover_popup = GameCardHoverPopup(detail_hotkey=detail_hotkey, parent=self)
        self._close_button = QPushButton("关闭蒙层", self)
        self._close_button.setWindowFlags(
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self._close_button.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_button.setStyleSheet(
            'QPushButton { background: #172131; color: #e2e8f0; border: 1px solid #475569;'
            ' border-radius: 7px; padding: 6px 10px; font: 13px "Microsoft YaHei UI"; }'
            'QPushButton:hover { background: #273449; border-color: #93c5fd; }'
            'QPushButton:pressed { background: #0f172a; }'
        )
        self._close_button.adjustSize()
        self._close_button.clicked.connect(self.closeRequested.emit)

        self._scan_animation = QTimer(self)
        self._scan_animation.setInterval(50)
        self._scan_animation.timeout.connect(self.update)

        # Lightweight 80ms global cursor poll enables hover details while staying 100% click-through!
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(80)
        self._poll_timer.timeout.connect(self._poll_cursor_hover)

    def _set_physical_geometry(self, rect: Dict[str, int]):
        self.setGeometry(physical_game_rect(rect))

    def showEvent(self, event):
        super().showEvent(event)
        _apply_win32_click_through(self)

    def hideEvent(self, event):
        self._hover_popup.hide()
        self._close_button.hide()
        super().hideEvent(event)

    def refresh_main_window_overlap(self):
        self._sync_close_button()
        self.update()

    def _sync_close_button(self):
        button = self._close_button
        if not self.isVisible() or not self._enabled:
            button.hide()
            return

        margin = 16
        y = self.height() - margin - button.height()
        viewport = self._viewport_norm
        if not viewport or y < (viewport["y"] + viewport["h"]) * self.height():
            # The inventory footer has a game shortcut in the bottom-left corner.
            y = self.height() - max(margin, round(self.height() * 0.12)) - button.height()
        bounds = QRect(self.mapToGlobal(QPoint(margin, y)), button.size())
        main_rect = self._exclude_rect_fn() if self._exclude_rect_fn else None
        if main_rect and main_rect.intersects(bounds):
            button.hide()
            return
        button.setGeometry(bounds)
        button.show()

    def update_overlay(
        self,
        capture_rect: Optional[Dict[str, int]],
        items: List[Dict],
        viewport_norm: Optional[Dict[str, float]] = None,
    ):
        self._items = []
        for it in items:
            if capture_rect and it.get("norm_rect"):
                c = dict(it)
                c["norm_rect"] = dict(it["norm_rect"])
                self._items.append(c)
        self._viewport_norm = dict(viewport_norm) if viewport_norm else None
        self._list_highlight_idx = None
        self._cursor_hover_idx = None
        self._hover_leave_ts = 0.0
        if capture_rect:
            self._set_physical_geometry(capture_rect)
        self._refresh_display()

    def begin_recognition(self, capture_rect: Dict[str, int]):
        self._recognizing = True
        self._set_physical_geometry(capture_rect)
        self._refresh_display()

    def end_recognition(self):
        if self._recognizing:
            self.hide_all()

    def shift_y(self, delta_norm_y: float):
        if not self._items or not self.isVisible():
            return
        self._hover_popup.hide()
        self._cursor_hover_idx = None
        for it in self._items:
            it["norm_rect"]["y"] += delta_norm_y
        self.update()

    def set_enabled(self, enabled: bool):
        self._enabled = enabled
        self._refresh_display()

    def _refresh_display(self):
        self._hover_popup.hide()
        self._poll_timer.stop()
        self._scan_animation.stop()
        if self._enabled and (self._recognizing or self._items):
            self.show()
            self._sync_close_button()
            if self._recognizing:
                self._scan_animation.start()
            else:
                self._poll_timer.start()
            self.update()
        else:
            self.hide()

    def hide_all(self):
        self._recognizing = False
        self._scan_animation.stop()
        self._poll_timer.stop()
        self._hover_popup.hide()
        self.hide()

    def is_enabled(self) -> bool:
        return self._enabled

    def set_highlight(self, index: Optional[int]):
        if self._list_highlight_idx != index:
            self._list_highlight_idx = index
            if self.isVisible():
                self.update()

    def set_detail_hotkey(self, hk: str):
        self._hover_popup.set_detail_hotkey(hk)

    def open_current_hovered_detail(self):
        """Open the currently hovered card in the main window."""
        if self._cursor_hover_idx is not None:
            idx = self._cursor_hover_idx
            self._hover_popup.hide()
            self.openDetailRequested.emit(idx)

    def _poll_cursor_hover(self):
        if not self.isVisible() or not self._items:
            self._hover_popup.hide()
            return
        pos = QCursor.pos()

        # Don't pop up game hover card if cursor is currently over the main list overlay window
        if self._exclude_rect_fn:
            ex = self._exclude_rect_fn()
            if ex and ex.contains(pos):
                if self._cursor_hover_idx is not None:
                    self._cursor_hover_idx = None
                    self._hover_leave_ts = 0.0
                    self._hover_popup.hide()
                    self.update()
                return

        geo = self.geometry()
        hit_item = None
        if geo.contains(pos):
            rx = (pos.x() - geo.left()) / max(1.0, float(geo.width()))
            ry = (pos.y() - geo.top()) / max(1.0, float(geo.height()))
            in_vp = True
            if self._viewport_norm:
                vn = self._viewport_norm
                in_vp = (vn["x"] <= rx <= vn["x"] + vn["w"] and vn["y"] <= ry <= vn["y"] + vn["h"])
            if in_vp:
                for it in self._items:
                    nr = it["norm_rect"]
                    if nr["x"] <= rx <= nr["x"] + nr["w"] and nr["y"] <= ry <= nr["y"] + nr["h"]:
                        hit_item = it
                        break

        if hit_item is not None:
            self._hover_leave_ts = 0.0
            hit_idx = hit_item["index"]
            if hit_idx != self._cursor_hover_idx or not self._hover_popup.isVisible():
                self._cursor_hover_idx = hit_idx
                self.update()
                nr = hit_item["norm_rect"]
                card_global = QRect(
                    int(round(geo.left() + nr["x"] * geo.width())),
                    int(round(geo.top() + nr["y"] * geo.height())),
                    int(round(nr["w"] * geo.width())),
                    int(round(nr["h"] * geo.height())),
                )
                self._hover_popup.show_for_card(hit_item, card_global)
                if self._close_button.isVisible() and self._close_button.geometry().intersects(self._hover_popup.geometry()):
                    self._close_button.raise_()
        else:
            # Brief hysteresis prevents the popup from flashing between nearby cards.
            if self._cursor_hover_idx is not None:
                now = time.monotonic()
                if self._hover_leave_ts == 0.0:
                    self._hover_leave_ts = now
                elif now - self._hover_leave_ts >= 0.22:
                    self._cursor_hover_idx = None
                    self._hover_leave_ts = 0.0
                    self._hover_popup.hide()
                    self.update()

    def _paint_recognition(self, painter: QPainter, region: QRegion):
        message = "正在识别装备…"
        font = QFont("Microsoft YaHei UI", 10)
        painter.setFont(font)
        badge_width = max(136, painter.fontMetrics().horizontalAdvance(message) + 48)
        badge = QRect(16, self.height() - 52, badge_width, 36)
        if self._close_button.isVisible():
            button = QRect(self.mapFromGlobal(self._close_button.geometry().topLeft()), self._close_button.size())
            if badge.intersects(button):
                badge.moveLeft(button.right() + 9)
        if not QRegion(badge).subtracted(region).isEmpty():
            badge.moveRight(self.width() - 17)
            if not QRegion(badge).subtracted(region).isEmpty():
                return
        painter.setClipRegion(region)
        painter.setBrush(QColor(16, 24, 39, 242))
        painter.setPen(QPen(QColor("#475569"), 1))
        painter.drawRoundedRect(badge, 8, 8)

        ring = QRectF(badge.left() + 12, badge.top() + 11, 14, 14)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#334155"), 2))
        painter.drawEllipse(ring)
        pen = QPen(QColor("#93c5fd"), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(ring, -int(time.monotonic() * 8640) % 5760, 135 * 16)

        painter.setPen(QColor("#f1f5f9"))
        painter.drawText(badge.adjusted(34, 0, -12, 0), Qt.AlignmentFlag.AlignVCenter, message)

    def paintEvent(self, event):
        if not self._recognizing and not self._items:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        main_rect = self._exclude_rect_fn() if self._exclude_rect_fn else None
        hud_rect = QRect(self.mapToGlobal(QPoint()), self.size())
        if self._recognizing:
            self._paint_recognition(painter, hud_clip_region(hud_rect, None, main_rect))
            return

        w = float(self.width())
        h = float(self.height())
        painter.setClipRegion(hud_clip_region(hud_rect, self._viewport_norm, main_rect))

        active_hi = self._list_highlight_idx if self._list_highlight_idx is not None else self._cursor_hover_idx

        for it in self._items:
            nr = it["norm_rect"]
            rx = nr["x"] * w
            ry = nr["y"] * h
            rw = nr["w"] * w
            rh = nr["h"] * h
            rect = QRectF(rx, ry, rw, rh)

            grade = it.get("grade", "D")
            idx = it.get("index", 0)
            gs = it.get("gs", 0.0)
            exp_gs = it.get("exp_gs")
            is_hi = (active_hi == idx)
            border_hex, bg_hex, fg_hex = GRADE_HUD_COLORS.get(grade, GRADE_HUD_COLORS["D"])

            # 1. Clean card outline (glowing when hovered in-game or in list)
            if is_hi:
                painter.setBrush(QBrush(QColor(59, 130, 246, 44)))
                painter.setPen(QPen(QColor("#60a5fa"), 3.0))
                painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 7, 7)
            else:
                border_col = QColor(border_hex)
                border_col.setAlpha(225 if grade in ("S", "A") else (175 if grade in ("B", "C") else 90))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(border_col, 2.2 if grade in ("S", "A") else 1.4))
                painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)

            # 2. Larger, crisp score & grade bar scaled dynamically to card size (zero overlap with icon/subs!)
            bar_x = rx + rw * 0.035
            bar_y = ry + rh * 0.72
            bar_w = rw * 0.515
            bar_h = max(22.0, rh * 0.245)
            bar_rect = QRectF(bar_x, bar_y, bar_w, bar_h)

            if grade == "!":
                pill_text = f"! #{idx}"
            elif grade == "D":
                pill_text = f"D {int(round(gs))}"
            elif exp_gs is not None:
                pill_text = f"{grade} {int(round(gs))}→{int(round(exp_gs))}"
            else:
                pill_text = f"{grade} {int(round(gs))}"

            # Dynamically scale font pixel size to fill the badge cleanly at any resolution (1080p / 2K / 4K)
            font_px = max(12, min(20, int(round(bar_h * 0.62))))
            font_pill = QFont("Consolas")
            font_pill.setBold(True)
            font_pill.setPixelSize(font_px)
            painter.setFont(font_pill)

            bg_col = QColor("#1d4ed8" if is_hi else bg_hex)
            bg_col.setAlpha(245)
            painter.setBrush(QBrush(bg_col))
            painter.setPen(QPen(QColor("#93c5fd" if is_hi else border_hex), 1.4))
            painter.drawRoundedRect(bar_rect, 5, 5)

            painter.setPen(QColor("#ffffff" if is_hi else fg_hex))
            painter.drawText(bar_rect, Qt.AlignmentFlag.AlignCenter, pill_text)
