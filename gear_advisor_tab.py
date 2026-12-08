"""Gear Advisor page for the ok-script Qt host."""
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLabel

from ok import og
from ok.task.exceptions import ExecutorBusyException
from ok.ui.qt.widget.CustomTab import CustomTab


def host_game_status(executor):
    window = executor.device_manager.hwnd_window if executor is not None else None
    if window is None or not window.exists or not window.pos_valid:
        return None
    x, y = window.get_capture_origin()
    return {"left": x, "top": y, "width": window.real_width or window.width,
            "height": window.real_height or window.height}


class OkGearCapture(QObject):
    """Capture through the host's selected game device; never grab the desktop."""

    captured = Signal(object, object)
    failed = Signal(str)
    sampled = Signal(object, object)

    def __init__(self, executor, parent=None):
        super().__init__(parent)
        self.executor = executor
        self._capture_job = None
        self._sampling = None
        self._samples = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gear-sample")
        self._closed = False

    def _game_window(self):
        return self.executor.device_manager.hwnd_window if self.executor is not None else None

    def game_rect(self):
        return host_game_status(self.executor)

    def is_game_foreground(self):
        window = self._game_window()
        return bool(window and window.exists and window.is_foreground())

    def _busy(self):
        return self.executor.current_task is not None or self.executor.exclusive_owner is not None

    @staticmethod
    def _with_rect(frame, window):
        if frame is None or not window.exists or not window.pos_valid:
            return None
        x, y = window.get_capture_origin()
        return frame.copy(), {
            "left": x, "top": y,
            "width": window.real_width or window.width,
            "height": window.real_height or window.height,
        }

    def request(self):
        if self._closed:
            return
        if self._busy():
            self.failed.emit("游戏任务正在运行。请在任务结束后再截图识别。")
            return
        try:
            self._capture_job = self.executor.submit(self._capture, name="gear_capture")
        except ExecutorBusyException:
            self.failed.emit("游戏任务正在运行。请在任务结束后再截图识别。")
            return
        self._capture_job.future.add_done_callback(self._capture_finished)

    def _capture(self):
        window = self._game_window()
        # HwndWindow.visible means foreground, which the ok-script window itself
        # is when the user presses the capture button. WGC can still capture.
        if window is None or not window.exists or not window.pos_valid:
            raise RuntimeError("未连接可见的《第七史诗》窗口。请打开游戏且不要最小化。")
        frame = self.executor.next_frame(time_out=3)
        result = self._with_rect(frame, window)
        if result is None:
            raise RuntimeError("ok-script 没有截到游戏画面。请确认窗口可见后重试。")
        return result

    def _capture_finished(self, future):
        if self._closed:
            return
        if future.cancelled():
            self.failed.emit("截图已取消，请重试。")
            return
        try:
            frame, rect = future.result()
        except Exception as error:
            self.failed.emit(str(error))
        else:
            self.captured.emit(frame, rect)

    def request_sample(self):
        if self._closed or self._busy() or (self._sampling is not None and not self._sampling.done()):
            return
        self._sampling = self._samples.submit(self._sample)
        self._sampling.add_done_callback(self._sample_finished)

    def _sample(self):
        window = self._game_window()
        method = self.executor.device_manager.capture_method
        if self._busy() or method is None or window is None or not window.exists or not window.pos_valid:
            return None
        if not method.connected():
            return None
        # The capture backend serializes requests with other observers. For a
        # scroll sample a busy frame can be skipped; it never queues a task.
        return self._with_rect(method.get_frame(), window)

    def _sample_finished(self, future):
        if self._closed or future.cancelled():
            return
        error = future.exception()
        if error is not None:
            return  # The next sample or an explicit capture can recover a lost window.
        if result := future.result():
            self.sampled.emit(*result)

    def dispose(self):
        if self._closed:
            return
        self._closed = True
        if self._capture_job is not None and not self._capture_job.future.done():
            self._capture_job.cancel()
        self._samples.shutdown(wait=False, cancel_futures=True)


