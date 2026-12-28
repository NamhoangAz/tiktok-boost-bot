#!/usr/bin/env python3
# language: Python, file: scripts/relay_up.py, runtime: Python 3.10+, target: Windows PC (IP nhà của operator)
"""Bật relay Turnstile trên máy operator: swarm_gateway.py (protocol relay /solve /token /api)
+ cloudflared quick tunnel, rồi đẩy URL vào relay.json trên nhánh `relay` của repo (KHÔNG
phải main -> Render không auto-deploy vì file này).
Render đọc raw.githubusercontent.com/.../relay/relay.json.

Lệnh:
  python -X utf8 scripts\\relay_up.py            # bật (tự tắt bản cũ nếu có)
  python -X utf8 scripts\\relay_up.py --status   # xem trạng thái
  python -X utf8 scripts\\relay_up.py --stop     # tắt relay + tunnel
  python -X utf8 scripts\\relay_up.py --no-push  # bật nhưng không đẩy pointer (test)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(SCRIPTS)
STATE_DIR = os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp", "tik_relay")
STATUS_FILE = os.path.join(STATE_DIR, "status.json")
POINTER_BRANCH = "relay"
POINTER_PATH = "relay.json"
REPO_SLUG = "NamhoangAz/tiktok-boost-bot"
RAW_POINTER = f"https://raw.githubusercontent.com/{REPO_SLUG}/{POINTER_BRANCH}/{POINTER_PATH}"
URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")
SERVICES = ("tik-swarm-gateway", "tik-token-relay")  # gateway mới + relay cũ (bản đang chạy bật tay)


def _is_relay_service(d: dict) -> bool:
    return str((d or {}).get("service") or "") in SERVICES


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _http_json(url: str, payload: dict | None = None, timeout: float = 15.0) -> tuple[int, dict]:
    data = None
    headers = {"cache-control": "no-cache"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["content-type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # bỏ qua proxy hệ thống
    with opener.open(req, timeout=timeout) as r:
        body = r.read().decode("utf-8", "replace")
        try:
            return r.status, json.loads(body or "{}")
        except ValueError:
            return r.status, {"raw": body[:300]}


def _find_cloudflared() -> str:
    cands = [
        shutil.which("cloudflared") or "",
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    raise FileNotFoundError("Không tìm thấy cloudflared.exe")


def _taskkill(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15)
    except Exception:  # noqa: BLE001
        pass


def _load_status() -> dict:
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:  # noqa: BLE001
        return {}


def _save_status(d: dict) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def _port_open(port: int) -> bool:
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    finally:
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass


def _wait_port_free(port: int, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _port_open(port):
            return True
        time.sleep(0.3)
    return not _port_open(port)


def _stop_stale_relay(port: int) -> None:
    """Relay bật tay (không có status.json) đang giữ cổng -> /shutdown êm rồi chờ cổng trống."""
    if not _port_open(port):
        return
    try:
        code, d = _http_json(f"http://127.0.0.1:{port}/health", timeout=2.0)
        if code == 200 and _is_relay_service(d):
            _http_json(f"http://127.0.0.1:{port}/shutdown", {}, timeout=2.0)
            _log("đã gửi /shutdown tới relay cũ trên cổng")
            _wait_port_free(port, 6.0)
    except Exception:  # noqa: BLE001
        pass


def _stop_previous() -> None:
    st = _load_status()
    port = int(st.get("port") or 8791)
    # đóng Chrome êm trước (endpoint /shutdown chỉ nghe loopback)
    try:
        _http_json(f"http://127.0.0.1:{port}/shutdown", {}, timeout=2.0)
        time.sleep(0.6)
    except Exception:  # noqa: BLE001
        pass
    for k in ("relay_pid", "tunnel_pid"):
        pid = int(st.get(k) or 0)
        if pid > 0:
            _taskkill(pid)
    if st:
        _log(f"đã tắt bản cũ relay_pid={st.get('relay_pid')} tunnel_pid={st.get('tunnel_pid')}")
        time.sleep(0.8)


def _git(args: list[str], input_bytes: bytes | None = None) -> bytes:
    p = subprocess.run(["git", "-C", REPO, *args], input=input_bytes, capture_output=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} lỗi: {p.stderr.decode('utf-8', 'replace')[:400]}")
    return p.stdout


def push_pointer(url: str, port: int, log=None) -> bool:
    """Ghi relay.json lên nhánh `relay` bằng git plumbing (không đụng main, không checkout)."""
    payload = {
        "url": url.rstrip("/"),
        "port": int(port),
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ts": int(time.time()),
        "v": 1,
        "by": "scripts/relay_up.py",
    }
    content = (json.dumps(payload, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    try:
        blob = _git(["hash-object", "-w", "--stdin"], content).decode().strip()
        tree_spec = f"100644 blob {blob}\t{POINTER_PATH}\n".encode()
        tree = _git(["mktree"], tree_spec).decode().strip()
        commit = _git(
            [
                "-c", "user.name=NamhoangAz",
                "-c", "user.email=NamhoangAz@users.noreply.github.com",
                "commit-tree", tree, "-m", f"relay: pointer {payload['updated']}",
            ]
        ).decode().strip()
        _git(["push", "-f", "origin", f"{commit}:refs/heads/{POINTER_BRANCH}"])
    except Exception as e:  # noqa: BLE001
        if log:
            log(f"push pointer lỗi: {e}")
        return False
    # chờ raw.githubusercontent trả bản mới (bust cache bằng query ts)
    deadline = time.time() + 40.0
    while time.time() < deadline:
        try:
            code, d = _http_json(f"{RAW_POINTER}?t={int(time.time())}", timeout=8.0)
            if code == 200 and str(d.get("url") or "").rstrip("/") == url.rstrip("/"):
                if log:
                    log(f"pointer OK: {RAW_POINTER} -> {d.get('url')}")
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2.0)
    if log:
        log("pointer đã push nhưng raw chưa trả bản mới sau 40s")
    return False


def cmd_status() -> int:
    st = _load_status()
    if not st:
        print("chưa có status (relay chưa bật bằng relay_up.py)")
        return 1
    out = dict(st)
    try:
        code, d = _http_json(f"http://127.0.0.1:{int(st.get('port') or 8791)}/health", timeout=4.0)
        out["local_health"] = d
    except Exception as e:  # noqa: BLE001
        out["local_health"] = {"error": str(e)[:120]}
    url = str(st.get("url") or "")
    if url:
        try:
            code, d = _http_json(url + "/health", timeout=10.0)
            out["public_health"] = d
        except Exception as e:  # noqa: BLE001
            out["public_health"] = {"error": str(e)[:120]}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Bật Turnstile relay + cloudflared quick tunnel + pointer")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--timeout", type=float, default=150.0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--keep-old", action="store_true", help="không tắt bản cũ trước khi bật")
    args = ap.parse_args()

    if args.status:
        return cmd_status()
    if args.stop:
        _stop_previous()
        st = _load_status()
        st.update({"url": "", "stopped_at": datetime.now(timezone.utc).isoformat()})
        _save_status(st)
        _log("đã tắt relay + tunnel")
        return 0

    os.makedirs(STATE_DIR, exist_ok=True)
    port = int(args.port)
    if not args.keep_old:
        _stop_previous()
        _stop_stale_relay(port)
        if not _wait_port_free(port, 8.0):
            _log(f"cổng {port} vẫn bị chiếm bởi tiến trình khác — đổi --port hoặc tắt tiến trình đó")
            return 1

    py = sys.executable or "python"
    relay_out = os.path.join(STATE_DIR, "relay.out.log")
    relay_err = os.path.join(STATE_DIR, "relay.err.log")
    fo = open(relay_out, "ab")
    fe = open(relay_err, "ab")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    relay_cmd = [py, "-X", "utf8", os.path.join(SCRIPTS, "swarm_gateway.py"), "--port", str(port),
                 "--timeout", str(args.timeout), "--workers", str(args.workers)]
    relay = subprocess.Popen(relay_cmd, cwd=REPO, stdout=fo, stderr=fe, stdin=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
    _log(f"relay pid={relay.pid} log={relay_out}")

    deadline = time.time() + 40.0
    up = False
    while time.time() < deadline:
        if relay.poll() is not None:
            _log(f"relay thoát sớm rc={relay.returncode} — xem {relay_err}")
            return 1
        try:
            code, d = _http_json(f"http://127.0.0.1:{port}/health", timeout=3.0)
            if code == 200 and _is_relay_service(d):
                up = True
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.4)
    if not up:
        _log("relay không lên sau 40s")
        _taskkill(relay.pid)
        return 1
    _log(f"relay OK http://127.0.0.1:{port}")

    cf = _find_cloudflared()
    tlog = os.path.join(STATE_DIR, "tunnel.log")
    try:
        os.remove(tlog)
    except FileNotFoundError:
        pass
        # (Windows) file còn mở bởi cloudflared cũ -> bỏ qua, cloudflared tự ghi tiếp
    except Exception:  # noqa: BLE001
        pass
    tun_cmd = [cf, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate", "--logfile", tlog, "--loglevel", "info"]
    tun = subprocess.Popen(tun_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           creationflags=flags, close_fds=True)
    _log(f"cloudflared pid={tun.pid} log={tlog}")

    url = ""
    deadline = time.time() + 45.0
    while time.time() < deadline:
        if tun.poll() is not None:
            _log(f"cloudflared thoát sớm rc={tun.returncode}")
            break
        try:
            with open(tlog, encoding="utf-8", errors="replace") as f:
                txt = f.read()
            m = URL_RE.search(txt)
            if m:
                url = m.group(0)
                break
        except FileNotFoundError:
            pass
        time.sleep(0.5)
    if not url:
        _log("không lấy được URL trycloudflare từ tunnel.log")
        _taskkill(tun.pid)
        return 1
    _log(f"tunnel url: {url}")

    ok = False
    deadline = time.time() + 40.0
    while time.time() < deadline:
        try:
            code, d = _http_json(url + "/health", timeout=8.0)
            if code == 200 and _is_relay_service(d):
                ok = True
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.5)
    if not ok:
        _log("URL tunnel chưa reachable công khai sau 40s (DNS mới có thể chậm) — vẫn tiếp tục nếu pointer push")
    else:
        _log("public /health OK")

    st = {
        "url": url,
        "port": port,
        "relay_pid": relay.pid,
        "tunnel_pid": tun.pid,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "relay_log": relay_out,
        "relay_err": relay_err,
        "tunnel_log": tlog,
        "pointer_pushed": False,
    }
    if not args.no_push:
        st["pointer_pushed"] = push_pointer(url, port, log=_log)
    _save_status(st)
    _log(f"STATUS {STATUS_FILE}")
    _log(f"URL {url}")
    if ok:
        return 0
    if st["pointer_pushed"] or args.no_push:
        _log("URL chưa reachable ngay (DNS trycloudflare mới có thể chậm 1-2 phút) — pointer đã đẩy, Render sẽ tự nhận khi DNS sẵn sàng")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
