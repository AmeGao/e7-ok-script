from pathlib import Path

ROOT = Path(__file__).resolve().parent
MCP_PORT = 18765
MCP_ARTIFACTS = ROOT / "logs" / "mcp"

config = {
    "version": "0.1.0",
    "gui_title": "Epic Seven · ok-script",
    "game_name": "第七史诗",
    "gui": {"type": "qt"},
    "gear_advisor_root": str(ROOT.parent / "e7-gear-advisor"),
    "custom_tabs": [["gear_advisor_tab", "GearAdvisorTab"]],
    "config_folder": str(ROOT / "configs"),
    "screenshots_folder": str(ROOT / "screenshots"),
    "windows": {
        "exe": ["EpicSeven.exe"],
        "title": "第七史诗",
        "capture_method": ["WGC", "BitBlt"],
        "interaction": "PostMessage",
        "start_exe": False,
    },
    "template_matching": {"template_folder": str(ROOT / "assets" / "templates")},
    "onetime_tasks": [
        ["advent_fire", "FireAdventUpperOneRun"],
        ["expedition_gigantes", "GigantesStageThree"],
        ["constellation_rachel", "RachelNightmare"],
        ["constellation_magnar", "MagnarNightmare"],
        ["constellation_ethel", "EthelNightmare"],
        ["constellation_aquina", "AquinaNightmare"],
    ],
    "trigger_tasks": [],
    "mcp": {
        "enabled": False,
        "port": MCP_PORT,
        "artifact_directory": str(MCP_ARTIFACTS),
    },
}
