#!/usr/bin/env python3
# language: Python, file: scripts/swarm_gateway.py, runtime: Python 3.10+, target: Windows PC (IP nhà của operator)
"""Swarm gateway gọn — bản tinh giản của cfbot-swarm, nằm thẳng trong bot.

cfbot-swarm gốc kéo Scrapling 0.5 + FastAPI + patchright solver (~1.5k dòng); solver
patchright fail trên tikfollowers (window.turnstile undefined sau 40s), phần còn dùng
được chỉ là fetch HTTP. Bản này bỏ hết phần chết, không thêm dependency:
  - POST /v1/fetch            fetch HTTP thường (requests, trust_env=False)
  - POST /v1/turnstile/solve  giải Turnstile bằng Chrome thật (_LocalEzTurnstile, nodriver)
  - GET  /healthz | /health   health JSON (service tik-swarm-gateway)
  - POST /solve /token /api   protocol relay — relay_up.py dùng file này làm relay server
  - POST /shutdown            (loopback) dừng server

Endpoints:
  GET  /healthz, /health -> {"ok": true, "service": "tik-swarm-gateway", ...}
  POST /v1/turnstile/solve  {"site_url"|"siteurl","site_key"|"sitekey","action","timeout_s"|"timeout"}
     -> {"ok","token","elapsed_ms","strategy":"nodriver","error"}
  POST /v1/fetch {"url","method","headers","timeout_ms","return_html"}
     -> {"ok","status","mode_used":"http","challenge","elapsed_ms","url","bytes","html"?, "error"}
  POST /solve {"sitekey","siteurl","action","timeout"} -> {"ok","token","ms","diag"}
  POST /token {"siteurl","timeout"} -> fetch /api/token?scope=tools same-origin (Chrome)
  POST /api   {"siteurl","path","payload","method","headers","referrer","timeout"} -> POST API same-origin

Allowlist: chỉ host trong --allow-host (mặc định tikfollowers.com) cho solve/token/api —
URL gateway có thể public nên không để người lạ dùng miễn phí.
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

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import tik_core  # noqa: E402

SERVICE = "tik-swarm-gateway"
VERSION = 1
ENGINE = "nodriver"
DEFAULT_ALLOW_HOSTS = ("tikfollowers.com",)
SITEKEY_RE = re.compile(r"^0x4[A-Za-z0-9_-]{10,}$")
LOCK_WAIT_S = 55.0
MAX_BODY = 1024 * 1024
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _now() -> str:
    return time.strftime("%H:%M:%S")


def _log(msg: str) -> None:
    print(f"[{_now()}] {msg}", flush=True)


def _looks_challenge(status: int, headers, text: str) -> bool:
    """Dấu hiệu Cloudflare challenge đơn giản (không cần Scrapling)."""
    hl = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    if "cf-mitigated" in hl:
        return True
    if status in (403, 429, 503):
        head = (text or "")[:6000].lower()
        return any(
            k in head
            for k in ("just a moment", "__cf_chl", "challenge-platform", "enable javascript and cookies")
        )
    return False


def _trim_diag(d) -> dict:
    """Gọn last_diag cho JSON trả về Render (giữ fp/spoof/errs/evs/clicks)."""
    if not isinstance(d, dict):
        return {}
    out = {}
    for k in ("fp", "spoof", "errs", "evs", "clicks", "err", "samples", "interactive_at", "after_at"):
        if k in d:
            out[k] = d[k]
    return out


class Gateway:
    """Một _LocalEzTurnstile dùng chung (1 Chrome ẩn) + session fetch HTTP."""

    def __init__(
        self,
        allow_hosts=DEFAULT_ALLOW_HOSTS,
        timeout: float = 120.0,
        workers: int = 1,
        spoof: str = "win",
        headless: bool = False,
        hidden: bool = True,
        local=None,
    ):
        self.allow_hosts = tuple(h.strip().lower().lstrip(".") for h in allow_hosts if h and h.strip())
        self.timeout = float(timeout)
        self.workers = max(1, int(workers or 1))
        self.spoof = spoof
        self.headless = bool(headless)
        self.hidden = bool(hidden)
        self._lock = threading.Lock()
        self._local = local
        self._t0 = time.time()
        self._http = requests.Session()
        self._http.trust_env = False  # bỏ HTTP_PROXY/HTTPS_PROXY của máy (hay treo trên box này)
        self._http.headers.update({"user-agent": UA})
        self.stats = {
            "solved": 0,
            "failed": 0,
            "fetches": 0,
            "fetch_failed": 0,
            "api_calls": 0,
            "api_failed": 0,
            "last_ms": 0.0,
            "last_err": "",
            "last_at": 0.0,
        }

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
        return {
            "ok": True,
            "service": SERVICE,
            "version": VERSION,
            "engine": ENGINE,
            "busy": self._lock.locked(),
            "chrome": self._local is not None,
            "uptime_s": int(time.time() - self._t0),
            "allow_hosts": list(self.allow_hosts),
            **self.stats,
        }

    # ── Turnstile (lock tuần tự hoá 1 Chrome) ──────────────────────────────
    def solve(self, sitekey: str, siteurl: str, action: str, timeout: float) -> dict:
        sitekey = str(sitekey or "")
        if not SITEKEY_RE.match(sitekey):
            raise ValueError("sitekey không hợp lệ")
        if not self.host_ok(siteurl):
            raise ValueError("siteurl ngoài allowlist")
        t = max(10.0, min(180.0, float(timeout or self.timeout)))
        if not self._lock.acquire(timeout=LOCK_WAIT_S):
            raise RuntimeError("gateway đang bận (đợi lock quá lâu)")
        t0 = time.perf_counter()
        try:
            loc = self._solver()
            tok = loc.solve(sitekey, siteurl, action or tik_core.TURNSTILE_ACTION, timeout=t)
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.stats.update(solved=self.stats["solved"] + 1, last_ms=ms, last_err="", last_at=time.time())
            _log(f"solve OK len={len(tok)} ms={ms:.0f}")
            return {"ok": True, "token": str(tok), "ms": ms, "diag": _trim_diag(getattr(loc, "last_diag", {}))}
        except Exception as e:  # noqa: BLE001
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.stats.update(
                failed=self.stats["failed"] + 1,
                last_ms=ms,
                last_err=f"{type(e).__name__}: {e}"[:300],
                last_at=time.time(),
            )
            _log(f"solve FAIL {type(e).__name__}: {str(e)[:200]} ms={ms:.0f}")
            raise
        finally:
            self._lock.release()

    def solve_turnstile(self, site_url: str, site_key: str, action: str = "", timeout_s=None) -> dict:
        """Swarm-shape wrapper: luôn trả dict {ok, token, elapsed_ms, strategy, error}."""
        site_url = str(site_url or "").strip()
        site_key = str(site_key or "").strip()
        if not SITEKEY_RE.match(site_key):
            raise ValueError("site_key không hợp lệ")
        if not self.host_ok(site_url):
            raise ValueError("site_url ngoài allowlist")
        t0 = time.perf_counter()
        try:
            d = self.solve(site_key, site_url, action or tik_core.TURNSTILE_ACTION, float(timeout_s or self.timeout))
            return {"ok": True, "token": d["token"], "elapsed_ms": d["ms"], "strategy": ENGINE, "error": None}
        except Exception as e:  # noqa: BLE001
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "ok": False,
                "token": None,
                "elapsed_ms": ms,
                "strategy": ENGINE,
                "error": f"{type(e).__name__}: {e}"[:400],
            }

    # ── Fetch HTTP thường ──────────────────────────────────────────────────
    def fetch(self, url: str, method: str = "GET", headers=None, timeout_ms: float = 30000.0,
              return_html: bool = True) -> dict:
        url = str(url or "").strip()
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.netloc:
            raise ValueError("url không hợp lệ (cần http/https)")
        m = str(method or "GET").upper()
        if m not in ("GET", "HEAD", "POST"):
            raise ValueError("method chỉ GET/HEAD/POST")
        t = max(1.0, min(120.0, float(timeout_ms or 30000.0) / 1000.0))
        hdrs = headers if isinstance(headers, dict) else {}
        t0 = time.perf_counter()
        try:
            r = self._http.request(m, url, headers=hdrs, timeout=(5.0, t), allow_redirects=True)
            text = r.text if m != "HEAD" else ""
            challenge = _looks_challenge(r.status_code, r.headers, text)
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            out = {
                "ok": bool(r.status_code < 400 and not challenge),
                "status": r.status_code,
                "mode_used": "http",
                "challenge": challenge,
                "elapsed_ms": ms,
                "url": r.url,
                "bytes": len(r.content or b""),
                "error": None,
            }
            if return_html:
                out["html"] = text
            self.stats.update(fetches=self.stats["fetches"] + 1)
            _log(f"fetch {m} {url[:80]} -> {r.status_code} challenge={challenge} ms={ms:.0f}")
            return out
        except Exception as e:  # noqa: BLE001
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.stats.update(
                fetches=self.stats["fetches"] + 1,
                fetch_failed=self.stats["fetch_failed"] + 1,
                last_err=f"{type(e).__name__}: {e}"[:300],
                last_at=time.time(),
            )
            _log(f"fetch FAIL {m} {url[:80]} {type(e).__name__}: {str(e)[:160]}")
            return {
                "ok": False,
                "status": 0,
                "mode_used": "http",
                "challenge": False,
                "elapsed_ms": ms,
                "url": url,
                "bytes": 0,
                "error": f"{type(e).__name__}: {e}"[:400],
            }

    # ── Protocol relay (/token, /api) ──────────────────────────────────────
    def token(self, siteurl: str, timeout: float) -> dict:
        if not self.host_ok(siteurl):
            raise ValueError("siteurl ngoài allowlist")
        t = max(6.0, min(40.0, float(timeout or 20.0)))
        if not self._lock.acquire(timeout=LOCK_WAIT_S):
            raise RuntimeError("gateway đang bận (đợi lock quá lâu)")
        try:
            loc = self._solver()
            info = loc.fetch_api_token(siteurl, timeout=t)
            self.stats.update(api_calls=self.stats["api_calls"] + 1)
            _log(f"token status={(info or {}).get('status')}")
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
            raise RuntimeError("gateway đang bận (đợi lock quá lâu)")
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
        try:
            self._http.close()
        except Exception:  # noqa: BLE001
            pass


def make_handler(gateway: Gateway):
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
            if n <= 0 or n > MAX_BODY:
                return {}
            try:
                d = json.loads(self.rfile.read(n).decode("utf-8"))
                return d if isinstance(d, dict) else {}
            except Exception:  # noqa: BLE001
                return {}

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/healthz", "/health", "/"):
                self._send(200, gateway.health())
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
                    gateway.close()

                threading.Thread(target=_stop, daemon=True).start()
                return
            data = self._json_body()
            try:
                if path == "/v1/turnstile/solve":
                    out = gateway.solve_turnstile(
                        data.get("site_url") or data.get("siteurl") or "",
                        data.get("site_key") or data.get("sitekey") or "",
                        str(data.get("action") or ""),
                        data.get("timeout_s") or data.get("timeout") or None,
                    )
                    self._send(200, out)
                    return
                if path == "/v1/fetch":
                    out = gateway.fetch(
                        str(data.get("url") or ""),
                        method=str(data.get("method") or "GET"),
                        headers=data.get("headers") if isinstance(data.get("headers"), dict) else None,
                        timeout_ms=float(data.get("timeout_ms") or 30000.0),
                        return_html=bool(data.get("return_html", True)),
                    )
                    self._send(200, out)
                    return
                if path == "/solve":
                    out = gateway.solve(
                        str(data.get("sitekey") or ""), str(data.get("siteurl") or ""),
                        str(data.get("action") or ""), float(data.get("timeout") or gateway.timeout),
                    )
                    self._send(200, out)
                    return
                if path == "/token":
                    out = gateway.token(str(data.get("siteurl") or ""), float(data.get("timeout") or 20.0))
                    self._send(200, out)
                    return
                if path == "/api":
                    out = gateway.api(
                        str(data.get("siteurl") or ""), str(data.get("path") or ""), data.get("payload"),
                        str(data.get("method") or "POST"),
                        data.get("headers") if isinstance(data.get("headers"), dict) else {},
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


class GatewayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    ap = argparse.ArgumentParser(description="Swarm gateway gọn: fetch HTTP + Turnstile bằng Chrome thật (nodriver)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8191)
    ap.add_argument("--allow-host", action="append", default=[],
                    help="host được phép solve/token/api (mặc định tikfollowers.com; lặp lại được)")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--spoof", default="win")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--show", action="store_true", help="hiện cửa sổ Chrome (debug)")
    args = ap.parse_args()

    allow = args.allow_host or list(DEFAULT_ALLOW_HOSTS)
    gw = Gateway(allow, timeout=args.timeout, workers=args.workers, spoof=args.spoof,
                 headless=args.headless, hidden=not args.show)
    srv = GatewayServer((args.host, int(args.port)), make_handler(gw))
    _log(f"{SERVICE} v{VERSION} listening http://{args.host}:{args.port} engine={ENGINE} allow={allow} workers={args.workers}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        gw.close()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
