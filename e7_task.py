import numpy as np
from ok import BaseTask


class E7Task(BaseTask):
    def click_in_game(self, box):
        window = self.executor.device_manager.hwnd_window
        if not window.is_foreground():
            window.bring_to_front()
        if not window.is_foreground():
            raise RuntimeError("游戏窗口不在前台，未发送点击。")
        self.click(box, move=True, down_time=0.09)

    @staticmethod
    def is_green_button(frame, box):
        # The same label can also match a disabled grey button.
        pixels = frame[box.y:box.y + box.height, box.x:box.x + box.width, :3]
        b, g, r = np.moveaxis(pixels.astype(np.int16), -1, 0)
        return np.mean((g >= 42) & (g >= b + 12) & (g >= r + 12)) > 0.40
