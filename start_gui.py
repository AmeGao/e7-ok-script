import os
from pathlib import Path
import sys

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    os.chdir(root)
    if sys.stderr is None:
        (root / "logs").mkdir(exist_ok=True)
        sys.stdout = sys.stderr = (root / "logs" / "gui-startup.log").open("a", encoding="utf-8")
    from ok.cli import main

    raise SystemExit(main(["gui", "--config", "config:config"]))
