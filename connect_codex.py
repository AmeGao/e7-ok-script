"""Connect Codex stdio to this project's running, authenticated ok-script MCP."""

from contextlib import redirect_stdout
import os
import subprocess
import sys
from urllib.parse import urlsplit

from config import MCP_ARTIFACTS, ROOT


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        from ok.core.mcp_server import discover_mcp_servers

        servers = discover_mcp_servers([str(ROOT)], artifact_directory=str(MCP_ARTIFACTS))
    for server in servers:
        url = urlsplit(server["url"])
        if (url.scheme, url.hostname, url.path) == ("http", "127.0.0.1", "/mcp"):
            break
    else:
        raise SystemExit("Start the Epic Seven ok-script MCP runtime before connecting.")

    proxy = ROOT / ".tools" / "mcp-proxy" / "Scripts" / "mcp-proxy.exe"
    env = {**os.environ, "API_ACCESS_TOKEN": server["token"], "NO_PROXY": "127.0.0.1"}
    raise SystemExit(subprocess.call(
        [str(proxy), "--transport=streamablehttp", server["url"]], env=env, cwd=ROOT
    ))
