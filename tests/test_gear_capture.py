import unittest
from concurrent.futures import Future
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from ok.device.capture_methods.image import ImageCaptureMethod

from gear_advisor_tab import GearAdvisorTab, OkGearCapture


FIXTURE = Path(__file__).resolve().parents[1] / "ok_templates" / "fire-upper-ready.png"


class GearCaptureTest(unittest.TestCase):
    def setUp(self):
        self.method = ImageCaptureMethod(Event(), [str(FIXTURE)])
        window = SimpleNamespace(exists=True, pos_valid=True, visible=False, get_capture_origin=lambda: (100, 120),
                                 real_width=0, real_height=0, width=self.method.width,
                                 height=self.method.height, is_foreground=lambda: True)
        self.executor = SimpleNamespace(
            device_manager=SimpleNamespace(hwnd_window=window, capture_method=self.method),
            current_task=None, exclusive_owner=None,
            next_frame=Mock(side_effect=lambda **_: self.method.get_frame()),
            submit=Mock(side_effect=self.submit),
        )
        self.capture = OkGearCapture(self.executor)
        self.addCleanup(self.capture.dispose)
        self.ready = Mock()
        self.failure = Mock()
        self.capture.captured.connect(self.ready)
        self.capture.failed.connect(self.failure)

    @staticmethod
    def submit(fn, *, name):
        future = Future()
        try:
            future.set_result(fn())
        except Exception as error:
            future.set_exception(error)
        return SimpleNamespace(future=future)

    def test_window_frame_and_overlay_coordinates_come_from_the_host(self):
        self.capture.request()
        self.executor.next_frame.assert_called_once_with(time_out=3)
        self.failure.assert_not_called()
        frame, rect = self.ready.call_args.args
        self.assertEqual(frame.shape[:2], (self.method.height, self.method.width))
        self.assertEqual(rect, {"left": 100, "top": 120, "width": self.method.width, "height": self.method.height})
        self.executor.device_manager.hwnd_window.is_foreground = lambda: False
        sample, sample_rect = self.capture._sample()
        self.assertEqual(sample.shape, frame.shape)
        self.assertEqual(sample_rect, rect)

    def test_busy_tasks_and_unavailable_windows_do_not_capture(self):
        self.executor.current_task = object()
        self.capture.request()
        self.assertIsNone(self.capture._sample())
        self.executor.submit.assert_not_called()
        self.executor.current_task = None
        self.executor.device_manager.hwnd_window.pos_valid = False
        self.capture.request()
        self.executor.next_frame.assert_not_called()
        self.ready.assert_not_called()
        self.assertEqual(self.failure.call_count, 2)

    def test_tab_releases_capture_source_even_without_panel(self):
        tab = SimpleNamespace(_disposed=False, hotkeys=None, panel=None, capture_source=Mock())
        GearAdvisorTab.dispose(tab)
        GearAdvisorTab.dispose(tab)
        tab.capture_source.dispose.assert_called_once_with()
