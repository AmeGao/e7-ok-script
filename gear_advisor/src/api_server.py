"""Zero-dependency local HTTP API server providing both update endpoints and gear evaluation."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse
from .gs_engine import evaluate_gear
from .updater import DataFoundationUpdater


def make_handler(updater: DataFoundationUpdater):
    class AdvisorHandler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw) if raw.strip() else {}

        def do_OPTIONS(self):
            self._send(200, {"ok": True})

        def do_GET(self):
            path = urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    html_file = updater.root / "web" / "index.html"
                    if html_file.exists():
                        data = html_file.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                if path == "/api/health":
                    lib = updater.load_dist()
                    self._send(200, {
                        "status": "ok",
                        "version": lib.get("version"),
                        "hero_count": lib.get("hero_count"),
                        "build_count": lib.get("build_count"),
                        "updated_at": lib.get("updated_at"),
                    })
                elif path == "/api/builds":
                    self._send(200, updater.load_dist())
                elif path == "/api/update/backups":
                    self._send(200, {"backups": updater.list_backups()})
                else:
                    self._send(404, {"error": f"Unknown route: {path}"})
            except Exception as e:
                self._send(500, {"error": str(e)})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                body = self._read_json()
                if path == "/api/evaluate":
                    lib = updater.load_dist()
                    tier = body.get("tier", "standard")
                    gear = body.get("gear", body)
                    result = evaluate_gear(gear, lib.get("builds", []), tier=tier)
                    self._send(200, result)
                elif path == "/api/update/rebuild":
                    lib = updater.rebuild(version_tag=body.get("version"))
                    self._send(200, {"ok": True, "version": lib["version"], "hero_count": lib["hero_count"], "build_count": lib["build_count"]})
                elif path == "/api/update/import-clusters":
                    clusters = body.get("clusters", [])
                    mode = body.get("mode", "merge")
                    lib = updater.import_clusters(clusters, mode=mode)
                    self._send(200, {"ok": True, "version": lib["version"], "hero_count": lib["hero_count"], "build_count": lib["build_count"]})
                elif path == "/api/update/sync-fribbels":
                    res = updater.sync_fribbels_base_stats(
                        local_herodata_path=body.get("local_herodata_path"),
                        url=body.get("url") or "https://e7-optimizer-game-data.s3-accelerate.amazonaws.com/herodata.json",
                    )
                    self._send(200, {"ok": True, **res})
                elif path == "/api/update/sync-hero-library":
                    res = updater.sync_hero_library(
                        only_heroes=body.get("only_heroes"),
                        max_workers=int(body.get("max_workers", 1)),
                        mode=body.get("mode", "replace"),
                    )
                    self._send(200, {"ok": True, **res})
                elif path == "/api/update/custom-build":
                    lib = updater.upsert_custom_build(body)
                    self._send(200, {"ok": True, "version": lib["version"], "build_count": lib["build_count"]})
                elif path == "/api/update/rollback":
                    lib = updater.rollback(backup_filename=body.get("backup"))
                    self._send(200, {"ok": True, "version": lib["version"], "build_count": lib["build_count"]})
                else:
                    self._send(404, {"error": f"Unknown route: {path}"})
            except ValueError as ve:
                self._send(400, {"error": str(ve)})
            except Exception as e:
                self._send(500, {"error": str(e)})

        def do_DELETE(self):
            path = urlparse(self.path).path
            try:
                if path.startswith("/api/update/custom-build/"):
                    bid = path.split("/api/update/custom-build/", 1)[1]
                    deleted, lib = updater.delete_custom_build(bid)
                    self._send(200 if deleted else 404, {"ok": deleted, "build_id": bid, "build_count": lib["build_count"]})
                else:
                    self._send(404, {"error": f"Unknown route: {path}"})
            except Exception as e:
                self._send(500, {"error": str(e)})

        def log_message(self, format, *args):
            return

    return AdvisorHandler


def run_server(project_root: Path, host: str = "127.0.0.1", port: int = 8765):
    updater = DataFoundationUpdater(project_root)
    updater.load_dist()
    server = HTTPServer((host, port), make_handler(updater))
    print(f"E7 Gear Advisor API running at http://{host}:{port}")
    server.serve_forever()