class GearAdvisorTab(CustomTab):
    icon = "layers"
    overviewChanged = Signal()

    def __init__(self):
        super().__init__()
        self.setProperty("skip_transition", True)
        self.panel = None
        self.capture_source = None
        self.hotkeys = None
        self._hotkey_bridge = None
        self._host = None
        self._disposed = False
        self._startup_error = None
        self._initial_hud = False
        self._preferences = None
        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.vBoxLayout.setSpacing(0)
        QTimer.singleShot(0, self._ensure_hotkeys)
        QApplication.instance().aboutToQuit.connect(self.dispose)

    @property
    def name(self):
        return "装备评估"

    def showEvent(self, event):
        super().showEvent(event)
        if self.panel is None and self._startup_error is None and not self._disposed:
            self._build_page()

    def _build_page(self):
        if self.panel is not None or self._disposed or self._startup_error is not None:
            return
        root = self._project_root()
        if not (root / "app" / "overlay_ui.py").is_file():
            self._startup_error = QLabel(f"找不到装备评估项目：{root}")
            self._startup_error.setWordWrap(True)
            self.add_widget(self._startup_error)
            return
        from app.overlay_ui import MainOverlayWindow

        self._ensure_hotkeys()
        self._host = self.window()
        try:
            self.panel = MainOverlayWindow(root, parent=self.view, frame_source=self.capture_source)
        except (OSError, ValueError) as error:
            self.capture_source.dispose()
            self._startup_error = QLabel(f"无法加载装备评估数据：{error}")
            self._startup_error.setWordWrap(True)
            self.add_widget(self._startup_error)
            return
        self._host.installEventFilter(self)
        self.panel.detailRequested.connect(self._show_in_host)
        self.panel.overviewChanged.connect(self.overviewChanged)
        self.add_widget(self.panel, 1)
        self.panel.show()
        self.panel.hotkeysChanged.connect(self._load_hotkeys)
        self.panel.set_hud_enabled(self._initial_hud)

    @staticmethod
    def _project_root():
        root = Path(og.config["gear_advisor_root"]).resolve()
        if str(root) not in sys.path:
            sys.path.append(str(root))
        return root

    def preferences(self):
        if self.panel is not None:
            return self.panel.cfg
        if self._preferences is None:
            root = self._project_root()
            from app.config import ConfigManager
            self._preferences = ConfigManager(root).load()
        return self._preferences

    def _ensure_hotkeys(self):
        if self._disposed or self.hotkeys is not None:
            return
        cfg = self.preferences()
        from app.hotkeys import GlobalHotkeyManager, HotkeyBridge
        self.capture_source = OkGearCapture(self.executor, self)
        self._hotkey_bridge = HotkeyBridge(self)
        self._hotkey_bridge.captureTriggered.connect(self._capture_hotkey)
        self._hotkey_bridge.hudToggleTriggered.connect(self._hud_hotkey)
        self._hotkey_bridge.detailTriggered.connect(self._detail_hotkey)
        self.hotkeys = GlobalHotkeyManager(self._hotkey_bridge)
        self._load_hotkeys(cfg.capture_hotkey, cfg.hud_toggle_hotkey, cfg.detail_hotkey)

    def _load_hotkeys(self, *keys):
        try:
            self.hotkeys.reload(*keys)
        except Exception as error:
            if self.panel is None:
                self.logger.warning(f"快捷键不可用：{error}")
                return
            if self.hotkeys.hotkeys is not None:
                self.panel.cfg.capture_hotkey, self.panel.cfg.hud_toggle_hotkey, self.panel.cfg.detail_hotkey = (
                    self.hotkeys.hotkeys
                )
                self.panel.cfg_mgr.save(self.panel.cfg)
            self.panel.status_bar.setText(f"快捷键不可用，可使用页面按钮。{error}")

    def _capture_hotkey(self):
        if self.capture_source.is_game_foreground():
            self.open_view(0, "capture")

    def _hud_hotkey(self):
        if self.capture_source.is_game_foreground():
            self.set_assist("hud", not self.hud_enabled())

    def _detail_hotkey(self):
        if self.panel is not None and self.capture_source.is_game_foreground():
            self.panel.open_hovered_detail()

    def hud_enabled(self):
        return self.panel.hud_enabled() if self.panel else self._initial_hud

    def set_assist(self, key, enabled):
        if key == "hud":
            self._initial_hud = enabled
            if self.panel is not None:
                self.panel.set_hud_enabled(enabled)
        elif self.panel is not None:
            self.panel.set_toast_enabled(enabled)
        else:
            cfg = self.preferences()
            cfg.single_gear_toast = enabled
            from app.config import ConfigManager
            ConfigManager(self._project_root()).save(cfg)

    def open_view(self, index, action=None):
        self._build_page()
        if self.panel is None:
            return
        self.panel.pages.setCurrentIndex(index)
        if action == "capture":
            self.panel.trigger_capture()
        elif action == "import":
            self.panel.import_gear()

    def open_queue(self, *, slot=None, item_id=None, unfinished=False):
        self._build_page()
        if self.panel is not None:
            self.panel.open_queue(slot=slot, item_id=item_id, unfinished=unfinished)

    def _show_in_host(self):
        self._host.switch_to(self)
        self._host.showNormal()
        self._host.raise_()
        self._host.activateWindow()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_host", None) and self.panel is not None and not self._disposed and event.type() in (
            QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide
        ):
            self.panel._hud.refresh_main_window_overlap()
        return super().eventFilter(obj, event)

    def dispose(self):
        if self._disposed:
            return
        self._disposed = True
        if self.hotkeys is not None:
            self.hotkeys.stop()
        if self.capture_source is not None:
            self.capture_source.dispose()
        if self.panel is not None:
            self.panel.force_quit()
