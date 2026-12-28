"""HTTP server tối giản — chỉ /healthz cho Render (không còn bảng web/API)."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/healthz", "/"):
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/diag":
            import json
            from urllib.parse import parse_qs

            qs = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            probe = (qs.get("probe") or [""])[0].lower() in ("1", "true", "yes")
            solve_sk = (qs.get("sk") or [""])[0].strip()
            solve_su = (qs.get("su") or [""])[0].strip()
            bg = (qs.get("bg") or [""])[0].strip().lower() in ("1", "true", "yes")
            api_probe = (qs.get("api") or [""])[0].strip().lower() in ("1", "true", "yes")
            e2e = (qs.get("e2e") or [""])[0].strip().lower() in ("1", "true", "yes")
            e2e_target = (qs.get("target") or [""])[0].strip()
            try:
                solve_to = float((qs.get("to") or ["0"])[0] or "0")
            except Exception:  # noqa: BLE001
                solve_to = 0.0
            # Override cho lan solve test: be=patchright|ez|auto, spoof=win|gl|off, nowarp=1 / warp=0|1
            solve_mode = (qs.get("be") or [""])[0].strip().lower()
            spoof_raw = (qs.get("spoof") or [""])[0].strip().lower()
            solve_spoof = None
            if spoof_raw in ("1", "true", "yes", "on", "win", "full"):
                solve_spoof = "win"
            elif spoof_raw in ("gl", "glonly"):
                solve_spoof = "gl"
            elif spoof_raw in ("0", "false", "no", "off", "none"):
                solve_spoof = "off"
            solve_warp = None
            if "nowarp" in qs:
                solve_warp = False
            else:
                warp_raw = (qs.get("warp") or [""])[0].strip().lower()
                if warp_raw in ("0", "false", "no", "off"):
                    solve_warp = False
                elif warp_raw in ("1", "true", "yes", "on"):
                    solve_warp = True
            try:
                from .engine import diag_info

                data = diag_info(
                    probe=probe,
                    solve_sk=solve_sk,
                    solve_su=solve_su,
                    solve_to=solve_to,
                    bg=bg,
                    solve_mode=solve_mode,
                    solve_spoof=solve_spoof,
                    solve_warp=solve_warp,
                    api_probe=api_probe,
                    e2e=e2e,
                    e2e_target=e2e_target,
                )
            except Exception as e:  # noqa: BLE001
                data = {"error": f"{type(e).__name__}: {e}"}
            body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = b"not found\n"
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        self.send_response(200 if self.path.split("?", 1)[0] in ("/healthz", "/") else 404)
        self.end_headers()

    def log_message(self, fmt: str, *args) -> None:
        return


class HealthServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_web(port: int) -> HealthServer:
    srv = HealthServer(("0.0.0.0", int(port)), _HealthHandler)
    th = threading.Thread(target=srv.serve_forever, name="health-http", daemon=True)
    th.start()
    print(f"[web] /healthz nghe cổng {port}", flush=True)
    return srv
