#!/usr/bin/env python3
# language: Python, file: scripts/token_relay.py, runtime: Python 3.10+, target: Windows PC (IP nhà của operator)
"""Relay giải Cloudflare Turnstile + proxy API bằng Chrome thật trên máy operator.

Vì sao: Render (IP datacenter AWS Singapore) bị Turnstile trả 600010 sau ~6s
(interactive -> error, 3 vòng) bất kể fingerprint đã spoof đúng; cùng code +
cùng Chromium build trên IP nhà giải trong ~7.5s không cần click. Token Turnstile
KHÔNG gắn IP, nên máy operator giải rồi trả token cho Render dùng.

Endpoints (bind 127.0.0.1, cloudflared quick tunnel đưa ra internet):
  GET  /health  -> {"ok": true, "service": "tik-token-relay", ...}
  POST /solve   {"sitekey","siteurl","action","timeout"} -> {"ok":true,"token":"...","ms":...}
  POST /token   {"siteurl","timeout"} -> fetch /api/token?scope=tools same-origin (Chrome)
  POST /api     {"siteurl","path","payload","method","headers","referrer","timeout"} -> POST API same-origin
  POST /shutdown (chỉ loopback) -> dừng server

Allowlist: chỉ host trong --allow-host (mặc định tikfollowers.com) — URL trycloudflare
là public nên không để người lạ dùng relay làm solver miễn phí cho site khác.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import tik_core  # noqa: E402

SERVICE = "tik-token-relay"
VERSION = 1
DEFAULT_ALLOW_HOSTS = ("tikfollowers.com",)
SITEKEY_RE = re.compile(r"^0x4[A-Za-z0-9_-]{10,}$")
LOCK_WAIT_S = 55.0


def _now() -> str:
    return time.strftime("%H:%M:%S")


def _log(msg: str) -> None:
    print(f"[{_now()}] {msg}", flush=True)


class Relay:
    """Một _LocalEzTurnstile dùng chung (1 Chrome ẩn), tuần tự hoá bằng lock."""

    def __init__(self, allow_hosts, timeout: float = 120.0, workers: int = 1, spoof: str = "win",
                 headless: bool = False, hidden: bool = True):
        self.allow_hosts = tuple(h.strip().lower().lstrip(".") for h in allow_hosts if h and h.strip())
        self.timeout = float(timeout)
        self.workers = max(1, int(workers or 1))
        self.spoof = spoof
        self.headless = bool(headless)
        self.hidden = bool(hidden)
        self._lock = threading.Lock()
        self._local = None
        self._t0 = time.time()
        self.stats = {"solved": 0, "failed": 0, "api_calls": 0, "api_failed": 0, "last_ms": 0.0,
                      "last_err": "", "last_at": 0.0}

    def _solver(self):
        if self._local is None:
            self._local = tik_core._LocalEzTurnstile(
                timeout=self.timeout,
                headless=self.headless,
                hidden=self.hidden,
                workers=self.workers,
                spoof=self.spoof,
                use_warp=False,  # IP nhà sẵn sạch — không cần WARP
            )
        return self._local

    def host_ok(self, siteurl: str) -> bool:
        try:
            u = urlparse(siteurl if "://" in siteurl else "https://" + siteurl)
        except Exception:  # noqa: BLE001
            return False
        h = (u.hostname or "").lower()
        if not h:
            return False
        return any(h == a or h.endswith("." + a) for a in self.allow_hosts)

    def health(self) -> dict:
        busy = self._lock.locked()
        return {
            "ok": True,
            "service": SERVICE,
            "version": VERSION,
            "busy": busy,
            "chrome": self._local is not None,
            "uptime_s": int(time.time() - self._t0),
            "allow_hosts": list(self.allow_hosts),
            **self.stats,
        }

    # ── thao tác có lock ───────────────────────────────────────────────────
    def solve(self, sitekey: str, siteurl: str, action: str, timeout: float) -> dict:
        if not SITEKEY_RE.match(str(sitekey or "")):
            raise ValueError("sitekey không hợp lệ")
        if not self.host_ok(siteurl):
            raise ValueError("siteurl ngoài allowlist")
        t = max(10.0, min(180.0, float(timeout or self.timeout)))
        if not self._lock.acquire(timeout=LOCK_WAIT_S):
            raise RuntimeError("relay đang bận (đợi lock quá lâu)")
        t0 = time.perf_counter()
        try:
            loc = self._solver()
            tok = loc.solve(sitekey, siteurl, action or tik_core.TURNSTILE_ACTION, timeout=t)
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.stats.update(solved=self.stats["solved"] + 1, last_ms=ms, last_err="", last_at=time.time())
            _log(f"solve OK len={len(tok)} ms={ms:.0f}")
            return {"ok": True, "token": str(tok), "ms": ms, "diag": _trim_diag(loc.last_diag)}
        except Exception as e:  # noqa: BLE001
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.stats.update(failed=self.stats["failed"] + 1, last_ms=ms, last_err=f"{type(e).__name__}: {e}"[:300], last_at=time.time())
            _log(f"solve FAIL {type(e).__name__}: {str(e)[:200]} ms={ms:.0f}")
            raise
        finally:
            self._lock.release()

    def token(self, siteurl: str, timeout: float) -> dict:
        if not self.host_ok(siteurl):
            raise ValueError("siteurl ngoài allowlist")
        t = max(6.0, min(40.0, float(timeout or 20.0)))
        if not self._lock.acquire(timeout=LOCK_WAIT_S):
            raise RuntimeError("relay đang bận (đợi lock quá lâu)")
        try:
            loc = self._solver()
            info = loc.fetch_api_token(siteurl, timeout=t)
            self.stats.update(api_calls=self.stats["api_calls"] + 1)
            _log(f"token status={(info or {}).get('status')} has_req_tok={bool(((info or {}).get('body') or '').find('token') >= 0)}")
            return info if isinstance(info, dict) else {}
        except Exception as e:  # noqa: BLE001
            self.stats.update(api_failed=self.stats["api_failed"] + 1, last_err=f"{type(e).__name__}: {e}"[:300])
            raise
        finally:
            self._lock.release()

    def api(self, siteurl: str, path: str, payload, method: str, headers: dict, referrer: str,
            timeout: float) -> dict:
        if not self.host_ok(siteurl):
            raise ValueError("siteurl ngoài allowlist")
        p = str(path or "")
        if not p.startswith("/api/") or "://" in p or ".." in p:
            raise ValueError("path phải là /api/... same-origin")
        m = str(method or "POST").upper()
        if m not in ("POST", "GET"):
            raise ValueError("method chỉ POST/GET")
        t = max(6.0, min(60.0, float(timeout or 20.0)))
        if not self._lock.acquire(timeout=LOCK_WAIT_S):
            raise RuntimeError("relay đang bận (đợi lock quá lâu)")
        try:
            loc = self._solver()
            info = loc.fetch_api(
                siteurl, p, payload=payload, method=m, headers=headers or {},
                referrer=referrer or "", timeout=t,
            )
            self.stats.update(api_calls=self.stats["api_calls"] + 1)
            _log(f"api {m} {p} -> status={(info or {}).get('status')}")
            return info if isinstance(info, dict) else {}
        except Exception as e:  # noqa: BLE001
            self.stats.update(api_failed=self.stats["api_failed"] + 1, last_err=f"{type(e).__name__}: {e}"[:300])
            raise
        finally:
            self._lock.release()

    def close(self) -> None:
        loc, self._local = self._local, None
        if loc is not None:
            try:
                loc.close()
            except Exception:  # noqa: BLE001
                pass


def _trim_diag(d: dict) -> dict:
    """Gọn last_diag cho JSON trả về Render (giữ fp/spoof/errs/evs/clicks)."""
    if not isinstance(d, dict):
        return {}
    out = {}
    for k in ("fp", "spoof", "errs", "evs", "clicks", "err", "samples", "interactive_at", "after_at"):
        if k in d:
            out[k] = d[k]
    return out


def make_handler(relay: Relay):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # tắt log mặc định (ồn)
            return

        def _send(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:  # noqa: BLE001
                pass

        def _json_body(self) -> dict:
            try:
                n = int(self.headers.get("content-length") or 0)
            except ValueError:
                n = 0
            if n <= 0 or n > 512 * 1024:
                return {}
            try:
                d = json.loads(self.rfile.read(n).decode("utf-8"))
                return d if isinstance(d, dict) else {}
            except Exception:  # noqa: BLE001
                return {}

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/health", "/"):
                self._send(200, relay.health())
                return
            self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/shutdown":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._send(403, {"ok": False, "error": "loopback only"})
                    return
                self._send(200, {"ok": True, "bye": True})

                def _stop():
                    time.sleep(0.2)
                    try:
                        self.server.shutdown()
                    except Exception:  # noqa: BLE001
                        pass
                    relay.close()

                threading.Thread(target=_stop, daemon=True).start()
                return
            data = self._json_body()
            try:
                if path == "/solve":
                    out = relay.solve(
                        str(data.get("sitekey") or ""), str(data.get("siteurl") or ""),
                        str(data.get("action") or ""), float(data.get("timeout") or relay.timeout),
                    )
                    self._send(200, out)
                    return
                if path == "/token":
                    out = relay.token(str(data.get("siteurl") or ""), float(data.get("timeout") or 20.0))
                    self._send(200, out)
                    return
                if path == "/api":
                    out = relay.api(
                        str(data.get("siteurl") or ""), str(data.get("path") or ""), data.get("payload"),
                        str(data.get("method") or "POST"), data.get("headers") if isinstance(data.get("headers"), dict) else {},
                        str(data.get("referrer") or ""), float(data.get("timeout") or 20.0),
                    )
                    self._send(200, out)
                    return
            except ValueError as e:
                self._send(400, {"ok": False, "error": str(e)})
                return
            except Exception as e:  # noqa: BLE001
                self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"[:600]})
                return
            self._send(404, {"ok": False, "error": "not found"})

    return Handler


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    ap = argparse.ArgumentParser(description="Turnstile relay (Chrome trên máy operator -> token cho Render)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--allow-host", action="append", default=[],
                    help="host được phép (mặc định tikfollowers.com; lặp lại được)")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--spoof", default="win")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--show", action="store_true", help="hiện cửa sổ Chrome (debug)")
    args = ap.parse_args()

    allow = args.allow_host or list(DEFAULT_ALLOW_HOSTS)
    relay = Relay(allow, timeout=args.timeout, workers=args.workers, spoof=args.spoof,
                  headless=args.headless, hidden=not args.show)
    srv = RelayServer((args.host, int(args.port)), make_handler(relay))
    _log(f"{SERVICE} v{VERSION} listening http://{args.host}:{args.port} allow={allow} workers={args.workers}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        relay.close()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
