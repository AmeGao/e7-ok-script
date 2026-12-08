"""Desktop client entrypoint: system tray + global hotkey listener + floating overlay."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from app.overlay_ui import MainOverlayWindow
from app.config import display_hotkey
from app.hotkeys import GlobalHotkeyManager, HotkeyBridge


def _make_tray_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setBrush(QColor("#2563eb"))
    p.setPen(QColor("#2563eb"))
    p.drawRoundedRect(4, 4, 56, 56, 12, 12)
    p.setPen(QColor("#ffffff"))
    p.drawText(pm.rect(), 0x0084, "E7")  # AlignCenter
    p.end()
    return QIcon(pm)


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    win = MainOverlayWindow(ROOT)
    win.show()

    bridge = HotkeyBridge()
    bridge.captureTriggered.connect(win.trigger_capture)
    bridge.hudToggleTriggered.connect(win.toggle_hud)
    bridge.detailTriggered.connect(win.open_hovered_detail)
    hotkeys = GlobalHotkeyManager(bridge)
    app.aboutToQuit.connect(hotkeys.stop)

    # System tray icon
    tray = QSystemTrayIcon(_make_tray_icon(), app)
    tray_notified = {"shown": False}

    def _on_minimized_to_tray():
        if not tray_notified["shown"]:
            tray_notified["shown"] = True
            tray.showMessage(
                "E7 Gear Advisor 已最小化到托盘",
                f"游戏蒙层继续运行。悬停卡片点底部按钮或按 {display_hotkey(win.cfg.detail_hotkey)} 可随时唤起主窗详情，右键托盘退出。",
                QSystemTrayIcon.MessageIcon.Information,
                3200,
            )

    win.minimizedToTray.connect(_on_minimized_to_tray)

    def _restore_main():
        win.showNormal()
        win.show()
        win.raise_()
        win.activateWindow()

    def _quit_all():
        win.force_quit()
        tray.hide()
        app.quit()

    menu = QMenu()
    act_show = QAction("显示主列表窗", menu)
    act_cap = QAction(f"识别单件装备 ({display_hotkey(win.cfg.capture_hotkey)})", menu)
    act_list = QAction("扫装备列表", menu)
    act_hud = QAction(f"显示 / 隐藏游戏蒙层 ({display_hotkey(win.cfg.hud_toggle_hotkey)})", menu)
    act_upd = QAction("数据底座管理与更新...", menu)
    act_set = QAction("设置...", menu)
    act_quit = QAction("退出", menu)

    def _reload_hotkeys(capture_hk, hud_hk, detail_hk):
        previous = hotkeys.hotkeys
        try:
            hotkeys.reload(capture_hk, hud_hk, detail_hk)
        except Exception as error:
            if previous:
                win.cfg.capture_hotkey, win.cfg.hud_toggle_hotkey, win.cfg.detail_hotkey = previous
                win.cfg_mgr.save(win.cfg)
                restored = "已恢复原快捷键。" if hotkeys.listener else "已恢复原设置，可使用托盘菜单。"
                QMessageBox.warning(win, "快捷键未更新", f"{restored}\n{error}")
            else:
                QMessageBox.warning(win, "全局快捷键不可用", f"请检查设置中的快捷键，也可使用托盘菜单。\n{error}")
        capture_key, hud_key, detail_key = map(display_hotkey, (win.cfg.capture_hotkey, win.cfg.hud_toggle_hotkey, win.cfg.detail_hotkey))
        act_cap.setText(f"识别单件装备 ({capture_key})")
        act_hud.setText(f"显示 / 隐藏游戏蒙层 ({hud_key})")
        tray.setToolTip(
            f"E7 Gear Advisor · 识别 {capture_key} · 蒙层 {hud_key} · 详情 {detail_key}"
            if hotkeys.listener else "E7 Gear Advisor（全局快捷键不可用）"
        )

    win.hotkeysChanged.connect(_reload_hotkeys)
    act_show.triggered.connect(_restore_main)
    act_cap.triggered.connect(win.trigger_capture)
    act_list.triggered.connect(win.trigger_list_capture)
    act_hud.triggered.connect(win.toggle_hud)
    act_upd.triggered.connect(lambda: (_restore_main(), win.open_updater_dialog()))
    act_set.triggered.connect(lambda: (_restore_main(), win.open_settings_dialog()))
    act_quit.triggered.connect(_quit_all)

    for a in (act_show, act_cap, act_list, act_hud, act_upd, act_set):
        menu.addAction(a)
    menu.addSeparator()
    menu.addAction(act_quit)

    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: _restore_main()
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
        else None
    )
    tray.show()
    _reload_hotkeys(win.cfg.capture_hotkey, win.cfg.hud_toggle_hotkey, win.cfg.detail_hotkey)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
