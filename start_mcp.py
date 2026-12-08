import os
from pathlib import Path

from ok.cli import main

if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    raise SystemExit(main(["mcp", "--config", "config:config"]))
