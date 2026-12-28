"""Engine — điều phối tik_core chạy nền với nhiều tài khoản, quy tắc và báo cáo.

Mối nối giữa các phần:
    Store (targets + accounts + rules)
        -> BoostEngine.start(): dựng client theo web, mỗi tài khoản = 1 Endpoint
        -> tik_core.run(): worker hot-add mục tiêu mỗi 5 giây từ targets.txt
        -> usage/state ghi vào Store -> bot Telegram + web panel đọc lại cùng nguồn
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import threading
import time

from . import tik_core
from .accounts import Account
from .rules import Rules
from .store import Store

LEO_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)


def _reset_core() -> None:
    tik_core.STOP.clear()
    tik_core.TASKS.clear()
    tik_core.TARGET_STATS.clear()
    tik_core.CLIENTS.clear()
    tik_core.FL_CACHE.clear()
    tik_core.LIKE_CACHE.clear()
    tik_core.VIDEO_META_CACHE.clear()
    tik_core.STAT_SKIP_UNTIL.clear()
    tik_core.LOGS.clear()
    with tik_core.PAUSE_LOCK:
        tik_core.PROVIDER_PAUSES.clear()
        for k in tik_core.PROVIDERS:
            tik_core.PROVIDER_PAUSES[k] = {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0}
    tik_core.WORKER_SEM = None
    tik_core.INFLIGHT_SEM = None
    tik_core.LIVE_MODE = False


_XVFB_PROC = None
_XVFB_DISPLAY = ""
_XVFB_LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "xvfb.log")


def _xvfb_sock(disp: str) -> str:
    num = (disp or "").lstrip(":").split(".")[0]
    return f"/tmp/.X11-unix/X{num}" if num else ""


def _x_socket_live(sock: str) -> bool:
    """Socket X11 còn nhận kết nối không (socket file sót lại sau crash không tính là sống)."""
    if not sock or not os.path.exists(sock):
        return False
    import socket as _socket

    s = None
    try:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(0.4)
        s.connect(sock)
        return True
    except Exception:
        return False
    finally:
        try:
            if s is not None:
                s.close()
        except Exception:
            pass


def _xvfb_alive(disp: str) -> bool:
    """DISPLAY này có X server sống không (socket X11 nhận kết nối và tiến trình Xvfb của mình chưa chết)."""
    if not disp:
        return False
    if _XVFB_PROC is not None and _XVFB_PROC.poll() is not None:
        return False
    return _x_socket_live(_xvfb_sock(disp))


def xvfb_status() -> dict:
    """Trạng thái Xvfb cho /diag."""
    st: dict = {
        "display_env": os.getenv("DISPLAY") or "",
        "display_ours": _XVFB_DISPLAY,
        "proc_pid": getattr(_XVFB_PROC, "pid", None),
        "proc_alive": bool(_XVFB_PROC is not None and _XVFB_PROC.poll() is None),
        "proc_rc": _XVFB_PROC.poll() if _XVFB_PROC is not None else None,
        "socket": os.path.exists(_xvfb_sock(os.getenv("DISPLAY") or _XVFB_DISPLAY)) if (_xvfb_sock(os.getenv("DISPLAY") or _XVFB_DISPLAY)) else False,
        "socket_live": _x_socket_live(_xvfb_sock(os.getenv("DISPLAY") or _XVFB_DISPLAY)),
        "log": _XVFB_LOG,
        "log_tail": "",
    }
    try:
        if os.path.exists(_XVFB_LOG):
            with open(_XVFB_LOG, "r", encoding="utf-8", errors="replace") as f:
                st["log_tail"] = f.read()[-1200:]
    except Exception as e:  # noqa: BLE001
        st["log_tail"] = f"{type(e).__name__}: {e}"
    return st


def ensure_virtual_display() -> str:
    """Linux không có DISPLAY (Render): bật Xvfb để Chrome chạy headful.

    Turnstile chặn Chromium headless (local test: headless=True timeout, headful 7s ra token),
    nên trên server phải có màn hình ảo. Render runtime Debian có sẵn /usr/bin/Xvfb.
    Tự bật lại nếu Xvfb chết giữa chừng; ghi log ra data/xvfb.log để /diag đọc.
    """
    global _XVFB_PROC, _XVFB_DISPLAY
    if os.name == "nt":
        return (os.getenv("DISPLAY") or "").strip()
    cur = (os.getenv("DISPLAY") or "").strip()
    if cur and _xvfb_alive(cur):
        return cur
    xvfb = shutil.which("Xvfb") or ("/usr/bin/Xvfb" if os.path.isfile("/usr/bin/Xvfb") else "")
    if not xvfb:
        os.environ.pop("DISPLAY", None)
        return ""
    try:
        os.makedirs("/tmp/.X11-unix", exist_ok=True)
    except Exception:
        pass
    for num in (99, 98, 97):
        disp = f":{num}"
        sock = f"/tmp/.X11-unix/X{num}"
        lock = f"/tmp/.X{num}-lock"
        if _x_socket_live(sock):
            # X đang sống thật (của mình hoặc xvfb-run bên ngoài) -> dùng luôn
            os.environ["DISPLAY"] = disp
            _XVFB_DISPLAY = disp
            return disp
        # socket/lock sót lại sau crash (socket chết) -> dọn rồi bật Xvfb mới
        for p in (sock, lock):
            try:
                os.unlink(p)
            except Exception:
                pass
        try:
            os.makedirs(os.path.dirname(_XVFB_LOG), exist_ok=True)
            logf = open(_XVFB_LOG, "ab")
        except Exception:
            logf = subprocess.DEVNULL
        try:
            _XVFB_PROC = subprocess.Popen(
                [xvfb, disp, "-screen", "0", "1366x768x24", "-ac", "-nolisten", "tcp"],
                stdout=logf,
                stderr=logf,
                start_new_session=True,
            )
        except Exception:
            _XVFB_PROC = None
            continue
        finally:
            try:
                if logf is not subprocess.DEVNULL:
                    logf.close()
            except Exception:
                pass
        _XVFB_DISPLAY = disp
        deadline = time.time() + 6.0
        while time.time() < deadline:
            if _XVFB_PROC.poll() is None and _x_socket_live(sock):
                os.environ["DISPLAY"] = disp
                return disp
            if _XVFB_PROC.poll() is not None:
                break
            time.sleep(0.15)
        # Xvfb chết -> thử display kế tiếp
    os.environ.pop("DISPLAY", None)
    return ""


def ensure_timezone() -> str:
    """Linux container (Render) mac dinh TZ=UTC — lech voi IP US -> tin hieu bot (TimeZone vs IP).

    Hoi geo IP (ipinfo/ipapi, timeout 3s) de dat TZ theo vung cua egress IP; loi thi giu nguyen.
    """
    if os.name == "nt":
        return os.getenv("TZ") or ""
    cur = (os.getenv("TZ") or "").strip()
    if cur:
        return cur
    tz = ""
    try:
        import json
        import urllib.request

        for url in ("https://ipinfo.io/json", "https://ipapi.co/json/"):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5.0"})
                with urllib.request.urlopen(req, timeout=3.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
                tz = str(data.get("timezone") or "").strip()
                if tz:
                    break
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        tz = ""
    if tz:
        os.environ["TZ"] = tz
        try:
            time.tzset()
        except Exception:  # noqa: BLE001
            pass
    return tz


def _solver_headless() -> bool:
    """Mặc định headless khi chạy server Linux không có DISPLAY (Render); env TIK_TURNSTILE_HEADLESS ghi đè."""
    raw = (os.getenv("TIK_TURNSTILE_HEADLESS") or "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    if os.name != "nt":
        disp = ensure_virtual_display()
        return not bool(disp)
    return False


_SOLVER_ATTEMPTS: list[str] = []


def _make_solver(mode: str | None = None, spoof: str | None = None, use_warp: bool | None = None):
    """Turnstile solver dùng chung cho mọi Endpoint (auto: CapMonster -> EzSolver -> Chrome/Camoufox).

    mode/spoof/use_warp: override cho /diag test (không đổi env Render).
    """
    env_mode = (os.getenv("TIK_TURNSTILE") or "auto").strip().lower() or "auto"
    mode = (str(mode).strip().lower() if mode else env_mode) or "auto"
    _SOLVER_ATTEMPTS.clear()
    _tmo = (os.getenv("TIK_TURNSTILE_TIMEOUT") or "").strip()
    # Render free 0.15 CPU: giai Turnstile cham gap ~10 lan so voi may local -> mac dinh 60s
    # khong du; chi nang default khi operator khong dat TIK_TURNSTILE_TIMEOUT.
    if not _tmo and os.name != "nt" and tik_core._lowmem_on():
        _tmo = "240"
    try:
        kw = dict(
            capmonster_key=(os.getenv("CAPMONSTER_API_KEY") or "").strip(),
            ezsolver_url=(os.getenv("EZSOLVER_URL") or "").strip(),
            timeout=float(_tmo or "60"),
            headless=_solver_headless(),
            # Linux có DISPLAY (kể cả Xvfb ảo) thì để cửa sổ trên màn hình ảo, không đẩy ra -32000
            hidden=(os.getenv("TIK_TURNSTILE_SHOW") or "").strip().lower() not in ("1", "true", "yes", "on")
            and not (os.name != "nt" and bool((os.getenv("DISPLAY") or "").strip())),
            workers=int(os.getenv("TIK_TURNSTILE_WORKERS") or "0"),
        )
        if spoof is not None:
            kw["spoof"] = spoof
        if use_warp is not None:
            kw["use_warp"] = bool(use_warp)
    except Exception as e:  # noqa: BLE001
        _SOLVER_ATTEMPTS.append(f"kw: {type(e).__name__}: {e}")
        return tik_core.TurnstileSolver(mode="off")
    try:
        return tik_core.TurnstileSolver(mode=mode, **kw)
    except Exception as e:  # noqa: BLE001
        _SOLVER_ATTEMPTS.append(f"{mode}: {type(e).__name__}: {e}")
        # vd mode=capmonster thiếu key / mode=ez-service thiếu URL -> thử auto rồi mới tắt
        if mode == "off":
            return tik_core.TurnstileSolver(mode="off")
        try:
            return tik_core.TurnstileSolver(mode="auto", **kw)
        except Exception as e2:  # noqa: BLE001
            _SOLVER_ATTEMPTS.append(f"auto: {type(e2).__name__}: {e2}")
            return tik_core.TurnstileSolver(mode="off")


def _solver_diag(sol) -> dict | None:
    """last_diag từ backend đang chạy: patchright (_gh) hoặc nodriver (_local)."""
    if sol is None:
        return None
    for attr in ("_gh", "_local"):
        d = getattr(getattr(sol, attr, None), "last_diag", None)
        if d:
            return d
    return getattr(sol, "last_diag", None)


_BG_SOLVE: dict = {"state": "idle", "test": None}
_BG_SOLVE_LOCK = threading.Lock()


def _bg_solve_start(sk: str, su: str, to: float, mode: str = "", spoof: str | None = None,
                    use_warp: bool | None = None) -> dict:
    """Chạy solve nền để /diag trả ngay, poll được memory/tiến độ trong lúc Chrome chạy."""
    opts = {"mode": mode, "spoof": spoof, "use_warp": use_warp}
    with _BG_SOLVE_LOCK:
        if _BG_SOLVE.get("state") == "running":
            return _bg_solve_snapshot()
        _BG_SOLVE.clear()
        _BG_SOLVE.update(
            {
                "state": "running",
                "started_at": time.time(),
                "sk": sk[:24],
                "su": su[:200],
                "to": to,
                "pid": os.getpid(),
                "test": None,
                "opts": opts,
            }
        )

    def _run() -> None:
        sol = None
        t0 = time.time()
        try:
            sol = _make_solver(mode=(mode or None), spoof=spoof, use_warp=use_warp)
            with _BG_SOLVE_LOCK:
                _BG_SOLVE["_sol"] = sol
            tok = sol.solve(sk, su or "https://example.com/", timeout=(to if to > 0 else None))
            test = {
                "ok": bool(tok),
                "ms": int((time.time() - t0) * 1000),
                "token_len": len(tok or ""),
                "token_prefix": (tok or "")[:10],
                "backend": sol.backend,
                "opts": opts,
                "diag": _solver_diag(sol),
            }
        except Exception as e:  # noqa: BLE001
            test = {
                "ok": False,
                "ms": int((time.time() - t0) * 1000),
                "error": f"{type(e).__name__}: {e}"[:2500],
                "opts": opts,
                "diag": _solver_diag(sol),
            }
        finally:
            # Dong Chrome sau test de khong giu ~250MB RAM tren Render free.
            if sol is not None:
                try:
                    sol.close()
                except Exception:  # noqa: BLE001
                    pass
            with _BG_SOLVE_LOCK:
                _BG_SOLVE.pop("_sol", None)
        with _BG_SOLVE_LOCK:
            _BG_SOLVE["state"] = "done" if test.get("ok") else "failed"
            _BG_SOLVE["ended_at"] = time.time()
            _BG_SOLVE["test"] = test

    th = threading.Thread(target=_run, name="bg-solve", daemon=True)
    _BG_SOLVE["thread"] = th
    th.start()
    return _bg_solve_snapshot()


def _bg_solve_snapshot() -> dict:
    with _BG_SOLVE_LOCK:
        d = dict(_BG_SOLVE)
    d.pop("thread", None)
    d.pop("_sol", None)
    t0 = d.get("started_at")
    if t0:
        end = d.get("ended_at") or time.time()
        d["elapsed_s"] = round(end - t0, 1)
    return d


def _bg_live_diag(snap: dict) -> dict:
    """Trace dang chay cua bg solve (de poll thay click/interactive/err truoc khi OOM)."""
    if not snap or snap.get("state") != "running":
        return snap
    try:
        import copy

        with _BG_SOLVE_LOCK:
            sol = _BG_SOLVE.get("_sol")
        d = _solver_diag(sol)
        if d is not None:
            snap["live"] = copy.deepcopy(d)
    except Exception:  # noqa: BLE001
        pass
    return snap


_E2E: dict = {"state": "idle", "result": None}
_E2E_LOCK = threading.Lock()


def _e2e_snapshot() -> dict:
    with _E2E_LOCK:
        d = dict(_E2E)
    d.pop("thread", None)
    t0 = d.get("started_at")
    if t0:
        end = d.get("ended_at") or time.time()
        d["elapsed_s"] = round(end - t0, 1)
    return d


def _e2e_start(target: str = "", kind: str = "followers", mode: str = "relay") -> dict:
    """E2E probe: Endpoint thật (relay) -> token() -> human_check() -> POST /api/search.

    /api/search (getUserDetails) là endpoint đọc — tra thông tin user, KHÔNG đặt đơn.
    Nó đi đúng đường của một đơn thật: x-request-token + x-human-check do Chrome máy
    operator gửi qua relay, nên 200 ở đây = Turnstile được server chấp nhận từ Render.
    """
    target = (target or "").strip().lstrip("@") or "tiktok"
    with _E2E_LOCK:
        if _E2E.get("state") == "running":
            return _e2e_snapshot()
        _E2E.clear()
        _E2E.update({"state": "running", "started_at": time.time(), "step": "init", "target": target, "result": None})

    def _run() -> None:
        t0 = time.time()
        out: dict = {"target": target, "env_proxy": bool(tik_core.env_proxy())}
        sol = None
        try:
            sol = _make_solver(mode=(mode or "relay"))
            out["solver"] = {"backend": sol.backend, "enabled": bool(sol.enabled), "describe": sol.describe()}
            ep = tik_core.Endpoint(
                base="https://tikfollowers.com",
                default_referer="/free-tiktok-followers",
                hc_solver=sol,
                timeout=25,
            )
            # Bỏ token cache để token() đi qua relay /token (Chrome máy operator) chứ không lấy bản cũ trên đĩa Render.
            ep._tok = None
            ep._deadline = 0.0
            ep._tok_cool_until = 0.0
            with _E2E_LOCK:
                _E2E["step"] = "token"
            t1 = time.time()
            tok = ep.token()
            out["token"] = {
                "ok": bool(tok),
                "len": len(tok or ""),
                "ms": int((time.time() - t1) * 1000),
                "sitekey": ep.hc_sitekey,
                "via": "relay" if sol.backend == "relay" else sol.backend,
            }
            with _E2E_LOCK:
                _E2E["step"] = "search"
            t2 = time.time()
            try:
                resp = ep.post(
                    "/api/search",
                    {"input": target, "type": "getUserDetails", "tool": kind},
                    referer="/free-tiktok-followers",
                    retries=0,
                    timeout=25.0,
                )
                rs: dict = {"ok": True, "ms": int((time.time() - t2) * 1000)}
                if isinstance(resp, dict):
                    rs["keys"] = sorted(str(k) for k in resp.keys())[:16]
                    for k in ("username", "nickname", "followers_count", "follower_count", "followerCount", "a74nk"):
                        if k in resp:
                            v = resp.get(k)
                            rs[k] = str(v)[:24] if isinstance(v, str) else v
                out["search"] = rs
            except tik_core.ApiError as e:
                out["search"] = {
                    "ok": False,
                    "api_error": True,
                    "status": e.status,
                    "code": e.code,
                    "message": str(e.message)[:240],
                    "human_check": bool(e.human_check),
                    "token_bad": bool(e.token_bad),
                    "ms": int((time.time() - t2) * 1000),
                }
            out["ok"] = bool((out.get("search") or {}).get("ok"))
        except Exception as e:  # noqa: BLE001
            out["ok"] = False
            out["error"] = f"{type(e).__name__}: {e}"[:800]
        finally:
            if sol is not None:
                try:
                    sol.close()
                except Exception:  # noqa: BLE001
                    pass
            with _E2E_LOCK:
                _E2E.update(
                    {
                        "state": "done" if out.get("ok") else "failed",
                        "ended_at": time.time(),
                        "step": "done",
                        "result": out,
                        "diag": _solver_diag(sol),
                    }
                )

    th = threading.Thread(target=_run, name="e2e-probe", daemon=True)
    _E2E["thread"] = th
    th.start()
    return _e2e_snapshot()


def diag_info(probe: bool = False, solve_sk: str = "", solve_su: str = "", solve_to: float = 0.0, bg: bool = False,
              solve_mode: str = "", solve_spoof: str | None = None, solve_warp: bool | None = None,
              api_probe: bool = False, e2e: bool = False, e2e_target: str = "") -> dict:
    """Thông tin chẩn đoán solver Turnstile cho endpoint /diag (không chứa secret).

    solve_mode/solve_spoof/solve_warp: override backend/spoof/warp cho lần solve test
    (vd ?be=patchright&spoof=gl&nowarp=1) — không cần sửa env Render.
    """
    from . import tik_core as _core

    mode = (os.getenv("TIK_TURNSTILE") or "auto").strip().lower() or "auto"
    info: dict = {
        "os": os.name,
        "platform": sys.platform,
        "env": {
            "TIK_TURNSTILE": os.getenv("TIK_TURNSTILE"),
            "TIK_TURNSTILE_HEADLESS": os.getenv("TIK_TURNSTILE_HEADLESS"),
            "TIK_TURNSTILE_WORKERS": os.getenv("TIK_TURNSTILE_WORKERS"),
            "TIK_TURNSTILE_TIMEOUT": os.getenv("TIK_TURNSTILE_TIMEOUT"),
            "PLAYWRIGHT_BROWSERS_PATH": os.getenv("PLAYWRIGHT_BROWSERS_PATH"),
            "DISPLAY": bool((os.getenv("DISPLAY") or "").strip()),
            "RENDER": os.getenv("RENDER"),
            "RENDER_SERVICE_ID": os.getenv("RENDER_SERVICE_ID"),
            "HAS_CAPMONSTER_KEY": bool((os.getenv("CAPMONSTER_API_KEY") or "").strip()),
            "HAS_EZSOLVER_URL": bool((os.getenv("EZSOLVER_URL") or "").strip()),
            "HAS_RELAY_URL": bool((os.getenv("RELAY_URL") or "").strip()),
            "HAS_SWARM_URL": bool((os.getenv("TIK_SWARM_URL") or "").strip()),
        },
        "mode": mode,
        "headless": _solver_headless(),
        "display_after": os.getenv("DISPLAY"),
        "patchright_available": _core._patchright_available(),
        "camoufox_available": _core._camoufox_available(),
        "relay": {
            "pointer_url": _core._relay_pointer_url(),
            "url": _core._relay_url(),
            "alive": _core._relay_alive(),
        },
        "swarm": {
            "url": _core._swarm_url(),
            "alive": _core._swarm_alive() if _core._swarm_url() else False,
        },
    }
    try:
        s = _make_solver()
        info.update(
            backend=s.backend,
            enabled=bool(s.enabled),
            describe=s.describe(),
            requested_mode=getattr(s, "requested_mode", mode),
            attempts=list(_SOLVER_ATTEMPTS),
        )
    except Exception as e:  # noqa: BLE001
        info["solver_error"] = f"{type(e).__name__}: {e}"
        info["attempts"] = list(_SOLVER_ATTEMPTS)

    try:
        cache = os.path.join(os.path.expanduser("~"), ".cache", "ms-playwright")
        info["playwright_cache"] = {
            "path": cache,
            "exists": os.path.isdir(cache),
            "entries": sorted(os.listdir(cache))[:10] if os.path.isdir(cache) else [],
        }
    except Exception as e:  # noqa: BLE001
        info["playwright_cache"] = {"error": f"{type(e).__name__}: {e}"}

    try:
        import shutil as _sh

        sysinfo = {
            "euid": os.geteuid() if hasattr(os, "geteuid") else None,
            "home": os.path.expanduser("~"),
            "cwd": os.getcwd(),
            "xvfb": _sh.which("Xvfb") or "",
            "xvfb_run": _sh.which("xvfb-run") or "",
            "apt_get": _sh.which("apt-get") or "",
            "dpkg": _sh.which("dpkg") or "",
            "sudo": _sh.which("sudo") or "",
            "usr_bin_writable": os.access("/usr/bin", os.W_OK),
            "project_writable": os.access(os.getcwd(), os.W_OK),
            "os_release": "",
            "xvfb_status": xvfb_status(),
        }
        try:
            with open("/etc/os-release", encoding="utf-8") as _f:
                sysinfo["os_release"] = _f.read()[:300]
        except Exception:
            pass
        try:
            import hashlib as _hl

            _blk = b"x" * 65536
            _t0 = time.perf_counter()
            _h = _hl.sha256()
            for _ in range(40):
                _h.update(_blk)
                _h.digest()
            sysinfo["cpu_bench_ms"] = round((time.perf_counter() - _t0) * 1000.0, 1)
        except Exception:
            pass
        try:
            with open("/proc/meminfo", encoding="utf-8") as _f:
                sysinfo["meminfo"] = " | ".join(_f.read().splitlines()[:4])
        except Exception:
            pass
        try:
            # Egress IP + Cloudflare edge (xem Turnstile co thay minh la datacenter IP khong)
            import requests as _rq

            _ct = _rq.get("https://www.cloudflare.com/cdn-cgi/trace", timeout=4).text
            _tr = dict(ln.split("=", 1) for ln in _ct.splitlines() if "=" in ln)
            _ij = {}
            try:
                _ij = _rq.get("https://ipinfo.io/json", timeout=4).json()
            except Exception:
                pass
            sysinfo["net"] = {
                "ip": _tr.get("ip") or _ij.get("ip") or "",
                "loc": _tr.get("loc") or "",
                "colo": _tr.get("colo") or "",
                "warp": _tr.get("warp") or "",
                "org": str(_ij.get("org") or "")[:60],
                "city": str(_ij.get("city") or "")[:30],
                "country": str(_ij.get("country") or ""),
            }
        except Exception as e:  # noqa: BLE001
            sysinfo["net"] = {"error": f"{type(e).__name__}: {e}"[:120]}
        try:
            # WARP egress: chi ensure khi probe=1 (tranh spawn trong poll thuong)
            from . import warp as _warp

            sysinfo["warp"] = _warp.warp_info(ensure=bool(probe), check_url=(solve_su if probe else ""))
        except Exception as _we:  # noqa: BLE001
            sysinfo["warp"] = {"error": f"{type(_we).__name__}: {_we}"[:160]}
        for _cg in (
            "/sys/fs/cgroup/memory.max",
            "/sys/fs/cgroup/memory.current",
            "/sys/fs/cgroup/memory.peak",
            "/sys/fs/cgroup/memory.events",
            "/sys/fs/cgroup/cpu.max",
            "/sys/fs/cgroup/cpu.stat",
        ):
            try:
                with open(_cg, encoding="utf-8") as _f:
                    sysinfo[os.path.basename(_cg)] = _f.read().strip()[:200]
            except Exception:
                pass
        try:
            with open("/sys/fs/cgroup/memory.stat", encoding="utf-8") as _f:
                _st = dict(ln.split()[:2] for ln in _f.read().splitlines() if " " in ln)
            sysinfo["mem_stat_mb"] = {k: round(int(_st.get(k, "0")) / 1048576.0, 1) for k in ("anon", "file", "slab", "shmem")}
        except Exception:
            pass
        try:
            _plist = []
            for _pid in os.listdir("/proc"):
                if not _pid.isdigit():
                    continue
                try:
                    with open(f"/proc/{_pid}/status", encoding="utf-8") as _f:
                        _txt = _f.read()
                    _nm = ""
                    _rss = 0
                    for _ln in _txt.splitlines():
                        if _ln.startswith("Name:"):
                            _nm = _ln.split(":", 1)[1].strip()
                        elif _ln.startswith("VmRSS:"):
                            _rss = int(_ln.split()[1]) // 1024
                    if _rss > 0:
                        _typ = ""
                        try:
                            with open(f"/proc/{_pid}/cmdline", "rb") as _fc:
                                _cl = _fc.read().decode("utf-8", "replace")
                            for _tok in _cl.split("\x00"):
                                if _tok.startswith("--type="):
                                    _typ = _tok[7:][:10]
                                    break
                        except Exception:
                            pass
                        _plist.append((_rss, int(_pid), f"{_nm}{('[' + _typ + ']') if _typ else ''}"))
                except Exception:
                    pass
            _plist.sort(reverse=True)
            sysinfo["procs"] = [f"{nm}:{rss}MB:{pid}" for rss, pid, nm in _plist[:14]]
            for rss, pid, nm in _plist:
                if nm.startswith("chrome") and "zygote" not in nm:
                    try:
                        with open(f"/proc/{pid}/cmdline", "rb") as _fc:
                            sysinfo["chrome_cmd"] = _fc.read().decode("utf-8", "replace").replace("\x00", " ")[:1800]
                    except Exception:
                        pass
                    break
        except Exception:
            pass
        info["sys"] = sysinfo
    except Exception as e:  # noqa: BLE001
        info["sys"] = {"error": f"{type(e).__name__}: {e}"}

    if probe and info.get("patchright_available"):
        try:
            from patchright.sync_api import sync_playwright

            pw = sync_playwright().start()
            try:
                exe = pw.chromium.executable_path
                args = ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
                b = pw.chromium.launch(headless=True, args=args)
                page = b.new_page()
                page.set_content("<html><body>ok</body></html>")
                title = page.inner_text("body")
                b.close()
                info["browser_probe"] = {"ok": True, "exe": exe, "body": title[:20]}
            finally:
                pw.stop()
        except Exception as e:  # noqa: BLE001
            info["browser_probe"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:600]}

    info["solve_opts"] = {"mode": solve_mode, "spoof": solve_spoof, "use_warp": solve_warp}
    info["code_ver"] = "nd+warp12+relay+e2e+envpx+swarm+gwr"
    if api_probe:
        # GET /api/token thẳng từ IP Render: để biết Render có bị Cloudflare WAF chặn không
        try:
            import requests as _rq

            r = _rq.get(
                "https://tikfollowers.com/api/token",
                params={"scope": "tools"},
                headers={"accept": "application/json, text/plain, */*", "cache-control": "no-cache"},
                timeout=(5.0, 12.0),
            )
            info["api_probe"] = {
                "status": r.status_code,
                "server": str(r.headers.get("server") or ""),
                "content_type": str(r.headers.get("content-type") or ""),
                "x_human_check": str(r.headers.get("x-human-check") or ""),
                "cf_mitigated": str(r.headers.get("cf-mitigated") or ""),
                "body": (r.text or "")[:160],
            }
        except Exception as e:  # noqa: BLE001
            info["api_probe"] = {"error": f"{type(e).__name__}: {e}"[:300]}
    info["bg_solve"] = _bg_live_diag(_bg_solve_snapshot())
    if e2e:
        info["e2e"] = _e2e_start(target=e2e_target, mode=(solve_mode or "relay"))
        return info
    info["e2e"] = _e2e_snapshot()
    if solve_sk and bg:
        info["bg_solve"] = _bg_solve_start(solve_sk, solve_su, solve_to, solve_mode, solve_spoof, solve_warp)
        return info

    if solve_sk and info.get("enabled"):
        sol = None
        try:
            t0 = time.time()
            sol = _make_solver(mode=(solve_mode or None), spoof=solve_spoof, use_warp=solve_warp)
            tok = sol.solve(solve_sk, solve_su or "https://example.com/", timeout=(solve_to if solve_to > 0 else None))
            info["solve_test"] = {
                "ok": bool(tok),
                "ms": int((time.time() - t0) * 1000),
                "token_len": len(tok or ""),
                "token_prefix": (tok or "")[:10],
                "backend": sol.backend,
                "diag": _solver_diag(sol),
            }
        except Exception as e:  # noqa: BLE001
            info["solve_test"] = {
                "ok": False,
                "error": f"{type(e).__name__}: {e}"[:2500],
                "diag": _solver_diag(sol),
            }
    return info


def _build_client(provider: str, accounts: list[Account], rules: Rules, hc_solver=None):
    meta = tik_core.PROVIDERS[provider]
    if provider == "leofame":
        cli = tik_core.LeofameTik(proxies=[], pool=max(32, int(rules.workers)))
        endpoints = []
        for acc in accounts:
            ep = tik_core.Endpoint(
                base="https://leofame.com",
                token="",
                cookie=acc.cookie,
                proxy=acc.proxy or None,
                pool=32,
                timeout=25,
                default_referer="/free-tiktok-followers",
                hc_solver=hc_solver,
            )
            ep.s.headers.update(
                {
                    "user-agent": LEO_DESKTOP_UA,
                    "origin": ep.base,
                    "referer": ep.base + "/free-tiktok-views",
                }
            )
            ep.s.headers.pop("content-type", None)
            ep.s.headers.pop("x-requested-with", None)
            ep.provider = "leofame"
            ep.acct_name = acc.usage_key
            endpoints.append(ep)
        cli.endpoints = endpoints
        return cli

    if provider in ("tikyfree", "mefreesocial"):
        api_base = "https://api.takipkit.com" if provider == "tikyfree" else "https://api.mefreesocial.com"
        return tik_core.FreeApiTik(
            provider,
            api_base,
            provider,
            proxies=[],
            pool=max(16, int(rules.concurrency) * 4),
            timeout=25,
            hc_solver=hc_solver,
        )
    if provider == "fameviso":
        return tik_core.FameVisoTik(proxies=[], pool=max(16, int(rules.concurrency) * 4), timeout=25, hc_solver=hc_solver)
    if provider == "naizop":
        return tik_core.NaizopTik(proxies=[], pool=max(16, int(rules.concurrency) * 4), timeout=25, hc_solver=hc_solver)
    if provider == "sitefame":
        return tik_core.SiteFameTik(proxies=[], pool=max(16, int(rules.concurrency) * 4), timeout=25, hc_solver=hc_solver)
    if provider == "heyfreefollowers":
        return tik_core.HeyFreeTik(proxies=[], pool=max(16, int(rules.concurrency) * 4), timeout=25, hc_solver=hc_solver)

    cli = tik_core.Tik(
        base=meta["base"],
        token="",
        cookie="",
        proxies=[],
        pool=max(64, int(rules.workers) * 2),
        timeout=25,
        provider=provider,
        landings=meta["landings"],
        hc_solver=hc_solver,
    )
    endpoints = []
    for acc in accounts:
        ep = tik_core.Endpoint(
            base=meta["base"],
            token=acc.token,
            cookie=acc.cookie,
            proxy=acc.proxy or None,
            pool=max(64, int(rules.workers) * 2),
            timeout=25,
            default_referer=meta["landings"].get("follow", "/free-tiktok-followers"),
            hc_solver=hc_solver,
        )
        ep.provider = provider
        ep.acct_name = acc.usage_key
        endpoints.append(ep)
    cli.endpoints = endpoints
    return cli


TASK_FIELDS = (
    "key", "target_id", "provider", "provider_name", "kind", "raw", "username", "aweme_id",
    "base_fl", "cur_fl", "api_total", "real_total", "last_api", "last_real", "ok", "note",
    "phase", "dead", "ready_at", "verify_at",
    "api_ms_last", "api_ms_total", "captcha_ms_last", "delay_s_last", "delay_s_total", "last_error",
)


class BoostEngine:
    def __init__(self, store: Store):
        self.store = store
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._opts = None
        self.started_at = 0.0
        self.finished_at = 0.0
        self.last_error = ""
        self.session_notes: list[str] = []
        self._solver = None

    # ---------- vòng đời ----------
    def running(self) -> bool:
        th = self._thread
        return bool(th and th.is_alive())

    def start(self) -> tuple[bool, str]:
        with self._lock:
            if self.running():
                return False, "Engine đang chạy rồi — /stop trước khi chạy lại"
            rules = self.store.rules.snapshot()
            targets = self.store.targets.list()
            if not targets:
                return False, "Chưa có mục tiêu nào — thêm bằng /add @username hoặc link TikTok"
            providers = [p for p in rules.providers if p in tik_core.PROVIDERS]
            if not providers:
                return False, "Chưa bật web nào — xem /providers"

            _reset_core()
            tik_core.STATE_FILE = str(self.store.state_path)
            tik_core.USAGE_FILE = str(self.store.usage_path)
            tik_core.TOKEN_CACHE_FILE = str(self.store.dir / "tik_token_cache.json")
            tik_core.usage_load(tik_core.USAGE_FILE)
            if self._solver is not None:
                try:
                    self._solver.close()
                except Exception:
                    pass
            self._solver = _make_solver()
            lines: list[str] = [f"• Turnstile: {self._solver.describe()}"]

            clients = {}
            for prov in providers:
                accs = self.store.accounts.for_provider(prov)
                if not accs:
                    accs = [Account(provider=prov, name=f"{prov}-anon")]
                clients[prov] = _build_client(prov, accs, rules, self._solver)
                lines.append(f"• {tik_core.PROVIDERS[prov]['name']}: {len(accs)} tài khoản")
            tik_core.CLIENTS.update(clients)

            self._opts = argparse.Namespace(
                mode=rules.mode,
                web="all",
                user="",
                file=str(self.store.targets.path),
                amount=int(rules.amount),
                workers=max(1, int(rules.workers)),
                concurrency=max(1, int(rules.concurrency)),
                pace=float(rules.pace),
                proxy_file="",
                no_proxy=True,
                sync=bool(rules.sync),
                cooldown=float(rules.cooldown_sec),
                token="",
                cookie="",
                plain=True,
                split=False,
                fresh=False,
                base=tik_core.BASE,
                providers=providers,
                video_mode=rules.video_mode,
            )
            self.started_at = time.time()
            self.finished_at = 0.0
            self.last_error = ""
            self.session_notes = lines
            th = threading.Thread(target=self._run, name="boost-engine", daemon=True)
            self._thread = th
            th.start()
            return True, (
                f"▶️ Engine đã chạy — {len(targets)} mục tiêu × {len(providers)} web\n" + "\n".join(lines)
            )

    def _run(self) -> None:
        try:
            tik_core.run(dict(tik_core.CLIENTS), self._opts)
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"
            try:
                tik_core.say(f"Engine lỗi: {self.last_error}", "err")
            except Exception:
                pass
        finally:
            self.finished_at = time.time()
            try:
                tik_core.usage_save(force=True)
            except Exception:
                pass
            if self._solver is not None:
                try:
                    self._solver.close()
                except Exception:
                    pass
                self._solver = None

    def stop(self, wait: float = 6.0) -> tuple[bool, str]:
        th = self._thread
        if not th or not th.is_alive():
            return False, "Engine đang không chạy"
        tik_core.STOP.set()
        th.join(timeout=wait)
        if th.is_alive():
            return True, "⏳ Đã gửi lệnh dừng — engine sẽ dừng sau khi các luồng hiện tại xong"
        return True, "⏹ Engine đã dừng"

    # ---------- ảnh chụp trạng thái ----------
    def tasks_snapshot(self) -> list[dict]:
        out: list[dict] = []
        for t in list(tik_core.TASKS.values()):
            try:
                row = {f: t.get(f) for f in TASK_FIELDS}
                row["real_total"] = int(t.get("real_total") or 0)
                row["api_total"] = int(t.get("api_total") or 0)
                row["ok"] = int(t.get("ok") or 0)
                row["last_real"] = int(t.get("last_real") or 0)
                row["last_api"] = int(t.get("last_api") or 0)
                row["dead"] = bool(t.get("dead"))
                for fk in ("api_ms_last", "api_ms_total", "captcha_ms_last", "delay_s_last", "delay_s_total"):
                    row[fk] = round(float(t.get(fk) or 0.0), 1)
                row["last_error"] = str(t.get("last_error") or "")
                out.append(row)
            except Exception:
                continue
        return out

    def status(self) -> dict:
        rules = self.store.rules.snapshot()
        now = time.time()
        tasks = self.tasks_snapshot()
        usage = tik_core.usage_snapshot()
        with tik_core.PAUSE_LOCK:
            pauses = {k: dict(v) for k, v in tik_core.PROVIDER_PAUSES.items()}
        accounts = []
        for a in self.store.accounts.list():
            accounts.append({
                "provider": a.provider,
                "name": a.name,
                "usage_key": a.usage_key,
                "proxy": bool(a.proxy),
                "has_token": bool(a.token),
                "has_cookie": bool(a.cookie),
                "used": int(usage["accounts"].get(a.usage_key, 0)),
            })
        providers = []
        for prov in tik_core.PROVIDERS:
            meta = tik_core.PROVIDERS[prov]
            p_pause = pauses.get(prov) or {}
            k_pauses = {
                k.split(":", 1)[1]: v
                for k, v in pauses.items()
                if k.startswith(prov + ":") and float(v.get("until") or 0) > now
            }
            providers.append({
                "id": prov,
                "name": meta["name"],
                "kinds": list(meta["kinds"]),
                "enabled": prov in rules.providers,
                "accounts": len(self.store.accounts.for_provider(prov)),
                "used": int(usage["providers"].get(prov, 0)),
                "paused_until": float(p_pause.get("until") or 0) if float(p_pause.get("until") or 0) > now else 0.0,
                "paused_reason": p_pause.get("reason") or "",
                "kind_pauses": k_pauses,
            })
        requests_made = sum(int(getattr(c, "requests_made", 0)) for c in tik_core.CLIENTS.values())
        return {
            "running": self.running(),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "last_error": self.last_error,
            "notes": list(self.session_notes),
            "targets_count": len(self.store.targets.list()),
            "requests_made": requests_made,
            "tasks": tasks,
            "totals": totals_from_rows(tasks),
            "usage": usage,
            "pauses": {k: v for k, v in pauses.items() if float(v.get("until") or 0) > now},
            "providers": providers,
            "accounts": accounts,
            "rules": rules.to_dict(),
            "logs": [list(x) for x in list(tik_core.LOGS)[-80:]],
            "now": now,
        }


def totals_from_rows(tasks: list[dict]) -> dict:
    try:
        agg = tik_core._aggregate_stats(tasks)
        return {
            "targets": agg[0],
            "active": agg[1],
            "dead": agg[2],
            "follow_real": agg[3],
            "follow_api": agg[4],
            "like_real": agg[5],
            "like_api": agg[6],
            "view_real": agg[7],
            "view_api": agg[8],
        }
    except Exception:
        return {
            "targets": 0, "active": 0, "dead": 0,
            "follow_real": 0, "follow_api": 0,
            "like_real": 0, "like_api": 0,
            "view_real": 0, "view_api": 0,
        }


def state_as_tasks(store: Store) -> list[dict]:
    """Đọc tiến độ đã lưu để báo cáo khi engine không chạy."""
    rows: list[dict] = []
    for key, t in store.load_state().items():
        if not isinstance(t, dict):
            continue
        row = dict(t)
        row.setdefault("key", key)
        row.setdefault("target_id", t.get("target_id") or "")
        row.setdefault("dead", False)
        rows.append(row)
    return rows


def format_report(tasks: list[dict], usage: dict, running: bool) -> str:
    tot = totals_from_rows(tasks)
    total_delay = sum(float(t.get("delay_s_total") or 0.0) for t in tasks)
    send_samples = [float(t.get("api_ms_last") or 0.0) for t in tasks if t.get("api_ms_last")]
    avg_send = (sum(send_samples) / len(send_samples)) if send_samples else 0.0
    err_tasks = [t for t in tasks if t.get("last_error")]
    lines = [
        "📈 BÁO CÁO TIẾN ĐỘ" + (" (đang chạy)" if running else " (đã lưu)"),
        f"• Mục tiêu: {tot['targets']} (sống {tot['active']}, bỏ {tot['dead']})",
        f"• Follow thực tăng: +{tot['follow_real']:,} (API báo +{tot['follow_api']:,})",
        f"• Like thực tăng: +{tot['like_real']:,} (API báo +{tot['like_api']:,})",
        f"• View thực tăng: +{tot['view_real']:,} (API báo +{tot['view_api']:,})",
        f"• Hôm nay ({usage.get('day', '-')}): tổng {usage.get('global', 0)} request gửi",
        f"• Gửi TB: {avg_send:.0f}ms | Delay tổng: {human_delay(total_delay)} | Lỗi: {len(err_tasks)}",
    ]
    if tasks:
        lines.append("")
        lines.append("Chi tiết từng mục tiêu:")
        for t in sorted(tasks, key=lambda x: (str(x.get("provider") or ""), str(x.get("target_id") or ""))):
            kind = str(t.get("kind") or "?")
            tag = {"follow": "FL", "like": "LIKE", "view": "VIEW"}.get(kind, kind.upper())
            name = f"@{t.get('username')}" if t.get("username") else (t.get("aweme_id") or str(t.get("raw") or "")[:28])
            if kind in ("like", "view") and t.get("aweme_id"):
                name += f" ·{str(t['aweme_id'])[-4:]}"
            prov = t.get("provider_name") or t.get("provider") or "?"
            real = int(t.get("real_total") or 0)
            api = int(t.get("api_total") or 0)
            ok = int(t.get("ok") or 0)
            note = str(t.get("note") or "")
            api_ms = float(t.get("api_ms_last") or 0.0)
            delay_s = float(t.get("delay_s_total") or 0.0)
            err = str(t.get("last_error") or "")
            line = f"- [{tag}] {name} @ {prov}: +{real} thực / +{api} API ({ok} lần)"
            if api_ms or delay_s:
                line += f" · gửi {api_ms:.0f}ms · delay {human_delay(delay_s)}"
            if note:
                line += f" — {note}"
            if err:
                line += f" · lỗi: {err[:80]}"
            lines.append(line)
    return "\n".join(lines)


def human_delay(sec: float) -> str:
    sec = float(max(0.0, sec))
    if sec >= 3600:
        return f"{int(sec // 3600)}h{int(sec % 3600 // 60):02d}m"
    if sec >= 60:
        return f"{int(sec // 60)}m{int(sec % 60):02d}s"
    return f"{sec:.1f}s" if sec < 10 else f"{int(sec)}s"
