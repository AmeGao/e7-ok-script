import os
from pathlib import Path
import sys

os.environ.setdefault("OK_DISABLE_PYAPPIFY", "1")

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    os.chdir(root)
    if sys.stderr is None:
        (root / "logs").mkdir(exist_ok=True)
        sys.stdout = sys.stderr = (root / "logs" / "gui-startup.log").open("a", encoding="utf-8")
    from ok import OK
    from ok.util.GlobalConfig import CREATE_DESKTOP_SHORTCUT, CREATE_START_MENU_SHORTCUT, basic_options

    from config import config

    runtime = OK(dict(config))
    if os.environ["OK_DISABLE_PYAPPIFY"] == "1":
        # ok-script 3.0.18 still consults Basic Options for shortcut creation.
        options = runtime.global_config.get_config(basic_options)
        options[CREATE_DESKTOP_SHORTCUT] = False
        options[CREATE_START_MENU_SHORTCUT] = False
    runtime.start()
