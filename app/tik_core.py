#!/usr/bin/env python3
"""TikTok Boost — Follow / Like / View đa luồng, đa provider."""
from __future__ import annotations

import argparse
import asyncio
import atexit
from collections import deque
import csv
import datetime as dt
import json
import os
import queue
import random
import re
import shutil
import socket
import sys
import threading
import time
from concurrent.futures import Future
from urllib.parse import quote, urlparse

try:
    import requests
    from requests.adapters import HTTPAdapter
except ImportError:
    os.system(f"{sys.executable} -m pip install -q requests")
    import requests
    from requests.adapters import HTTPAdapter

try:
    from rich import box
    from rich.console import Console, Group
    from rich.live import Live
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    HAS_RICH = True
except ImportError:
    os.system(f"{sys.executable} -m pip install -q rich")
    try:
        from rich import box
        from rich.console import Console, Group
        from rich.live import Live
        from rich.panel import Panel
        from rich.table import Table
        from rich.text import Text

        HAS_RICH = True
    except ImportError:
        HAS_RICH = False

BASE = "https://tikfollowers.com"
LANDINGS = {
    "follow": "/free-tiktok-followers",
    "like": "/free-tiktok-like",
    "view": "/free-tiktok-video-views",
}
PROVIDERS = {
    "tikfollowers": {
        "name": "TikFollowers",
        "short": "TF",
        "base": "https://tikfollowers.com",
        "landings": {
            "follow": "/free-tiktok-followers",
            "like": "/free-tiktok-like",
            "view": "/free-tiktok-video-views",
        },
        "style": "bright_cyan",
        "kinds": ("follow", "like"),
    },
    "tikfames": {
        "name": "TikFames",
        "short": "FM",
        "base": "https://tikfames.com",
        "landings": {
            "follow": "/free-tiktok-fans",
            "like": "/free-tiktok-likes",
            "view": "/free-tiktok-video-views",
        },
        "style": "bright_magenta",
        "kinds": ("follow", "like"),
    },
    "leofame": {
        "name": "Leofame",
        "short": "LF",
        "base": "https://leofame.com",
        "landings": {
            "follow": "/free-tiktok-followers",
            "view": "/free-tiktok-views",
        },
        "style": "bright_yellow",
        "kinds": ("follow", "view"),
    },
    "tikyfree": {
        "name": "TikyFree",
        "short": "TY",
        "base": "https://tikyfree.com",
        "landings": {
            "follow": "/free-tiktok-followers",
            "like": "/free-tiktok-likes",
            "view": "/free-tiktok-views",
        },
        "style": "bright_blue",
        "kinds": ("follow", "like", "view"),
    },
    "mefreesocial": {
        "name": "MeFreeSocial",
        "short": "MF",
        "base": "https://mefreesocial.com",
        "landings": {
            "follow": "/tiktok/free-followers",
            "like": "/tiktok/free-likes",
            "view": "/tiktok/free-views",
        },
        "style": "bright_green",
        "kinds": ("follow", "like", "view"),
    },
    "fameviso": {
        "name": "FameViso",
        "short": "FV",
        "base": "https://fameviso.com",
        "landings": {
            "follow": "/free-tiktok-followers/",
            "like": "/free-tiktok-likes/",
            "view": "/free-tiktok-views/",
        },
        "style": "bright_magenta",
        "kinds": ("follow", "like", "view"),
    },
    "naizop": {
        "name": "Naizop",
        "short": "NZ",
        "base": "https://naizop.com",
        "landings": {
            "follow": "/free-tiktok-followers",
            "like": "/free-tiktok-likes",
            "view": "/free-tiktok-views",
        },
        "style": "bright_cyan",
        "kinds": ("follow", "like", "view"),
    },
    "sitefame": {
        "name": "SiteFame",
        "short": "SF",
        "base": "https://sitefame.com",
        "landings": {
            "follow": "/free-tiktok-followers/",
            "like": "/free-tiktok-likes/",
            "view": "/free-tiktok-views/",
        },
        "style": "bright_yellow",
        "kinds": ("follow", "like", "view"),
    },
    "heyfreefollowers": {
        "name": "HeyFreeFollowers",
        "short": "HF",
        "base": "https://heyfreefollowers.com",
        "landings": {
            "follow": "/free-tiktok-followers/",
            "like": "/free-tiktok-likes/",
            "view": "/free-tiktok-views/",
        },
        "style": "green",
        "kinds": ("follow", "like", "view"),
        "in_all": False,
    },
}
STATE_FILE = "tik_state.json"
LIST_FILE = "tt.txt"
PROXY_FILE = "proxies.txt"
TOKEN_CACHE_FILE = "tik_token_cache.json"
DEFAULT_COOKIE = os.getenv("TIK_COOKIE", "")
DEFAULT_TOKEN = os.getenv("TIK_TOKEN", "")

# ---- livecounts.nl: số thật realtime, không tốn token Turnstile ----
LIVECOUNTS_BASE = "https://livecounts.nl"
_LC_CACHE: dict[str, tuple[float, dict | None]] = {}
_LC_CACHE_LOCK = threading.Lock()
_LC_INFLIGHT: dict[str, threading.Lock] = {}
_LC_STATE_LOCK = threading.Lock()
_LC_FAIL_STREAK = 0
_LC_SKIP_UNTIL = 0.0
_LC_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:162.0) Gecko/20100101 Firefox/162.0"
_LC_SESSION = requests.Session()
_LC_SESSION.trust_env = False
_LC_SESSION.headers.update(
    {
        "User-Agent": _LC_UA,
        "Accept": "application/json",
        "Referer": "https://livecounts.nl/tiktok-realtime/",
    }
)
_LC_SESSION.mount("https://", HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0))


def _lc_get(path: str, timeout: tuple[float, float] | float = (3.0, 4.5)) -> dict | None:
    global _LC_FAIL_STREAK, _LC_SKIP_UNTIL
    now = time.time()
    with _LC_STATE_LOCK:
        if _LC_SKIP_UNTIL > now:
            return None
    try:
        r = _LC_SESSION.get(LIVECOUNTS_BASE + path, timeout=timeout)
        if r.status_code != 200:
            with _LC_STATE_LOCK:
                if r.status_code == 429 or r.status_code >= 500:
                    _LC_FAIL_STREAK += 1
                    if _LC_FAIL_STREAK >= 3:
                        _LC_SKIP_UNTIL = time.time() + 60.0
                        _LC_FAIL_STREAK = 0
            return None
        d = r.json()
        with _LC_STATE_LOCK:
            _LC_FAIL_STREAK = 0
        return d if isinstance(d, dict) else None
    except Exception:
        with _LC_STATE_LOCK:
            _LC_FAIL_STREAK += 1
            if _LC_FAIL_STREAK >= 3:
                _LC_SKIP_UNTIL = time.time() + 60.0
                _LC_FAIL_STREAK = 0
        return None


def _lc_user_stats(username: str) -> dict | None:
    """Trả {followers, likes, following, videos, name, checked_at} từ livecounts."""
    u = clean_name(username).lower()
    if not u or u.startswith("http"):
        return None
    key = "u:" + u
    now = time.time()
    with _LC_CACHE_LOCK:
        hit = _LC_CACHE.get(key)
        if hit and now - hit[0] < (8.0 if hit[1] is not None else 35.0):
            return hit[1]
    with _flight_lock(_LC_INFLIGHT, key):
        now = time.time()
        with _LC_CACHE_LOCK:
            hit = _LC_CACHE.get(key)
            if hit and now - hit[0] < (8.0 if hit[1] is not None else 35.0):
                return hit[1]
        q = quote(u, safe="")
        live = _lc_get("/api/tiktok/live/%s?_=%d" % (q, int(now // 5))) or {}
        base = {}
        if live.get("followers") is None:
            base = _lc_get("/api/tiktok/user/%s" % q) or {}
        if not live and not base:
            out = None
        elif live.get("followers") is None and base.get("followers") is None:
            out = None
        else:
            out = {
                "followers": live.get("followers") if live.get("followers") is not None else base.get("followers"),
                "likes": base.get("likes"),
                "following": base.get("following"),
                "videos": base.get("videos"),
                "name": live.get("name") or base.get("name") or u,
                "checked_at": live.get("checkedAt") or base.get("checkedAt") or "",
            }
        with _LC_CACHE_LOCK:
            _LC_CACHE[key] = (time.time(), out)
        return out


def _lc_video_stats(username: str, aweme_id: str) -> dict | None:
    """Trả {likes, views, shares, comments, aweme_id} của video từ livecounts."""
    u = clean_name(username).lower()
    vid = str(aweme_id or "").strip()
    if not u or u.startswith("http") or not vid:
        return None
    key = "v:%s:%s" % (u, vid)
    now = time.time()
    with _LC_CACHE_LOCK:
        hit = _LC_CACHE.get(key)
        if hit and now - hit[0] < (8.0 if hit[1] is not None else 35.0):
            return hit[1]
    with _flight_lock(_LC_INFLIGHT, f"vlist:{u}"):
        now = time.time()
        with _LC_CACHE_LOCK:
            hit = _LC_CACHE.get(key)
            if hit and now - hit[0] < (8.0 if hit[1] is not None else 35.0):
                return hit[1]
        d = _lc_get("/api/tiktok/videos/%s" % quote(u, safe=""))
        out = None
        now_done = time.time()
        if isinstance(d, dict):
            with _LC_CACHE_LOCK:
                for v in (d.get("videos") or []):
                    v_id = str(v.get("id") or "")
                    if not v_id:
                        continue
                    v_obj = {
                        "aweme_id": v_id,
                        "likes": v.get("likes"),
                        "views": v.get("views"),
                        "shares": v.get("shares"),
                        "comments": v.get("comments"),
                        "username": u,
                        "checked_at": d.get("fetched_at") or "",
                    }
                    _LC_CACHE[f"v:{u}:{v_id}"] = (now_done, v_obj)
                    if v_id == vid:
                        out = v_obj
        with _LC_CACHE_LOCK:
            if out is None:
                _LC_CACHE[key] = (now_done, None)
        return out


HEADERS = {
    "user-agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Mobile Safari/537.36",
    "accept": "application/json, text/plain, */*",
    "accept-language": "vi-VN,vi;q=0.9,en;q=0.8",
    "content-type": "application/json",
    "origin": BASE,
    "sec-ch-ua": '"Not:A-Brand";v="8", "Chromium";v="156", "Quetta";v="156"',
    "sec-ch-ua-mobile": "?1",
    "sec-ch-ua-platform": '"Android"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "x-requested-with": "XMLHttpRequest",
}

if os.name == "nt":
    os.system("")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PRINT_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
PAUSE_LOCK = threading.Lock()
LOG_LOCK = threading.Lock()
PACE_LOCK = threading.Lock()
FL_CACHE_LOCK = threading.Lock()
LIKE_CACHE_LOCK = threading.Lock()
STAT_PACE_LOCK = threading.Lock()
STATS_LOCK = threading.Lock()
TOKEN_CACHE_LOCK = threading.Lock()
LAST_SEND_AT = 0.0
LAST_STAT_AT = 0.0
LAST_SAVE_AT = 0.0
STOP = threading.Event()
PROVIDER_PAUSES: dict[str, dict] = {
    k: {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0}
    for k in PROVIDERS
}
TASKS: dict[str, dict] = {}
TARGET_STATS: dict[str, dict] = {}
CLIENTS: dict[str, "Tik"] = {}
FL_CACHE: dict[str, tuple[float, int | None, bool]] = {}
LIKE_CACHE: dict[str, tuple[float, int | None]] = {}
VIDEO_META_CACHE: dict[str, tuple[str, str]] = {}
INFLIGHT_MAP_LOCK = threading.Lock()
FL_INFLIGHT: dict[str, threading.Lock] = {}
VIDEO_INFLIGHT: dict[str, threading.Lock] = {}
STAT_SKIP_UNTIL: dict[str, float] = {}
LOGS: deque[tuple[str, str, str]] = deque(maxlen=5)
LIVE_MODE = False
START_TIME = time.time()
CONSOLE = Console(force_terminal=True, legacy_windows=False) if HAS_RICH else None
WORKER_SEM: threading.Semaphore | None = None
INFLIGHT_SEM: threading.Semaphore | None = None
STAT_SEM = threading.Semaphore(10)

# ---------- đếm request trong ngày cho bot (chỉ để hiển thị, không giới hạn) ----------
USAGE_LOCK = threading.Lock()
USAGE = {"day": "", "accounts": {}, "providers": {}, "global": 0}
USAGE_FILE = ""
USAGE_SAVE_AT = 0.0


def _today_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d")


def usage_roll() -> None:
    day = _today_str()
    with USAGE_LOCK:
        if USAGE.get("day") != day:
            USAGE["day"] = day
            USAGE["accounts"] = {}
            USAGE["providers"] = {}
            USAGE["global"] = 0


def usage_load(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("day") != _today_str():
            return
        with USAGE_LOCK:
            USAGE["day"] = data["day"]
            USAGE["accounts"] = {str(k): int(v) for k, v in (data.get("accounts") or {}).items()}
            USAGE["providers"] = {str(k): int(v) for k, v in (data.get("providers") or {}).items()}
            USAGE["global"] = int(data.get("global") or 0)
    except Exception:
        pass


def usage_save(force: bool = False) -> None:
    global USAGE_SAVE_AT
    if not USAGE_FILE:
        return
    now = time.time()
    if not force and now - USAGE_SAVE_AT < 5.0:
        return
    usage_roll()
    with USAGE_LOCK:
        snap = {
            "day": USAGE["day"],
            "accounts": dict(USAGE["accounts"]),
            "providers": dict(USAGE["providers"]),
            "global": int(USAGE["global"]),
        }
        USAGE_SAVE_AT = now
    try:
        tmp = f"{USAGE_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=2)
        os.replace(tmp, USAGE_FILE)
    except Exception:
        pass


def usage_snapshot() -> dict:
    usage_roll()
    with USAGE_LOCK:
        return {
            "day": USAGE["day"],
            "accounts": dict(USAGE["accounts"]),
            "providers": dict(USAGE["providers"]),
            "global": int(USAGE["global"]),
        }


def usage_reset_today(scope: str = "all") -> None:
    usage_roll()
    with USAGE_LOCK:
        if scope in ("all", "global"):
            USAGE["global"] = 0
        if scope in ("all", "providers"):
            USAGE["providers"] = {}
        if scope in ("all", "accounts"):
            USAGE["accounts"] = {}
    usage_save(force=True)


def _usage_inc_account(name: str) -> None:
    if not name:
        return
    usage_roll()
    with USAGE_LOCK:
        USAGE["accounts"][name] = int(USAGE["accounts"].get(name, 0)) + 1
    usage_save()


def _usage_inc_provider(provider: str) -> None:
    if not provider:
        return
    usage_roll()
    with USAGE_LOCK:
        USAGE["providers"][provider] = int(USAGE["providers"].get(provider, 0)) + 1
    usage_save()


def _usage_inc_global() -> None:
    usage_roll()
    with USAGE_LOCK:
        USAGE["global"] = int(USAGE["global"]) + 1
    usage_save()



class _Stopped(RuntimeError):
    """Ném ra khi STOP được bật để hủy nhanh các việc đang chờ."""


def _sem_acquire_stop(sem, timeout: float = 0.2) -> bool:
    if sem is None:
        return True
    while not STOP.is_set():
        if sem.acquire(timeout=timeout):
            return True
    return False


async def _async_acquire_stop(sem, timeout: float = 0.2) -> bool:
    if sem is None:
        return True
    while not STOP.is_set():
        try:
            await asyncio.wait_for(sem.acquire(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            continue
    return False


def _flight_lock(pool: dict[str, threading.Lock], key: str) -> threading.Lock:
    with INFLIGHT_MAP_LOCK:
        lk = pool.get(key)
        if lk is None:
            lk = threading.Lock()
            pool[key] = lk
        return lk


def _ordered_stat_clients(self_cli: "Tik") -> list["Tik"]:
    now = time.time()
    cands: list["Tik"] = []
    seen: set[int] = set()
    for c in ([self_cli] if self_cli.provider in ("tikfollowers", "tikfames") else []) + [
        c for k, c in CLIENTS.items() if k in ("tikfollowers", "tikfames")
    ]:
        if id(c) not in seen:
            seen.add(id(c))
            cands.append(c)
    return [
        c
        for c in cands
        if STAT_SKIP_UNTIL.get(c.provider, 0.0) <= now
        and c.token_gate_until() <= now
        and not any(getattr(ep, "hc_sitekey", "") for ep in c.endpoints)
    ]


def say(msg: str, level: str = "info") -> None:
    ts = f"{dt.datetime.now():%H:%M:%S}"
    with LOG_LOCK:
        LOGS.append((ts, level, msg))
    if not LIVE_MODE:
        with PRINT_LOCK:
            print(f"[{ts}] {msg}", flush=True)


def clock(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%H:%M:%S")


def human(sec: float) -> str:
    sec = int(max(0, sec))
    if sec >= 3600:
        return f"{sec // 3600}h{sec % 3600 // 60:02d}m"
    return f"{sec // 60}m{sec % 60:02d}s" if sec >= 60 else f"{sec}s"


def human_narrow(sec: float) -> str:
    sec = int(max(0, sec))
    if sec >= 3600:
        return f"{sec // 3600}h{sec % 3600 // 60:02d}m"
    return f"{sec // 60}m" if sec >= 60 else f"{sec}s"


def uptime_str(since: float) -> str:
    sec = int(max(0, time.time() - since))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def split_entry_prefix(raw: str) -> tuple[str | None, str]:
    s = (raw or "").strip()
    m = re.match(r"^(follow|like|likes|view|views|both|all)\s*[:|]\s*(.+)$", s, re.I)
    if not m:
        return None, s
    tag = m.group(1).lower()
    if tag == "likes":
        tag = "like"
    elif tag == "views":
        tag = "view"
    elif tag == "all":
        tag = "both"
    return tag, m.group(2).strip()


def clean_name(v: str) -> str:
    _, v = split_entry_prefix(v)
    v = re.sub(r"^https?://(www\.|m\.)?tiktok\.com/@?", "", v, flags=re.I)
    return v.split("?")[0].split("/")[0].lstrip("@").strip()


def video_id(v: str) -> str:
    _, v = split_entry_prefix(v)
    m = re.search(r"/(?:video|photo)/(\d+)", v) or re.search(r"[?&](?:aweme_id|video_id)=(\d+)", v)
    if m:
        return m.group(1)
    return v if v.isdigit() and len(v) >= 10 else ""


def is_video_entry(raw: str) -> bool:
    _, s = split_entry_prefix(raw)
    low = s.lower()
    return bool(video_id(s) or re.search(r"/(?:video|photo)/", low) or "vt.tiktok.com" in low or "vm.tiktok.com" in low)


def detect_kinds(raw: str, mode: str, video_mode: str = "like") -> tuple[list[str], str]:
    prefix, cleaned = split_entry_prefix(raw)
    is_vid = is_video_entry(cleaned)
    if prefix == "both":
        return (["like", "view"] if is_vid else ["follow"]), cleaned
    if prefix in ("follow", "like", "view"):
        return [prefix], cleaned

    m = (mode or "auto").strip().lower()
    if m == "follow":
        return ["follow"], cleaned
    if m == "like":
        return ["like"], cleaned
    if m == "view":
        return ["view"], cleaned
    if m == "like+view":
        return (["like", "view"] if is_vid else ["follow"]), cleaned
    if is_vid:
        vm = (video_mode or "like").strip().lower()
        if vm == "like+view":
            return ["like", "view"], cleaned
        if vm == "view":
            return ["view"], cleaned
        return ["like"], cleaned
    return ["follow"], cleaned


def detect_kind(raw: str, mode: str, video_mode: str = "like") -> str:
    return detect_kinds(raw, mode, video_mode)[0][0]


def target_key(raw: str, kind: str) -> str:
    _, cleaned = split_entry_prefix(raw)
    if kind == "follow":
        return f"follow:{clean_name(cleaned).lower()}"
    vid = video_id(cleaned)
    return f"{kind}:{vid or cleaned.strip().lower()}"


def as_epoch(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            v = float(s)
        except ValueError:
            try:
                return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
    if isinstance(v, (int, float)):
        v = float(v)
        return v / 1000 if v > 1e12 else v if v > 1e9 else time.time() + v
    return None


def next_midnight() -> float:
    d = dt.datetime.now().date() + dt.timedelta(days=1)
    return dt.datetime.combine(d, dt.time(0, 10)).timestamp()


def sleep_until(epoch: float) -> None:
    while not STOP.is_set() and epoch > time.time():
        STOP.wait(min(epoch - time.time(), 15.0))


def jitter(opts, fixed: float, lo: float, hi: float) -> float:
    return fixed if opts.sync else random.uniform(lo, hi)


def _pause_key(provider: str, kind: str = "") -> str:
    return f"{provider}:{kind}" if kind else provider


def _pause_from_map(pause_map: dict[str, dict], provider: str, kind: str = "") -> dict:
    """Lấy trạng thái tạm nghỉ theo (provider, kind), giữ tương thích nếu có pause toàn web."""
    base = dict(pause_map.get(provider) or {})
    if not kind:
        return base or {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0}
    sub = dict(pause_map.get(_pause_key(provider, kind)) or {})
    if base.get("until", 0.0) > sub.get("until", 0.0):
        return {
            "until": base.get("until", 0.0),
            "reason": base.get("reason", ""),
            "consec_503": sub.get("consec_503", 0),
            "breaker": sub.get("breaker", 0),
        }
    return sub or {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0}


def _provider_pause(provider: str, kind: str = "") -> dict:
    with PAUSE_LOCK:
        key = _pause_key(provider, kind)
        if key not in PROVIDER_PAUSES:
            PROVIDER_PAUSES[key] = {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0}
        return _pause_from_map(PROVIDER_PAUSES, provider, kind)


def defer(t: dict, wake: float, everyone: bool, reason: str = "") -> None:
    cur_ready = float(t.get("ready_at") or 0.0)
    now = time.time()
    new_ready = max(cur_ready, float(wake))
    add_delay = max(0.0, new_ready - max(cur_ready, now))
    if add_delay > 0:
        t["delay_s_last"] = round(add_delay, 1)
        t["delay_s_total"] = round(float(t.get("delay_s_total") or 0.0) + add_delay, 1)
    t["ready_at"] = new_ready
    t["phase"] = "wait"
    if reason:
        t["wait_reason"] = reason
    if everyone:
        prov = t.get("provider") or "tikfollowers"
        kind = t.get("kind") or ""
        key = _pause_key(prov, kind)
        with PAUSE_LOCK:
            p_st = PROVIDER_PAUSES.setdefault(key, {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0})
            if wake > p_st["until"]:
                p_st["until"] = wake
                k_tag = f" ({kind.upper()})" if kind else ""
                p_st["reason"] = reason or f"Chờ cooldown chung ({PROVIDERS.get(prov, {}).get('name', prov)}{k_tag})"


def _extract_int(obj: dict, keys: tuple[str, ...]) -> int | None:
    for k in keys:
        cur = obj
        ok = True
        for part in k.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok and isinstance(cur, (int, float)) and not isinstance(cur, bool):
            val = int(cur)
            if val >= 0:
                return val
    return None


class ApiError(Exception):
    def __init__(self, status: int, body: dict | None, text: str = ""):
        self.status, self.body = status, body or {}
        self.code = str(self.body.get("code") or "")
        self.message = str(self.body.get("message") or text[:200] or f"HTTP {status}")
        super().__init__(f"HTTP {status} {self.code} {self.message}")

    cooldown = property(lambda s: s.code in ("cooldown", "rate_limited", "too_many_requests") or s.status == 429)
    daily = property(lambda s: bool(s.body.get("daily_limit")))
    token_bad = property(lambda s: s.code.startswith("token_") or s.status == 401)
    human_check = property(lambda s: s.code == "human_check")
    not_found = property(
        lambda s: s.code in ("not_found", "user_not_found", "video_not_found", "bad_video") or s.status == 404
    )
    wake_at = property(lambda s: as_epoch(s.body.get("retry_at") or s.body.get("next_at")))


class _FetchResponse:
    """Response giả lập từ fetch trong Chrome thật (cùng interface tối thiểu với requests.Response)."""

    def __init__(self, data: dict):
        self.status_code = int(data.get("status") or 0)
        self.headers = requests.structures.CaseInsensitiveDict(
            {
                "x-human-check": str(data.get("x_human_check") or ""),
                "retry-after": str(data.get("retry_after") or ""),
                "content-type": str(data.get("content_type") or ""),
                "server": str(data.get("server") or ""),
                "cf-mitigated": str(data.get("cf_mitigated") or ""),
            }
        )
        self.text = str(data.get("body") or "")

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self):
        return json.loads(self.text) if self.text else None


def normalize_proxy(raw: str) -> str | None:
    s = (raw or "").strip()
    if not s or s.startswith("#"):
        return None
    if "://" in s:
        return s
    parts = s.split(":")
    # Hỗ trợ ip:port:user:pass hoặc user:pass@ip:port hoặc ip:port
    if len(parts) == 4 and "@" not in s:
        host, port, user, pwd = parts
        return f"http://{user}:{pwd}@{host}:{port}"
    return f"http://{s}"


def env_proxy() -> str | None:
    """Proxy egress mặc định từ env TIK_PROXY (đặt trên Render — không cần sửa code/commit creds).

    Dùng khi account không có proxy riêng: Endpoint, human_check (patchright) và /api/token
    đều đi cùng 1 IP dân cư. Trống -> None (giữ hành vi cũ).
    """
    raw = (os.getenv("TIK_PROXY") or "").strip()
    return normalize_proxy(raw) if raw else None


def read_proxies(path: str | None) -> list[str]:
    if not path or not os.path.exists(path):
        return []
    out: list[str] = []
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                p = normalize_proxy(line)
                if p:
                    out.append(p)
    except OSError:
        return []
    return list(dict.fromkeys(out))


# ---------- Cloudflare: ép IPv4 + giải Turnstile human-check ----------
TURNSTILE_ACTION = "api"


def force_ipv4() -> None:
    """Ép các kết nối urllib3/requests đi IPv4 (Cloudflare hay chặn IPv6 của mạng nhà)."""
    if os.environ.get("TIK_IPV4", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    try:
        import urllib3.util.connection as _u3c

        _u3c.allowed_gai_family = lambda: socket.AF_INET
    except Exception:
        pass


force_ipv4()


def _is_turnstile_sitekey(v: str | None) -> bool:
    s = (v or "").strip()
    # 1x000/2x000/3x000 = dummy test sitekeys cua Cloudflare (1=pass, 2=fail, 3=forced interactive)
    return s.startswith("0x4A") or s.startswith("0x1") or s.startswith(("1x000", "2x000", "3x000"))


def _find_chrome_exe() -> str:
    if os.environ.get("CHROME_PATH"):
        return os.environ["CHROME_PATH"]
    cands = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        "/usr/bin/google-chrome-stable",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
    ]
    for p in cands:
        if os.path.isfile(p):
            return p
    raise FileNotFoundError("Không tìm thấy Chrome — đặt CHROME_PATH hoặc dùng --turnstile capmonster")


def _find_bundled_chrome_exe() -> str:
    """Chrome bundled trong patchright (Render: PLAYWRIGHT_BROWSERS_PATH=0, may khong co Chrome he thong)."""
    try:
        import glob
        import importlib.util

        spec = importlib.util.find_spec("patchright")
        if not spec or not spec.submodule_search_locations:
            return ""
        base = list(spec.submodule_search_locations)[0]
        pats = [
            os.path.join(base, "driver", "package", ".local-browsers", "chromium-*", "chrome-linux*", "chrome"),
            os.path.join(base, "driver", "package", ".local-browsers", "chromium-*", "chrome-win*", "chrome.exe"),
        ]
        for pat in pats:
            hits = sorted(glob.glob(pat))
            if hits:
                return hits[-1]
    except Exception:  # noqa: BLE001
        pass
    return ""


def _lowmem_on() -> bool:
    return (os.getenv("TIK_TURNSTILE_LOWMEM") or "1").strip().lower() not in ("0", "false", "no", "off")


def _patch_nodriver_connect_wait() -> None:
    """nodriver chi cho Chrome ~2.75s mo debug port (5 lan x 0.5s).

    Render free 0.15 CPU: Chrome can >5s moi bind port -> 'Failed to connect to browser'.
    Patch HTTPApi.get('version') de retry toi khi port san sang (mac dinh 60s).
    """
    try:
        from nodriver.core import browser as _nb
    except Exception:  # noqa: BLE001
        return
    if getattr(_nb.HTTPApi, "_tik_wait_patched", False):
        return
    _orig_get = _nb.HTTPApi.get
    wait_s = float((os.getenv("TIK_ND_CONNECT_WAIT") or "60").strip() or "60")

    async def _get(self, endpoint):
        if str(endpoint) != "version":
            return await _orig_get(self, endpoint)
        deadline = time.time() + wait_s
        while True:
            try:
                return await _orig_get(self, endpoint)
            except Exception:
                if time.time() >= deadline:
                    raise
                await asyncio.sleep(0.4)

    _nb.HTTPApi.get = _get
    _nb.HTTPApi._tik_wait_patched = True


def _lowmem_linux_args() -> list[str]:
    """Co Chrome cho Render free (512MB / 0.15 CPU): gop tien trinh + ha heap V8 de khong bi OOM."""
    if os.name == "nt" or not _lowmem_on():
        return []
    return [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--in-process-gpu",
        "--enable-features=NetworkServiceInProcess",
        "--renderer-process-limit=1",
        "--process-per-site",
        "--disable-site-isolation-trials",
        "--disable-features=IsolateOrigins,site-per-process,SpareRendererForSitePerProcess,Translate,BackForwardCache,AcceptCHFrame,MediaRouter,OptimizationHints,GeometryOnlyCaptureOnRender,InterestFeedContentSuggestions,AutofillServerCommunication,CalculateNativeWinOcclusion",
        "--enable-low-end-device-mode",
        # Render khong co driver GL: thieu flag nay WebGL renderer = "" (tin hieu bot manh -> 600010)
        "--enable-unsafe-swiftshader",
        "--window-size=1280,720",
        "--disable-component-extensions-with-background-pages",
        "--disable-client-side-phishing-detection",
        "--disable-sync",
        "--disable-default-apps",
        "--metrics-recording-only",
        "--disable-blink-features=AutomationControlled",
    ]


def _hide_chrome_windows(pid: int) -> int:
    """Đẩy cửa sổ Chrome của pid ra ngoài màn hình và bỏ khỏi taskbar/Alt+Tab."""
    if sys.platform != "win32" or not pid:
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        gwl_exstyle = -20
        ws_ex_toolwindow = 0x00000080
        ws_ex_appwindow = 0x00040000
        swp_nozorder = 0x0004
        swp_noactivate = 0x0010
        swp_framechanged = 0x0020
        sw_show_noactivate = 4

        get_long = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
        get_long.restype = ctypes.c_ssize_t
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        set_long = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
        set_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        u32.EnumWindows.restype = wintypes.BOOL
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint
        ]
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]

        handled = 0

        def cb(hwnd, _lparam):
            nonlocal handled
            wpid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value != pid:
                return True
            cls = ctypes.create_unicode_buffer(128)
            u32.GetClassNameW(hwnd, cls, 128)
            if cls.value != "Chrome_WidgetWin_1":
                return True
            ex = get_long(hwnd, gwl_exstyle)
            ex = (ex & ~ws_ex_appwindow) | ws_ex_toolwindow
            set_long(hwnd, gwl_exstyle, ex)
            u32.SetWindowPos(
                hwnd,
                None,
                -32000,
                -32000,
                1280,
                900,
                swp_nozorder | swp_noactivate | swp_framechanged,
            )
            u32.ShowWindow(hwnd, sw_show_noactivate)
            handled += 1
            return True

        u32.EnumWindows(enum_proc(cb), 0)
        return handled
    except Exception:
        return 0


def _get_foreground_window() -> int:
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        u32.GetForegroundWindow.restype = wintypes.HWND
        return int(u32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _window_owner_pid(hwnd: int) -> int:
    if sys.platform != "win32" or not hwnd:
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _restore_foreground(prev_hwnd: int, owned_pid: int) -> bool:
    """Nếu cửa sổ Chrome của solver đang giữ focus thì trả focus về cửa sổ người dùng trước đó."""
    if sys.platform != "win32" or not prev_hwnd or not owned_pid:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        cur = int(u32.GetForegroundWindow() or 0)
        if not cur or _window_owner_pid(cur) != owned_pid:
            return False
        if _window_owner_pid(prev_hwnd) == 0:
            return False
        # Chrome vừa mở cửa sổ nên Windows đang khoá foreground; tap Alt để mở khoá rồi trả lại.
        u32.keybd_event(0x12, 0, 0, 0)
        u32.keybd_event(0x12, 0, 2, 0)
        time.sleep(0.02)
        u32.SetForegroundWindow(prev_hwnd)
        time.sleep(0.04)
        if _get_foreground_window() == prev_hwnd:
            return True
    except Exception:
        pass
    try:
        k32 = ctypes.windll.kernel32
        fg = _get_foreground_window()
        if not fg or _window_owner_pid(fg) != owned_pid:
            return False
        tid_cur = k32.GetCurrentThreadId()
        tid_fg = ctypes.windll.user32.GetWindowThreadProcessId(fg, None)
        if tid_fg and tid_fg != tid_cur:
            ctypes.windll.user32.AttachThreadInput(tid_cur, tid_fg, True)
            ctypes.windll.user32.BringWindowToTop(prev_hwnd)
            ctypes.windll.user32.SetForegroundWindow(prev_hwnd)
            ctypes.windll.user32.AttachThreadInput(tid_cur, tid_fg, False)
        return _get_foreground_window() == prev_hwnd
    except Exception:
        return False


def _auto_turnstile_workers() -> int:
    """Chọn số lane Chrome theo CPU/RAM: VPS 2 vCPU/2GB chỉ nên 1 lane (nhiều lane tốn RAM, không nhanh hơn)."""
    cpus = os.cpu_count() or 1
    ram_gb = 0.0
    try:
        if sys.platform == "win32":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MS()
            st.dwLength = ctypes.sizeof(_MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                ram_gb = st.ullTotalPhys / float(1024 ** 3)
    except Exception:
        ram_gb = 0.0
    if cpus <= 4 or (0.0 < ram_gb < 15.0):
        return 1
    if cpus >= 8 and ram_gb >= 15.0:
        return 2
    return 1


# ── Fingerprint spoof cho Chrome chay tren Render (Linux, SwiftShader, 512MB) ──
# WebGL SwiftShader + deviceMemory 2 + hardwareConcurrency 8 la bo ba tin hieu bot
# khien Turnstile tra 600010. Gia lap may Windows that (giong fingerprint may local
# giai duoc Turnstile) qua CDP: UA/platform + WebGL vendor/renderer + mem/core.
_SPOOF_GL_VENDOR = "Google Inc. (Intel)"
_SPOOF_GL_RENDERER = (
    "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E91) Direct3D11 vs_5_0 ps_5_0, D3D11)"
)
_SPOOF_UA_WIN_FALLBACK = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)
_SPOOF_JS = """
(() => {
  try {
    window.__tikSpoof = 1;
    const G = '__VENDOR__';
    const R = '__RENDERER__';
    const glPatch = (proto) => {
      if (!proto || !proto.getParameter) return;
      const orig = proto.getParameter;
      proto.getParameter = function (p) {
        if (p === 37445 || p === 7936) return G;
        if (p === 37446 || p === 7937) return R;
        return orig.apply(this, arguments);
      };
    };
    if (typeof WebGLRenderingContext !== 'undefined') glPatch(WebGLRenderingContext.prototype);
    if (typeof WebGL2RenderingContext !== 'undefined') glPatch(WebGL2RenderingContext.prototype);
    const def = (obj, prop, val) => {
      try { Object.defineProperty(obj, prop, { get: () => val, configurable: true }); } catch (e) {}
    };
    def(Navigator.prototype, 'deviceMemory', 8);
    def(Navigator.prototype, 'hardwareConcurrency', 4);
    const UA = '__UA__';
    if (UA) {
      def(Navigator.prototype, 'platform', 'Win32');
      def(Navigator.prototype, 'userAgent', UA);
      try { def(Navigator.prototype, 'appVersion', UA.replace(/^Mozilla\\//, '')); } catch (e) {}
    }
  } catch (e) {}
})()
"""


def _spoof_mode(v) -> str:
    """Chuan hoa che do spoof: 'win' (UA+platform+GL+mem), 'gl' (chi GL+mem), 'off'."""
    raw = str(v if v is not None else "win").strip().lower()
    if raw in ("", "0", "off", "false", "no", "none"):
        return "off"
    if raw in ("gl", "glonly", "lite"):
        return "gl"
    return "win"


def _spoof_win_ua(linux_ua: str) -> str:
    """Doi UA Linux/X11 cua Chrome thanh Windows cung version (lay tu UA that, khong doan)."""
    ua = (linux_ua or "").strip()
    if ua.startswith("Mozilla/") and ") " in ua:
        tail = ua.split(") ", 1)[1]
        if "Chrome/" in tail:
            return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) " + tail
    return _SPOOF_UA_WIN_FALLBACK


def _spoof_js(mode: str, win_ua: str = "") -> str:
    return (
        _SPOOF_JS.replace("__VENDOR__", _SPOOF_GL_VENDOR)
        .replace("__RENDERER__", _SPOOF_GL_RENDERER)
        .replace("__UA__", win_ua if mode == "win" else "")
    )


def _chrome_ver(ua: str) -> str:
    """Version Chrome trong UA (vd '156.0.0.0') de UA-CH khop UA; rong neu khong thay."""
    s = str(ua or "")
    i = s.find("Chrome/")
    if i < 0:
        return ""
    v = s[i + 7:].split(" ", 1)[0].strip()
    return v if v and v[0].isdigit() else ""


class _SolverLane:
    __slots__ = ("page", "origin")

    def __init__(self, page):
        self.page = page
        self.origin = ""


class _LocalEzTurnstile:
    """Giải Turnstile bằng Chrome thật qua nodriver (theo EzSolver/solver.py).

    Mỗi lane là 1 cửa sổ Chrome riêng (ẩn ngoài màn hình, không lên taskbar).
    Nhiều tab trong cùng 1 cửa sổ bị Chrome coi là background (visibilityState=hidden)
    nên Turnstile treo khi re-render; cửa sổ riêng luôn visible và giải song song được.
    """

    CHROME_ARGS = [
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--disable-extensions",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-breakpad",
        "--disable-component-update",
        "--disable-domain-reliability",
        "--disable-sync",
        "--disable-translate",
        "--mute-audio",
        "--disk-cache-size=33554432",
        "--js-flags=--max-old-space-size=256",
        "--disable-blink-features=AutomationControlled",
    ]
    HIDDEN_ARGS = [
        "--window-position=-32000,-32000",
        "--window-size=1280,900",
        "--disable-backgrounding-occluded-windows",
        "--disable-features=CalculateNativeWinOcclusion",
    ]
    SOLVE_PATH = "/robots.txt"

    def __init__(self, timeout: float = 60.0, headless: bool = False, hidden: bool = True, workers: int = 3,
                 spoof: str = "win", use_warp: bool = True):
        self.timeout = float(timeout)
        self.headless = bool(headless)
        self.hidden = bool(hidden) and not self.headless
        self.workers = max(1, int(workers or 1))
        self.spoof = _spoof_mode(spoof)
        self.use_warp = bool(use_warp)
        self._spoof_info: dict = {}
        self._lock = threading.Lock()
        self._loop = None
        self._browser = None
        self._lanes: list[_SolverLane] = []
        self._idle: list[_SolverLane] = []
        self._init_lock = None
        self._create_lock = None
        self._sem = None
        self._fg_prev = 0
        self._profile_dir = os.path.join(
            os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp",
            f"tik_ts_profile_{os.getpid()}_{int(time.time() * 1000)}",
        )
        self.last_diag: dict = {}

    def _ensure_loop(self):
        if self._loop is not None:
            return
        with self._lock:
            if self._loop is not None:
                return
            loop = asyncio.new_event_loop()
            th = threading.Thread(target=self._run_loop, args=(loop,), daemon=True, name="tik-turnstile")
            th.start()
            self._loop = loop

    @staticmethod
    def _run_loop(loop):
        asyncio.set_event_loop(loop)
        loop.run_forever()

    def solve(self, sitekey: str, siteurl: str, action: str = TURNSTILE_ACTION, timeout: float | None = None) -> str:
        self._ensure_loop()
        self.last_diag = {}
        t = float(timeout or self.timeout)
        fut = asyncio.run_coroutine_threadsafe(self._solve_async(sitekey, siteurl, action, t), self._loop)
        try:
            token = str(fut.result(timeout=t + 60.0) or "")
        except Exception:
            fut.cancel()
            raise
        if not token:
            raise RuntimeError("Turnstile trả về token rỗng")
        return token

    def fetch_api_token(self, siteurl: str, timeout: float = 20.0) -> dict:
        """Lấy /api/token?scope=tools bằng chính Chrome thật (fetch same-origin, kèm cookie request_binding)."""
        self._ensure_loop()
        t = max(6.0, float(timeout or 20.0))
        fut = asyncio.run_coroutine_threadsafe(self._fetch_api_token_async(siteurl, t), self._loop)
        try:
            return fut.result(timeout=t + 6.0) or {}
        except Exception:
            fut.cancel()
            raise

    async def _fetch_api_token_async(self, siteurl: str, timeout: float) -> dict:
        try:
            import nodriver as uc
            from nodriver import cdp
        except ImportError as e:
            raise RuntimeError("Chưa cài nodriver — chạy: pip install nodriver") from e

        u = urlparse(siteurl)
        origin = f"{u.scheme}://{u.netloc}"
        await self._ensure_browser(uc)
        if not await _async_acquire_stop(self._sem):
            raise _Stopped("Đã dừng")
        lane = None
        try:
            lane = await self._acquire_lane()
            page = lane.page
            await self._goto_origin(lane, origin, timeout)
            js = """
            (async () => {
                try {
                    const r = await fetch('/api/token?scope=tools', {
                        method: 'GET',
                        credentials: 'include',
                        cache: 'no-store',
                        headers: {
                            'accept': 'application/json, text/plain, */*',
                            'cache-control': 'no-cache'
                        }
                    });
                    const body = await r.text();
                    return JSON.stringify({
                        status: r.status,
                        x_human_check: r.headers.get('x-human-check') || '',
                        retry_after: r.headers.get('retry-after') || '',
                        content_type: r.headers.get('content-type') || '',
                        server: r.headers.get('server') || '',
                        body: body
                    });
                } catch (e) {
                    return JSON.stringify({status: 0, error: String(e)});
                }
            })()
            """
            if STOP.is_set():
                raise _Stopped("Đã dừng")
            raw = await asyncio.wait_for(self._ev(page, js), timeout=timeout)
            if isinstance(raw, dict):
                data = dict(raw)
            else:
                try:
                    data = json.loads(str(raw or "{}"))
                except ValueError:
                    data = {"status": 0, "error": f"bad eval: {str(raw)[:120]}"}
            cookies: dict[str, str] = {}
            if int(data.get("status") or 0) == 200:
                try:
                    cks = await page.send(cdp.network.get_cookies(urls=[origin + "/api/token?scope=tools"]))
                    for c in cks or []:
                        nm = str(getattr(c, "name", "") or "")
                        if nm:
                            cookies[nm] = str(getattr(c, "value", "") or "")
                except Exception:
                    cookies = {}
                if not cookies:
                    try:
                        cks = await page.send(cdp.storage.get_cookies())
                        host = (u.hostname or "").lower()
                        for c in cks or []:
                            dom = str(getattr(c, "domain", "") or "").lstrip(".").lower()
                            if dom == host and str(getattr(c, "path", "") or "").startswith("/api"):
                                cookies[str(c.name)] = str(c.value or "")
                    except Exception:
                        pass
            data["cookies"] = cookies
            return data
        except Exception:
            if self._browser is not None and getattr(self._browser, "stopped", False):
                await self._reset()
            raise
        finally:
            if lane is not None and lane in self._lanes:
                self._idle.append(lane)
            self._sem.release()

    def fetch_api(
        self,
        siteurl: str,
        path: str,
        payload: dict | None = None,
        method: str = "POST",
        headers: dict | None = None,
        referrer: str = "",
        timeout: float = 20.0,
    ) -> dict:
        """Gửi request API bằng chính Chrome thật (same-origin fetch, kèm cookie + header human_check)."""
        self._ensure_loop()
        t = max(6.0, float(timeout or 20.0))
        fut = asyncio.run_coroutine_threadsafe(
            self._fetch_api_async(siteurl, path, payload, method, headers or {}, referrer, t), self._loop
        )
        try:
            return fut.result(timeout=t + 6.0) or {}
        except Exception:
            fut.cancel()
            raise

    async def _fetch_api_async(self, siteurl, path, payload, method, headers, referrer, timeout) -> dict:
        try:
            import nodriver as uc
        except ImportError as e:
            raise RuntimeError("Chưa cài nodriver — chạy: pip install nodriver") from e

        u = urlparse(siteurl)
        origin = f"{u.scheme}://{u.netloc}"
        ref = ""
        if referrer:
            ru = urlparse(referrer)
            if f"{ru.scheme}://{ru.netloc}" == origin:
                ref = referrer
        await self._ensure_browser(uc)
        if not await _async_acquire_stop(self._sem):
            raise _Stopped("Đã dừng")
        lane = None
        try:
            lane = await self._acquire_lane()
            await self._goto_origin(lane, origin, timeout)
            clean_headers: dict[str, str] = {}
            for k, v in (headers or {}).items():
                lk = str(k).lower()
                if lk in (
                    "accept",
                    "content-type",
                    "referer",
                    "referrer",
                    "origin",
                    "cookie",
                    "host",
                    "content-length",
                    "connection",
                ):
                    continue
                if lk.startswith("sec-"):
                    continue
                clean_headers[str(k)] = str(v)
            clean_headers["accept"] = "application/json, text/plain, */*"
            if payload is not None:
                clean_headers["content-type"] = "application/json"
            parts = [
                "(async () => { try {",
                "const r = await fetch(" + json.dumps(str(path)) + ", {",
                "method: " + json.dumps(str(method or "POST").upper()) + ",",
                "credentials: 'include', cache: 'no-store',",
                "headers: " + json.dumps(clean_headers) + ",",
            ]
            if payload is not None:
                parts.append("body: " + json.dumps(json.dumps(payload)) + ",")
            if ref:
                parts.append("referrer: " + json.dumps(ref) + ",")
            parts.append(
                "}); const body = await r.text();"
                " return JSON.stringify({status: r.status,"
                " x_human_check: r.headers.get('x-human-check') || '',"
                " retry_after: r.headers.get('retry-after') || '',"
                " content_type: r.headers.get('content-type') || '',"
                " server: r.headers.get('server') || '',"
                " cf_mitigated: r.headers.get('cf-mitigated') || '',"
                " body: body});"
                " } catch (e) { return JSON.stringify({status: 0, error: String(e)}); } })()"
            )
            js = "\n".join(parts)
            if STOP.is_set():
                raise _Stopped("Đã dừng")
            raw = await asyncio.wait_for(self._ev(lane.page, js), timeout=timeout)
            if isinstance(raw, dict):
                return raw
            try:
                return json.loads(str(raw or "{}"))
            except ValueError:
                return {"status": 0, "error": f"bad eval: {str(raw)[:120]}"}
        except Exception:
            if self._browser is not None and getattr(self._browser, "stopped", False):
                await self._reset()
            raise
        finally:
            if lane is not None and lane in self._lanes:
                self._idle.append(lane)
            self._sem.release()

    def _hide_browser_window_now(self) -> int:
        if not self.hidden or sys.platform != "win32" or self._browser is None:
            return 0
        pid = int(getattr(self._browser, "_process_pid", 0) or 0)
        return _hide_chrome_windows(pid) if pid else 0

    async def _hide_browser_windows(self, expect: int = 1) -> None:
        if not self.hidden or sys.platform != "win32":
            return
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if self._hide_browser_window_now() >= expect:
                return
            await asyncio.sleep(0.08)

    def _remember_user_foreground(self, pid: int = 0) -> None:
        fg = _get_foreground_window()
        if fg and (not pid or _window_owner_pid(fg) != pid):
            self._fg_prev = fg

    def _restore_user_foreground(self) -> bool:
        if not self.hidden or sys.platform != "win32" or self._browser is None or not self._fg_prev:
            return False
        pid = int(getattr(self._browser, "_process_pid", 0) or 0)
        return _restore_foreground(self._fg_prev, pid) if pid else False

    async def _ensure_browser(self, uc):
        if self._init_lock is None:
            self._init_lock = asyncio.Lock()
            self._create_lock = asyncio.Lock()
            self._sem = asyncio.Semaphore(self.workers)
        async with self._init_lock:
            browser = self._browser
            if browser is not None and not getattr(browser, "stopped", False):
                return
            if browser is not None:
                await self._reset()
            os.makedirs(self._profile_dir, exist_ok=True)
            args = list(self.CHROME_ARGS)
            lm = _lowmem_linux_args()
            if lm:
                args = [a for a in args if not a.startswith("--js-flags=")] + lm + [
                    "--js-flags=--max-old-space-size=128 --max-semi-space-size=8",
                ]
                # Egress qua Cloudflare WARP (usque/wireproxy) de Turnstile khong thay
                # AWS datacenter IP (600010). WARP tat/loi -> Chrome chay truc tiep.
                if self.use_warp:
                    try:
                        from . import warp as _warp

                        _px = await asyncio.to_thread(_warp.ensure_warp)
                        if _px:
                            args.append("--proxy-server=" + _px)
                    except Exception:  # noqa: BLE001
                        pass
            if self.hidden:
                args.extend(self.HIDDEN_ARGS)
            if self.hidden:
                self._remember_user_foreground()
            exe = ""
            try:
                exe = _find_chrome_exe()
            except Exception:  # noqa: BLE001
                exe = _find_bundled_chrome_exe()
            _patch_nodriver_connect_wait()
            from nodriver.core.browser import Browser as _NdBrowser
            from nodriver.core.config import Config as _NdConfig

            cfg = _NdConfig(
                user_data_dir=self._profile_dir,
                headless=self.headless,
                browser_executable_path=(exe or None),
                browser_args=args,
                sandbox=False,
            )
            br = _NdBrowser(cfg)
            try:
                await br.start()
            except Exception:
                # Chrome da spawn nhung chua kip mo debug port (Render 0.15 CPU):
                # don sach process truoc khi bao loi de khong ngon RAM.
                try:
                    br.stop()
                except Exception:  # noqa: BLE001
                    pass
                raise
            self._browser = br
            if self.hidden:
                await self._hide_browser_windows(expect=1)
                await asyncio.sleep(0.08)
                self._restore_user_foreground()

    async def _create_lane(self) -> _SolverLane:
        if self.hidden:
            pid = int(getattr(self._browser, "_process_pid", 0) or 0)
            self._remember_user_foreground(pid)
        if not self._lanes:
            page = await self._browser.get("about:blank")
        else:
            page = await self._browser.get("about:blank", new_window=True)
        lane = _SolverLane(page)
        if self.spoof != "off":
            await self._apply_spoof(page)
        self._lanes.append(lane)
        if self.hidden:
            await self._hide_browser_windows(expect=len(self._lanes))
            await asyncio.sleep(0.08)
            self._restore_user_foreground()
        return lane

    async def _acquire_lane(self) -> _SolverLane:
        if self._idle:
            return self._idle.pop()
        async with self._create_lock:
            if self._idle:
                return self._idle.pop()
            return await self._create_lane()

    async def _solve_async(self, sitekey, siteurl, action, timeout):
        try:
            import nodriver as uc
        except ImportError as e:
            raise RuntimeError("Chưa cài nodriver — chạy: pip install nodriver") from e
        await self._ensure_browser(uc)
        if not await _async_acquire_stop(self._sem):
            raise _Stopped("Đã dừng")
        lane = None
        try:
            lane = await self._acquire_lane()
            try:
                return await self._solve_on_lane(lane, sitekey, siteurl, action, timeout)
            except Exception:
                if self._browser is not None and getattr(self._browser, "stopped", False):
                    await self._reset()
                raise
        finally:
            if lane is not None and lane in self._lanes:
                self._idle.append(lane)
            self._sem.release()

    async def _reset(self):
        try:
            if self._browser is not None:
                self._browser.stop()
        except Exception:
            pass
        self._browser = None
        self._lanes = []
        self._idle = []

    @staticmethod
    async def _ev(page, expr: str):
        return await page.evaluate(expr, await_promise=True, return_by_value=True)

    async def _apply_spoof(self, page) -> None:
        """Chen script gia lap fingerprint truoc moi navigation cua lane (CDP)."""
        from nodriver import cdp as _cdp

        mode = self.spoof
        info: dict = {"mode": mode, "script": False, "ua": False, "err": []}
        self._spoof_info = info
        win_ua = ""
        if mode == "win":
            try:
                linux_ua = str(await self._ev(page, "navigator.userAgent") or "")
                info["linux_ua"] = linux_ua[:120]
            except Exception as e:  # noqa: BLE001
                linux_ua = ""
                info["err"].append("eval_ua: " + str(e)[:80])
            win_ua = _spoof_win_ua(linux_ua)
            info["win_ua"] = win_ua[:120]
            # Render container chay TZ=UTC trong khi egress WARP o SG -> lech mui gio
            # la tin hieu bot. Chi sua khi dang la UTC/mac dinh, may local giu nguyen.
            try:
                cur_tz = str(
                    await self._ev(page, "String(Intl.DateTimeFormat().resolvedOptions().timeZone || '')")
                    or ""
                )
                info["tz"] = cur_tz
                if cur_tz in ("", "UTC", "Etc/UTC", "Etc/GMT", "GMT", "Universal"):
                    await page.send(_cdp.emulation.set_timezone_override(timezone_id="Asia/Singapore"))
                    info["tz_override"] = "Asia/Singapore"
            except Exception as e:  # noqa: BLE001
                info["err"].append("tz: " + str(e)[:80])
        try:
            # Page.enable BAT BUOC truoc add_script... (khong enable thi Chrome tra id
            # nhung script khong bao gio duoc chen vao document moi — da kiem chung).
            await page.send(_cdp.page.enable())
            await page.send(_cdp.page.add_script_to_evaluate_on_new_document(source=_spoof_js(mode, win_ua)))
            info["script"] = True
        except Exception as e:  # noqa: BLE001
            info["err"].append("script: " + str(e)[:100])
        if mode != "win" or not win_ua:
            return
        full = _chrome_ver(win_ua) or "156.0.0.0"
        major = full.split(".")[0]
        try:
            meta = _cdp.emulation.UserAgentMetadata(
                platform="Windows",
                platform_version="10.0.0",
                architecture="x86",
                model="",
                mobile=False,
                brands=[
                    _cdp.emulation.UserAgentBrandVersion(brand="Chromium", version=major),
                    _cdp.emulation.UserAgentBrandVersion(brand="Google Chrome", version=major),
                    _cdp.emulation.UserAgentBrandVersion(brand="Not_A Brand", version="24"),
                ],
                full_version_list=[
                    _cdp.emulation.UserAgentBrandVersion(brand="Chromium", version=full),
                    _cdp.emulation.UserAgentBrandVersion(brand="Google Chrome", version=full),
                    _cdp.emulation.UserAgentBrandVersion(brand="Not_A Brand", version="24.0.0.0"),
                ],
                full_version=full,
                bitness="64",
                wow64=False,
            )
            await page.send(
                _cdp.emulation.set_user_agent_override(
                    user_agent=win_ua,
                    accept_language="en-US,en",
                    platform="Win32",
                    user_agent_metadata=meta,
                )
            )
            info["ua"] = True
        except Exception as e:  # noqa: BLE001
            info["err"].append("ua_meta: " + str(e)[:100])
            try:
                await page.send(
                    _cdp.emulation.set_user_agent_override(
                        user_agent=win_ua, accept_language="en-US,en", platform="Win32"
                    )
                )
                info["ua"] = True
            except Exception as e2:  # noqa: BLE001
                info["err"].append("ua: " + str(e2)[:100])

    async def _goto_origin(self, lane: _SolverLane, origin: str, timeout: float) -> None:
        if lane.origin == origin:
            return
        try:
            await asyncio.wait_for(
                lane.page.get(origin + self.SOLVE_PATH), timeout=min(15.0, max(8.0, float(timeout)))
            )
        except asyncio.TimeoutError:
            pass
        deadline = time.time() + 3.0
        href = ""
        while True:
            try:
                href = str(await self._ev(lane.page, "location.href") or "")
            except Exception:
                href = ""
            if href.startswith(origin) or time.time() >= deadline:
                break
            await asyncio.sleep(0.15)
        if not href.startswith(origin):
            lane.origin = ""
            detail = ""
            try:
                detail = str(
                    await self._ev(lane.page, "String((document.body && document.body.innerText) || '').slice(0,160)")
                    or ""
                )
            except Exception:  # noqa: BLE001
                detail = ""
            raise RuntimeError(f"Chrome chưa mở được {origin} (đang ở {href[:80]}) {detail}".strip())
        lane.origin = origin
        await asyncio.sleep(0.2)

    async def _solve_on_lane(self, lane: _SolverLane, sitekey: str, siteurl: str, action: str, timeout: float) -> str:
        u = urlparse(siteurl)
        origin = f"{u.scheme}://{u.netloc}"
        page = lane.page
        await self._goto_origin(lane, origin, timeout)

        inject = """
        (() => {
            window._tsToken = null;
            window._tsError = null;
            window._tsInteractive = false;
            window._tsAfter = false;
            window._tsTimeout = false;
            window._tsQ = [];
            window._tsResolve = null;
            window._tsPush = function (o) {
                if (o.ev === 'token') window._tsToken = o.token || '';
                else if (o.ev === 'error') window._tsError = String(o.code || 'ERR');
                else if (o.ev === 'before') window._tsInteractive = true;
                else if (o.ev === 'after') window._tsAfter = true;
                else if (o.ev === 'tmo') window._tsTimeout = true;
                window._tsQ.push(o);
                if (window._tsResolve) {
                    const r = window._tsResolve;
                    window._tsResolve = null;
                    r(JSON.stringify(window._tsQ.shift()));
                }
            };
            try {
                if (window._tsWidget && window.turnstile) window.turnstile.remove(window._tsWidget);
            } catch (e) {}
            const old = document.getElementById('_ts_box');
            if (old) old.remove();
            const wrap = document.createElement('div');
            wrap.id = '_ts_box';
            wrap.style = 'position:fixed;top:12px;left:12px;z-index:2147483647;width:300px;min-height:65px;background:#fff;color:#000;';
            (document.body || document.documentElement).appendChild(wrap);
            window._tsLoad = function () {
                try {
                    window._tsWidget = turnstile.render('#_ts_box', {
                        sitekey: '__SITEKEY__',
                        action: '__ACTION__',
                        callback: function (t) { window._tsPush({ev: 'token', token: t}); },
                        'error-callback': function (c) { window._tsPush({ev: 'error', code: String(c)}); },
                        'before-interactive-callback': function () { window._tsPush({ev: 'before'}); },
                        'after-interactive-callback': function () { window._tsPush({ev: 'after'}); },
                        'timeout-callback': function () { window._tsPush({ev: 'tmo'}); }
                    });
                } catch (e) { window._tsPush({ev: 'error', code: 'EX ' + e}); }
            };
            if (window.turnstile) {
                window._tsLoad();
            } else {
                const s = document.createElement('script');
                s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?onload=_tsLoad&render=explicit';
                s.async = true;
                s.onerror = function () { window._tsPush({ev: 'error', code: 'SCRIPT_LOAD_FAIL'}); };
                document.head.appendChild(s);
            }
        })()
        """.replace("__SITEKEY__", sitekey).replace("__ACTION__", action or "")
        await self._ev(page, inject)

        # Cho su kien Turnstile qua 1 promise duy nhat thay vi poll CDP moi 0.5s:
        # it evaluate -> bot nho heap tren Render, va bat before-interactive ngay khi callback chay.
        wait_js = """
        new Promise((resolve) => {
            if (window._tsQ && window._tsQ.length) {
                return resolve(JSON.stringify(window._tsQ.shift()));
            }
            let done = false;
            const fin = (s) => { if (done) return; done = true; resolve(s); };
            window._tsResolve = fin;
            setTimeout(() => {
                if (window._tsResolve === fin) window._tsResolve = null;
                fin(JSON.stringify({ev: 'tick'}));
            }, 20000);
        })
        """
        rect_js = """
        JSON.stringify((() => {
            const out = [];
            const add = (el) => {
                const r = el.getBoundingClientRect();
                if (r.width > 60 && r.height > 20) out.push({x:r.x, y:r.y, w:r.width, h:r.height});
            };
            const walk = (root) => {
                if (!root || !root.querySelectorAll) return;
                for (const el of root.querySelectorAll('iframe')) add(el);
                for (const el of root.querySelectorAll('*')) {
                    if (el.shadowRoot) walk(el.shadowRoot);
                }
            };
            walk(document.body || document.documentElement);
            return out;
        })())
        """
        reset_js = """
        (() => {
            try {
                window._tsQ = []; window._tsResolve = null;
                window._tsToken = null; window._tsError = null;
                window._tsInteractive = false; window._tsAfter = false; window._tsTimeout = false;
                if (window.turnstile && window._tsWidget) { turnstile.reset(window._tsWidget); return 'ok'; }
            } catch (e) { return 'EX ' + e; }
            return 'no';
        })()
        """
        # Fingerprint nhan dang may ao (colorDepth 16, software GL, webdriver...) de chan doan 600010.
        fp_js = """
        JSON.stringify((() => {
            let gl = '', glv = '';
            try {
                const c = document.createElement('canvas');
                const g = c.getContext('webgl');
                if (g) {
                    const d = g.getExtension('WEBGL_debug_renderer_info');
                    gl = d ? g.getParameter(d.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER);
                    glv = d ? g.getParameter(d.UNMASKED_VENDOR_WEBGL) : g.getParameter(g.VENDOR);
                }
            } catch (e) { gl = 'ERR ' + e; }
            let uad = null;
            try { uad = navigator.userAgentData ? navigator.userAgentData.platform : null; } catch (e) {}
            return {
                wd: !!navigator.webdriver,
                cd: screen.colorDepth,
                sw: screen.width, sh: screen.height,
                dm: navigator.deviceMemory || null,
                hc: navigator.hardwareConcurrency || 0,
                lang: navigator.language,
                langs: (navigator.languages || []).slice(0, 4),
                plat: navigator.platform || '',
                uad: uad,
                tz: (Intl.DateTimeFormat().resolvedOptions().timeZone || ''),
                gl: String(gl).slice(0, 90),
                glv: String(glv).slice(0, 40),
                sp: window.__tikSpoof || 0,
                ua: navigator.userAgent.slice(-60)
            };
        })())
        """

        started = time.time()
        deadline = started + timeout
        last_reset = 0.0
        clicks = 0
        trace: dict = {
            "clicks": [],
            "interactive_at": None,
            "after_at": None,
            "tmo_at": None,
            "samples": [],
            "err": "",
            "errs": [],
            "resets": [],
            "click_x": None,
            "click_y": None,
            "click_rect": None,
            "rects": [],
            "mouse": None,
            "fp": None,
            "evs": [],
        }
        trace["spoof"] = getattr(self, "_spoof_info", None)
        self.last_diag = trace
        try:
            _fpr = await self._ev(page, fp_js)
            trace["fp"] = json.loads(_fpr) if _fpr else None
        except Exception:  # noqa: BLE001
            trace["fp"] = None

        async def _human_click(r: dict, rects: list) -> list:
            from nodriver import cdp as _cdp

            trace["rects"] = rects[:4]
            trace["click_rect"] = [
                round(float(r["x"]), 1),
                round(float(r["y"]), 1),
                round(float(r["w"]), 1),
                round(float(r["h"]), 1),
            ]
            cx = float(r["x"]) + min(28.0, max(14.0, float(r["w"]) * 0.15))
            cy = float(r["y"]) + float(r["h"]) / 2.0
            trace["click_x"] = round(cx, 1)
            trace["click_y"] = round(cy, 1)

            async def _move(x: float, y: float) -> None:
                # dispatchMouseEvent thuan. KHONG dung page.mouse_move cua nodriver: no ban
                # 1 mouseReleased sau moi lan move va xuat phat tu (0,0) -> chuot "ma".
                await page.send(
                    _cdp.input_.dispatch_mouse_event("mouseMoved", x=float(x), y=float(y), buttons=0)
                )

            # Cua so phai co focus truoc khi click (Xvfb khong co WM: click vao cua so
            # chua focus co the bi tieu lam thao tac activate).
            try:
                await page.bring_to_front()
            except Exception:  # noqa: BLE001
                pass
            # Diem xuat phat tu phia duoi-ben phai checkbox, lang vong 1 diem (vung noi dung),
            # roi ve dich theo bezier bac 2 nhieu buoc + jitter, dung lai roi click.
            sx = min(1240.0, cx + random.uniform(90.0, 300.0))
            sy = min(660.0, cy + random.uniform(40.0, 190.0))
            wx = min(1240.0, max(20.0, sx + random.uniform(60.0, 180.0)))
            wy = min(660.0, max(20.0, sy + random.uniform(-70.0, 70.0)))
            await _move(wx, wy)
            await asyncio.sleep(random.uniform(0.09, 0.22))
            await _move(sx, sy)
            await asyncio.sleep(random.uniform(0.06, 0.16))
            mx = (sx + cx) / 2.0 + random.uniform(-18.0, 18.0)
            my = (sy + cy) / 2.0 + random.uniform(-26.0, 26.0)
            steps = random.randint(14, 22)
            for si in range(1, steps + 1):
                t = si / float(steps)
                bx = (1 - t) ** 2 * sx + 2 * (1 - t) * t * mx + t ** 2 * cx
                by = (1 - t) ** 2 * sy + 2 * (1 - t) * t * my + t ** 2 * cy
                if si < steps:
                    bx += random.uniform(-1.4, 1.4)
                    by += random.uniform(-1.4, 1.4)
                await _move(bx, by)
                await asyncio.sleep(random.uniform(0.010, 0.040))
            await asyncio.sleep(random.uniform(0.10, 0.24))
            # Click that: mousePressed -> giu 50-110ms -> mouseReleased (buttons=0 dung chuan)
            await page.send(
                _cdp.input_.dispatch_mouse_event(
                    "mousePressed",
                    x=float(cx),
                    y=float(cy),
                    button=_cdp.input_.MouseButton("left"),
                    buttons=1,
                    click_count=1,
                )
            )
            await asyncio.sleep(random.uniform(0.05, 0.11))
            await page.send(
                _cdp.input_.dispatch_mouse_event(
                    "mouseReleased",
                    x=float(cx),
                    y=float(cy),
                    button=_cdp.input_.MouseButton("left"),
                    buttons=0,
                    click_count=1,
                )
            )
            return [round(wx, 1), round(wy, 1), round(sx, 1), round(sy, 1), steps]

        while time.time() < deadline:
            if STOP.is_set():
                raise _Stopped("Đã dừng")
            try:
                raw = await asyncio.wait_for(
                    self._ev(page, wait_js),
                    timeout=max(1.0, min(30.0, deadline - time.time() + 1.0)),
                )
            except asyncio.TimeoutError:
                continue
            try:
                ev = json.loads(raw) if raw else {}
            except Exception:  # noqa: BLE001
                ev = {}
            kind = str(ev.get("ev") or "")
            now = time.time()
            if len(trace["evs"]) < 40:
                trace["evs"].append([round(now - started, 1), kind, str(ev.get("code") or "")[:24]])
            if kind == "token":
                trace["token_at"] = round(now - started, 1)
                return str(ev.get("token") or "")
            if kind == "before":
                if trace["interactive_at"] is None:
                    trace["interactive_at"] = round(now - started, 1)
                if clicks < 1:
                    # before-interactive = challenge vao che do tuong tac: cho nguoi phan ung
                    # 0.45-1.1s, tim iframe checkbox (Render 0.15 CPU co the chua kip chen DOM),
                    # roi di chuyen chuot kieu nguoi + click.
                    await asyncio.sleep(random.uniform(0.45, 1.1))
                    rects = []
                    for _attempt in range(5):
                        try:
                            rr = await self._ev(page, rect_js)
                            rects = json.loads(rr) if rr else []
                        except Exception:  # noqa: BLE001
                            rects = []
                        if rects:
                            break
                        await asyncio.sleep(0.4)
                    r = None
                    for cand in rects:
                        cw = float(cand.get("w", 0))
                        ch = float(cand.get("h", 0))
                        if 240 <= cw <= 340 and 45 <= ch <= 90:
                            r = cand
                            break
                    if r is None and rects:
                        r = rects[0]
                    if r is None:
                        # widget luon dat position:fixed top:12 left:12, 300x65
                        r = {"x": 12.0, "y": 12.0, "w": 300.0, "h": 65.0}
                    try:
                        trace["mouse"] = await _human_click(r, rects)
                    except Exception as exc:  # noqa: BLE001
                        trace["mouse"] = "ERR " + str(exc)[:80]
                    clicks += 1
                    trace["clicks"].append(round(now - started, 1))
                continue
            if kind == "after":
                if trace["after_at"] is None:
                    trace["after_at"] = round(now - started, 1)
                continue
            if kind == "tmo":
                if trace["tmo_at"] is None:
                    trace["tmo_at"] = round(now - started, 1)
                continue
            if kind == "tick":
                continue
            if kind == "error":
                err = str(ev.get("code") or "")
                now_s = round(now - started, 1)
                trace["err"] = err
                errs = trace["errs"]
                if not errs or errs[-1][1] != err or now_s - errs[-1][0] > 1.0:
                    errs.append([now_s, err])
                if not err.startswith(("600", "300")):
                    desc = {
                        "110100": "sitekey không hợp lệ",
                        "110110": "sitekey không tồn tại",
                        "110200": "domain không được phép với sitekey",
                        "110600": "challenge hết hạn",
                        "110620": "interaction hết hạn",
                        "200500": "iframe Turnstile không tải được",
                    }.get(err, "")
                    raise RuntimeError(f"Turnstile lỗi {err}{(' — ' + desc) if desc else ''}")
                # 600* / 300* = generic challenge failure (retryable, CF nghi bot).
                # Chu dong reset() toi da 3 lan, moi lan cach >= 8s, de xin challenge moi.
                if len(trace["resets"]) < 3 and (not trace["resets"] or now - last_reset > 8.0):
                    try:
                        await self._ev(page, reset_js)
                    except Exception:  # noqa: BLE001
                        pass
                    last_reset = now
                    trace["resets"].append(now_s)
                    clicks = 0
                    await asyncio.sleep(1.0)
                    continue
                continue
        trace["timeout_s"] = round(float(timeout), 1)
        raise TimeoutError(f"Turnstile không có token sau {timeout:.0f}s")

    def close(self):
        loop = self._loop
        if loop is None:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self._reset(), loop)
            fut.result(timeout=6)
        except Exception:
            pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except Exception:
            pass
        self._loop = None
        self._init_lock = None
        self._create_lock = None
        self._sem = None
        for _ in range(6):
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            if not os.path.exists(self._profile_dir):
                break
            time.sleep(0.3)


# ═══════════════════════════════════════════════════════════════════════════
# LOCAL CAPTCHA (Camoufox) — nhúng từ fl/turnstile_camoufox.py
# Tự đủ trong tik.py: không cần /root/fl hay module ngoài; chỉ cần package
# `camoufox` (+ playwright) và Xvfb khi chạy headful trên Linux.
# Worker thread giữ 1 browser + 1 page ấm, tái sử dụng qua nhiều token.
# ═══════════════════════════════════════════════════════════════════════════
_CAMO_PAGE_SCRIPT = r"""
(function(){
  var SITEKEY = __SITEKEY__, ACTION = __ACTION__;
  var state = document.getElementById("fl-ts-state");
  function setState(obj){ if (state) state.textContent = JSON.stringify(obj); }
  setState({status: "loading"});
  function start(){
    try {
      setState({status: "rendering"});
      if (window.__flWidget !== undefined && window.__flWidget !== null) {
        try { window.turnstile.remove(window.__flWidget); } catch(e) {}
        window.__flWidget = null;
      }
      var d = document.getElementById("fl-ts-box");
      window.__flWidget = window.turnstile.render(d, {
        sitekey: SITEKEY,
        action: ACTION,
        callback: function(t){ setState({status: "token", token: t}); },
        "error-callback": function(e){ setState({status: "error", error: String(e)}); },
        "expired-callback": function(){}
      });
    } catch(e) {
      setState({status: "error", error: "throw:" + (e && e.message ? e.message : String(e))});
    }
  }
  if (window.turnstile && window.turnstile.render) { start(); }
  else {
    var s = document.createElement("script");
    s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
    s.async = true;
    s.onload = start;
    s.onerror = function(){ setState({status: "error", error: "api.js load error"}); };
    (document.head || document.documentElement).appendChild(s);
  }
})();
"""

# Các điểm click tương đối so với góc trên-trái của hộp widget.
# Turnstile thường cần click vào checkbox/khung; click giữa hộp là hiệu quả nhất.
_CAMO_CLICK_POINTS = [
    (30, 30), (20, 30), (40, 35), (60, 35), (100, 35), (140, 40),
    (30, 30), (40, 35), (60, 35), (100, 35), (140, 40), (140, 40),
]

def _camo_log(msg: str) -> None:
    if os.environ.get("FL_TURNSTILE_VERBOSE", "1").strip().lower() not in ("0", "false", "no", "off"):
        sys.stderr.write("[turnstile-camoufox] %s\n" % msg)
        sys.stderr.flush()


_CAMO_LOCK = threading.Lock()
_CAMO_QUEUE = None
_CAMO_THREAD = None
_CAMO_WORKER_GUARD = threading.Lock()
_CAMO_IDLE_TIMEOUT = float(os.environ.get("FL_CAMOUFOX_IDLE", "") or 75)
_CAMO_MAX_ATTEMPTS = 2


def _camo_worker_loop(q):
    """1 thread sở hữu 1 Camoufox + 1 page, tái sử dụng qua nhiều token."""
    launch_error = None
    try:
        from camoufox.sync_api import Camoufox
    except Exception as exc:  # pragma: no cover
        launch_error = RuntimeError(
            "Chưa cài camoufox/playwright. Chạy: pip install 'camoufox[geoip]' playwright browserforge "
            "và python3 -m camoufox fetch. Lỗi: %s" % exc
        )
        Camoufox = None

    cm = browser = page = None
    current_url = ""

    def close_browser():
        nonlocal cm, browser, page, current_url
        try:
            if cm is not None:
                cm.__exit__(None, None, None)
        except Exception:
            pass
        cm = browser = page = None
        current_url = ""

    def launch():
        nonlocal cm, browser, page, current_url
        headless = os.environ.get("FL_CAMOUFOX_HEADLESS", "").strip().lower() in ("1", "true", "yes", "on")
        cm = Camoufox(headless=headless, os=["linux"], humanize=True)
        browser = cm.__enter__()
        page = browser.new_page()
        current_url = ""
        _camo_log("mở Camoufox (worker thread)")

    while True:
        try:
            job = q.get(timeout=max(10.0, _CAMO_IDLE_TIMEOUT))
        except Exception:
            # idle -> đóng browser để trả RAM
            if browser is not None:
                _camo_log("idle %.0fs — đóng browser" % _CAMO_IDLE_TIMEOUT)
                close_browser()
            continue
        if job is None:
            close_browser()
            return
        sitekey, action, page_url, timeout, fut = job
        try:
            if launch_error is not None:
                raise launch_error
            if browser is None or page is None:
                launch()
            token = _camo_solve_on_page(browser, page, current_url, sitekey, action, page_url, timeout)
            # cập nhật current_url nếu đã navigate
            try:
                current_url = page.url or page_url
            except Exception:
                current_url = page_url
            if not fut.done():
                fut.set_result((token, None))
        except Exception as exc:
            close_browser()
            if not fut.done():
                fut.set_result((None, exc))


def _camo_solve_on_page(browser, page, current_url, sitekey, action, page_url, timeout):
    deadline = time.time() + max(25.0, float(timeout or 120.0))
    # Chỉ navigate khi sang trang/origin khác — giữ page ấm cho token sau
    if not current_url or current_url.split("#")[0] != page_url.split("#")[0]:
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=60000)
        except Exception as exc:
            _camo_log("goto lỗi: %s — vẫn thử tiếp" % exc)
        page.wait_for_timeout(1200)
    # Dọn widget/container cũ rồi tạo mới (DOM dùng chung với isolated world)
    page.evaluate("""() => {
        try {
            const b = document.getElementById('fl-ts-box'); if (b) b.remove();
            const s = document.getElementById('fl-ts-state'); if (s) s.remove();
        } catch (e) {}
    }""")
    page.evaluate("""() => {
        const d = document.createElement('div');
        d.id = 'fl-ts-box';
        d.style.cssText = 'position:fixed;left:20px;top:20px;z-index:2147483647;background:#fff;padding:8px;width:340px;height:140px;box-shadow:0 2px 10px rgba(0,0,0,.2);';
        (document.body || document.documentElement).appendChild(d);
        const s = document.createElement('div');
        s.id = 'fl-ts-state';
        s.style.cssText = 'position:fixed;left:20px;top:200px;z-index:2147483647;background:#ffe;font:12px monospace;padding:2px;max-width:400px;';
        (document.body || document.documentElement).appendChild(s);
    }""")
    code = _CAMO_PAGE_SCRIPT.replace("__SITEKEY__", json.dumps(sitekey)).replace(
        "__ACTION__", json.dumps(action if action is not None else TURNSTILE_ACTION)
    )
    page.evaluate(
        "(code) => { const s = document.createElement('script'); s.textContent = code; document.documentElement.appendChild(s); }",
        code,
    )
    click_idx = 0
    click_count = 0
    last_click = 0.0
    start = time.time()
    state = {"status": "init"}
    last_state = ""
    while time.time() < deadline:
        page.wait_for_timeout(350)
        try:
            raw = page.evaluate("() => { const e = document.getElementById('fl-ts-state'); return e ? e.textContent : ''; }")
        except Exception:
            raw = ""
        try:
            state = json.loads(raw or "{}")
        except Exception:
            state = {"status": "raw", "raw": raw}
        st = state.get("status")
        if st != last_state:
            _camo_log("state=%s" % json.dumps(state)[:160])
            last_state = st
        if st == "token" and state.get("token"):
            return str(state["token"])
        if st == "error":
            raise RuntimeError("Turnstile error: %s" % state.get("error"))
        now = time.time()
        if st in ("rendering", "pending", "raw") and now - start > 8.0 and now - last_click > 1.8:
            try:
                rect = page.evaluate("""() => {
                    const b = document.getElementById('fl-ts-box');
                    if (!b) return null;
                    const r = b.getBoundingClientRect();
                    return {x: r.x, y: r.y, w: r.width, h: r.height};
                }""")
            except Exception:
                rect = None
            if rect:
                dx, dy = _CAMO_CLICK_POINTS[click_idx % len(_CAMO_CLICK_POINTS)]
                click_idx += 1
                click_count += 1
                xx = float(rect.get("x", 20)) + dx
                yy = float(rect.get("y", 20)) + dy
                try:
                    page.mouse.move(xx, yy)
                    page.mouse.click(xx, yy)
                    _camo_log("click #%d (%.0f,%.0f) state=%s" % (click_count, xx, yy, st))
                except Exception:
                    pass
                last_click = time.time()
    raise RuntimeError("Turnstile timeout (state=%s)" % json.dumps(state)[:200])


def _camo_ensure_worker():
    global _CAMO_QUEUE, _CAMO_THREAD
    with _CAMO_WORKER_GUARD:
        if _CAMO_QUEUE is None or _CAMO_THREAD is None or not _CAMO_THREAD.is_alive():
            _CAMO_QUEUE = queue.Queue()
            _CAMO_THREAD = threading.Thread(target=_camo_worker_loop, args=(_CAMO_QUEUE,), daemon=True)
            _CAMO_THREAD.start()
        return _CAMO_QUEUE


def _camoufox_solve_token(sitekey: str, action: str = "api", host: str = "",
                page_url: str = "", timeout: float = 0.0) -> str:
    """Lấy 1 token Turnstile bằng Camoufox (browser ấm, tái sử dụng). Raise RuntimeError nếu lỗi."""
    sitekey = (sitekey or "").strip()
    if not sitekey:
        raise RuntimeError("Thiếu sitekey")
    page = (page_url or "").strip()
    if not page:
        h = (host or "").strip()
        if not h:
            raise RuntimeError("Cần host hoặc page_url")
        page = "https://%s/" % h
    try:
        total = float(timeout or os.environ.get("FL_TURNSTILE_TIMEOUT", "") or 120)
    except ValueError:
        total = 120.0
    q = _camo_ensure_worker()
    last_err = None
    with _CAMO_LOCK:
        for attempt in range(_CAMO_MAX_ATTEMPTS):
            fut = Future()
            q.put((sitekey, action if action is not None else TURNSTILE_ACTION, page, total, fut))
            try:
                tok, err = fut.result(timeout=total + 180)
            except Exception as exc:
                tok, err = None, exc
            if tok:
                return str(tok)
            last_err = err
            _camo_log("attempt %d lỗi: %s" % (attempt + 1, err))
            if attempt + 1 < _CAMO_MAX_ATTEMPTS:
                time.sleep(1.0)
    raise RuntimeError(str(last_err))


def _fl_dir() -> str:
    return os.environ.get("FL_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "fl")


def _camoufox_available() -> bool:
    """Đã nhúng code local captcha; chỉ cần package camoufox được cài."""
    try:
        import importlib.util
        return importlib.util.find_spec("camoufox") is not None
    except Exception:
        return False


def _patchright_available() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("patchright") is not None
    except Exception:
        return False


class _PatchrightTurnstile:
    """Giải Turnstile theo Theyka/Turnstile-Solver (GitHub ~1k★, MIT-style repo):
    patchright (Chromium stealth) + Chrome thật, chèn widget vào đúng origin trang đích
    bằng route fulfill rồi bấm checkbox, đọc input[name=cf-turnstile-response].
    """

    HTML = (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async></script>'
        '</head><body><div class="cf-turnstile" data-sitekey="{sitekey}"{action}></div></body></html>'
    )

    def __init__(self, timeout: float = 60.0, headless: bool = False, hidden: bool = True,
                 spoof: str = "win", use_warp: bool = True):
        self.timeout = float(timeout)
        self.headless = bool(headless)
        self.hidden = bool(hidden) and not self.headless
        self.spoof = _spoof_mode(spoof)
        self.use_warp = bool(use_warp)
        self.last_ms = 0.0
        self.last_error = ""
        self.last_diag: dict = {}

    def solve(self, sitekey: str, siteurl: str, action: str = "", proxy: str | None = None, timeout: float | None = None) -> str:
        t0 = time.perf_counter()
        self.last_error = ""
        self.last_diag = {}
        try:
            from patchright.sync_api import sync_playwright
        except ImportError as e:
            raise RuntimeError("Chưa cài patchright — chạy: pip install patchright") from e

        target = str(siteurl or "").strip()
        if "://" not in target:
            target = "https://" + target
        if not target.endswith("/"):
            target += "/"
        action = action or ""
        html = self.HTML.format(sitekey=sitekey, action=(f' data-action="{action}"' if action else ""))

        args = ["--window-size=1280,900", "--mute-audio"]
        if os.name != "nt":
            args += [
                "--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--disable-extensions", "--no-first-run", "--disable-background-networking",
                "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding", "--disable-features=CalculateNativeWinOcclusion",
            ]
            args += _lowmem_linux_args()
            if _lowmem_on():
                args += ["--js-flags=--max-old-space-size=128 --max-semi-space-size=8"]
        if self.hidden:
            args += ["--window-position=-32000,-32000", "--window-size=1280,900"]
        launch_kw: dict = {"headless": self.headless, "args": args}
        try:
            if _find_chrome_exe():
                launch_kw["channel"] = "chrome"
        except Exception:
            pass
        px = proxy
        if not px and self.use_warp and os.name != "nt" and _lowmem_on():
            # Cung duong egress WARP nhu nodriver (tranh AWS datacenter IP)
            try:
                from . import warp as _warp

                px = _warp.ensure_warp()
            except Exception:  # noqa: BLE001
                px = None
        if px:
            try:
                pu = urlparse(px if "://" in px else "http://" + px)
                pcfg: dict = {"server": f"{pu.scheme}://{pu.hostname}" + (f":{pu.port}" if pu.port else "")}
                if pu.username:
                    pcfg["username"] = pu.username
                if pu.password:
                    pcfg["password"] = pu.password
                launch_kw["proxy"] = pcfg
            except Exception:
                pass

        t_total = float(timeout or self.timeout)
        pw = browser = page = None
        token = ""
        console_msgs: list[str] = []
        page_errors: list[str] = []
        net_log: list[dict] = []
        net_resps: list[tuple[dict, object]] = []
        req_log: list[dict] = []
        failed_log: list[str] = []
        t_start = time.perf_counter()

        def _elapsed() -> float:
            return round(time.perf_counter() - t_start, 1)

        def _snapshot() -> dict:
            d: dict = {}
            try:
                d["url"] = page.url
                d["title"] = page.title()
                d["turnstile_js"] = page.evaluate("typeof window.turnstile")
                d["vis"] = page.evaluate("document.visibilityState + '|' + document.hasFocus()")
                d["body_text"] = (page.inner_text("body") or "")[:400]
                d["frames"] = [f.url[:180] for f in page.frames if f.url and f.url != "about:blank"][:8]
                el = page.query_selector("[name=cf-turnstile-response]")
                d["has_response_input"] = bool(el)
                d["response_value_len"] = len((el.get_attribute("value") or "").strip()) if el else 0
                w = page.query_selector(".cf-turnstile")
                d["widget_html"] = (w.inner_html() if w else "")[:600]
                d["widget_box"] = w.bounding_box() if w else None
                d["console"] = console_msgs[-12:]
                d["page_errors"] = page_errors[-6:]
                d["net"] = net_log[-24:]
                d["requests"] = req_log[-40:]
                d["failed"] = failed_log[-12:]
                bodies = []
                for meta, resp in net_resps[-10:]:
                    try:
                        txt = (resp.text() or "")[:260]
                    except Exception as e:  # noqa: BLE001
                        txt = f"<{type(e).__name__}: {e}>"[:120]
                    bodies.append({**meta, "body": txt})
                d["bodies"] = bodies
                shot = page.screenshot(type="jpeg", quality=35)
                import base64 as _b64

                d["shot_jpeg_b64"] = _b64.b64encode(shot).decode("ascii")
                d["shot_bytes"] = len(shot)
            except Exception as e:  # noqa: BLE001
                d["snap_err"] = f"{type(e).__name__}: {e}"[:200]
            return d

        try:
            pw = sync_playwright().start()
            browser = pw.chromium.launch(**launch_kw)
            init_js = ""
            ua_win = ""
            if self.spoof != "off":
                if self.spoof == "win":
                    try:
                        ver = str(browser.version or "").strip()
                    except Exception:  # noqa: BLE001
                        ver = ""
                    if ver and ver[0].isdigit():
                        ua_win = (
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/" + ver + " Safari/537.36"
                        )
                    else:
                        ua_win = _SPOOF_UA_WIN_FALLBACK
                init_js = _spoof_js(self.spoof, ua_win)
            # Render free 0.1 CPU: thu nhỏ cửa sổ + tắt animation (spinner) để đỡ rasterize phần mềm
            ctx_kw: dict = {"viewport": {"width": 480, "height": 260}}
            if self.spoof == "win" and ua_win:
                ctx_kw["user_agent"] = ua_win
                ctx_kw["locale"] = "en-US"
            context = browser.new_context(**ctx_kw)
            page = context.new_page()
            if init_js:
                try:
                    page.add_init_script(init_js)
                except Exception:  # noqa: BLE001
                    pass
            try:
                page.emulate_media(reduced_motion="reduce")
            except Exception:
                pass
            page.on("console", lambda m: console_msgs.append(f"{m.type}: {(m.text or '')[:200]}"))
            page.on("pageerror", lambda e: page_errors.append(str(e)[:200]))
            page.on("requestfailed", lambda r: failed_log.append(f"{r.url[:150]} :: {r.failure}"))

            def _on_request(r):
                u = r.url or ""
                if "challenges.cloudflare.com" in u or "tikfollowers" in u:
                    req_log.append({"t": _elapsed(), "m": r.method, "rt": r.resource_type, "u": u[:170]})

            def _on_response(resp):
                u = resp.url or ""
                if "challenges.cloudflare.com" in u or "turnstile" in u:
                    meta = {"t": _elapsed(), "s": resp.status, "u": u[:170]}
                    net_log.append(meta)
                    low = u.lower()
                    if any(k in low for k in ("/pat/", "/di/", "/fo/", "/turnstile/v0/g/")):
                        net_resps.append((meta, resp))

            page.on("request", _on_request)
            page.on("response", _on_response)
            page.route(
                target,
                lambda route: route.fulfill(body=html, status=200, content_type="text/html; charset=utf-8"),
            )
            t_nav = time.perf_counter()
            page.goto(target, timeout=max(15000, int(t_total * 1000)))
            self.last_diag["nav_ms"] = round((time.perf_counter() - t_nav) * 1000.0, 1)
            deadline = time.time() + t_total
            attempt = 0
            while time.time() < deadline:
                if STOP.is_set():
                    raise _Stopped("Đã dừng")
                try:
                    el = page.query_selector("[name=cf-turnstile-response]")
                    if el:
                        token = (el.get_attribute("value") or "").strip()
                        if token:
                            break
                    if attempt % 3 == 0:
                        try:
                            page.click("//div[@class='cf-turnstile']", timeout=2500)
                        except Exception:
                            pass
                except Exception:
                    pass
                attempt += 1
                STOP.wait(0.6)
            self.last_diag["attempts"] = attempt
            if not token:
                self.last_diag["snapshot"] = _snapshot()
                raise RuntimeError("Hết thời gian, không lấy được token Turnstile (patchright)")
            return token
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            raise
        finally:
            self.last_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            try:
                if pw is not None:
                    pw.stop()
            except Exception:
                pass


# ── RELAY: giải Turnstile trên máy operator (IP nhà) qua cloudflared tunnel ───
# Render (IP datacenter) bị Turnstile trả 600010; máy operator giải bằng Chrome
# thật rồi trả token qua tunnel. Token Turnstile KHÔNG gắn IP. Địa chỉ relay nằm
# ở relay.json trên nhánh `relay` của repo (raw.githubusercontent, public).
_RELAY_POINTER_URL = "https://raw.githubusercontent.com/NamhoangAz/tiktok-boost-bot/relay/relay.json"
_RELAY_POINTER_TTL = 15.0
_RELAY_HEALTH_TTL = 4.0
_RELAY_NEG_TTL = 10.0
_RELAY_LOCK = threading.Lock()
_RELAY_CACHE: dict = {"url": "", "fetched": 0.0, "err": "", "alive": False, "alive_ts": 0.0}


def _relay_pointer_url() -> str:
    return (os.getenv("TIK_RELAY_POINTER") or _RELAY_POINTER_URL).strip()


def _relay_pointer(force: bool = False) -> dict:
    """Đọc relay.json (cache 15s). Trả {"url","fetched"} hoặc {"err"}."""
    now = time.time()
    if not force:
        with _RELAY_LOCK:
            if _RELAY_CACHE["fetched"] and now - float(_RELAY_CACHE["fetched"]) < _RELAY_POINTER_TTL:
                if _RELAY_CACHE["url"]:
                    return {"url": _RELAY_CACHE["url"], "fetched": _RELAY_CACHE["fetched"], "err": ""}
                return {"err": _RELAY_CACHE["err"]}
    u = _relay_pointer_url()
    sep = "&" if "?" in u else "?"
    url = ""
    err = ""
    try:
        # ?t=... phá cache CDN của raw.githubusercontent (max-age ~300s)
        r = requests.get(f"{u}{sep}t={int(now)}", timeout=(3.0, 5.0), headers={"cache-control": "no-cache"})
        if r.ok:
            d = r.json()
            cand = str((d or {}).get("url") or "").strip().rstrip("/")
            if cand.startswith("https://") or cand.startswith("http://"):
                url = cand
            else:
                err = "relay.json thiếu url"
        else:
            err = f"relay.json HTTP {r.status_code}"
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"[:200]
    with _RELAY_LOCK:
        _RELAY_CACHE.update({"url": url, "fetched": time.time(), "err": err})
    return {"url": url, "fetched": _RELAY_CACHE["fetched"]} if url else {"err": err}


def _relay_url(explicit: str = "") -> str:
    u = (explicit or os.getenv("RELAY_URL") or "").strip().rstrip("/")
    if u:
        return u
    return str(_relay_pointer().get("url") or "")


def _relay_probe_health(url: str, timeout: float = 2.5) -> bool:
    if not url:
        return False
    try:
        r = requests.get(url + "/health", timeout=(2.0, timeout), headers={"cache-control": "no-cache"})
        head = (r.text or "")[:400]
        # relay cũ (token_relay.py -> tik-token-relay) hoặc swarm gateway (swarm_gateway.py -> tik-swarm-gateway)
        return bool(r.ok and ("tik-token-relay" in head or "tik-swarm-gateway" in head))
    except Exception:  # noqa: BLE001
        return False


def _relay_alive(explicit: str = "") -> bool:
    """Relay có sống không (health cache: sống 4s / chết 10s; chết thì đọc lại pointer ngay)."""
    if explicit or os.getenv("RELAY_URL"):
        return _relay_probe_health((explicit or os.getenv("RELAY_URL") or "").strip().rstrip("/"))
    now = time.time()
    with _RELAY_LOCK:
        age = now - float(_RELAY_CACHE.get("alive_ts") or 0.0)
        alive = bool(_RELAY_CACHE.get("alive"))
        if age < (_RELAY_HEALTH_TTL if alive else _RELAY_NEG_TTL):
            return alive
    url = _relay_url()
    ok = _relay_probe_health(url)
    if not ok:
        # pointer có thể vừa đổi URL sau khi operator bật lại tunnel
        p = _relay_pointer(force=True)
        u2 = str(p.get("url") or "")
        if u2 and u2 != url:
            ok = _relay_probe_health(u2)
    with _RELAY_LOCK:
        _RELAY_CACHE["alive"] = ok
        _RELAY_CACHE["alive_ts"] = time.time()
    return ok


def _swarm_url() -> str:
    return (os.getenv("TIK_SWARM_URL") or "").strip().rstrip("/")


def _swarm_alive(url: str = "", timeout: float = 2.5) -> bool:
    """Swarm gateway (scripts/swarm_gateway.py) có sống không — health trả service tik-swarm-gateway."""
    u = (url or _swarm_url()).strip().rstrip("/")
    if not u:
        return False
    try:
        r = requests.get(u + "/healthz", timeout=(2.0, timeout), headers={"cache-control": "no-cache"})
        return bool(r.ok and "tik-swarm" in (r.text or "")[:600])
    except Exception:  # noqa: BLE001
        return False


class TurnstileSolver:
    """Chọn backend giải Turnstile: CapMonster / EzSolver / Camoufox / patchright (Theyka) / Chrome nodriver / relay / swarm."""

    def __init__(
        self,
        mode: str = "auto",
        capmonster_key: str = "",
        ezsolver_url: str = "",
        timeout: float = 60.0,
        headless: bool = False,
        hidden: bool = True,
        workers: int = 0,
        spoof: str = "win",
        use_warp: bool = True,
        proxy: str | None = None,
    ):
        self.timeout = float(timeout)
        self.headless = bool(headless)
        self.hidden = bool(hidden)
        self.spoof = _spoof_mode(spoof)
        self.use_warp = bool(use_warp)
        # Proxy mặc định cho mọi lần solve (vd env TIK_PROXY trên Render); call-site truyền proxy riêng thì ghi đè
        self.proxy = proxy or env_proxy()
        w = int(workers or 0)
        self.workers = w if w > 0 else _auto_turnstile_workers()
        self.capmonster_key = (capmonster_key or "").strip()
        self.ezsolver_url = (ezsolver_url or "").strip().rstrip("/")
        self.relay_url = (os.getenv("RELAY_URL") or "").strip().rstrip("/")
        self.swarm_url = _swarm_url()
        self._local: _LocalEzTurnstile | None = None
        self._gh: _PatchrightTurnstile | None = None
        self.last_ms = 0.0
        self.last_diag: dict = {}
        self.requested_mode = (mode or "auto").strip().lower()
        self.backend = self._pick_backend(self.requested_mode)
        # Mỗi lần giải patchright mở 1 Chromium (~250-350MB RAM): xếp hàng theo workers
        # để nhiều provider cùng gọi human_check không OOM instance 512MB (Render free).
        self._solve_sem = threading.Semaphore(max(1, int(self.workers or 1)))

    def _pick_backend(self, mode: str) -> str:
        if mode == "off":
            return "off"
        if mode in ("relay", "token-relay"):
            return "relay"
        if mode in ("swarm", "swarm-gateway", "gateway"):
            if not self.swarm_url:
                raise RuntimeError("--turnstile swarm cần TIK_SWARM_URL (vd https://xxx.trycloudflare.com)")
            return "swarm"
        if mode == "capmonster":
            if not self.capmonster_key:
                raise RuntimeError("--turnstile capmonster cần CAPMONSTER_API_KEY (hoặc --capmonster-key)")
            return "capmonster"
        if mode == "camoufox":
            return "camoufox"
        if mode == "ez":
            return "ez-local"
        if mode == "ez-service":
            if not self.ezsolver_url:
                raise RuntimeError("--turnstile ez-service cần --ezsolver-url hoặc biến EZSOLVER_URL")
            return "ez-service"
        if mode in ("patchright", "theyka", "github"):
            if not _patchright_available():
                raise RuntimeError("--turnstile patchright cần: pip install patchright")
            return "patchright"
        # auto: ưu tiên key CapMonster nếu có, rồi EzSolver service đang chạy, Camoufox,
        # patchright (Theyka/Turnstile-Solver) rồi mới tới Chrome nodriver local.
        if self.capmonster_key:
            return "capmonster"
        if self.ezsolver_url and self._ez_service_alive():
            return "ez-service"
        # Relay trên máy operator (IP nhà) — chỉ ưu tiên khi không chạy trên máy
        # operator (Windows auto vẫn giải local như cũ); Linux/Render đọc relay.json.
        if os.name != "nt" and _relay_alive(self.relay_url):
            return "relay"
        # Swarm gateway (scripts/swarm_gateway.py) — cũng chạy trên máy operator (IP nhà).
        if os.name != "nt" and self.swarm_url and _swarm_alive(self.swarm_url):
            return "swarm"
        if _camoufox_available():
            return "camoufox"
        # Linux lowmem (Render free 512MB): nodriver khong co tien trinh node driver (~110MB)
        # nhu patchright -> chiu duoc memory.max lau hon, du thoi gian giai tren 0.15 CPU.
        if os.name != "nt" and _lowmem_on():
            try:
                import nodriver  # noqa: F401

                return "ez-local"
            except Exception:  # noqa: BLE001
                pass
        if _patchright_available():
            return "patchright"
        return "ez-local"

    def _ez_service_alive(self) -> bool:
        try:
            return requests.get(self.ezsolver_url + "/health", timeout=1.5).ok
        except Exception:
            return False

    @property
    def enabled(self) -> bool:
        return self.backend != "off"

    def describe(self) -> str:
        if self.backend == "ez-local":
            return f"EzSolver local (Chrome/nodriver, {self.workers} cửa sổ ẩn)"
        if self.backend == "camoufox":
            return "Camoufox local (nhúng trong tik.py — Firefox anti-detect, browser ấm)"
        if self.backend == "patchright":
            return "Theyka/Turnstile-Solver (patchright + Chrome thật, chèn widget theo origin)"
        if self.backend == "relay":
            return f"Relay Turnstile từ máy operator ({self.relay_url or _relay_url() or 'chưa có relay.json'})"
        if self.backend == "swarm":
            return f"Swarm gateway (nodriver Chrome, {self.swarm_url or _swarm_url() or 'chưa có TIK_SWARM_URL'})"
        return {
            "off": "tắt",
            "capmonster": "CapMonster Cloud",
            "ez-service": f"EzSolver service ({self.ezsolver_url})",
        }.get(self.backend, self.backend)

    def solve(self, sitekey: str, siteurl: str, action: str = TURNSTILE_ACTION, proxy: str | None = None, timeout: float | None = None) -> str:
        if not self.enabled:
            raise RuntimeError("Turnstile solver đang tắt (--turnstile off)")
        if not _is_turnstile_sitekey(sitekey):
            raise RuntimeError(f"sitekey Turnstile không hợp lệ: {sitekey!r}")
        if proxy is None:
            proxy = self.proxy
        self.last_ms = 0.0
        if self.backend == "patchright":
            if self._gh is None:
                self._gh = _PatchrightTurnstile(
                    timeout=self.timeout,
                    headless=self.headless,
                    hidden=self.hidden,
                    spoof=self.spoof,
                    use_warp=self.use_warp,
                )
            with self._solve_sem:
                try:
                    tok = self._gh.solve(sitekey, siteurl, action, proxy=proxy, timeout=float(timeout or self.timeout))
                finally:
                    self.last_ms = float(getattr(self._gh, "last_ms", 0.0) or 0.0)
            return tok
        if self.backend == "camoufox":
            try:
                return self._solve_camoufox(sitekey, siteurl, action)
            finally:
                self.last_ms = float(getattr(self, "_camo_last_ms", 0.0) or 0.0)
        if self.backend == "capmonster":
            t0 = time.perf_counter()
            try:
                return self._solve_capmonster(sitekey, siteurl, action, proxy)
            finally:
                self.last_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if self.backend == "relay":
            t0 = time.perf_counter()
            try:
                tok = self._solve_relay(sitekey, siteurl, action, float(timeout or self.timeout))
                self.last_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                return tok
            except Exception as e:  # noqa: BLE001
                if self.requested_mode != "auto":
                    raise
                # Relay chết giữa chừng (operator tắt máy): rơi về Chrome local như auto cũ
                self.last_diag = {"relay_err": f"{type(e).__name__}: {e}"[:400]}
                self.backend = "ez-local"
        if self.backend == "swarm":
            t0 = time.perf_counter()
            try:
                tok = self._solve_swarm(sitekey, siteurl, action, float(timeout or self.timeout))
                self.last_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                return tok
            except Exception as e:  # noqa: BLE001
                if self.requested_mode != "auto":
                    raise
                # Swarm gateway chết giữa chừng: rơi về Chrome local như relay
                self.last_diag = {"swarm_err": f"{type(e).__name__}: {e}"[:400]}
                self.backend = "ez-local"
        if self.backend == "ez-service":
            try:
                t0 = time.perf_counter()
                tok = self._solve_ez_service(sitekey, siteurl)
                self.last_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                return tok
            except Exception:
                if self.requested_mode != "auto":
                    raise
                # Service lỗi/chết giữa chừng: tự chuyển sang Chrome local để không gãy luồng
                self.backend = "ez-local"
        if self._local is None:
            self._local = _LocalEzTurnstile(
                timeout=self.timeout,
                headless=self.headless,
                hidden=self.hidden,
                workers=self.workers,
                spoof=self.spoof,
                use_warp=self.use_warp,
            )
        t0 = time.perf_counter()
        try:
            # Timeout theo tung lan goi (bg test co the dat to ngan hon self.timeout)
            return self._local.solve(sitekey, siteurl, action, float(timeout or self.timeout))
        finally:
            self.last_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    def fetch_token(self, siteurl: str, timeout: float | None = None) -> dict | None:
        if self.enabled and self.backend in ("relay", "swarm"):
            # /api/token?scope=tools lấy bằng Chrome máy operator (IP nhà, cookie thật)
            t = float(timeout or min(self.timeout, 20.0))
            try:
                base = self.swarm_url if self.backend == "swarm" else ""
                return self._relay_post("/token", {"siteurl": siteurl, "timeout": t}, t + 25.0, base=base)
            except Exception:  # noqa: BLE001
                return None
        if not self.enabled or self.backend in ("capmonster", "camoufox", "patchright"):
            return None
        if self.backend == "ez-service" and self.requested_mode != "auto":
            return None
        if self._local is None:
            self._local = _LocalEzTurnstile(
                timeout=self.timeout,
                headless=self.headless,
                hidden=self.hidden,
                workers=self.workers,
                spoof=self.spoof,
                use_warp=self.use_warp,
            )
        return self._local.fetch_api_token(siteurl, float(timeout or min(self.timeout, 20.0)))

    def fetch_api(
        self,
        siteurl: str,
        path: str,
        payload: dict | None = None,
        method: str = "POST",
        headers: dict | None = None,
        referrer: str = "",
        timeout: float | None = None,
    ) -> dict | None:
        if self.enabled and self.backend in ("relay", "swarm"):
            # POST API same-origin bằng Chrome máy operator (kèm cookie + x-request-token + x-human-check)
            t = float(timeout or min(self.timeout, 20.0))
            try:
                base = self.swarm_url if self.backend == "swarm" else ""
                return self._relay_post(
                    "/api",
                    {
                        "siteurl": siteurl,
                        "path": path,
                        "payload": payload,
                        "method": method,
                        "headers": headers or {},
                        "referrer": referrer or "",
                        "timeout": t,
                    },
                    t + 25.0,
                    base=base,
                )
            except Exception:  # noqa: BLE001
                return None
        if not self.enabled or self.backend in ("capmonster", "camoufox", "patchright"):
            return None
        if self.backend == "ez-service" and self.requested_mode != "auto":
            return None
        if self._local is None:
            self._local = _LocalEzTurnstile(
                timeout=self.timeout,
                headless=self.headless,
                hidden=self.hidden,
                workers=self.workers,
                spoof=self.spoof,
                use_warp=self.use_warp,
            )
        return self._local.fetch_api(
            siteurl,
            path,
            payload=payload,
            method=method,
            headers=headers,
            referrer=referrer,
            timeout=float(timeout or min(self.timeout, 20.0)),
        )

    def _solve_camoufox(self, sitekey: str, siteurl: str, action: str = TURNSTILE_ACTION) -> str:
        # Code local captcha (Camoufox) đã nhúng thẳng trong file này.
        host = urlparse(siteurl).netloc
        t0 = time.perf_counter()
        try:
            return _camoufox_solve_token(
                sitekey, action if action is not None else TURNSTILE_ACTION, host=host, page_url=siteurl, timeout=self.timeout
            )
        finally:
            self._camo_last_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    def _solve_ez_service(self, sitekey: str, siteurl: str) -> str:
        if not self.ezsolver_url:
            raise RuntimeError("Chưa cấu hình EZSOLVER_URL (mặc định http://127.0.0.1:8191)")
        try:
            r = requests.post(
                self.ezsolver_url + "/solve",
                json={"sitekey": sitekey, "siteurl": siteurl, "timeout": int(self.timeout)},
                timeout=self.timeout + 25,
            )
        except requests.RequestException as e:
            raise RuntimeError(f"EzSolver service không phản hồi: {e}") from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if not r.ok or not isinstance(data, dict) or data.get("error") or not data.get("token"):
            raise RuntimeError(f"EzSolver service lỗi: {(data or {}).get('error') or r.status_code}")
        return str(data["token"])

    # ── Relay (máy operator) ────────────────────────────────────────────────
    def _relay_base(self) -> str:
        return (self.relay_url or _relay_url()).strip().rstrip("/")

    def _relay_post(self, path: str, payload: dict, timeout: float, base: str = "") -> dict:
        base = (base or self._relay_base()).strip().rstrip("/")
        if not base:
            raise RuntimeError("Chưa có relay: relay.json trống hoặc RELAY_URL chưa đặt")
        try:
            r = requests.post(base + path, json=payload, timeout=(5.0, float(timeout)))
        except requests.RequestException as e:
            raise RuntimeError(f"Relay không phản hồi ({base}{path}): {e}") from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if not r.ok or not isinstance(data, dict) or data.get("error") or (path == "/solve" and data.get("ok") is False):
            raise RuntimeError(f"Relay lỗi ({path}): {(data or {}).get('error') or r.status_code}")
        return data

    def _solve_relay(self, sitekey: str, siteurl: str, action: str, timeout: float) -> str:
        tmo = int(max(10.0, min(180.0, float(timeout or self.timeout))))
        d = self._relay_post(
            "/solve",
            {"sitekey": sitekey, "siteurl": siteurl, "action": action or TURNSTILE_ACTION, "timeout": tmo},
            tmo + 40.0,
        )
        tok = str(d.get("token") or "")
        if not tok:
            raise RuntimeError("Relay trả token rỗng")
        self.last_diag = {"relay": {"base": self._relay_base(), "ms": d.get("ms"), "diag": d.get("diag")}}
        return tok

    # ── Swarm gateway (scripts/swarm_gateway.py) ────────────────────────────
    def _solve_swarm(self, sitekey: str, siteurl: str, action: str, timeout: float) -> str:
        base = (self.swarm_url or _swarm_url()).strip().rstrip("/")
        if not base:
            raise RuntimeError("Chưa cấu hình TIK_SWARM_URL")
        tmo = int(max(10.0, min(180.0, float(timeout or self.timeout))))
        try:
            r = requests.post(
                base + "/v1/turnstile/solve",
                json={
                    "site_url": siteurl,
                    "site_key": sitekey,
                    "action": action or TURNSTILE_ACTION,
                    "timeout_s": tmo,
                },
                timeout=(5.0, tmo + 40.0),
            )
        except requests.RequestException as e:
            raise RuntimeError(f"Swarm gateway không phản hồi ({base}): {e}") from e
        try:
            d = r.json()
        except ValueError:
            d = {}
        if not r.ok or not isinstance(d, dict) or not d.get("ok") or not d.get("token"):
            err = (d or {}).get("error") if isinstance(d, dict) else ""
            raise RuntimeError(f"Swarm lỗi: {err or (str(d)[:200] if d else r.status_code)}")
        tok = str(d.get("token") or "")
        if not tok:
            raise RuntimeError("Swarm trả token rỗng")
        self.last_diag = {"swarm": {"base": base, "ms": d.get("elapsed_ms"), "strategy": d.get("strategy")}}
        return tok

    def _solve_capmonster(self, sitekey: str, siteurl: str, action: str, proxy: str | None) -> str:
        try:
            from capmonstercloudclient import CapMonsterClient, ClientOptions
            from capmonstercloudclient.requests import TurnstileRequest
        except ImportError as e:
            raise RuntimeError("Chưa cài capmonstercloudclient: pip install capmonstercloudclient") from e
        kwargs: dict = {"websiteURL": siteurl, "websiteKey": sitekey}
        if action:
            kwargs["pageAction"] = action
        if proxy:
            try:
                from urllib.parse import urlparse
                from capmonstercloudclient.requests.proxy_info import ProxyInfo

                u = urlparse(proxy)
                kwargs["proxy"] = ProxyInfo(
                    proxyType=(u.scheme or "http"),
                    proxyAddress=u.hostname or "",
                    proxyPort=int(u.port or 80),
                    proxyLogin=u.username or "",
                    proxyPassword=u.password or "",
                )
            except Exception as e:
                raise RuntimeError(f"Proxy cho CapMonster không hợp lệ: {e}") from e
        try:
            req = TurnstileRequest(**kwargs)
            client = CapMonsterClient(
                options=ClientOptions(api_key=self.capmonster_key, client_timeout=max(30.0, self.timeout))
            )
            res = asyncio.run(client.solve_captcha(req))
            token = str((res or {}).get("token") or (res or {}).get("gRecaptchaResponse") or "")
        except Exception as e:
            raise RuntimeError(f"CapMonster không giải được Turnstile: {e}") from e
        if not token:
            raise RuntimeError("CapMonster trả về token rỗng")
        return token

    def close(self):
        if self._local is not None:
            try:
                self._local.close()
            except Exception:
                pass
            self._local = None


def _load_token_cache() -> dict:
    try:
        with open(TOKEN_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_token_cache_entry(key: str, entry: dict | None) -> None:
    """Lưu token + cooldown /api/token ra đĩa để lần chạy sau không đốt lại rate limit."""
    with TOKEN_CACHE_LOCK:
        data = _load_token_cache()
        if entry is None:
            data.pop(key, None)
        else:
            data[key] = entry
        try:
            tmp = f"{TOKEN_CACHE_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, TOKEN_CACHE_FILE)
        except Exception:
            pass


class Endpoint:
    """Một phiên làm việc độc lập (có thể gắn proxy, cookie và token riêng)."""

    def __init__(
        self,
        base: str,
        token: str = "",
        cookie: str = "",
        proxy: str | None = None,
        pool: int = 64,
        timeout: int = 14,
        default_referer: str = "/free-tiktok-followers",
        hc_solver: "TurnstileSolver | None" = None,
    ):
        self.base, self.timeout = base.rstrip("/"), timeout
        # Proxy egress: ưu tiên proxy riêng của account; trống thì lấy env TIK_PROXY (Render env)
        self.proxy = proxy or env_proxy()
        self.hc_solver = hc_solver
        self.s = requests.Session()
        self.s.trust_env = False
        self.s.headers.update(HEADERS)
        self.s.headers.update(origin=self.base, referer=self.base + default_referer)
        if cookie.strip():
            self.s.headers["cookie"] = cookie.strip()
        if self.proxy:
            self.s.proxies.update({"http": self.proxy, "https": self.proxy})
        ad = HTTPAdapter(pool_connections=pool, pool_maxsize=pool, max_retries=0)
        self.s.mount("https://", ad)
        self.s.mount("http://", ad)
        self._tok = (token or "").strip() or None
        self._deadline = 0.0
        self._tok_cool_until = 0.0
        self._tok_cool_reason = ""
        self._lock = threading.Lock()
        self.cool_until = 0.0
        self.err_streak = 0
        self.hc_sitekey = ""
        self.hc_page = self.base + default_referer
        self._tok_fail_level = 0
        self._auth_cookies: dict[str, str] = {}
        self._tok_cache_key = f"{self.base}|{self.proxy or ''}"
        self._load_cached_token()

    def _persist_tok_cache(self, clear_token: bool = False) -> None:
        entry = {
            "token": "" if clear_token else (self._tok or ""),
            "expires_at": 0.0 if clear_token else float(self._deadline or 0.0),
            "sitekey": self.hc_sitekey,
            "cookies": dict(self._auth_cookies),
            "cool_until": float(self._tok_cool_until or 0.0),
            "cool_reason": self._tok_cool_reason or "",
            "fail_level": int(self._tok_fail_level or 0),
            "saved_at": time.time(),
        }
        _save_token_cache_entry(self._tok_cache_key, entry)

    def _load_cached_token(self) -> None:
        data = _load_token_cache()
        d = data.get(self._tok_cache_key)
        if not isinstance(d, dict):
            return
        now = time.time()
        try:
            self._tok_fail_level = int(d.get("fail_level") or 0)
        except Exception:
            self._tok_fail_level = 0
        try:
            cool_until = float(d.get("cool_until") or 0.0)
        except Exception:
            cool_until = 0.0
        if cool_until > now:
            self._tok_cool_until = cool_until
            self._tok_cool_reason = str(d.get("cool_reason") or "Chờ gỡ hạn chế token")
        tok = str(d.get("token") or "").strip()
        try:
            exp = float(d.get("expires_at") or 0.0)
        except Exception:
            exp = 0.0
        if tok and exp > now + 20.0:
            self._tok = tok
            self._deadline = exp
            sk = str(d.get("sitekey") or "")
            if _is_turnstile_sitekey(sk):
                self.hc_sitekey = sk
            cks = d.get("cookies")
            if isinstance(cks, dict) and cks:
                self._auth_cookies = {str(k): str(v) for k, v in cks.items() if k and v}
                self._apply_browser_cookies(self._auth_cookies)

    def _note_human_check(self, headers) -> str:
        v = str(headers.get("x-human-check") or "").strip()
        if _is_turnstile_sitekey(v):
            self.hc_sitekey = v
            return v
        return ""

    @staticmethod
    def _looks_like_cf_block(r) -> bool:
        if r.status_code != 403:
            return False
        ctype = str(r.headers.get("content-type") or "").lower()
        if "json" in ctype:
            return False
        low = (r.text or "").lower()
        return bool(
            "cloudflare" in str(r.headers.get("server") or "").lower()
            or r.headers.get("cf-mitigated")
            or "<html" in low
            or "just a moment" in low
            or "you have been blocked" in low
            or "cf-chl" in low
        )

    @staticmethod
    def _retry_after(r, default: float = 5.0) -> float:
        try:
            v = float(str(r.headers.get("retry-after") or "").strip())
            if v > 0:
                return min(v, 120.0)
        except Exception:
            pass
        return default

    def _apply_browser_cookies(self, cookies: dict) -> None:
        host = (urlparse(self.base).hostname or "").lower()
        if not host:
            return
        for name, value in (cookies or {}).items():
            if not name or not value:
                continue
            self._auth_cookies[str(name)] = str(value)
            for c in list(self.s.cookies):
                if c.name == name and (c.domain or "").lstrip(".").lower() == host:
                    try:
                        self.s.cookies.clear(c.domain, c.path, c.name)
                    except KeyError:
                        pass
            self.s.cookies.set(name, str(value), domain=host, path="/api")

    def _token_via_browser(self) -> tuple[str, str, float]:
        solver = self.hc_solver
        if self.proxy or solver is None or not solver.enabled:
            return "", "", 0.0
        fn = getattr(solver, "fetch_token", None)
        if fn is None:
            return "", "", 0.0
        try:
            info = fn(self.hc_page, timeout=min(self.timeout, 20.0))
        except Exception as e:
            return "", f"Chrome: {e}", 0.0
        if not isinstance(info, dict) or not info:
            return "", "", 0.0
        status = int(info.get("status") or 0)
        if status == 0 and info.get("error"):
            return "", f"Chrome fetch: {info.get('error')}", 0.0
        ct = str(info.get("content_type") or "").lower()
        server = str(info.get("server") or "").lower()
        body = str(info.get("body") or "")
        low = body.lower()
        self._note_human_check(
            {
                "x-human-check": str(info.get("x_human_check") or ""),
                "content-type": ct,
                "server": server,
                "retry-after": str(info.get("retry_after") or ""),
            }
        )
        if status == 429:
            ra = 0.0
            try:
                ra = min(120.0, float(info.get("retry_after") or 0))
            except Exception:
                ra = 0.0
            return "", "HTTP 429 rate limit", ra
        if status == 403:
            if "json" not in ct and (
                "cloudflare" in server
                or "<html" in low
                or "just a moment" in low
                or "you have been blocked" in low
                or "cf-chl" in low
            ):
                raise RuntimeError(
                    "Cloudflare WAF chặn /api/token (403 HTML) — IP/IPv6 đang bị chặn; "
                    "dùng IPv4 (mặc định) hoặc proxy sạch."
                )
            return "", f"/api/token bị từ chối (403 {body[:120]})".strip(), 0.0
        if status != 200:
            return "", f"/api/token HTTP {status} {body[:120]}".strip(), 0.0
        try:
            d = json.loads(body or "{}")
        except ValueError:
            d = {}
        tok = str(d.get("token") or d.get("x_request_token") or d.get("request_token") or "").strip()
        if not tok:
            return "", "Server trả JSON nhưng không có token (Chrome)", 0.0
        self._apply_browser_cookies(info.get("cookies") or {})
        self._tok = tok
        self._deadline = time.time() + max(30.0, float(d.get("expires_in") or 1800) - 60)
        self._tok_cool_until = 0.0
        self._tok_cool_reason = ""
        self._tok_fail_level = 0
        self._persist_tok_cache()
        return tok, "", 0.0

    def token(self, bad: str | None = None) -> str:
        with self._lock:
            if self._tok and bad != self._tok and (not self._deadline or time.time() < self._deadline):
                return self._tok
            if bad == self._tok:
                self._tok = None
                self._deadline = 0.0
                self._persist_tok_cache(clear_token=True)
            now = time.time()
            if self._tok_cool_until > now:
                rem = max(1, int(self._tok_cool_until - now))
                raise RuntimeError(f"{self._tok_cool_reason or 'Chờ gỡ hạn chế token'} ({rem}s)")
            last_err = ""
            last_ra = 0.0
            waf = False
            need_requests = True
            # /api/token: Chrome thật thử đúng 1 lần; 429 là dừng ngay, không bắn thêm request trong cùng chu kỳ
            if self.hc_solver is not None and self.hc_solver.enabled and not self.proxy:
                try:
                    tok, berr, ra = self._token_via_browser()
                except RuntimeError as e:
                    waf = True
                    last_err = str(e)
                    need_requests = False
                else:
                    if tok:
                        return tok
                    if STOP.is_set():
                        raise RuntimeError("Đã dừng")
                    if berr:
                        last_err = berr
                        if ra > last_ra:
                            last_ra = ra
                        low_b = berr.lower()
                        if "429" in berr:
                            need_requests = False
                        elif "403" in berr or "waf" in low_b or "chặn /api/token" in low_b:
                            waf = True
                            need_requests = False
                        elif not (low_b.startswith("chrome") or "chưa mở được" in low_b or "bad eval" in low_b):
                            need_requests = False
            if need_requests and not STOP.is_set():
                net_tries = 0
                while True:
                    try:
                        r = self.s.get(
                            f"{self.base}/api/token",
                            params={"scope": "tools"},
                            headers={"accept": "application/json, text/plain, */*", "cache-control": "no-cache"},
                            timeout=(5.0, min(self.timeout, 10.0)),
                        )
                    except requests.RequestException as e:
                        last_err = str(e)
                        net_tries += 1
                        if self.proxy or net_tries >= 2:
                            break
                        STOP.wait(0.6 * net_tries)
                        continue
                    if r.status_code == 429:
                        last_err = "HTTP 429 rate limit"
                        last_ra = max(last_ra, self._retry_after(r, 0.0))
                        break
                    if r.status_code == 403:
                        self._note_human_check(r.headers)
                        waf = True
                        if self._looks_like_cf_block(r):
                            last_err = "Cloudflare WAF chặn /api/token (403 HTML)"
                        else:
                            try:
                                data = r.json()
                                code = str(data.get("code") or "")
                                msg = str(data.get("message") or "")
                            except Exception:
                                code, msg = "", (r.text or "")[:160]
                            last_err = f"/api/token bị từ chối (403 {code} {msg})".strip()
                        break
                    if r.status_code != 200:
                        last_err = f"HTTP {r.status_code} {((r.text or '')[:120]).strip()}".strip()
                        break
                    self._note_human_check(r.headers)
                    try:
                        d = r.json()
                    except ValueError:
                        d = {}
                    tok = str(d.get("token") or d.get("x_request_token") or d.get("request_token") or "").strip()
                    if not tok:
                        last_err = "Server trả JSON nhưng không có token"
                        break
                    self._tok = tok
                    self._deadline = time.time() + max(30.0, float(d.get("expires_in") or 1800) - 60)
                    self._tok_cool_until = 0.0
                    self._tok_cool_reason = ""
                    self._tok_fail_level = 0
                    self._persist_tok_cache()
                    return self._tok
            now = time.time()
            low_err = last_err.lower()
            if waf or "403" in low_err or "waf" in low_err:
                self._tok_fail_level = min(int(self._tok_fail_level or 0) + 1, 6)
                base_cool = 300.0 if ("403 html" in low_err or "waf" in low_err or "chặn /api/token" in low_err) else 120.0
                cool = min(1800.0, base_cool * (2 ** (self._tok_fail_level - 1))) + random.uniform(0, 15)
                reason = last_err or "Cloudflare chặn /api/token"
            elif "429" in low_err:
                self._tok_fail_level = min(int(self._tok_fail_level or 0) + 1, 6)
                cool = min(1800.0, 120.0 * (2 ** (self._tok_fail_level - 1))) + random.uniform(0, 20)
                if last_ra:
                    cool = max(cool, min(float(last_ra), 1800.0))
                reason = "HTTP 429 rate limit"
            else:
                cool = 45.0
                reason = last_err or "Không lấy được token"
            self._tok_cool_until = now + cool
            self._tok_cool_reason = reason
            self._persist_tok_cache(clear_token=True)
            raise RuntimeError(
                f"Không lấy được token ({last_err}). Kiểm tra mạng/IPv4/proxy hoặc truyền --token / TIK_TOKEN."
            )

    def human_check(self, page_url: str | None = None) -> str:
        """Giải 1 Turnstile token mới cho scope tools (token dùng 1 lần)."""
        if STOP.is_set():
            raise RuntimeError("Đã dừng")
        if not self.hc_solver or not self.hc_solver.enabled:
            return ""
        if not _is_turnstile_sitekey(self.hc_sitekey):
            return ""
        page = page_url or self.hc_page
        attempts = 1 if self.hc_solver.backend == "capmonster" else 2
        last_err: Exception | None = None
        for i in range(attempts):
            try:
                return self.hc_solver.solve(self.hc_sitekey, page, TURNSTILE_ACTION, proxy=self.proxy)
            except Exception as e:
                last_err = e
                if STOP.is_set() or i + 1 >= attempts:
                    break
                STOP.wait(1.0)
        raise RuntimeError(
            f"Không giải được Turnstile human_check ({self.hc_solver.describe()}): {last_err}"
        )

    def _browser_post(
        self, path: str, payload: dict, headers: dict, page_url: str, timeout: float
    ) -> _FetchResponse | None:
        solver = self.hc_solver
        if self.proxy or solver is None or not solver.enabled:
            return None
        fn = getattr(solver, "fetch_api", None)
        if fn is None:
            return None
        try:
            info = fn(
                self.hc_page,
                path,
                payload=payload,
                method="POST",
                headers=headers,
                referrer=page_url,
                timeout=timeout,
            )
        except Exception:
            return None
        if not isinstance(info, dict) or not info:
            return None
        if int(info.get("status") or 0) <= 0:
            return None
        return _FetchResponse(info)

    def post(
        self,
        path: str,
        payload: dict,
        referer: str | None = None,
        on_request=None,
        retries: int = 1,
        timeout: float | None = None,
        extra_headers: dict[str, str] | None = None,
        allow_browser: bool = True,
    ) -> dict:
        req_timeout = self.timeout if timeout is None else timeout
        net_tries = 0
        token_retried = False
        hc_retried = False
        loops = 0
        while net_tries <= retries and loops < 8:
            loops += 1
            if STOP.is_set():
                raise RuntimeError("Đã dừng")
            tok = self.token()
            hdrs = {"x-request-token": tok}
            page_url = self.hc_page
            if referer:
                ref_path = referer if referer.startswith("/") else "/" + referer
                page_url = self.base + ref_path
                hdrs["referer"] = page_url
            if self.hc_sitekey and self.hc_solver and self.hc_solver.enabled:
                hc = self.human_check(page_url)
                if hc:
                    hdrs["x-human-check"] = hc
            if extra_headers:
                hdrs.update(extra_headers)
            # Cloudflare hiện chặn requests (429) ở cả /api/token lẫn POST API; gửi bằng Chrome thật khi có solver
            r = self._browser_post(path, payload, hdrs, page_url, req_timeout) if allow_browser else None
            if r is None:
                if STOP.is_set():
                    raise RuntimeError("Đã dừng")
                try:
                    r = self.s.post(self.base + path, json=payload, headers=hdrs, timeout=(5.0, req_timeout))
                except requests.RequestException as e:
                    if net_tries >= retries:
                        raise RuntimeError(f"Lỗi mạng: {e}") from e
                    net_tries += 1
                    STOP.wait(0.8 * net_tries)
                    continue
            if on_request:
                on_request()
            if path == "/api/process":
                _usage_inc_account(getattr(self, "acct_name", "") or "")
            try:
                body = r.json() if r.text else None
            except ValueError:
                body = None
            if r.ok:
                self.err_streak = 0
                return body or {}
            self._note_human_check(r.headers)
            if self._looks_like_cf_block(r):
                raise RuntimeError(
                    f"Cloudflare WAF chặn {path} (403 HTML) — IP/proxy đang bị chặn, thử proxy sạch hoặc IPv4."
                )
            err = ApiError(r.status_code, body, r.text)
            if err.human_check and not hc_retried:
                hc_retried = True
                if not self.hc_solver or not self.hc_solver.enabled:
                    raise RuntimeError(
                        "API yêu cầu Turnstile human_check nhưng solver đang tắt — bật --turnstile auto/ez/capmonster."
                    )
                if not _is_turnstile_sitekey(self.hc_sitekey):
                    raise RuntimeError("API yêu cầu human_check nhưng thiếu sitekey trong header X-Human-Check.")
                continue
            if err.token_bad and not token_retried:
                token_retried = True
                self.token(bad=tok)
                continue
            # Không tự retry ngay khi 5xx/503 để tránh nhân đôi request khi server đang quá tải
            if r.status_code >= 500:
                self.err_streak += 1
                if self.proxy:
                    self.cool_until = time.time() + min(180.0, 15.0 * self.err_streak)
            raise err
        raise RuntimeError("Gửi request thất bại")


class Tik:
    def __init__(
        self,
        base=BASE,
        token="",
        cookie="",
        proxies: list[str] | None = None,
        pool=64,
        timeout=14,
        provider: str = "tikfollowers",
        landings: dict[str, str] | None = None,
        hc_solver: TurnstileSolver | None = None,
    ):
        self.base, self.timeout = base.rstrip("/"), timeout
        self.provider = provider
        self.hc_solver = hc_solver
        self.provider_name = PROVIDERS.get(provider, {}).get("name", provider)
        self.landings = dict(landings or PROVIDERS.get(provider, {}).get("landings") or LANDINGS)
        proxy_list = proxies or []
        if proxy_list:
            per_pool = max(16, pool // max(1, len(proxy_list)))
            self.endpoints = [
                Endpoint(
                    base=base,
                    token=token,
                    cookie=cookie,
                    proxy=p,
                    pool=per_pool,
                    timeout=timeout,
                    default_referer=self.landings["follow"],
                    hc_solver=hc_solver,
                )
                for p in proxy_list
            ]
        else:
            self.endpoints = [
                Endpoint(
                    base=base,
                    token=token,
                    cookie=cookie,
                    proxy=None,
                    pool=pool,
                    timeout=timeout,
                    default_referer=self.landings["follow"],
                    hc_solver=hc_solver,
                )
            ]

        self.web = requests.Session()
        self.web.trust_env = False
        self.web.headers.update(
            {
                "user-agent": HEADERS["user-agent"],
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "accept-language": HEADERS["accept-language"],
            }
        )
        web_ad = HTTPAdapter(pool_connections=pool, pool_maxsize=pool, max_retries=0)
        self.web.mount("https://", web_ad)

        self._ep_lock = threading.Lock()
        self._ep_idx = 0
        self._req_lock = threading.Lock()
        self._pace_lock = threading.Lock()
        self._last_send_at = 0.0
        self.requests_made = 0

    @property
    def has_proxies(self) -> bool:
        return len(self.endpoints) > 1 or bool(self.endpoints[0].proxy)

    @property
    def multi_proxy(self) -> bool:
        return len(self.endpoints) > 1

    def _inc_req(self) -> None:
        with self._req_lock:
            self.requests_made += 1

    def _pick_endpoint(self) -> Endpoint:
        if len(self.endpoints) == 1:
            return self.endpoints[0]
        now = time.time()
        with self._ep_lock:
            for step in range(len(self.endpoints)):
                ep = self.endpoints[(self._ep_idx + step) % len(self.endpoints)]
                if ep.cool_until <= now:
                    self._ep_idx = (self._ep_idx + step + 1) % len(self.endpoints)
                    return ep
            # Nếu mọi proxy đều đang backoff, chọn proxy sắp hồi sớm nhất
            ep = min(self.endpoints, key=lambda x: x.cool_until)
            self._ep_idx = (self._ep_idx + 1) % len(self.endpoints)
            return ep

    def token(self, bad: str | None = None) -> str:
        return self._pick_endpoint().token(bad=bad)

    def token_gate_until(self) -> float:
        try:
            return max(float(getattr(ep, "_tok_cool_until", 0.0) or 0.0) for ep in self.endpoints)
        except Exception:
            return 0.0

    def set_fallback_token(self, tok: str) -> None:
        val = (tok or "").strip() or None
        for ep in self.endpoints:
            ep._tok = val

    def post(
        self,
        path: str,
        payload: dict,
        referer: str | None = None,
        retries: int = 1,
        count_req: bool = True,
        timeout: float | None = None,
        extra_headers: dict[str, str] | None = None,
        allow_browser: bool = True,
    ) -> dict:
        ep = self._pick_endpoint()
        return ep.post(
            path,
            payload,
            referer=referer,
            on_request=(self._inc_req if count_req else None),
            retries=retries,
            timeout=timeout,
            extra_headers=extra_headers,
            allow_browser=allow_browser,
        )

    def pace_send(self, gap: float) -> None:
        if gap <= 0:
            return
        with self._pace_lock:
            now = time.time()
            target = max(now, self._last_send_at + gap)
            wait = target - now
            self._last_send_at = target
        if wait > 0:
            STOP.wait(wait)

    def lookup(self, value: str, tool: str = "likes", count_req: bool = False) -> dict:
        v = value.strip()
        if not v.lower().startswith("http") and video_id(v):
            v = f"https://www.tiktok.com/@x/video/{video_id(v)}"
        ref_key = "view" if tool == "views" else "like"
        return self.post(
            "/api/search",
            {"input": v, "type": "videoDetails", "tool": tool},
            referer=self.landings.get(ref_key, self.landings["like"]),
            retries=0,
            count_req=count_req,
            timeout=8.0,
            allow_browser=False,
        )

    def search_account(self, username: str) -> dict | None:
        uname = clean_name(username).lower()
        if not uname:
            return None
        resp = self.post(
            "/api/search/accounts",
            {"input": uname, "cursor": 0, "count": 10, "tool": "followers"},
            referer=self.landings["follow"],
            retries=0,
            count_req=False,
            timeout=8.0,
            allow_browser=False,
        )
        accounts = resp.get("accounts") if isinstance(resp, dict) else None
        if isinstance(accounts, list):
            for acc in accounts:
                if isinstance(acc, dict) and str(acc.get("username") or "").strip().lower() == uname:
                    return acc
        return None

    def _web_get_text(self, url: str, headers: dict | None = None) -> str:
        proxies = None
        if self.has_proxies and os.environ.get("TIK_STAT_VIA_PROXY", "").strip().lower() in ("1", "true", "yes", "on"):
            ep = self._pick_endpoint()
            if ep.proxy:
                proxies = {"http": ep.proxy, "https": ep.proxy}
        r = self.web.get(url, headers=headers, proxies=proxies, timeout=(3.5, min(self.timeout, 5.5)))
        return r.text if r.ok else ""

    def _pace_stat(self) -> None:
        global LAST_STAT_AT
        gap = 0.05 if self.multi_proxy else 0.12
        with STAT_PACE_LOCK:
            now = time.time()
            target = max(now, LAST_STAT_AT + gap)
            wait = target - now
            LAST_STAT_AT = target
        if wait > 0:
            STOP.wait(wait)

    def check_followers_detail(self, username: str, ttl: float = 45.0, force: bool = False) -> tuple[int | None, bool]:
        """Trả (follower_count, is_exact). Có singleflight chống check trùng đồng thời và skip nguồn chậm."""
        uname = clean_name(username).lower()
        if not uname:
            return None, False
        now = time.time()
        if not force:
            with FL_CACHE_LOCK:
                cached = FL_CACHE.get(uname)
                if cached and now - cached[0] < (ttl if cached[1] is not None else 20.0):
                    return cached[1], cached[2]

        # livecounts trước: số thật, không tốn token; lỗi mới fallback API/TikTok.
        if os.environ.get("TIK_USE_LIVECOUNTS", "1").strip().lower() not in ("0", "false", "no", "off"):
            lc = _lc_user_stats(uname)
            if isinstance(lc, dict) and lc.get("followers") is not None:
                try:
                    v = int(lc["followers"])
                    with FL_CACHE_LOCK:
                        FL_CACHE[uname] = (time.time(), v, True)
                    return v, True
                except Exception:
                    pass

        with _flight_lock(FL_INFLIGHT, uname):
            if not force:
                now2 = time.time()
                with FL_CACHE_LOCK:
                    cached = FL_CACHE.get(uname)
                    if cached and now2 - cached[0] < (ttl if cached[1] is not None else 20.0):
                        return cached[1], cached[2]

            val: int | None = None
            is_exact = False
            if not _sem_acquire_stop(STAT_SEM):
                return None, False
            try:
                self._pace_stat()
                # 1) Nguồn chính xác 100%: API /api/search/accounts (ưu tiên web khỏe, bỏ Leofame)
                for c_src in _ordered_stat_clients(self):
                    if val is not None or STOP.is_set():
                        break
                    try:
                        acc = c_src.search_account(uname)
                        STAT_SKIP_UNTIL.pop(c_src.provider, None)
                        if acc:
                            raw_val = _extract_int(acc, ("followers_count", "follower_count", "followerCount"))
                            if raw_val is not None:
                                val = raw_val
                                is_exact = True
                    except ApiError as e:
                        if e.status >= 500 or e.cooldown:
                            STAT_SKIP_UNTIL[c_src.provider] = time.time() + 45.0
                        val = None
                    except Exception:
                        STAT_SKIP_UNTIL[c_src.provider] = time.time() + 45.0
                        val = None

                # 2) Fallback 1: TikTok Embed (chính xác khi < 10.000 FL, >= 10.000 làm tròn hàng trăm)
                if val is None and not STOP.is_set():
                    try:
                        html_txt = self._web_get_text(
                            f"https://www.tiktok.com/embed/@{uname}",
                            headers={
                                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                            },
                        )
                        m = re.search(r'"(?:followerCount|follower_count)"\s*:\s*(\d+)', html_txt)
                        if m:
                            val = int(m.group(1))
                            is_exact = val < 10000
                    except Exception:
                        val = None

                # 3) Fallback 2: Trang web TikTok trực tiếp (kèm proxy nếu có)
                if val is None and not STOP.is_set():
                    try:
                        html_txt = self._web_get_text(
                            f"https://www.tiktok.com/@{uname}",
                            headers={
                                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                            },
                        )
                        m = re.search(r'"(?:followerCount|follower_count)"\s*:\s*(\d+)', html_txt)
                        if m:
                            val = int(m.group(1))
                            is_exact = val < 10000
                    except Exception:
                        val = None
            finally:
                STAT_SEM.release()

            with FL_CACHE_LOCK:
                FL_CACHE[uname] = (time.time(), val, is_exact)
            return val, is_exact

    def check_followers(self, username: str, ttl: float = 45.0, force: bool = False) -> int | None:
        val, _ = self.check_followers_detail(username, ttl=ttl, force=force)
        return val

    def check_video_stat(
        self,
        raw_or_url: str,
        stat: str = "like",
        aweme_id: str = "",
        ttl: float = 45.0,
        force: bool = False,
    ) -> tuple[int | None, str, str]:
        """Lấy số Like hoặc View thật của video (TikFollowers/TikFames videoDetails -> TikWM -> TikTok Web)."""
        stat_kind = "view" if stat == "view" else "like"
        vid = (aweme_id or video_id(raw_or_url) or "").strip()
        base_ck = vid or raw_or_url.strip().lower()
        cache_key = f"{stat_kind}:{base_ck}" if base_ck else ""
        now = time.time()
        if not force and cache_key:
            with LIKE_CACHE_LOCK:
                cached = LIKE_CACHE.get(cache_key)
                if cached and now - cached[0] < (ttl if cached[1] is not None else 20.0):
                    m_vid, m_user = VIDEO_META_CACHE.get(base_ck, (vid, ""))
                    return cached[1], m_vid or vid, m_user

        counts: dict[str, int | None] = {"like": None, "view": None}
        found_vid = vid
        found_user = ""
        lookup_input = raw_or_url.strip()
        if not lookup_input.lower().startswith("http") and found_vid:
            lookup_input = f"https://www.tiktok.com/@x/video/{found_vid}"
        tool_name = "views" if stat_kind == "view" else "likes"
        flight_key = base_ck or lookup_input.lower()

        # livecounts trước: số like/view thật, không tốn token.
        if os.environ.get("TIK_USE_LIVECOUNTS", "1").strip().lower() not in ("0", "false", "no", "off"):
            m_u = re.search(r"/@([^/?#]+)", raw_or_url or "") or re.search(r"/@([^/?#]+)", lookup_input or "")
            lc_user = m_u.group(1) if m_u else ""
            if lc_user:
                lc_v = _lc_video_stats(lc_user, found_vid or video_id(raw_or_url))
                if isinstance(lc_v, dict):
                    vv = lc_v.get("views") if stat_kind == "view" else lc_v.get("likes")
                    if vv is not None:
                        try:
                            iv = int(vv)
                            with LIKE_CACHE_LOCK:
                                if cache_key:
                                    LIKE_CACHE[cache_key] = (time.time(), iv)
                                VIDEO_META_CACHE[base_ck] = (found_vid or str(lc_v.get("aweme_id") or ""), lc_user)
                            return iv, found_vid or str(lc_v.get("aweme_id") or ""), lc_user
                        except Exception:
                            pass

        with _flight_lock(VIDEO_INFLIGHT, flight_key):
            if not force and cache_key:
                now2 = time.time()
                with LIKE_CACHE_LOCK:
                    cached = LIKE_CACHE.get(cache_key)
                    if cached and now2 - cached[0] < (ttl if cached[1] is not None else 20.0):
                        m_vid, m_user = VIDEO_META_CACHE.get(base_ck, (vid, ""))
                        return cached[1], m_vid or vid, m_user

            if not _sem_acquire_stop(STAT_SEM):
                return None, found_vid, found_user
            try:
                self._pace_stat()
                # 1) Ưu tiên TikWM public API (nhanh ~0.3s, không chiếm slot API / Turnstile của web buff)
                if counts[stat_kind] is None and not STOP.is_set():
                    try:
                        rw = self.web.get(
                            "https://www.tikwm.com/api/",
                            params={"url": lookup_input},
                            timeout=(3.5, min(self.timeout, 5.5)),
                        )
                        if rw.ok:
                            jd = rw.json()
                            d = jd.get("data") if isinstance(jd, dict) else None
                            if isinstance(d, dict):
                                found_vid = str(d.get("id") or found_vid or "")
                                found_user = str((d.get("author") or {}).get("unique_id") or found_user or "")
                                raw_likes = _extract_int(d, ("digg_count",))
                                raw_views = _extract_int(d, ("play_count",))
                                if raw_likes is not None and counts["like"] is None:
                                    counts["like"] = raw_likes
                                if raw_views is not None and counts["view"] is None:
                                    counts["view"] = raw_views
                    except Exception:
                        pass

                # 2) Fallback: API /api/search (type=videoDetails), chỉ dùng khi các web khỏe & không vướng human_check
                if counts[stat_kind] is None and not STOP.is_set():
                    stat_clients = _ordered_stat_clients(self)
                    for idx_src, c_src in enumerate(stat_clients):
                        if counts[stat_kind] is not None or STOP.is_set():
                            break
                        try:
                            info = c_src.lookup(lookup_input, tool=tool_name)
                            STAT_SKIP_UNTIL.pop(c_src.provider, None)
                            if isinstance(info, dict):
                                found_vid = str(info.get("aweme_id") or found_vid or "")
                                found_user = str(
                                    info.get("username") or (info.get("author") or {}).get("unique_id") or found_user or ""
                                )
                                raw_likes = _extract_int(info, ("stats.digg_count", "statistics.digg_count", "digg_count"))
                                raw_views = _extract_int(info, ("stats.play_count", "statistics.play_count", "play_count"))
                                if raw_likes is not None and counts["like"] is None:
                                    counts["like"] = raw_likes
                                if raw_views is not None and counts["view"] is None:
                                    counts["view"] = raw_views
                        except ApiError as e:
                            if e.status >= 500 or e.cooldown:
                                STAT_SKIP_UNTIL[c_src.provider] = time.time() + 45.0
                            if e.not_found and idx_src == 0 and len(stat_clients) == 1:
                                raise
                        except Exception:
                            STAT_SKIP_UNTIL[c_src.provider] = time.time() + 45.0

                # 3) Fallback 2: TikTok video web page
                if counts[stat_kind] is None and found_vid and not STOP.is_set():
                    try:
                        target_u = found_user or "_"
                        html_txt = self._web_get_text(f"https://www.tiktok.com/@{target_u}/video/{found_vid}")
                        m_like = re.search(r'"(?:diggCount|digg_count)"\s*:\s*(\d+)', html_txt)
                        m_view = re.search(r'"(?:playCount|play_count)"\s*:\s*(\d+)', html_txt)
                        if m_like and counts["like"] is None:
                            counts["like"] = int(m_like.group(1))
                        if m_view and counts["view"] is None:
                            counts["view"] = int(m_view.group(1))
                    except Exception:
                        pass
            finally:
                STAT_SEM.release()

            store_ids = [s for s in dict.fromkeys((found_vid, base_ck)) if s]
            if store_ids:
                ts_now = time.time()
                with LIKE_CACHE_LOCK:
                    for sid in store_ids:
                        if found_vid or found_user:
                            VIDEO_META_CACHE[sid] = (found_vid or sid, found_user)
                        for sk, sv in counts.items():
                            if sv is not None or sk == stat_kind:
                                LIKE_CACHE[f"{sk}:{sid}"] = (ts_now, sv)
            return counts[stat_kind], found_vid, found_user

    def check_likes(
        self, raw_or_url: str, aweme_id: str = "", ttl: float = 45.0, force: bool = False
    ) -> tuple[int | None, str, str]:
        return self.check_video_stat(raw_or_url, stat="like", aweme_id=aweme_id, ttl=ttl, force=force)

    def check_views(
        self, raw_or_url: str, aweme_id: str = "", ttl: float = 45.0, force: bool = False
    ) -> tuple[int | None, str, str]:
        return self.check_video_stat(raw_or_url, stat="view", aweme_id=aweme_id, ttl=ttl, force=force)

    def _send_with_ticket(
        self,
        search_payload: dict,
        process_type: str,
        referer: str,
        fallback_fields: dict,
        amount: int = 0,
        default_amt: int = 5,
    ) -> dict:
        ep = self._pick_endpoint()

        # API mới (2026-12): /api/process nhận thẳng username/aweme_id, không cần a74nk.
        # Gọi direct = 1 token Turnstile thay vì search + process = 2; lỗi ticket thì fallback cũ.
        if os.environ.get("TIK_DIRECT_PROCESS", "1").strip().lower() not in ("0", "false", "no", "off") and fallback_fields:
            proc_payload = {"type": process_type, **fallback_fields}
            if amount:
                proc_payload["amount"] = amount
            try:
                return ep.post(
                    "/api/process",
                    proc_payload,
                    referer=referer,
                    on_request=self._inc_req,
                    retries=1,
                )
            except ApiError as e:
                low_e = f"{e.code or ''} {e.message or ''}".lower()
                if not (e.status == 400 and ("ticket" in low_e or e.code in ("bad_ticket", "ticket_expired", "missing_ticket"))):
                    raise

        def _fetch_ticket() -> str:
            info = None
            for attempt in range(2):
                t0 = time.monotonic()
                try:
                    info = ep.post(
                        "/api/search",
                        search_payload,
                        referer=referer,
                        retries=0,
                        timeout=min(14.0, float(self.timeout)),
                    )
                    break
                except ApiError as e:
                    if e.status >= 500 and attempt == 0 and not STOP.is_set():
                        STOP.wait(1.2)
                        continue
                    raise
                except RuntimeError:
                    # Nếu rớt nhanh (<10s) thử lại 1 lần; nếu đã treo quá lâu (>=10s) thoát ngay để khỏi nghẽn luồng
                    if attempt == 0 and (time.monotonic() - t0) < 10.0 and not STOP.is_set():
                        STOP.wait(1.0)
                        continue
                    raise
            if not isinstance(info, dict):
                return ""
            # Cập nhật cache stat nếu server trả kèm số liệu mới nhất
            if process_type == "followers":
                raw_fl = _extract_int(info, ("followers_count", "follower_count", "followerCount"))
                uname_k = str(info.get("username") or search_payload.get("input") or "").strip().lower()
                if raw_fl is not None and uname_k:
                    with FL_CACHE_LOCK:
                        FL_CACHE[uname_k] = (time.time(), raw_fl, True)
            else:
                vid_k = str(info.get("aweme_id") or fallback_fields.get("aweme_id") or "").strip()
                raw_likes = _extract_int(info, ("stats.digg_count", "statistics.digg_count", "digg_count"))
                raw_views = _extract_int(info, ("stats.play_count", "statistics.play_count", "play_count"))
                if vid_k:
                    ts_now = time.time()
                    with LIKE_CACHE_LOCK:
                        if raw_likes is not None:
                            LIKE_CACHE[f"like:{vid_k}"] = (ts_now, raw_likes)
                        if raw_views is not None:
                            LIKE_CACHE[f"view:{vid_k}"] = (ts_now, raw_views)
            return str(info.get("a74nk") or "").strip()

        def _submit(ticket: str, amt: int) -> dict:
            if ticket:
                proc_payload: dict = {"type": process_type}
                extra_hdrs = {"x-a74nk": ticket}
            else:
                proc_payload = {"type": process_type, **fallback_fields}
                extra_hdrs = None
            if amt:
                proc_payload["amount"] = amt
            return ep.post(
                "/api/process",
                proc_payload,
                referer=referer,
                on_request=self._inc_req,
                retries=1,
                extra_headers=extra_hdrs,
            )

        ticket = _fetch_ticket()
        try:
            return _submit(ticket, amount)
        except ApiError as e:
            if e.status == 400 and e.code in ("bad_ticket", "ticket_expired"):
                ticket = _fetch_ticket()
                return _submit(ticket, amount)
            if not amount and "amount" in f"{e.code} {e.message}".lower():
                if ticket:
                    ticket = _fetch_ticket()
                return _submit(ticket, default_amt)
            raise

    def send_follow(self, username: str, amount: int = 0) -> dict:
        uname = clean_name(username)
        return self._send_with_ticket(
            {"input": uname, "type": "getUserDetails", "tool": "followers"},
            "followers",
            self.landings["follow"],
            {"username": uname},
            amount=amount,
            default_amt=5,
        )

    def send_like(self, username: str, aweme_id: str, amount: int = 0) -> dict:
        return self.send_video("like", username, aweme_id, amount=amount)

    def send_view(self, username: str, aweme_id: str, amount: int = 0) -> dict:
        return self.send_video("view", username, aweme_id, amount=amount)

    def send_video(self, kind: str, username: str, aweme_id: str, amount: int = 0, raw_url: str = "") -> dict:
        proc_type = "video_views" if kind == "view" else "like"
        ref = self.landings.get("view" if kind == "view" else "like", self.landings["like"])
        default_amt = 100 if kind == "view" else 5
        vid = str(aweme_id or video_id(raw_url) or "").strip()
        fallback_fields: dict = {"aweme_id": vid}
        if username:
            fallback_fields["username"] = clean_name(username)
        search_input = (
            f"https://www.tiktok.com/@{clean_name(username)}/video/{vid}"
            if (username and vid)
            else (raw_url if raw_url.lower().startswith("http") else f"https://www.tiktok.com/@x/video/{vid}")
        )
        return self._send_with_ticket(
            {"input": search_input, "type": "videoDetails", "tool": "views" if kind == "view" else "likes"},
            proc_type,
            ref,
            fallback_fields,
            amount=amount,
            default_amt=default_amt,
        )


def _parse_wait_seconds(msg: str, default_sec: float = 3600.0) -> float:
    low = (msg or "").lower()
    total = 0.0
    for val_s, unit in re.findall(r"(\d+)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", low):
        val = int(val_s)
        if unit.startswith("h"):
            total += val * 3600
        elif unit.startswith("m"):
            total += val * 60
        else:
            total += val
    return total if total > 0 else default_sec


class LeofameTik(Tik):
    """Client tăng Follow (+20/20h) & View (+200/20h) TikTok thật qua Leofame (không CAPTCHA)."""

    def __init__(self, proxies: list[str] | None = None, pool: int = 32, timeout: int = 14):
        super().__init__(
            base="https://leofame.com",
            proxies=proxies,
            pool=pool,
            timeout=timeout,
            provider="leofame",
            landings={"view": "/free-tiktok-views", "follow": "/free-tiktok-followers", "like": "/free-tiktok-likes"},
        )
        self._lf_lock = threading.Lock()
        self._vid_cd: dict[tuple[int, str], float] = {}
        self._desktop_ua = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
        )
        for ep in self.endpoints:
            ep.s.headers.update(
                {
                    "user-agent": self._desktop_ua,
                    "origin": self.base,
                    "referer": self.base + "/free-tiktok-views",
                }
            )
            ep.s.headers.pop("content-type", None)
            ep.s.headers.pop("x-requested-with", None)

    def token(self, bad: str | None = None) -> str:
        return "leofame-form"

    def _submit_leofame(
        self,
        path: str,
        free_link: str,
        lock_key: str,
        qty: int,
        extra_form: dict[str, str] | None = None,
    ) -> dict:
        now = time.time()
        last_cooldown_wake: float | None = None
        last_cooldown_msg = ""

        n_eps = len(self.endpoints)
        with self._lf_lock:
            start_idx = self._ep_idx % n_eps
            self._ep_idx += 1
        order = [(start_idx + offset) % n_eps for offset in range(n_eps)]

        for ep_i in order:
            ep = self.endpoints[ep_i]
            with self._lf_lock:
                cd_until = self._vid_cd.get((ep_i, lock_key), 0.0)
            if cd_until > now:
                if last_cooldown_wake is None or cd_until < last_cooldown_wake:
                    last_cooldown_wake = cd_until
                continue

            page_url = f"{self.base}{path}"
            r_get = None
            for get_try in range(2):
                t_get = time.monotonic()
                try:
                    r_get = ep.s.get(page_url, timeout=(5.0, self.timeout))
                    self._inc_req()
                    break
                except requests.RequestException:
                    try:
                        ep.s.close()
                    except Exception:
                        pass
                    if get_try == 0 and (time.monotonic() - t_get) < 6.0 and not STOP.is_set():
                        STOP.wait(0.4)
                        continue
                    raise
            if r_get is None or not r_get.ok:
                raise ApiError(r_get.status_code if r_get is not None else 503, None, (r_get.text[:200] if r_get is not None else ""))
            m_tok = re.search(r'name="token"\s+value="([^"]+)"', r_get.text)
            if not m_tok:
                raise RuntimeError("Không lấy được form token trên Leofame")
            tok = m_tok.group(1)
            STOP.wait(1.5)
            if STOP.is_set():
                raise RuntimeError("Đã dừng")

            form_data = {
                "token": tok,
                "timezone_offset": "Asia/Ho_Chi_Minh",
                "timezone_offset_2": "abcd",
                "free_link": free_link,
            }
            if extra_form:
                form_data.update(extra_form)

            r_post = ep.s.post(
                f"{page_url}?api=1",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Referer": page_url,
                    "Origin": self.base,
                },
                data=form_data,
                timeout=(5.0, self.timeout),
            )
            self._inc_req()
            try:
                body = r_post.json()
            except ValueError:
                body = None

            if not r_post.ok or not isinstance(body, dict):
                raise ApiError(r_post.status_code, body if isinstance(body, dict) else None, r_post.text[:200])

            if body.get("success"):
                done_now = time.time()
                _usage_inc_account(getattr(ep, "acct_name", "") or "")
                with self._lf_lock:
                    self._vid_cd[(ep_i, lock_key)] = done_now + 20 * 3600
                    avail = [j for j in range(n_eps) if self._vid_cd.get((j, lock_key), 0.0) <= done_now]
                    if avail:
                        next_at = done_now + 4.0
                    else:
                        next_at = min(self._vid_cd.get((j, lock_key), done_now + 20 * 3600) for j in range(n_eps))
                return {"status": "success", "delivery": {"amount": qty}, "next_at": next_at}

            raw_err = body.get("error")
            raw_msg = body.get("message")
            err_msg = str((raw_msg if raw_err in (None, True, False) or str(raw_err).lower() == "error" else raw_err) or raw_err or raw_msg or "").strip()
            low_err = err_msg.lower()
            if any(w in low_err for w in ("wait", "hour", "minute", "limit", "already", "later", "cooldown")):
                wait_sec = _parse_wait_seconds(err_msg, default_sec=20 * 3600)
                wake_ep = time.time() + wait_sec
                with self._lf_lock:
                    self._vid_cd[(ep_i, lock_key)] = wake_ep
                if last_cooldown_wake is None or wake_ep < last_cooldown_wake:
                    last_cooldown_wake = wake_ep
                last_cooldown_msg = err_msg
                continue

            if any(w in low_err for w in ("not found", "private", "invalid", "unavailable")):
                raise ApiError(404, {"code": "not_found", "message": err_msg}, err_msg)
            if not err_msg or low_err == "error":
                err_msg = "Leofame từ chối/chặn tạm (có thể do IP VPS hoặc quá tải)"
            raise ApiError(400, {"code": "leofame_error", "message": err_msg}, err_msg)

        wake_final = last_cooldown_wake or (time.time() + 20 * 3600)
        raise ApiError(
            429,
            {"code": "cooldown", "retry_at": wake_final, "message": last_cooldown_msg or "Leofame cooldown"},
            last_cooldown_msg,
        )

    def send_follow(self, username: str, amount: int = 0) -> dict:
        uname = clean_name(username)
        qty = amount if (1 <= amount <= 20) else 20
        return self._submit_leofame("/free-tiktok-followers", uname, f"fl:{uname.lower()}", qty)

    def send_video(self, kind: str, username: str, aweme_id: str, amount: int = 0, raw_url: str = "") -> dict:
        if kind != "view":
            raise ApiError(400, {"code": "unsupported", "message": "Leofame chỉ hỗ trợ Follow và View (Likes lỗi server)"})
        vid = str(aweme_id or video_id(raw_url) or "").strip()
        target_url = (
            f"https://www.tiktok.com/@{clean_name(username)}/video/{vid}"
            if (username and vid)
            else (raw_url if raw_url.lower().startswith("http") else f"https://www.tiktok.com/@x/video/{vid}")
        )
        qty = amount if (100 <= amount <= 200) else 200
        return self._submit_leofame(
            "/free-tiktok-views",
            target_url,
            f"vw:{vid}",
            qty,
            extra_form={"quantity": str(qty)},
        )


# ---------- provider gọi API trực tiếp (không qua /api/token của tikfollowers) ----------
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_DOMAIN_RE = re.compile(r"^(?:[a-z0-9-]+\.)+[a-z]{2,}$", re.I)


class DirectProviderTik(Tik):
    """Nền chung cho web/API TikTok mới: không lấy /api/token, header desktop, sleep dừng được."""

    def __init__(
        self,
        provider: str,
        base: str,
        landings: dict[str, str],
        proxies: list[str] | None = None,
        pool: int = 32,
        timeout: int = 25,
        hc_solver: "TurnstileSolver | None" = None,
    ):
        super().__init__(
            base=base,
            proxies=proxies,
            pool=pool,
            timeout=timeout,
            provider=provider,
            landings=landings,
            hc_solver=hc_solver,
        )
        for ep in self.endpoints:
            for h in (
                "content-type",
                "x-requested-with",
                "sec-ch-ua",
                "sec-ch-ua-mobile",
                "sec-ch-ua-platform",
                "sec-fetch-dest",
                "sec-fetch-mode",
                "sec-fetch-site",
            ):
                ep.s.headers.pop(h, None)
            ep.s.headers.update(
                {
                    "user-agent": DESKTOP_UA,
                    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                    "accept-language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
                    "origin": self.base,
                    "referer": self.base + self.landings.get("follow", "/"),
                }
            )

    def token(self, bad: str | None = None) -> str:
        return f"{self.provider}-direct"

    def set_fallback_token(self, tok: str) -> None:
        return None

    def token_gate_until(self) -> float:
        return 0.0

    def _sleep(self, sec: float) -> None:
        end = time.time() + max(0.0, float(sec))
        while True:
            if STOP.is_set():
                raise _Stopped("Đã dừng")
            left = end - time.time()
            if left <= 0:
                return
            STOP.wait(min(1.0, left))

    def _request(self, ep: Endpoint, method: str, url: str, **kw):
        self._inc_req()
        kw.setdefault("timeout", (6.0, max(12.0, float(self.timeout))))
        try:
            return ep.s.request(method, url, **kw)
        except requests.RequestException as e:
            raise RuntimeError(f"Lỗi mạng: {e}") from e

    def _solve_captcha(self, ep: Endpoint, sitekey: str, page_url: str, action: str = "") -> str:
        solver = self.hc_solver
        self.last_captcha_ms = 0.0
        if solver is None or not getattr(solver, "enabled", False):
            self.last_error = "captcha: Turnstile solver đang tắt"
            raise ApiError(
                503,
                {"code": "captcha_unavailable", "message": "Turnstile solver đang tắt"},
                "Turnstile solver đang tắt",
            )
        t0 = time.perf_counter()
        try:
            tok = solver.solve(sitekey, page_url, action, proxy=ep.proxy)
        except _Stopped:
            raise
        except Exception as e:
            self.last_captcha_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.last_error = f"captcha: {type(e).__name__}: {e}"
            raise ApiError(503, {"code": "captcha_failed", "message": f"Không giải được Turnstile: {e}"}, str(e))
        self.last_captcha_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        self.last_error = ""
        return tok

    @staticmethod
    def _username_of(raw_url: str) -> str:
        _, s = split_entry_prefix(raw_url or "")
        m = re.search(r"tiktok\.com/@([A-Za-z0-9_.]+)", s or "")
        return m.group(1) if m else ""

    @staticmethod
    def _follow_target(username: str, raw_url: str = "") -> str:
        name = (username or "").strip().lstrip("@")
        if not name or "/" in name or _DOMAIN_RE.match(name):
            name = DirectProviderTik._username_of(raw_url or username)
        name = name.lstrip("@").strip()
        if (
            not name
            or not re.match(r"^[A-Za-z0-9_.]{2,24}$", name)
            or name.startswith(".")
            or name.endswith(".")
            or ".." in name
        ):
            raise ApiError(
                400,
                {"code": "invalid_target", "message": "Username TikTok không hợp lệ"},
                "Username TikTok không hợp lệ",
            )
        return name

    @staticmethod
    def _video_url(username: str, aweme_id: str, raw_url: str = "") -> str:
        raw = (raw_url or "").strip()
        vid = str(aweme_id or video_id(raw) or "").strip()
        uname = ""
        cand = (username or "").strip().lstrip("@")
        if cand and "/" not in cand and not _DOMAIN_RE.match(cand):
            uname = cand
        if not uname:
            uname = DirectProviderTik._username_of(raw)
        if vid:
            stem = f"https://www.tiktok.com/@{uname}" if uname else "https://www.tiktok.com/@x"
            return f"{stem}/{'photo' if '/photo/' in raw.lower() else 'video'}/{vid}"
        low = raw.lower()
        if low.startswith("http") and "tiktok.com" in low:
            return raw
        if re.match(r"^(?:vm|vt|m)\.tiktok\.com/", low):
            return "https://" + raw
        raise ApiError(
            400,
            {"code": "invalid_target", "message": "Thiếu link/ID video TikTok hợp lệ"},
            "Thiếu link/ID video TikTok hợp lệ",
        )


class FreeApiTik(DirectProviderTik):
    """TikyFree / MeFreeSocial: POST {api}/api/v1/free/claim (Turnstile) + poll /api/v1/free/status/{id}."""

    SITEKEY = "0x4AAAAAACBqWUYkQDPI0VXf"
    ACTION = "free_claim"
    CFG = {
        "follow": {"slug": "ucretsiz-tiktok-takipci", "qty": 10, "cooldown": 24 * 3600},
        "like": {"slug": "ucretsiz-tiktok-begeni", "qty": 15, "cooldown": 6 * 3600},
        "view": {"slug": "ucretsiz-tiktok-izlenme", "qty": 100, "cooldown": 6 * 3600},
    }
    KNOWN = ("register_for_bonus", "target_cooldown", "quota_exhausted", "rate_limited")

    def __init__(
        self,
        provider: str,
        api_base: str,
        source: str,
        proxies: list[str] | None = None,
        pool: int = 32,
        timeout: int = 25,
        hc_solver: "TurnstileSolver | None" = None,
    ):
        meta = PROVIDERS[provider]
        super().__init__(
            provider,
            meta["base"],
            dict(meta["landings"]),
            proxies=proxies,
            pool=pool,
            timeout=timeout,
            hc_solver=hc_solver,
        )
        self.api_base = api_base.rstrip("/")
        self.source = source

    def _claim_error(self, r, d: dict | None) -> ApiError:
        d = d if isinstance(d, dict) else {}
        status = int(getattr(r, "status_code", 0) or 0)
        raw_code = str(d.get("code") or "")
        msg = str(
            d.get("message")
            or d.get("error")
            or (getattr(r, "text", "") or "")[:160]
            or f"HTTP {status}"
        )
        eff = (
            raw_code
            if raw_code in self.KNOWN
            else "rate_limited"
            if status == 429
            else "captcha"
            if status == 400
            else "inactive"
            if status == 404
            else "disabled"
            if status == 503
            else "generic"
        )
        retry = as_epoch(d.get("nextAvailableUtc"))
        if retry is None:
            ch = d.get("cooldownHours")
            if isinstance(ch, (int, float)) and ch > 0:
                retry = time.time() + float(ch) * 3600.0
        if retry is None:
            try:
                ra = float((getattr(r, "headers", {}) or {}).get("Retry-After") or 0)
            except (TypeError, ValueError):
                ra = 0.0
            if ra > 0:
                retry = time.time() + ra
        if eff in ("rate_limited", "target_cooldown", "quota_exhausted", "register_for_bonus"):
            return ApiError(
                429,
                {"code": "cooldown", "message": msg, "retry_at": retry or (time.time() + 6 * 3600)},
                msg,
            )
        if eff == "disabled":
            return ApiError(503, {"code": "disabled", "message": msg}, msg)
        if eff in ("captcha", "inactive"):
            return ApiError(400, {"code": eff, "message": msg}, msg)
        return ApiError(400, {"code": "free_claim_error", "message": msg}, msg)

    def _poll_claim(self, ep: Endpoint, claim_id: str) -> None:
        url = f"{self.api_base}/api/v1/free/status/{quote(str(claim_id), safe='')}"
        headers = {"accept": "application/json", "referer": self.base + "/", "origin": self.base}
        for i in range(12):
            if i:
                self._sleep(1.5)
            try:
                r = self._request(ep, "GET", url, headers=headers)
            except _Stopped:
                raise
            except Exception:
                continue
            if not r.ok:
                continue
            try:
                d = r.json()
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            st = str(d.get("status") or "").lower()
            if st in ("submitted", "completed"):
                return
            if st == "failed":
                ec = str(d.get("errorCode") or d.get("error_code") or "failed")
                msg = f"Claim thất bại: {ec}"
                raise ApiError(400, {"code": "claim_failed", "message": msg}, msg)

    def _claim(self, kind: str, target: str) -> dict:
        cfg = self.CFG[kind]
        ep = self._pick_endpoint()
        page_url = self.base + self.landings[kind]
        token = self._solve_captcha(ep, self.SITEKEY, page_url, self.ACTION)
        url = self.api_base + "/api/v1/free/claim"
        r = self._request(
            ep,
            "POST",
            url,
            json={"slug": cfg["slug"], "target": target, "captchaToken": token, "source": self.source},
            headers={
                "content-type": "application/json",
                "accept": "application/json",
                "origin": self.base,
                "referer": page_url,
            },
            timeout=(8.0, 30.0),
        )
        try:
            data = r.json()
        except ValueError:
            data = None
        if not r.ok:
            raise self._claim_error(r, data if isinstance(data, dict) else None)
        data = data if isinstance(data, dict) else {}
        claim_id = str(data.get("id") or "")
        if claim_id:
            self._poll_claim(ep, claim_id)
        return {
            "status": "success",
            "delivery": {"amount": cfg["qty"]},
            "next_at": time.time() + cfg["cooldown"],
        }

    def send_follow(self, username: str, amount: int = 0) -> dict:
        return self._claim("follow", self._follow_target(username))

    def send_video(self, kind: str, username: str, aweme_id: str, amount: int = 0, raw_url: str = "") -> dict:
        if kind not in ("like", "view"):
            raise ApiError(400, {"code": "unsupported", "message": "FreeApiTik chỉ hỗ trợ like/view cho video"})
        return self._claim(kind, self._video_url(username, aweme_id, raw_url))


class FameVisoTik(DirectProviderTik):
    """FameViso: form PHP (csrf + Turnstile) → tasks (start/complete) → countdown → final_submit."""

    SITEKEY = "0x4AAAAAACNSySbOlCbD83B0"
    QTY = {"follow": 15, "like": 15, "view": 280}
    SERVICES = {"follow": "7784000", "like": "10787000", "view": "10774000"}

    def __init__(
        self,
        proxies: list[str] | None = None,
        pool: int = 32,
        timeout: int = 25,
        hc_solver: "TurnstileSolver | None" = None,
    ):
        meta = PROVIDERS["fameviso"]
        super().__init__(
            "fameviso",
            meta["base"],
            dict(meta["landings"]),
            proxies=proxies,
            pool=pool,
            timeout=timeout,
            hc_solver=hc_solver,
        )

    def _ajax_headers(self, page_url: str) -> dict[str, str]:
        return {
            "x-requested-with": "XMLHttpRequest",
            "accept": "application/json, text/javascript, */*; q=0.01",
            "accept-language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
            "origin": self.base,
            "referer": page_url,
        }

    @staticmethod
    def _browser_info() -> str:
        rnd = "".join(random.choice("0123456789abcdefghijklmnopqrstuvwxyz") for _ in range(9))
        fp = f"fp_{int(time.time() * 1000)}_{rnd}"
        app_ver = DESKTOP_UA.split("Mozilla/", 1)[-1]
        return (
            f"Fingerprint: {fp} | Browser CodeName: Mozilla | Browser Name: Netscape | "
            f"Browser Version: {app_ver} | Cookies Enabled: true | Platform: Win32 | "
            f"User-agent header: {DESKTOP_UA}"
        )

    def _load_form(self, ep: Endpoint, kind: str, page_url: str) -> dict:
        r = self._request(
            ep,
            "GET",
            page_url,
            headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "referer": self.base + "/",
            },
        )
        if not r.ok:
            raise ApiError(
                503 if r.status_code >= 500 else 400,
                {"code": "landing_error", "message": f"FameViso landing HTTP {r.status_code}"},
                f"HTTP {r.status_code}",
            )
        h = r.text or ""
        m_csrf = re.search(r'name=["\']csrf_token["\'][^>]*value=["\']([^"\']+)', h)
        m_serv = re.search(r'name=["\']service["\'][^>]*value=["\']([^"\']+)', h)
        action = ""
        for ftag in re.findall(r"<form\b[^>]*>", h, re.I):
            if "free-views-form" in ftag or "submitForm" in ftag:
                ma = re.search(r'action=["\']([^"\']+)["\']', ftag)
                if ma:
                    action = ma.group(1)
                    break
        if not action:
            action = f"/themes/vision/part/{str(self.landings[kind]).strip('/')}/submitForm.php"
        if action.startswith("/"):
            action = self.base + action
        cfg: dict = {}
        m_cfg = re.search(r"window\.FreeViewsConfig\s*=\s*(\{.*?\})\s*;", h, re.S)
        if m_cfg:
            try:
                parsed = json.loads(m_cfg.group(1))
                if isinstance(parsed, dict):
                    cfg = parsed
            except ValueError:
                cfg = {}
        csrf = m_csrf.group(1) if m_csrf else ""
        if not csrf:
            raise ApiError(400, {"code": "fameviso_form", "message": "Không đọc được csrf_token"}, "Không đọc được csrf_token")
        service = (m_serv.group(1) if m_serv else "") or self.SERVICES[kind]
        return {"action": action, "csrf": csrf, "service": service, "cfg": cfg}

    def _fv_post_raw(self, ep: Endpoint, action_url: str, fields: dict, page_url: str) -> tuple[int, dict]:
        r = self._request(
            ep,
            "POST",
            action_url,
            files={str(k): (None, str(v)) for k, v in fields.items()},
            headers=self._ajax_headers(page_url),
            timeout=(8.0, 35.0),
        )
        try:
            d = r.json()
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        return int(r.status_code or 0), d

    def _fv_error(self, d: dict, http_status: int = 200) -> None:
        code = str(d.get("error_code") or "")
        msg = str(d.get("message") or "")
        raw = f"{code} {msg}".lower()
        if code in ("TURNSTILE_EMPTY", "TURNSTILE_FAILED") or "turnstile" in raw or "captcha" in raw:
            raise ApiError(400, {"code": "captcha_failed", "message": msg or code or "Turnstile thất bại"}, msg or code)
        if code == "REMOTE_API_ERROR" or msg == "REMOTE_API_ERROR":
            raise ApiError(503, {"code": "remote_api_error", "message": msg or code}, msg or code)
        if any(w in raw for w in ("wait", "limit", "cooldown", "too many", "later", "already", "hours")):
            wait_s = _parse_wait_seconds(msg or code, 24 * 3600.0)
            raise ApiError(429, {"code": "cooldown", "message": msg or code, "retry_at": time.time() + wait_s}, msg or code)
        if any(w in raw for w in ("invalid", "private", "not found", "not_found", "unavailable", "not available", "unable")):
            raise ApiError(400, {"code": "invalid_target", "message": msg or code}, msg or code)
        status = 503 if http_status >= 500 else 400
        raise ApiError(status, {"code": "fameviso_error", "message": msg or code or f"HTTP {http_status}"}, msg or code)

    def _run_tasks(self, ep: Endpoint, action_url: str, fields: dict, seq: list[dict], wait_s: float, page_url: str) -> None:
        for task in seq:
            tid = str(task.get("id") or "")
            payload = {
                "action_type": "start_task",
                "task_id": tid,
                "request_token": str(fields.get("request_token") or ""),
                "photoLink": str(fields.get("photoLink") or ""),
                "service": str(fields.get("service") or ""),
                "viewsQuantity": str(fields.get("viewsQuantity") or ""),
            }
            try:
                self._fv_post_raw(ep, action_url, payload, page_url)
            except _Stopped:
                raise
            except Exception:
                pass
            self._sleep(max(1.0, wait_s))
            payload["action_type"] = "complete_task"
            for _ in range(4):
                st_code, d = self._fv_post_raw(ep, action_url, payload, page_url)
                st = str(d.get("status") or "").lower()
                if st == "task_completed":
                    break
                if st == "wait_task":
                    try:
                        rem = float(d.get("remaining") or wait_s)
                    except (TypeError, ValueError):
                        rem = wait_s
                    self._sleep(max(1.0, min(rem, 180.0)))
                    continue
                if d:
                    self._fv_error(d, st_code)
                raise ApiError(
                    503 if st_code >= 500 else 400,
                    {"code": "fameviso_task", "message": f"complete_task HTTP {st_code}"},
                    f"HTTP {st_code}",
                )

    def _submit(self, kind: str, target: str) -> dict:
        ep = self._pick_endpoint()
        page_url = self.base + self.landings[kind]
        info = self._load_form(ep, kind, page_url)
        token = self._solve_captcha(ep, self.SITEKEY, page_url, "")
        fields = {
            "csrf_token": info["csrf"],
            "service": info["service"],
            "photoLink": target,
            "cf-turnstile-response": token,
            "extended_user_agent": self._browser_info(),
        }
        cfg = info["cfg"]
        action_url = info["action"]
        fields["action_type"] = "initial_request"
        status, d = self._fv_post_raw(ep, action_url, fields, page_url)
        if status >= 400 and not d:
            raise ApiError(
                503 if status >= 500 else 400,
                {"code": "fameviso_http", "message": f"HTTP {status}"},
                f"HTTP {status}",
            )
        if d.get("request_token"):
            fields["request_token"] = str(d["request_token"])
        st = str(d.get("status") or "").lower()
        if st == "tasks":
            tasks = d.get("tasks") if isinstance(d.get("tasks"), list) else []
            wait_s = float(d.get("wait_seconds") or cfg.get("taskWaitSeconds") or 30)
            max_n = int(d.get("max_tasks_before_start") or cfg.get("maxTasksBeforeStart") or 4)
            seq = [t for t in tasks[: max(1, max_n)] if isinstance(t, dict) and str(t.get("id") or "")]
            if seq:
                self._run_tasks(ep, action_url, fields, seq, wait_s, page_url)
            self._sleep(1.0)
        elif st == "wait":
            rem = d.get("remainingTime") or d.get("remaining_time") or 0
            try:
                rem_s = float(rem)
            except (TypeError, ValueError):
                rem_s = 0.0
            if rem_s <= 0:
                rem_s = _parse_wait_seconds(str(d.get("message") or ""), 24 * 3600.0)
            msg = str(d.get("message") or "FameViso cooldown")
            raise ApiError(429, {"code": "cooldown", "message": msg, "retry_at": time.time() + rem_s}, msg)
        elif st == "proceed":
            pass
        else:
            self._fv_error(d, status)
        self._sleep(max(0.0, float(cfg.get("countdownSeconds") or 25)))
        fields["action_type"] = "final_submit"
        status2, d2 = self._fv_post_raw(ep, action_url, fields, page_url)
        if str(d2.get("status") or "").lower() == "success":
            return {
                "status": "success",
                "delivery": {"amount": self.QTY[kind]},
                "next_at": time.time() + 24 * 3600,
            }
        if status2 >= 400 and not d2:
            raise ApiError(
                503 if status2 >= 500 else 400,
                {"code": "fameviso_http", "message": f"HTTP {status2}"},
                f"HTTP {status2}",
            )
        self._fv_error(d2, status2)
        raise ApiError(400, {"code": "fameviso_error", "message": "FameViso từ chối final_submit"}, "FameViso từ chối")

    def send_follow(self, username: str, amount: int = 0) -> dict:
        return self._submit("follow", self._follow_target(username))

    def send_video(self, kind: str, username: str, aweme_id: str, amount: int = 0, raw_url: str = "") -> dict:
        if kind not in ("like", "view"):
            raise ApiError(400, {"code": "unsupported", "message": "FameViso chỉ hỗ trợ like/view cho video"})
        return self._submit(kind, self._video_url(username, aweme_id, raw_url))


class NaizopTik(DirectProviderTik):
    """Naizop: POST rmaxsolutions.com:3000/api/freetools JSON (10/10/100 mỗi 12 giờ)."""

    API = "https://rmaxsolutions.com:3000/api/freetools"
    SERVICE = {"follow": "tkfollowers", "like": "tklikes", "view": "tkviews"}
    QTY = {"follow": 10, "like": 10, "view": 100}

    def __init__(
        self,
        proxies: list[str] | None = None,
        pool: int = 32,
        timeout: int = 25,
        hc_solver: "TurnstileSolver | None" = None,
    ):
        meta = PROVIDERS["naizop"]
        super().__init__(
            "naizop",
            meta["base"],
            dict(meta["landings"]),
            proxies=proxies,
            pool=pool,
            timeout=timeout,
            hc_solver=hc_solver,
        )

    def _order(self, kind: str, target: str) -> dict:
        ep = self._pick_endpoint()
        landing = self.base + self.landings[kind]
        body = {"username": target, "serviceType": self.SERVICE[kind], "panelUser": "", "userIp": ""}
        r = self._request(
            ep,
            "POST",
            self.API,
            json=body,
            headers={
                "content-type": "application/json",
                "accept": "application/json, text/plain, */*",
                "origin": self.base,
                "referer": landing,
            },
            timeout=(8.0, 30.0),
        )
        try:
            d = r.json()
        except ValueError:
            d = None
        d = d if isinstance(d, dict) else {}
        data = d.get("data") if isinstance(d.get("data"), dict) else {}
        if r.ok and d.get("success") and data.get("order") is not None:
            return {
                "status": "success",
                "delivery": {"amount": self.QTY[kind]},
                "next_at": time.time() + 12 * 3600,
            }
        msg = str(d.get("message") or d.get("error") or (r.text or "")[:160] or f"HTTP {r.status_code}")
        low = msg.lower()
        if r.status_code == 429 or any(
            w in low for w in ("limit", "wait", "cooldown", "too many", "already", "12 hours", "later")
        ):
            raise ApiError(
                429,
                {"code": "cooldown", "message": msg, "retry_at": time.time() + 12 * 3600},
                msg,
            )
        if r.status_code >= 500:
            raise ApiError(503, {"code": "naizop_error", "message": msg}, msg)
        if any(w in low for w in ("not found", "private", "invalid", "username", "not exist", "unavailable")):
            raise ApiError(400, {"code": "invalid_target", "message": msg}, msg)
        raise ApiError(400, {"code": "naizop_error", "message": msg}, msg)

    def send_follow(self, username: str, amount: int = 0) -> dict:
        return self._order("follow", self._follow_target(username))

    def send_video(self, kind: str, username: str, aweme_id: str, amount: int = 0, raw_url: str = "") -> dict:
        if kind not in ("like", "view"):
            raise ApiError(400, {"code": "unsupported", "message": "Naizop chỉ hỗ trợ like/view cho video"})
        return self._order(kind, self._video_url(username, aweme_id, raw_url))


class SiteFameTik(DirectProviderTik):
    """SiteFame: POST /restapi/order/v1/free form {url} (10 mỗi 12 giờ)."""

    API = "https://sitefame.com/restapi/order/v1/free"
    QTY = {"follow": 10, "like": 10, "view": 10}

    def __init__(
        self,
        proxies: list[str] | None = None,
        pool: int = 32,
        timeout: int = 25,
        hc_solver: "TurnstileSolver | None" = None,
    ):
        meta = PROVIDERS["sitefame"]
        super().__init__(
            "sitefame",
            meta["base"],
            dict(meta["landings"]),
            proxies=proxies,
            pool=pool,
            timeout=timeout,
            hc_solver=hc_solver,
        )

    def _order(self, kind: str, link: str) -> dict:
        ep = self._pick_endpoint()
        landing = self.base + self.landings[kind]
        r = self._request(
            ep,
            "POST",
            self.API,
            data={"url": link},
            headers={
                "x-requested-with": "XMLHttpRequest",
                "accept": "application/json, text/javascript, */*; q=0.01",
                "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                "origin": self.base,
                "referer": landing,
            },
            timeout=(8.0, 30.0),
        )
        try:
            d = r.json()
        except ValueError:
            d = None
        d = d if isinstance(d, dict) else {}
        if r.ok and d.get("success") is True:
            return {
                "status": "success",
                "delivery": {"amount": self.QTY[kind]},
                "next_at": time.time() + 24 * 3600,
            }
        msg = str(d.get("message") or d.get("error") or (r.text or "")[:200] or f"HTTP {r.status_code}")
        low = msg.lower()
        if r.status_code == 429 or any(
            w in low for w in ("reached the limit", "limit", "wait", "cooldown", "too many", "already", "12 hours")
        ):
            raise ApiError(
                429,
                {"code": "cooldown", "message": msg, "retry_at": time.time() + 12 * 3600},
                msg,
            )
        if r.status_code >= 500:
            raise ApiError(503, {"code": "sitefame_error", "message": msg}, msg)
        if any(w in low for w in ("invalid", "not found", "private", "username", "enter your", "unavailable")):
            raise ApiError(400, {"code": "invalid_target", "message": msg}, msg)
        raise ApiError(400, {"code": "sitefame_error", "message": msg}, msg)

    def send_follow(self, username: str, amount: int = 0) -> dict:
        uname = self._follow_target(username)
        return self._order("follow", f"https://www.tiktok.com/@{uname}")

    def send_video(self, kind: str, username: str, aweme_id: str, amount: int = 0, raw_url: str = "") -> dict:
        if kind not in ("like", "view"):
            raise ApiError(400, {"code": "unsupported", "message": "SiteFame chỉ hỗ trợ like/view cho video"})
        return self._order(kind, self._video_url(username, aweme_id, raw_url))


class HeyFreeTik(DirectProviderTik):
    """HeyFreeFollowers: admin-ajax dupe_check + submit_order (username, qty min..max, cooldown 12h)."""

    def __init__(
        self,
        proxies: list[str] | None = None,
        pool: int = 32,
        timeout: int = 25,
        hc_solver: "TurnstileSolver | None" = None,
    ):
        meta = PROVIDERS["heyfreefollowers"]
        super().__init__(
            "heyfreefollowers",
            meta["base"],
            dict(meta["landings"]),
            proxies=proxies,
            pool=pool,
            timeout=timeout,
            hc_solver=hc_solver,
        )

    @staticmethod
    def _base36_js_hash(raw: str) -> str:
        h = 0
        for ch in raw:
            h = ((h << 5) - h + ord(ch)) & 0xFFFFFFFF
        if h >= 0x80000000:
            h -= 0x100000000
        v = abs(h)
        if v == 0:
            return "0"
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"
        out = ""
        while v:
            out = digits[v % 36] + out
            v //= 36
        return out

    def _fp(self) -> str:
        raw = "|".join([DESKTOP_UA, "vi-VN", "1920x1080", "24", "-420", "data:image/png;base64,c21tLWZw"])
        return self._base36_js_hash(raw)

    def _load_panel(self, ep: Endpoint, page_url: str) -> dict:
        r = self._request(
            ep,
            "GET",
            page_url,
            headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "referer": self.base + "/",
            },
        )
        if not r.ok:
            raise ApiError(
                503 if r.status_code >= 500 else 400,
                {"code": "landing_error", "message": f"HeyFree landing HTTP {r.status_code}"},
                f"HTTP {r.status_code}",
            )
        h = r.text or ""
        m = re.search(r"var\s+smm_panel_ajax\s*=\s*(\{.*?\})\s*;", h, re.S)
        if not m:
            raise ApiError(400, {"code": "heyfree_parse", "message": "Không đọc được smm_panel_ajax"}, "Không đọc được smm_panel_ajax")
        try:
            cfg = json.loads(m.group(1))
        except ValueError as e:
            raise ApiError(400, {"code": "heyfree_parse", "message": f"JSON smm_panel_ajax lỗi: {e}"}, str(e))
        cfg = cfg if isinstance(cfg, dict) else {}
        ajax_url = str(cfg.get("ajax_url") or "").strip()
        nonce = str(cfg.get("nonce") or "").strip()
        service, smin, smax = "", 0, 0
        sel = re.search(r'<select[^>]*id=["\']smm-service["\'][^>]*>(.*?)</select>', h, re.S | re.I)
        if sel:
            tags = re.findall(r"<option\b[^>]*>", sel.group(1), re.I)
            pick = next((tg for tg in tags if "selected" in tg.lower()), tags[0] if tags else "")
            if pick:
                mv = re.search(r'value=["\'](\d+)["\']', pick)
                mn = re.search(r'data-min=["\'](\d+)["\']', pick)
                mx = re.search(r'data-max=["\'](\d+)["\']', pick)
                service = mv.group(1) if mv else ""
                smin = int(mn.group(1)) if mn else 0
                smax = int(mx.group(1)) if mx else 0
        if not (ajax_url and nonce and service):
            raise ApiError(400, {"code": "heyfree_parse", "message": "Thiếu ajax_url/nonce/service"}, "Thiếu ajax_url/nonce/service")
        return {
            "ajax_url": ajax_url,
            "nonce": nonce,
            "service": service,
            "min": smin or 1,
            "max": smax or (smin or 1),
            "cooldown": float(cfg.get("cooldown") or 12),
        }

    def _hf_post(self, ep: Endpoint, ajax_url: str, fields: dict, page_url: str) -> dict:
        r = self._request(
            ep,
            "POST",
            ajax_url,
            files={str(k): (None, str(v)) for k, v in fields.items()},
            headers={
                "x-requested-with": "XMLHttpRequest",
                "accept": "application/json, text/javascript, */*; q=0.01",
                "origin": self.base,
                "referer": page_url,
            },
        )
        if r.status_code == 429:
            raise ApiError(
                429,
                {"code": "cooldown", "message": "HTTP 429", "retry_at": time.time() + 12 * 3600},
                "HTTP 429",
            )
        if r.status_code >= 500:
            raise ApiError(503, {"code": "heyfree_http", "message": (r.text or "")[:160] or f"HTTP {r.status_code}"}, "")
        try:
            d = r.json()
        except ValueError:
            raise ApiError(400, {"code": "heyfree_bad_response", "message": (r.text or "")[:160] or "Không phải JSON"}, "")
        return d if isinstance(d, dict) else {}

    def _heyfree_fail(self, msg: str, cooldown_s: float) -> None:
        low = (msg or "").lower()
        if any(w in low for w in ("not enough funds", "balance", "insufficient")):
            raise ApiError(503, {"code": "provider_out_of_funds", "message": msg or "Provider out of funds"}, msg or "")
        if any(w in low for w in ("wait", "limit", "cooldown", "already", "duplicate", "hours", "another order")):
            raise ApiError(
                429,
                {"code": "cooldown", "message": msg or "Cooldown", "retry_at": time.time() + max(cooldown_s, 60.0)},
                msg or "Cooldown",
            )
        raise ApiError(400, {"code": "heyfree_error", "message": msg or "HeyFree từ chối"}, msg or "HeyFree từ chối")

    def _order(self, kind: str, target: str, amount: int = 0) -> dict:
        ep = self._pick_endpoint()
        page_url = self.base + self.landings[kind]
        p = self._load_panel(ep, page_url)
        lo, hi = int(p["min"]), int(p["max"])
        qty = max(lo, min(hi, int(amount))) if int(amount or 0) > 0 else lo
        fp = self._fp()
        cooldown_s = float(p.get("cooldown") or 12) * 3600.0
        d1 = self._hf_post(
            ep,
            p["ajax_url"],
            {
                "action": "smm_panel_dupe_check",
                "nonce": p["nonce"],
                "service": p["service"],
                "link": target,
                "fp": fp,
            },
            page_url,
        )
        if not d1.get("success"):
            dd = d1.get("data") if isinstance(d1.get("data"), dict) else {}
            msg = str(dd.get("message") or d1.get("message") or "Duplicate order detected.")
            self._heyfree_fail(msg, cooldown_s)
        d2 = self._hf_post(
            ep,
            p["ajax_url"],
            {
                "action": "smm_panel_submit_order",
                "nonce": p["nonce"],
                "service": p["service"],
                "link": target,
                "quantity": str(qty),
                "fp": fp,
            },
            page_url,
        )
        if d2.get("success"):
            return {"status": "success", "delivery": {"amount": qty}, "next_at": time.time() + cooldown_s}
        dd2 = d2.get("data") if isinstance(d2.get("data"), dict) else {}
        msg2 = str(dd2.get("message") or d2.get("message") or "HeyFree từ chối")
        self._heyfree_fail(msg2, cooldown_s)
        raise ApiError(400, {"code": "heyfree_error", "message": msg2}, msg2)

    def send_follow(self, username: str, amount: int = 0) -> dict:
        return self._order("follow", self._follow_target(username), amount)

    def send_video(self, kind: str, username: str, aweme_id: str, amount: int = 0, raw_url: str = "") -> dict:
        if kind not in ("like", "view"):
            raise ApiError(400, {"code": "unsupported", "message": "HeyFree chỉ hỗ trợ like/view cho video"})
        return self._order(kind, self._follow_target(username, raw_url), amount)


# ---------- trạng thái & đọc đầu vào ----------
SAVE_FIELDS = (
    "target_id",
    "provider",
    "kind",
    "raw",
    "aweme_id",
    "username",
    "base_fl",
    "cur_fl",
    "exact_stat",
    "api_total",
    "real_total",
    "last_api",
    "last_real",
    "ok",
    "note",
)


def sync_real_total(t: dict) -> None:
    """Giữ Thực tăng luôn khớp đúng với (Sau - Gốc), không lệch hay cộng dồn ảo."""
    base, cur = t.get("base_fl"), t.get("cur_fl")
    if isinstance(base, int) and isinstance(cur, int):
        t["real_total"] = max(0, cur - base)


def apply_stat(t: dict, val: int | None, is_exact: bool = True) -> bool:
    """Cập nhật & đồng bộ Gốc/Sau/Thực tăng cho mục tiêu và mọi luồng web cùng mục tiêu đó."""
    if val is None:
        return False
    tid = t.get("target_id") or t["key"]
    with STATS_LOCK:
        shared = TARGET_STATS.setdefault(
            tid,
            {
                "base_fl": t.get("base_fl"),
                "cur_fl": t.get("cur_fl"),
                "exact_stat": bool(t.get("exact_stat")),
                "boot_checked": False,
                "look_tries": 0,
                "aweme_id": t.get("aweme_id") or "",
                "username": t.get("username") or "",
            },
        )
        if shared.get("exact_stat") and not is_exact and val >= 10000:
            return False
        if not shared.get("exact_stat") and is_exact and isinstance(shared.get("base_fl"), int) and shared["base_fl"] >= 10000:
            shared["base_fl"] = val
            shared["cur_fl"] = val
        else:
            if shared.get("base_fl") is None:
                shared["base_fl"] = val
            shared["cur_fl"] = val
        if is_exact:
            shared["exact_stat"] = True
        if t.get("aweme_id") and not shared.get("aweme_id"):
            shared["aweme_id"] = t["aweme_id"]
        if t.get("username") and not shared.get("username"):
            shared["username"] = t["username"]
        shared["boot_checked"] = True
        base_v = shared["base_fl"]
        cur_v = shared["cur_fl"]
        exact_v = bool(shared["exact_stat"])

        for row in list(TASKS.values()):
            if (row.get("target_id") or row["key"]) == tid:
                row["base_fl"] = base_v
                row["cur_fl"] = cur_v
                row["exact_stat"] = exact_v
                row["boot_checked"] = True
                if shared["aweme_id"] and not row.get("aweme_id"):
                    row["aweme_id"] = shared["aweme_id"]
                if shared["username"] and not row.get("username"):
                    row["username"] = shared["username"]
                sync_real_total(row)
    return True


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


_SAVE_IO_LOCK = threading.Lock()
_LAST_SAVED_JSON = ""
_ENTRIES_CACHE: dict[str, tuple[tuple[int, int], list[str]]] = {}


def save_state(force: bool = False) -> None:
    global LAST_SAVE_AT, _LAST_SAVED_JSON
    now = time.time()
    if not force and now - LAST_SAVE_AT < 5.0:
        return
    with STATE_LOCK:
        if not force and now - LAST_SAVE_AT < 5.0:
            return
        data = {k: {f: t.get(f) for f in SAVE_FIELDS} for k, t in list(TASKS.items())}
        LAST_SAVE_AT = now
    try:
        payload = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        return
    with _SAVE_IO_LOCK:
        if not force and payload == _LAST_SAVED_JSON:
            return
        try:
            tmp = f"{STATE_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, STATE_FILE)
            _LAST_SAVED_JSON = payload
        except Exception:
            pass


def read_entries(opts) -> list[str]:
    items: list[str] = []
    if opts.user:
        items.extend(x.strip() for x in re.split(r"[,\s]+", opts.user) if x.strip())
    if opts.file and os.path.exists(opts.file):
        try:
            st = os.stat(opts.file)
            sig = (int(st.st_mtime_ns), int(st.st_size))
            cached = _ENTRIES_CACHE.get(opts.file)
            if cached and cached[0] == sig:
                items.extend(cached[1])
            else:
                file_items: list[str] = []
                with open(opts.file, encoding="utf-8-sig") as f:
                    for line in f:
                        s = line.strip()
                        if s and not s.startswith("#"):
                            file_items.append(s)
                _ENTRIES_CACHE[opts.file] = (sig, file_items)
                items.extend(file_items)
        except OSError:
            pass
    return list(dict.fromkeys(items))


def new_task(raw: str, opts, saved: dict, provider: str = "tikfollowers", kind_override: str | None = None) -> dict | None:
    use_saved = not bool(getattr(opts, "fresh", False))
    _, cleaned_raw = split_entry_prefix(raw)
    kind = kind_override or detect_kind(raw, opts.mode, getattr(opts, "video_mode", "like"))
    prov = provider if provider in PROVIDERS else "tikfollowers"
    prov_name = PROVIDERS[prov]["name"]

    if kind == "follow":
        uname = clean_name(cleaned_raw)
        if not uname:
            return None
        tid = target_key(cleaned_raw, "follow")
        k = f"{tid}|{prov}"
        if use_saved:
            st = saved.get(k) or (saved.get(tid) or saved.get(uname.lower()) if prov == "tikfollowers" else {}) or {}
        else:
            st = {}
    else:
        tid = target_key(cleaned_raw, kind)
        vid = video_id(cleaned_raw)
        k = f"{tid}|{prov}"
        uname = clean_name(cleaned_raw) if "tiktok.com/@" in cleaned_raw.lower() else ""
        if use_saved:
            legacy_match = (saved.get(tid) or saved.get(vid) or saved.get(cleaned_raw.strip().lower())) if kind == "like" else saved.get(tid)
            st = saved.get(k) or (legacy_match if prov == "tikfollowers" else {}) or {}
        else:
            st = {}

    base_fl = st.get("base_fl")
    cur_fl = st.get("cur_fl")
    exact_stat = bool(st.get("exact_stat"))
    if isinstance(base_fl, int) and base_fl >= 10000 and not exact_stat:
        base_fl = None
        cur_fl = None

    with STATS_LOCK:
        shared = TARGET_STATS.get(tid)
        if shared is None:
            init_base = int(base_fl) if isinstance(base_fl, int) else None
            init_aweme = st.get("aweme_id") or (video_id(cleaned_raw) if kind in ("like", "view") else "")
            shared = {
                "base_fl": init_base,
                "cur_fl": int(cur_fl) if isinstance(cur_fl, int) else None,
                "exact_stat": exact_stat,
                "boot_checked": bool(init_base is not None and (kind == "follow" or init_aweme)),
                "look_tries": 0,
                "aweme_id": init_aweme,
                "username": st.get("username") or uname,
            }
            TARGET_STATS[tid] = shared
        else:
            if shared["base_fl"] is None and isinstance(base_fl, int):
                shared["base_fl"] = base_fl
                if shared["cur_fl"] is None and isinstance(cur_fl, int):
                    shared["cur_fl"] = cur_fl
                if exact_stat:
                    shared["exact_stat"] = True

        t = {
            "key": k,
            "target_id": tid,
            "provider": prov,
            "provider_name": prov_name,
            "kind": kind,
            "raw": cleaned_raw,
            "aweme_id": shared["aweme_id"] or st.get("aweme_id") or (video_id(cleaned_raw) if kind in ("like", "view") else ""),
            "username": shared["username"] or st.get("username") or uname,
            "base_fl": shared["base_fl"],
            "cur_fl": shared["cur_fl"],
            "exact_stat": bool(shared["exact_stat"]),
            "api_total": int(st.get("api_total") or st.get("delivered") or 0),
            "real_total": int(st.get("real_total") or 0),
            "last_api": int(st.get("last_api") or 0),
            "last_real": int(st.get("last_real") or 0),
            "ok": int(st.get("ok") or st.get("requests_ok") or 0),
            "note": "",
            "ready_at": 0.0,
            "verify_at": 0.0,
            "recheck_at": 0.0,
            "verify_pre": None,
            "verify_expected": 0,
            "boot_checked": bool(shared.get("boot_checked")),
            "dead": False,
            "tries": 0,
            "err_streak": 0,
            "look_tries": int(shared.get("look_tries") or 0),
            "phase": "init",
            "wait_reason": "",
            "api_ms_last": float(st.get("api_ms_last") or 0.0),
            "api_ms_total": float(st.get("api_ms_total") or 0.0),
            "captcha_ms_last": float(st.get("captcha_ms_last") or 0.0),
            "delay_s_last": float(st.get("delay_s_last") or 0.0),
            "delay_s_total": float(st.get("delay_s_total") or 0.0),
            "last_error": str(st.get("last_error") or ""),
        }
    if t["base_fl"] is None:
        t["real_total"] = 0
    else:
        sync_real_total(t)
    return t


def task_label(t: dict) -> str:
    base_lbl = (
        f"@{t['username']}"
        if t["kind"] == "follow"
        else ((f"@{t['username']} " if t["username"] else "") + (t["aweme_id"] or t["raw"][:40]))
    )
    prov_lbl = t.get("provider_name")
    return f"{base_lbl} ({prov_lbl})" if prov_lbl else base_lbl


def fmt_num(val: int | None) -> str:
    if val is None:
        return "Chưa có"
    return f"{val:,}".replace(",", ".")


def fmt_delta(t: dict) -> Text:
    base, cur = t.get("base_fl"), t.get("cur_fl")
    if isinstance(base, int) and isinstance(cur, int):
        diff = cur - base
        style = "bold bright_green" if diff > 0 else ("red" if diff < 0 else "dim")
        sign = "+" if diff > 0 else ""
        return Text(f"{sign}{diff:,}".replace(",", "."), style=style)
    return Text("-", style="dim")


_KIND_UI = {
    "follow": ("Follow", "bold bright_cyan"),
    "like": ("Like", "bold bright_magenta"),
    "view": ("View", "bold bright_yellow"),
}


def _aggregate_stats(tasks: list[dict]) -> tuple[int, int, int, int, int, int, int, int, int]:
    unique_targets: dict[str, tuple[str, int, bool]] = {}
    api_by_kind = {"follow": 0, "like": 0, "view": 0}
    dead_count = 0
    for t in tasks:
        if t.get("dead"):
            dead_count += 1
        tid = t.get("target_id") or t["key"]
        prev = unique_targets.get(tid)
        is_alive = not bool(t.get("dead"))
        k_kind = t["kind"] if t["kind"] in api_by_kind else "like"
        unique_targets[tid] = (k_kind, int(t.get("real_total") or 0), (prev[2] if prev else False) or is_alive)
        api_by_kind[k_kind] += int(t.get("api_total") or 0)

    real_by_kind = {
        k_name: sum(v for k, v, _ in unique_targets.values() if k == k_name)
        for k_name in ("follow", "like", "view")
    }
    total_targets = len(unique_targets)
    active_targets = sum(1 for _, _, alive in unique_targets.values() if alive)
    return (
        total_targets,
        active_targets,
        dead_count,
        real_by_kind["follow"],
        api_by_kind["follow"],
        real_by_kind["like"],
        api_by_kind["like"],
        real_by_kind["view"],
        api_by_kind["view"],
    )


def _target_display_name(t: dict) -> str:
    if t["kind"] in ("like", "view"):
        vid = t.get("aweme_id") or ""
        if t.get("username") and vid:
            return f"@{t['username']} ·{vid[-4:]}"
        return f"@{t['username']}" if t.get("username") else (vid or (t.get("raw") or "")[:20])
    return f"@{t['username']}" if t.get("username") else (t.get("aweme_id") or (t.get("raw") or "")[:20])


def _append_status(
    st: Text, t: dict, pause_snapshot: dict, now: float, *, compact: bool, show_prov: bool = False, narrow: bool = False
) -> None:
    prov = t.get("provider") or "tikfollowers"
    kind = t.get("kind") or ""
    if show_prov:
        p_meta = PROVIDERS.get(prov, {})
        st.append(p_meta.get("short", prov[:2].upper()), style=f"bold {p_meta.get('style', 'white')}")
        if not narrow:
            st.append(" ", style="dim")

    p_until = _pause_from_map(pause_snapshot, prov, kind).get("until", 0.0)
    wake = max(t["ready_at"], p_until)
    rem = wake - now
    h_fn = human_narrow if narrow else human

    if t["dead"]:
        note = t.get("note") or "Lỗi"
        max_n = 7 if narrow else 12
        if compact and len(note) > max_n:
            note = note[: max_n - 1] + "."
        st.append(f"x{note}" if narrow else f"x {note}", style="bold red")
    elif t["phase"] == "resolve":
        st.append("~Chk" if narrow else ("~ Check..." if compact else "~ Đang kiểm tra..."), style="bright_cyan")
    elif t["phase"] == "sending":
        st.append(">Gửi" if narrow else ("> Gửi..." if compact else "> Đang gửi..."), style="bold bright_yellow")
    elif t["phase"] == "verify":
        v_rem = max(0.0, t.get("verify_at", 0.0) - now)
        if narrow:
            st.append(f"?{h_fn(v_rem)}" if v_rem > 0.5 else "?Đo", style="bold cyan")
        elif compact:
            st.append(f"? Đo {human(v_rem)}" if v_rem > 0.5 else "? Đang đo", style="bold cyan")
        else:
            st.append(f"? Đo thật {human(v_rem)}..." if v_rem > 0.5 else "? Đang đo số thật...", style="bold cyan")
    elif rem > 0.5:
        if p_until >= t["ready_at"] and p_until > now:
            if narrow:
                st.append(f"||{h_fn(rem)}", style="yellow")
            elif compact:
                st.append(f"|| Nghỉ {human(rem)}", style="yellow")
            else:
                st.append(f"|| Nghỉ chung {human(rem)} ({clock(wake)})", style="yellow")
        else:
            st_style = "bright_white" if rem <= 60 else "grey74"
            if compact or narrow:
                st.append(h_fn(rem), style=st_style)
            else:
                st.append(f"Chờ {human(rem)} ({clock(wake)})", style=st_style)
    else:
        st.append("+OK" if narrow else "+ Sẵn sàng", style="bold bright_green")


# ---------- giao diện CMD (Rich) ----------
def build_dashboard(clients: dict[str, Tik], opts) -> Group:
    now = time.time()
    with STATE_LOCK:
        tasks = list(TASKS.values())
    (
        total_targets,
        active_targets,
        dead_count,
        total_follow_real,
        total_follow_api,
        total_like_real,
        total_like_api,
        total_view_real,
        total_view_api,
    ) = _aggregate_stats(tasks)
    total_ok = sum(t["ok"] for t in tasks)
    total_req = sum(c.requests_made for c in clients.values())
    any_cli = next(iter(clients.values()))
    providers = list(getattr(opts, "providers", None) or [k for k in PROVIDERS if k in clients] or ["tikfollowers"])
    multi_web = len(providers) > 1
    split_mode = bool(getattr(opts, "split", False))
    web_names = " + ".join(PROVIDERS[p]["name"] for p in providers if p in PROVIDERS) or PROVIDERS["tikfollowers"]["name"]

    with PAUSE_LOCK:
        pause_snapshot = {k: dict(v) for k, v in PROVIDER_PAUSES.items()}
    with LOG_LOCK:
        recent = list(LOGS)

    term_h = CONSOLE.size.height if CONSOLE else 36
    term_w = CONSOLE.size.width if CONSOLE else 140
    narrow = term_w < 118
    ultra_narrow = term_w < 86
    recent_shown = recent[-(3 if term_h < 28 else 5):]

    header = Table.grid(expand=True)
    header.add_column(justify="left", ratio=4)
    header.add_column(justify="right", width=19 if narrow else 26, no_wrap=True)

    dot_sep = " • " if narrow else "  •  "
    title_line = Text(no_wrap=True, overflow="ellipsis")
    title_line.append("TIKTOK BOOST" if not narrow else "TIKBOOST", style="bold bright_cyan")
    title_line.append(dot_sep, style="dim")
    for idx_p, p_key in enumerate(providers):
        if idx_p > 0:
            title_line.append("+" if narrow else " + ", style="dim")
        pm = PROVIDERS.get(p_key, {})
        title_line.append(pm.get("short", p_key) if narrow else pm.get("name", p_key), style=f"bold {pm.get('style', 'white')}")
    if any(t.get("provider") == "leofame" for t in tasks) and "leofame" not in providers:
        title_line.append("+" if narrow else " + ", style="dim")
        title_line.append("LF" if narrow else "Leofame", style=f"bold {PROVIDERS['leofame']['style']}")
    title_line.append(dot_sep, style="dim")
    title_line.append(f"{opts.mode.upper()}", style="white")
    if opts.file:
        title_line.append(dot_sep, style="dim")
        title_line.append(opts.file, style="white")
    if not narrow:
        title_line.append(dot_sep, style="dim")
        title_line.append("Sync: ", style="dim")
        title_line.append("BẬT" if opts.sync else "TẮT", style="bold bright_green" if opts.sync else "yellow")
    title_line.append(dot_sep, style="dim")
    net_info = f"{len(any_cli.endpoints)} proxy" if any_cli.has_proxies else f"{opts.concurrency} req/web"
    title_line.append(f"{opts.workers}T" if narrow else f"{opts.workers} luồng ({net_info})", style="white")

    right_line = Text()
    if narrow:
        right_line.append(f"{uptime_str(START_TIME)}", style="bold white")
        right_line.append(f"|{dt.datetime.now():%H:%M:%S}", style="grey74")
    else:
        right_line.append(f"Up {uptime_str(START_TIME)}", style="bold white")
        right_line.append(f"  |  {dt.datetime.now():%H:%M:%S}", style="grey74")
    header.add_row(title_line, right_line)

    stats = Text(no_wrap=True, overflow="ellipsis")
    s_sep = " | " if narrow else "  |  "
    stats.append("MT:" if narrow else "Mục tiêu: ", style="dim")
    stats.append(f"{active_targets}", style="bold bright_cyan")
    stats.append(f"/{total_targets}", style="dim")
    if multi_web:
        stats.append(f"({len(tasks)}L)" if narrow else f" ({len(tasks)} luồng)", style="dim")
    if dead_count:
        stats.append(f"({dead_count}x)" if narrow else f" ({dead_count} lỗi)", style="bold red")
    for lbl_n, lbl_w, r_v, a_v, st_c in (
        ("FL:", "FL: ", total_follow_real, total_follow_api, "bold bright_green"),
        ("LK:", "Like: ", total_like_real, total_like_api, "bold bright_magenta"),
        ("VW:", "View: ", total_view_real, total_view_api, "bold bright_yellow"),
    ):
        stats.append(s_sep, style="dim")
        stats.append(lbl_n if narrow else lbl_w, style="dim")
        stats.append(f"+{r_v:,}", style=st_c)
        stats.append("(" if narrow else " (API ", style="dim")
        stats.append(f"+{a_v:,}", style="yellow")
        stats.append(")", style="dim")
    stats.append(s_sep, style="dim")
    stats.append("OK:" if narrow else "OK: ", style="dim")
    stats.append(f"{total_ok}", style="bold white")
    stats.append(s_sep, style="dim")
    stats.append("R:" if narrow else "Req: ", style="dim")
    stats.append(f"{total_req}", style="white")
    send_samples = [float(t.get("api_ms_last") or 0.0) for t in tasks if t.get("api_ms_last")]
    if send_samples:
        stats.append(s_sep, style="dim")
        stats.append("Gửi:" if narrow else "Gửi TB: ", style="dim")
        stats.append(f"{sum(send_samples) / len(send_samples):.0f}ms", style="white")
    err_now = sum(1 for t in tasks if t.get("last_error"))
    if err_now:
        stats.append(s_sep, style="dim")
        stats.append("Lỗi: ", style="dim")
        stats.append(f"{err_now}", style="bold red")

    header_items = [header, stats]
    pause_lines = 0
    banner_provs = list(providers)
    if "leofame" not in banner_provs and any(t.get("provider") == "leofame" for t in tasks):
        banner_provs.append("leofame")
    for p_key in banner_provs:
        for k_sub in ("", "follow", "like", "view"):
            pst = pause_snapshot.get(_pause_key(p_key, k_sub)) or {}
            p_until = pst.get("until", 0.0)
            if p_until > now:
                pause_lines += 1
                p_txt = Text(no_wrap=True, overflow="ellipsis")
                k_tag = f" ({k_sub.upper()})" if k_sub else ""
                p_txt.append(f"[TẠM NGHỈ {PROVIDERS[p_key]['name'].upper()}{k_tag}] ", style="bold yellow")
                p_txt.append(f"còn {human(p_until - now)} ", style="bold white")
                p_txt.append(f"(chạy lại lúc {clock(p_until)})", style="yellow")
                if pst.get("reason"):
                    p_txt.append(f" - {pst['reason']}", style="dim")
                header_items.append(p_txt)

    overhead = 12 + pause_lines + max(1, len(recent_shown))
    max_rows = max(4, term_h - overhead)

    header_panel = Panel(
        Group(*header_items),
        box=box.ROUNDED,
        border_style="cyan",
        padding=(0, 1),
    )

    tbl = Table(
        box=box.ROUNDED,
        border_style="bright_black",
        header_style="bold white on #1e293b",
        row_styles=["", "on #141c2b"],
        expand=True,
        show_lines=False,
        pad_edge=not narrow,
        padding=(0, 0) if narrow else (0, 1),
    )

    kind_short_map = {"follow": "FL", "like": "LK", "view": "VW"}
    grouped_view = multi_web and not split_mode
    if grouped_view:
        prov_shorts = "/".join(PROVIDERS[p]["short"] for p in providers if p in PROVIDERS)
        prov_pipes = ("|" if narrow else " | ").join(PROVIDERS[p]["short"] for p in providers if p in PROVIDERS)
        if narrow:
            api_col_w = 11 if len(providers) >= 3 else 9
            ok_col_w = 6 if len(providers) >= 3 else 5
            tbl.add_column("#", justify="right", style="dim", width=2, no_wrap=True)
            tbl.add_column("Lo", width=3, no_wrap=True)
            tbl.add_column("Mục tiêu", style="bright_cyan", ratio=2, min_width=13, max_width=22, no_wrap=True, overflow="ellipsis")
            if not ultra_narrow:
                tbl.add_column("Gốc", justify="right", width=6, no_wrap=True)
            tbl.add_column("Sau", justify="right", width=6, no_wrap=True)
            tbl.add_column("Thực", justify="right", width=5, no_wrap=True)
            tbl.add_column(f"API", justify="right", width=api_col_w, no_wrap=True)
            tbl.add_column("Lần", justify="right", width=ok_col_w, no_wrap=True)
            tbl.add_column(f"TT ({prov_pipes})", ratio=3, min_width=20, no_wrap=True, overflow="ellipsis")
        else:
            api_col_w = 15 if len(providers) >= 3 else 12
            ok_col_w = 8 if len(providers) >= 3 else 6
            st_min_w = 28 if len(providers) >= 3 else 22
            tbl.add_column("#", justify="right", style="dim", width=2, no_wrap=True)
            tbl.add_column("Loại", width=6, no_wrap=True)
            tbl.add_column("Mục tiêu", style="bright_cyan", ratio=1, min_width=15, max_width=22, no_wrap=True, overflow="ellipsis")
            tbl.add_column("Gốc", justify="right", width=8, no_wrap=True)
            tbl.add_column("Sau", justify="right", width=8, no_wrap=True)
            tbl.add_column("Thực", justify="right", width=6, no_wrap=True)
            tbl.add_column(f"API ({prov_shorts})", justify="right", width=api_col_w, no_wrap=True)
            tbl.add_column("Lần", justify="right", width=ok_col_w, no_wrap=True)
            tbl.add_column(f"Trạng thái ({prov_pipes})", ratio=3, min_width=st_min_w, no_wrap=True, overflow="ellipsis")
    elif multi_web:
        tbl.add_column("#", justify="right", style="dim", width=2, no_wrap=True)
        tbl.add_column("Lo" if narrow else "Loại", width=3 if narrow else 6, no_wrap=True)
        tbl.add_column("Mục tiêu", style="bright_cyan", ratio=2 if narrow else 1, min_width=13 if narrow else 15, max_width=22, no_wrap=True, overflow="ellipsis")
        tbl.add_column("Web", width=4 if narrow else 12, no_wrap=True)
        if not ultra_narrow:
            tbl.add_column("Gốc", justify="right", width=6 if narrow else 8, no_wrap=True)
        tbl.add_column("Sau", justify="right", width=6 if narrow else 8, no_wrap=True)
        tbl.add_column("Thực", justify="right", width=5 if narrow else 7, no_wrap=True)
        tbl.add_column("API" if narrow else "API báo", justify="right", width=6 if narrow else 8, no_wrap=True)
        tbl.add_column("Lần", justify="right", width=3 if narrow else 4, no_wrap=True)
        tbl.add_column("TT" if narrow else "Trạng thái", ratio=3, min_width=14 if narrow else 18, no_wrap=True, overflow="ellipsis")
    else:
        tbl.add_column("#", justify="right", style="dim", width=2, no_wrap=True)
        tbl.add_column("Lo" if narrow else "Loại", width=3 if narrow else 6, no_wrap=True)
        tbl.add_column("Mục tiêu", style="bright_cyan", ratio=2 if narrow else 1, min_width=13 if narrow else 15, max_width=22, no_wrap=True, overflow="ellipsis")
        if not ultra_narrow:
            tbl.add_column("Gốc", justify="right", width=6 if narrow else 8, no_wrap=True)
        tbl.add_column("Sau", justify="right", width=6 if narrow else 8, no_wrap=True)
        tbl.add_column("Thực", justify="right", width=5 if narrow else 7, no_wrap=True)
        tbl.add_column("API" if narrow else "API báo", justify="right", width=6 if narrow else 8, no_wrap=True)
        tbl.add_column("Lần", justify="right", width=3 if narrow else 4, no_wrap=True)
        tbl.add_column("TT" if narrow else "Trạng thái", ratio=3, min_width=14 if narrow else 18, no_wrap=True, overflow="ellipsis")

    if not tasks:
        empty_msg = Text(f"Chờ thêm ({opts.file or 'stdin'})", style="yellow")
        if multi_web and split_mode:
            row_empty = ["-", "-", empty_msg, "-", "-", "-", "-", "-", "0", Text("Đang chờ...", style="dim")]
        else:
            row_empty = ["-", "-", empty_msg, "-", "-", "-", "-", "0", Text("Đang chờ...", style="dim")]
        if ultra_narrow:
            row_empty.pop(4 if (multi_web and split_mode) else 3)
        tbl.add_row(*row_empty)
    elif grouped_view:
        groups: dict[str, list[dict]] = {}
        for t in tasks:
            tid = t.get("target_id") or t["key"]
            groups.setdefault(tid, []).append(t)
        group_list = list(groups.values())

        hidden_count = 0
        if len(group_list) > max_rows:
            def _group_rank(pair: tuple[int, list[dict]]) -> tuple[int, float, int]:
                i_g, grp = pair
                has_active = any(x["phase"] in ("sending", "resolve", "verify") for x in grp)
                all_dead = all(x.get("dead") for x in grp)
                earliest = min(x["ready_at"] for x in grp)
                return (0 if has_active else (2 if all_dead else 1), earliest, i_g)

            ranked = sorted(enumerate(group_list, 1), key=_group_rank)
            chosen = sorted(ranked[: max_rows - 1], key=lambda pair: pair[0])
            hidden_count = len(group_list) - len(chosen)
        else:
            chosen = list(enumerate(group_list, 1))

        for idx, grp in chosen:
            by_prov = {x.get("provider") or "tikfollowers": x for x in grp}
            rep = grp[0]
            k_lbl, k_style = _KIND_UI.get(rep["kind"], ("Like", "bold bright_magenta"))
            kind_txt = Text(kind_short_map.get(rep["kind"], k_lbl) if narrow else k_lbl, style=k_style)
            user = _target_display_name(rep)

            base_val = next((x["base_fl"] for x in grp if x.get("base_fl") is not None), None)
            cur_val = next((x["cur_fl"] for x in grp if x.get("cur_fl") is not None), None)
            real_val = max((int(x.get("real_total") or 0) for x in grp), default=0)

            base_txt = Text(f"{base_val:,}".replace(",", "."), style="grey82") if base_val is not None else Text("-", style="dim")
            cur_txt = Text(f"{cur_val:,}".replace(",", "."), style="bold bright_cyan") if cur_val is not None else Text("-", style="dim")
            real_txt = Text(f"+{real_val:,}".replace(",", "."), style="bold bright_green") if real_val > 0 else Text("-", style="dim")

            api_txt = Text()
            ok_txt = Text()
            st_txt = Text()
            row_provs = [p for p in providers if p in by_prov]
            if not row_provs:
                row_provs = [p for p in by_prov if p in PROVIDERS] or list(by_prov.keys())
            st_sep = "|" if narrow else "  |  "
            for pi, p_key in enumerate(row_provs):
                pt = by_prov.get(p_key)
                p_style = PROVIDERS.get(p_key, {}).get("style", "white")
                if pi > 0:
                    api_txt.append("/", style="dim")
                    ok_txt.append("/", style="dim")
                    st_txt.append(st_sep, style="dim")

                a_val = int(pt.get("api_total") or 0) if pt else 0
                o_val = int(pt.get("ok") or 0) if pt else 0
                api_txt.append(f"+{a_val:,}" if a_val > 0 else "-", style=p_style if a_val > 0 else "dim")
                ok_txt.append(str(o_val), style=p_style if o_val > 0 else "dim")
                if pt:
                    _append_status(st_txt, pt, pause_snapshot, now, compact=True, show_prov=True, narrow=narrow)
                else:
                    st_txt.append(PROVIDERS[p_key]["short"], style=f"bold {p_style}")
                    st_txt.append("-" if narrow else " -", style="dim")

            if narrow and ultra_narrow:
                tbl.add_row(str(idx), kind_txt, user, cur_txt, real_txt, api_txt, ok_txt, st_txt)
            else:
                tbl.add_row(str(idx), kind_txt, user, base_txt, cur_txt, real_txt, api_txt, ok_txt, st_txt)

        if hidden_count > 0:
            if narrow and ultra_narrow:
                tbl.add_row(
                    "..", Text("+", style="dim"), Text(f"Còn {hidden_count} mục tiêu", style="dim"),
                    "-", "-", "-", "-", Text("Phóng to để xem thêm", style="dim"),
                )
            else:
                tbl.add_row(
                    "..", Text("+", style="dim"), Text(f"Còn {hidden_count} mục tiêu nữa", style="dim"),
                    "-", "-", "-", "-", "-", Text("Phóng to CMD để xem thêm", style="dim"),
                )
    else:
        hidden_count = 0
        if len(tasks) > max_rows:
            ranked = sorted(
                enumerate(tasks, 1),
                key=lambda pair: (
                    0 if pair[1]["phase"] in ("sending", "resolve", "verify") else (2 if pair[1]["dead"] else 1),
                    pair[1]["ready_at"],
                    pair[0],
                ),
            )
            chosen = sorted(ranked[: max_rows - 1], key=lambda pair: pair[0])
            hidden_count = len(tasks) - len(chosen)
        else:
            chosen = list(enumerate(tasks, 1))

        for idx, t in chosen:
            k_lbl, k_style = _KIND_UI.get(t["kind"], ("Like", "bold bright_magenta"))
            kind_txt = Text(kind_short_map.get(t["kind"], k_lbl) if narrow else k_lbl, style=k_style)
            user = _target_display_name(t)
            prov = t.get("provider") or "tikfollowers"
            p_meta = PROVIDERS.get(prov, {})
            web_txt = Text(p_meta.get("short", prov) if narrow else p_meta.get("name", prov), style=p_meta.get("style", "white"))

            st_text = Text()
            _append_status(st_text, t, pause_snapshot, now, compact=narrow, show_prov=False, narrow=narrow)

            base_txt = Text(f"{t['base_fl']:,}".replace(",", "."), style="grey82") if t["base_fl"] is not None else Text("-", style="dim")
            cur_txt = Text(f"{t['cur_fl']:,}".replace(",", "."), style="bold bright_cyan") if t["cur_fl"] is not None else Text("-", style="dim")
            api_txt = Text(
                f"+{t['api_total']:,}" if t["api_total"] > 0 else "-",
                style="yellow" if t["api_total"] > 0 else "dim",
            )
            real_txt = Text(
                f"+{t['real_total']:,}".replace(",", ".") if t["real_total"] > 0 else "-",
                style="bold bright_green" if t["real_total"] > 0 else "dim",
            )

            if multi_web:
                if ultra_narrow:
                    tbl.add_row(str(idx), kind_txt, user, web_txt, cur_txt, real_txt, api_txt, str(t["ok"]), st_text)
                else:
                    tbl.add_row(str(idx), kind_txt, user, web_txt, base_txt, cur_txt, real_txt, api_txt, str(t["ok"]), st_text)
            else:
                if ultra_narrow:
                    tbl.add_row(str(idx), kind_txt, user, cur_txt, real_txt, api_txt, str(t["ok"]), st_text)
                else:
                    tbl.add_row(str(idx), kind_txt, user, base_txt, cur_txt, real_txt, api_txt, str(t["ok"]), st_text)

        if hidden_count > 0:
            if multi_web:
                row_more = [
                    "..", Text("+", style="dim"), Text(f"Còn {hidden_count} luồng", style="dim"),
                    "-", "-", "-", "-", "-", "-", Text("Phóng to để xem thêm", style="dim"),
                ]
                if ultra_narrow:
                    row_more.pop(4)
                tbl.add_row(*row_more)
            else:
                row_more = [
                    "..", Text("+", style="dim"), Text(f"Còn {hidden_count} mục tiêu", style="dim"),
                    "-", "-", "-", "-", "-", Text("Phóng to để xem thêm", style="dim"),
                ]
                if ultra_narrow:
                    row_more.pop(3)
                tbl.add_row(*row_more)

    log_lines = []
    icon_map = {
        "ok": ("+", "bold bright_green"),
        "send": (">", "bold yellow"),
        "wait": ("~", "grey74"),
        "warn": ("!", "bold yellow"),
        "err": ("x", "bold red"),
        "info": ("•", "bright_cyan"),
    }
    if not recent_shown:
        log_lines.append(Text("Chưa có hoạt động nào.", style="dim"))
    else:
        for ts, lvl, msg in recent_shown:
            icon, style = icon_map.get(lvl, ("•", "white"))
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(f"[{ts}] ", style="dim")
            line.append(f"{icon} ", style=style)
            line.append(msg, style="white" if lvl in ("info", "send") else style)
            log_lines.append(line)

    log_panel = Panel(
        Group(*log_lines),
        title="[bold white]Nhật ký gần đây[/bold white]",
        title_align="left",
        box=box.ROUNDED,
        border_style="bright_black",
        padding=(0, 1),
    )

    footer_src = f"Tự động quét {opts.file} mỗi 10s  •  " if opts.file else ""
    footer_mode = "  •  Thêm --split nếu muốn tách từng dòng theo web" if grouped_view else ""
    footer = Text(f" {footer_src}Nhấn Ctrl+C để dừng và lưu file CSV{footer_mode}", style="dim", no_wrap=True, overflow="ellipsis")

    return Group(header_panel, tbl, log_panel, footer)


# ---------- xử lý từng mục tiêu ----------
def need_resolve(t: dict) -> bool:
    if t["kind"] == "follow":
        return bool(t["username"]) and (not t.get("boot_checked") or (t["base_fl"] is None and t["look_tries"] < 4))
    return t["kind"] in ("like", "view") and (not t["aweme_id"] or not t.get("boot_checked") or (t["base_fl"] is None and t["look_tries"] < 4))


def resolve(cli: Tik, t: dict) -> None:
    t["phase"] = "resolve"
    t["look_tries"] += 1
    if t["kind"] == "follow":
        fl, is_exact = cli.check_followers_detail(t["username"], ttl=25.0, force=False)
        if fl is not None:
            apply_stat(t, fl, is_exact)
            t["boot_checked"] = True
            t["note"] = ""
        elif t["look_tries"] >= 2:
            t["boot_checked"] = True
        t["phase"] = "init"
        return

    stat_kind = "view" if t["kind"] == "view" else "like"
    stat_name = "View" if stat_kind == "view" else "Like"
    try:
        cnt, aid, uname = cli.check_video_stat(t["raw"], stat=stat_kind, aweme_id=t["aweme_id"], ttl=25.0, force=False)
    except ApiError as e:
        if e.not_found:
            t["dead"], t["phase"], t["note"] = True, "dead", "Không tìm thấy video"
            say(f"Bỏ qua {t['raw'][:55]} — server không thấy video", "err")
        elif not t["aweme_id"]:
            defer(t, time.time() + min(600, 30 * t["look_tries"]), False, "Thử tra lại")
            t["note"] = f"Lỗi tra ({e.status})"
            say(f"Lỗi tra video {t['raw'][:50]}: {e.status} {e.code or '-'} {e.message}", "warn")
        else:
            t["boot_checked"] = True
            t["phase"] = "init"
        return
    except Exception as e:
        if not t["aweme_id"]:
            defer(t, time.time() + 60, False, "Lỗi mạng")
            t["note"] = "Lỗi mạng"
        else:
            t["boot_checked"] = True
            t["phase"] = "init"
        say(f"Lỗi tra video: {e}", "warn")
        return

    if aid:
        t["aweme_id"] = aid
    if uname and not t["username"]:
        t["username"] = uname
    if cnt is not None:
        apply_stat(t, cnt, is_exact=True)
    if not t["aweme_id"]:
        defer(t, time.time() + 300, False, "Chưa lấy được ID")
        say(f"Không lấy được ID video: {t['raw'][:55]}", "warn")
    else:
        t["boot_checked"] = True
        t["phase"] = "init"
        t["note"] = ""
        stat_txt = f" · {stat_name}: {fmt_num(cnt)}" if cnt is not None else ""
        say(f"Nhận video {t['aweme_id']}" + (f" @{t['username']}" if t["username"] else "") + stat_txt, "info")


def _classify_body_limit(resp: dict) -> str | None:
    if not isinstance(resp, dict):
        return None
    if resp.get("daily_limit"):
        return "daily"
    code = str(resp.get("code") or "").lower()
    status = str(resp.get("status") or resp.get("outcome") or "").lower()
    msg = str(resp.get("message") or "").lower()
    if code in ("cooldown", "rate_limited", "too_many_requests") or status in ("cooldown", "rate_limited"):
        return "cooldown"
    if "daily" in msg and "limit" in msg:
        return "daily"
    if "cooldown" in msg or "rate limit" in msg or "too many" in msg:
        return "cooldown"
    return None


def _is_confirmed_delivery(resp: dict) -> tuple[bool, int]:
    """Chỉ xác nhận thành công khi response không báo lỗi/giới hạn và có bằng chứng giao."""
    if not isinstance(resp, dict):
        return False, 0
    if resp.get("success") is False or resp.get("error") is True:
        return False, 0
    if _classify_body_limit(resp) is not None:
        return False, 0
    status = str(resp.get("status") or resp.get("outcome") or "").lower()
    if status in ("error", "failed", "rejected", "denied"):
        return False, 0
    gave = _extract_int(resp, ("delivery.amount", "amount", "delivered"))
    if gave is not None and gave > 0:
        return True, gave
    if status in ("ok", "success", "accepted", "completed", "sent"):
        return True, 0
    return False, 0


def _reset_503_breaker(provider: str, kind: str = "") -> None:
    key = _pause_key(provider, kind)
    with PAUSE_LOCK:
        st = PROVIDER_PAUSES.setdefault(key, {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0})
        st["consec_503"] = 0
        st["breaker"] = 0


def _trip_503_breaker(cli: Tik, kind: str = "", reason_tag: str = "503") -> float | None:
    """Tăng bộ đếm quá tải riêng theo từng (web, loại dịch vụ) để lỗi Like không làm Follow nghỉ oan."""
    if cli.multi_proxy:
        return None
    key = _pause_key(cli.provider, kind)
    with PAUSE_LOCK:
        st = PROVIDER_PAUSES.setdefault(key, {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0})
        st["consec_503"] += 1
        if st["consec_503"] < 4:
            return None
        st["breaker"] = min(st["breaker"] + 1, 3)
        st["consec_503"] = 0
        delay = 60.0 * (2 ** (st["breaker"] - 1)) + random.uniform(5, 15)
        wake = time.time() + delay
        if wake > st["until"]:
            st["until"] = wake
            k_tag = f" ({kind.upper()})" if kind else ""
            st["reason"] = f"{cli.provider_name}{k_tag} quá tải ({reason_tag}) — tạm nghỉ {human(delay)}"
        return wake


def send_one(cli: Tik, t: dict, opts) -> None:
    kind = t["kind"]
    unit = "follow" if kind == "follow" else ("view" if kind == "view" else "like")
    label = task_label(t)

    gate_fn = getattr(cli, "token_gate_until", None)
    gate_until = gate_fn() if gate_fn else 0.0
    if gate_until > time.time():
        t["note"] = f"Chờ {human(gate_until - time.time())}"
        defer(t, gate_until + 1.0, False, "Chờ lấy token lại")
        return

    t["phase"] = "wait"
    t["wait_reason"] = "Xếp hàng gửi"
    cli.pace_send(opts.pace)
    if STOP.is_set():
        return

    sem = INFLIGHT_SEM.get(cli.provider) if isinstance(INFLIGHT_SEM, dict) else INFLIGHT_SEM
    if sem and not _sem_acquire_stop(sem):
        return
    t["phase"] = "sending"
    try:
        gate_until = gate_fn() if gate_fn else 0.0
        if gate_until > time.time():
            t["note"] = f"Chờ {human(gate_until - time.time())}"
            defer(t, gate_until + 1.0, False, "Chờ lấy token lại")
            return
        if STOP.is_set():
            return
        _usage_inc_provider(cli.provider)
        _usage_inc_global()
        say(f"Gửi {opts.amount or 'mặc định'} {unit} -> {label}", "send")
        if t["base_fl"] is None:
            if kind == "follow":
                pre, pre_exact = cli.check_followers_detail(t["username"], ttl=25.0, force=False)
                if pre is not None:
                    apply_stat(t, pre, pre_exact)
            else:
                try:
                    pre_val, aid, uname = cli.check_video_stat(
                        t["raw"], stat=unit, aweme_id=t["aweme_id"], ttl=25.0, force=False
                    )
                    if aid and not t["aweme_id"]:
                        t["aweme_id"] = aid
                    if uname and not t["username"]:
                        t["username"] = uname
                    if pre_val is not None:
                        apply_stat(t, pre_val, True)
                except Exception:
                    pass
        pre_snapshot = t["cur_fl"] if t["cur_fl"] is not None else t["base_fl"]
        api_t0 = time.perf_counter()
        try:
            if kind == "follow":
                resp = cli.send_follow(t["username"], opts.amount)
            else:
                resp = cli.send_video(unit, t["username"], t["aweme_id"], opts.amount, raw_url=t["raw"])
        except ApiError as e:
            t["api_ms_last"] = round((time.perf_counter() - api_t0) * 1000.0, 1)
            t["captcha_ms_last"] = round(float(getattr(cli, "last_captcha_ms", 0.0) or 0.0), 1)
            t["last_error"] = (
                f"send[{e.status}{('/' + e.code) if e.code else ''}]: {e.message}"
            )[:200]
            t["last_api"] = 0
            t["last_real"] = 0
            if e.daily:
                _reset_503_breaker(cli.provider, kind)
                t["err_streak"] = 0
                wake = next_midnight()
                t["note"] = "Hết lượt hôm nay"
                say(f"{cli.provider_name} ({kind.upper()}) hết lượt hôm nay ({e.message}) — nghỉ tới {clock(wake)}", "warn")
                defer(t, wake, True, f"{cli.provider_name} ({kind.upper()}) hết lượt hôm nay")
            elif e.cooldown:
                _reset_503_breaker(cli.provider, kind)
                t["err_streak"] = 0
                wake = (e.wake_at or time.time() + opts.cooldown) + jitter(opts, 4, 2, 6)
                t["note"] = "Cooldown"
                say(f"{label}: server bắt chờ {human(wake - time.time())} (lúc {clock(wake)})", "wait")
                defer(t, wake, False, "Server yêu cầu chờ cooldown")
            elif e.not_found:
                if t["ok"] > 0:
                    t["note"] = "Tạm ẩn / 404"
                    defer(t, time.time() + 600, False, "Server tạm báo 404")
                    say(f"{label}: server tạm báo 404 — thử lại sau 10m (không bỏ acc)", "warn")
                else:
                    msg = "Không tìm thấy user" if kind == "follow" else "Không tìm thấy video"
                    t["dead"], t["phase"], t["note"] = True, "dead", msg
                    say(f"Bỏ qua {label} — server {msg.lower()}", "err")
            elif e.status >= 500:
                t["err_streak"] += 1
                backoff = min(420.0, 45.0 * (2 ** min(t["err_streak"] - 1, 3))) + random.uniform(3, 15)
                t["note"] = f"HTTP {e.status} (lần {t['err_streak']})"
                defer(t, time.time() + backoff, False, f"Server {e.status}, nghỉ {human(backoff)}")
                say(f"{label}: lỗi server {e.status} — giãn {human(backoff)} (lần {t['err_streak']})", "warn")
                breaker_wake = _trip_503_breaker(cli, kind)
                if breaker_wake:
                    say(
                        f"{cli.provider_name} ({kind.upper()}) quá tải {e.status} liên tiếp — tạm nghỉ mục {kind} tới {clock(breaker_wake)}",
                        "warn",
                    )
            else:
                t["err_streak"] += 1
                backoff = min(600.0, 45.0 * (2 ** min(t["err_streak"] - 1, 3))) + random.uniform(3, 12)
                t["note"] = f"HTTP {e.status} (lần {t['err_streak']})"
                defer(t, time.time() + backoff, False, f"Lỗi {e.status}, thử lại sau {human(backoff)}")
                say(
                    f"{label}: [send] lỗi server {e.status} {e.code or '-'} {e.message} (chờ {human(backoff)}, lần {t['err_streak']})",
                    "warn",
                )
            return
        except Exception as e:
            t["api_ms_last"] = round((time.perf_counter() - api_t0) * 1000.0, 1)
            t["captcha_ms_last"] = round(float(getattr(cli, "last_captcha_ms", 0.0) or 0.0), 1)
            t["last_api"] = 0
            t["last_real"] = 0
            msg_low = str(e).lower()
            is_token_gate = any(
                k in msg_low
                for k in (
                    "không lấy được token",
                    "chờ gỡ hạn chế token",
                    "rate limit token",
                    "429 rate limit",
                    "403 html",
                    "chặn /api/token",
                    "cloudflare waf chặn",
                )
            )
            is_net_timeout = any(k in msg_low for k in ("lỗi mạng", "timed out", "timeout", "connection", "reset", "eof"))
            err_stage = "token" if is_token_gate else ("network" if is_net_timeout else "send")
            t["last_error"] = f"{err_stage}: {type(e).__name__}: {e}"[:200]
            if is_token_gate:
                now_t = time.time()
                gate_fn = getattr(cli, "token_gate_until", None)
                ep_cool = gate_fn() if gate_fn else 0.0
                if ep_cool > now_t:
                    wake = ep_cool + 1.0
                else:
                    cool = 300.0 if ("403" in msg_low or "waf" in msg_low) else 120.0
                    wake = now_t + cool
                if "429" in msg_low:
                    pause_reason = "Chờ lấy token lại (429 rate limit)"
                elif "403" in msg_low or "waf" in msg_low:
                    pause_reason = "Chờ lấy token lại (Cloudflare chặn)"
                else:
                    pause_reason = "Chờ lấy token lại"
                STAT_SKIP_UNTIL[cli.provider] = max(STAT_SKIP_UNTIL.get(cli.provider, 0.0), wake)
                with PAUSE_LOCK:
                    p_st = PROVIDER_PAUSES.setdefault(
                        cli.provider, {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0}
                    )
                    newly_paused = wake > p_st["until"] + 5.0
                    if wake > p_st["until"]:
                        p_st["until"] = wake
                        p_st["reason"] = pause_reason
                t["note"] = f"Chờ {human(wake - now_t)}"
                defer(t, wake, False, "Chờ gỡ hạn chế web")
                if newly_paused:
                    say(f"{cli.provider_name}: {e} — tạm nghỉ tới {clock(wake)} rồi thử lại", "warn")
            elif is_net_timeout:
                t["err_streak"] += 1
                backoff = min(420.0, 45.0 * (2 ** min(t["err_streak"] - 1, 3))) + random.uniform(3, 15)
                t["note"] = f"Timeout (lần {t['err_streak']})"
                defer(t, time.time() + backoff, False, f"Mạng chậm/timeout, nghỉ {human(backoff)}")
                say(f"{label}: server phản hồi chậm/timeout — giãn {human(backoff)} (lần {t['err_streak']})", "warn")
                breaker_wake = _trip_503_breaker(cli, kind, reason_tag="timeout")
                if breaker_wake:
                    say(
                        f"{cli.provider_name} ({kind.upper()}) timeout liên tiếp — tạm nghỉ mục {kind} tới {clock(breaker_wake)}",
                        "warn",
                    )
            else:
                t["tries"] += 1
                t["note"] = str(e)[:40]
                if t["tries"] >= 8 and t["ok"] == 0:
                    t["dead"], t["phase"] = True, "dead"
                    say(f"Lỗi 8 lần — bỏ {unit} {label}", "err")
                else:
                    wait_sec = min(300.0, 20.0 * t["tries"]) + random.uniform(2, 8)
                    defer(t, time.time() + wait_sec, False, "Thử lại")
                    say(f"{label}: [{t['last_error'][:10]}] lỗi {e} (chờ {human(wait_sec)})", "warn")
            return
    finally:
        if sem:
            sem.release()

    send_ms = (time.perf_counter() - api_t0) * 1000.0
    t["api_ms_last"] = round(send_ms, 1)
    t["api_ms_total"] = round(float(t.get("api_ms_total") or 0.0) + send_ms, 1)
    t["captcha_ms_last"] = round(float(getattr(cli, "last_captcha_ms", 0.0) or 0.0), 1)
    t["last_error"] = ""
    _reset_503_breaker(cli.provider, kind)
    t["err_streak"] = 0
    limit_kind = _classify_body_limit(resp)
    if limit_kind == "daily":
        t["last_error"] = f"send[limit:daily]: {resp.get('message') or resp.get('code') or 'hết lượt hôm nay'}"[:200]
        t["last_api"] = 0
        t["last_real"] = 0
        wake = as_epoch(resp.get("retry_at") or resp.get("next_at")) or next_midnight()
        t["note"] = "Hết lượt hôm nay"
        say(f"{label}: server báo hết lượt hôm nay — nghỉ tới {clock(wake)}", "warn")
        defer(t, wake, True, f"{cli.provider_name} ({kind.upper()}) hết lượt hôm nay")
        return
    if limit_kind == "cooldown":
        t["last_error"] = f"send[limit:cooldown]: {resp.get('message') or resp.get('code') or 'server cooldown'}"[:200]
        t["last_api"] = 0
        t["last_real"] = 0
        wake = (as_epoch(resp.get("retry_at") or resp.get("next_at")) or (time.time() + opts.cooldown)) + jitter(
            opts, 4, 2, 6
        )
        t["note"] = "Cooldown"
        say(f"{label}: server báo cooldown — chờ {human(wake - time.time())} (lúc {clock(wake)})", "wait")
        defer(t, wake, False, "Server báo cooldown")
        return

    confirmed, gave = _is_confirmed_delivery(resp)
    if not confirmed:
        t["last_error"] = "verify: phản hồi chưa xác nhận giao thật"
        t["last_api"] = 0
        t["last_real"] = 0
        t["note"] = "Chưa xác nhận"
        wake = time.time() + 60
        say(f"{label}: phản hồi chưa xác nhận giao thật — không cộng số liệu", "warn")
        defer(t, wake, False, "Chờ xác nhận lại")
        return

    t["ok"] += 1
    t["tries"], t["note"] = 0, ""
    t["last_api"] = gave
    if gave > 0:
        t["api_total"] += gave

    nxt = as_epoch(resp.get("next_at"))
    wake = (nxt if nxt and nxt > time.time() else time.time() + opts.cooldown) + jitter(opts, 5, 5, 10)
    t["verify_pre"] = pre_snapshot
    t["verify_expected"] = gave
    if kind == "view":
        t["verify_at"] = min(wake - 2.0, time.time() + 125.0) if (wake - time.time()) > 130.0 else 0.0
        t["recheck_at"] = min(wake - 5.0, time.time() + 240.0) if (wake - time.time()) > 250.0 else 0.0
    elif cli.provider == "leofame":
        t["verify_at"] = min(wake - 2.0, time.time() + 750.0) if (wake - time.time()) > 760.0 else 0.0
        t["recheck_at"] = min(wake - 5.0, time.time() + 960.0) if (wake - time.time()) > 970.0 else 0.0
    else:
        t["verify_at"] = min(wake - 2.0, time.time() + 18.0) if (wake - time.time()) > 22.0 else 0.0
        t["recheck_at"] = min(wake - 5.0, time.time() + 75.0) if (wake - time.time()) > 85.0 else 0.0
    say(
        f"{label}: API báo +{gave} — gửi {t['api_ms_last']:.0f}ms"
        + (f" (captcha {t['captcha_ms_last']:.0f}ms)" if t.get("captcha_ms_last") else "")
        + f", chờ đo số thật rồi nghỉ tới {clock(wake)}",
        "ok",
    )
    defer(t, wake, False, "Nghỉ sau khi gửi")


def refresh_stat(cli: Tik, t: dict, is_final_verify: bool = False) -> None:
    kind = t["kind"]
    label = task_label(t)
    pre = t.get("verify_pre") if is_final_verify else t.get("cur_fl")
    gave = t.get("verify_expected") or t.get("last_api") or 0
    if kind == "follow":
        try:
            latest, is_exact = cli.check_followers_detail(t["username"], ttl=25.0, force=False)
        except Exception as e:
            t["last_error"] = f"stat: {type(e).__name__}: {e}"[:200]
            say(f"{label}: [stat] không check được FL thật: {e}", "warn")
            latest, is_exact = None, False
        if latest is not None and apply_stat(t, latest, is_exact):
            cur = t["cur_fl"]
            if isinstance(pre, int) and isinstance(cur, int) and cur > pre:
                gain = cur - pre
                t["last_real"] = gain
                say(f"{label}  thực +{gain} follow (Sau: {fmt_num(cur)} | API +{gave})", "ok")
            elif is_final_verify:
                t["last_real"] = 0
                say(f"{label}  FL hiện tại: {fmt_num(cur)} (đang cập nhật tiếp)", "info")
        elif is_final_verify:
            say(f"{label}  API báo +{gave} (chưa check được FL thật)", "info")
    else:
        stat_kind = "view" if kind == "view" else "like"
        stat_title = "View" if stat_kind == "view" else "Like"
        latest_val = None
        try:
            latest_val, aid, uname = cli.check_video_stat(
                t["raw"], stat=stat_kind, aweme_id=t["aweme_id"], ttl=25.0, force=False
            )
            if aid and not t["aweme_id"]:
                t["aweme_id"] = aid
            if uname and not t["username"]:
                t["username"] = uname
        except Exception as e:
            latest_val = None
            t["last_error"] = f"stat: {type(e).__name__}: {e}"[:200]
            say(f"{label}: [stat] không check được {stat_title} thật: {e}", "warn")
        if latest_val is not None and apply_stat(t, latest_val, True):
            cur = t["cur_fl"]
            if isinstance(pre, int) and isinstance(cur, int) and cur > pre:
                gain = cur - pre
                t["last_real"] = gain
                say(f"{label}  thực +{gain} {stat_kind} (Sau: {fmt_num(cur)} | API +{gave})", "ok")
            elif is_final_verify:
                t["last_real"] = 0
                say(f"{label}  {stat_title} hiện tại: {fmt_num(cur)} (đang cập nhật tiếp)", "info")
        elif is_final_verify:
            say(f"{label}  API báo +{gave} (chưa check được {stat_title} thật)", "info")


def worker(cli: Tik, t: dict, opts, barrier: threading.Barrier | None) -> None:
    prov = t.get("provider") or cli.provider
    kind = t.get("kind") or ""
    while not STOP.is_set() and not t["dead"]:
        try:
            if t.get("verify_at", 0.0) > 0:
                v_at = t["verify_at"]
                if v_at > time.time():
                    t["phase"] = "verify"
                    sleep_until(v_at)
                if STOP.is_set():
                    break
                t["verify_at"] = 0.0
                t["phase"] = "resolve"
                refresh_stat(cli, t, is_final_verify=True)
                save_state()

            p_until = _provider_pause(prov, kind)["until"]
            target = max(t["ready_at"], p_until)
            r_at = t.get("recheck_at", 0.0)
            if r_at > time.time() and r_at < target - 2.0:
                t["phase"] = "wait"
                sleep_until(r_at)
                if STOP.is_set():
                    break
                t["recheck_at"] = 0.0
                refresh_stat(cli, t, is_final_verify=False)
                save_state()
                p_until = _provider_pause(prov, kind)["until"]
                target = max(t["ready_at"], p_until)

            if target > time.time():
                t["phase"] = "wait"
                sleep_until(target)
            if STOP.is_set():
                break
            p_until = _provider_pause(prov, kind)["until"]
            if max(t["ready_at"], p_until) > time.time():
                continue
            if need_resolve(t):
                resolve(cli, t)
            if barrier:
                try:
                    barrier.wait(timeout=5)
                except threading.BrokenBarrierError:
                    pass
                barrier = None
            if t["dead"] or (t["kind"] in ("like", "view") and not t["aweme_id"]) or t["ready_at"] > time.time():
                continue
            if WORKER_SEM and not _sem_acquire_stop(WORKER_SEM):
                break
            try:
                send_one(cli, t, opts)
            finally:
                if WORKER_SEM:
                    WORKER_SEM.release()
            save_state()
        except Exception as e:
            t["note"] = f"{type(e).__name__}"
            t["last_error"] = f"worker: {type(e).__name__}: {e}"[:200]
            say(f"Luồng lỗi {t['key']}: [worker] {type(e).__name__}: {e}", "err")
            STOP.wait(30)
    save_state(force=True)


def providers_for_kind(kind: str, opts, clients: dict[str, Tik]) -> list[str]:
    provs = list(getattr(opts, "providers", ()) or clients.keys())
    return [
        p
        for p in provs
        if p in clients and kind in PROVIDERS.get(p, {}).get("kinds", ("follow", "like"))
    ]


def run(clients: dict[str, Tik], opts) -> list[dict]:
    global LIVE_MODE, START_TIME, WORKER_SEM, INFLIGHT_SEM
    START_TIME = time.time()
    WORKER_SEM = threading.Semaphore(opts.workers)
    any_has_proxy = any(c.has_proxies for c in clients.values())
    any_multi_proxy = any(c.multi_proxy for c in clients.values())
    if any_has_proxy and not any_multi_proxy:
        per_prov = max(1, min(opts.concurrency, 2))
        INFLIGHT_SEM = {p: threading.Semaphore(per_prov) for p in clients}
    else:
        INFLIGHT_SEM = {p: threading.Semaphore(opts.concurrency) for p in clients}
    saved, threads = load_state(), []
    first = True
    last_scan = 0.0
    use_rich = HAS_RICH and not opts.plain

    def scan_targets() -> None:
        nonlocal first
        new = []
        video_mode = getattr(opts, "video_mode", "like")
        for raw in read_entries(opts):
            kinds, _ = detect_kinds(raw, opts.mode, video_mode)
            for kind in kinds:
                tid = target_key(raw, kind)
                for prov in providers_for_kind(kind, opts, clients):
                    k = f"{tid}|{prov}"
                    if k not in TASKS:
                        t = new_task(raw, opts, saved, provider=prov, kind_override=kind)
                        if t is None:
                            continue
                        with STATE_LOCK:
                            TASKS[k] = t
                        new.append(t)
                        tag = _KIND_UI.get(kind, ("Like", ""))[0]
                        say(f"Thêm [{tag} · {PROVIDERS[prov]['name']}]: {task_label(t)}", "info")
        barrier = threading.Barrier(len(new)) if first and opts.sync and 1 < len(new) <= 12 else None
        for t in new:
            th = threading.Thread(
                target=worker,
                args=(clients[t["provider"]], t, opts, barrier),
                name=f"tik-{t['provider'][:4]}-{t['target_id'][:10]}",
                daemon=True,
            )
            th.start()
            threads.append(th)
        if first and not new:
            hint = f"trong {opts.file}" if opts.file else "hợp lệ"
            say(f"Chưa có mục tiêu {hint} — thêm mỗi dòng 1 username/link, tool sẽ tự nhận", "warn")
        first = first and not new

    try:
        if use_rich and CONSOLE is not None:
            LIVE_MODE = True
            say(f"Sẵn sàng — {len(read_entries(opts))} mục tiêu × {len(clients)} web — chạy tới khi bấm Ctrl+C", "info")
            scan_targets()
            last_scan = time.time()
            try:
                with Live(
                    build_dashboard(clients, opts),
                    console=CONSOLE,
                    screen=True,
                    auto_refresh=False,
                    redirect_stdout=False,
                    redirect_stderr=False,
                ) as live:
                    while not STOP.is_set():
                        if time.time() - last_scan >= 10:
                            scan_targets()
                            last_scan = time.time()
                        live.update(build_dashboard(clients, opts), refresh=True)
                        STOP.wait(2.2 if len(TASKS) > 30 else 1.5)
            finally:
                LIVE_MODE = False
        else:
            say(f"Sẵn sàng — {len(read_entries(opts))} mục tiêu × {len(clients)} web — chạy tới khi bấm Ctrl+C", "info")
            while not STOP.is_set():
                scan_targets()
                save_state()
                STOP.wait(10)
    except KeyboardInterrupt:
        STOP.set()
        LIVE_MODE = False
        say("Đang dừng — chờ các luồng lưu kết quả...", "warn")
    finally:
        LIVE_MODE = False

    STOP.set()
    join_deadline = time.time() + 6.0
    for th in threads:
        left = join_deadline - time.time()
        if left <= 0:
            break
        th.join(timeout=min(0.5, left))
    save_state(force=True)
    return list(TASKS.values())


def summary(tasks: list[dict], requests_made: int) -> None:
    path = f"ket_qua_tik_{dt.datetime.now():%Y%m%d_%H%M%S}.csv"
    _, _, _, total_follow_real, total_follow_api, total_like_real, total_like_api, total_view_real, total_view_api = _aggregate_stats(tasks)
    total_delay = sum(float(t.get("delay_s_total") or 0.0) for t in tasks)
    total_send_ms = sum(float(t.get("api_ms_total") or 0.0) for t in tasks)
    send_samples = [float(t.get("api_ms_last") or 0.0) for t in tasks if t.get("api_ms_last")]
    err_tasks = [t for t in tasks if t.get("last_error")]
    try:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([
                "kind",
                "provider",
                "username",
                "aweme_id",
                "base_fl",
                "cur_fl",
                "delta_fl",
                "api_total",
                "real_total",
                "requests_ok",
                "api_ms",
                "captcha_ms",
                "delay_s",
                "last_error",
                "note",
            ])
            for t in tasks:
                base, cur = t.get("base_fl"), t.get("cur_fl")
                delta = (cur - base) if (isinstance(base, int) and isinstance(cur, int)) else ""
                w.writerow([
                    t["kind"],
                    t.get("provider_name") or t.get("provider") or "TikFollowers",
                    t["username"],
                    t["aweme_id"],
                    base if base is not None else "",
                    cur if cur is not None else "",
                    delta,
                    t["api_total"],
                    t["real_total"],
                    t["ok"],
                    round(float(t.get("api_ms_total") or 0.0), 1),
                    round(float(t.get("captcha_ms_last") or 0.0), 1),
                    round(float(t.get("delay_s_total") or 0.0), 1),
                    t.get("last_error") or "",
                    t["note"],
                ])
    except OSError as e:
        say(f"Không ghi được {path}: {e}", "err")

    if HAS_RICH and CONSOLE is not None:
        tbl = Table(title="TỔNG KẾT PHIÊN CHẠY", box=box.ROUNDED, border_style="cyan")
        tbl.add_column("Loại", style="bold")
        tbl.add_column("Tài khoản", style="cyan")
        tbl.add_column("Web", style="magenta")
        tbl.add_column("Gốc", justify="right")
        tbl.add_column("Sau", justify="right", style="cyan")
        tbl.add_column("Δ", justify="right")
        tbl.add_column("API báo", justify="right", style="yellow")
        tbl.add_column("Thực tăng", justify="right", style="bold bright_green")
        tbl.add_column("Lần", justify="right")
        tbl.add_column("Gửi(ms)", justify="right", style="white")
        tbl.add_column("Delay", justify="right", style="yellow")
        tbl.add_column("Lỗi cuối", style="red")
        tbl.add_column("Ghi chú", style="dim")
        for t in tasks:
            api_ms = float(t.get("api_ms_last") or 0.0)
            delay_s = float(t.get("delay_s_total") or 0.0)
            tbl.add_row(
                _KIND_UI.get(t["kind"], ("Like", ""))[0],
                f"@{t['username']}" if t["username"] else (t["aweme_id"] or t["raw"][:25]),
                t.get("provider_name") or "TikFollowers",
                fmt_num(t.get("base_fl")),
                fmt_num(t.get("cur_fl")),
                fmt_delta(t),
                f"+{t['api_total']:,}",
                f"+{t['real_total']:,}",
                str(t["ok"]),
                f"{api_ms:.0f}" if api_ms > 0 else "-",
                human(delay_s) if delay_s > 0 else "-",
                (t.get("last_error") or "-")[:48],
                t["note"] or "-",
            )
        CONSOLE.print()
        CONSOLE.print(tbl)
        avg_send = (sum(send_samples) / len(send_samples)) if send_samples else 0.0
        CONSOLE.print(
            f"[bold bright_green]FL thực tăng: +{total_follow_real:,}[/bold bright_green]  |  "
            f"[yellow]FL API báo: +{total_follow_api:,}[/yellow]  |  "
            f"[bold bright_cyan]Like thực tăng: +{total_like_real:,} (API +{total_like_api:,})[/bold bright_cyan]  |  "
            f"[bold bright_yellow]View thực tăng: +{total_view_real:,} (API +{total_view_api:,})[/bold bright_yellow]  |  "
            f"Tổng request: [bold]{requests_made}[/bold]  |  "
            f"Gửi TB: [white]{avg_send:.0f}ms[/white]  |  Delay tổng: [yellow]{human(total_delay)}[/yellow]  |  "
            f"Lỗi cuối: [red]{len(err_tasks)}[/red]  |  Đã lưu: [cyan]{path}[/cyan]"
        )
    else:
        print(f"\nTỔNG KẾT\n{'loại':<8}{'web':<14}{'mục tiêu':<24}{'lần':>6}{'API':>10}{'Thực':>10}{'Gửi(ms)':>9}{'Delay':>8}  lỗi cuối")
        for t in tasks:
            target = f"@{t['username']}" if t["kind"] == "follow" else (t["aweme_id"] or t["raw"])
            prov_n = t.get("provider_name") or "TikFollowers"
            api_ms = float(t.get("api_ms_last") or 0.0)
            delay_s = float(t.get("delay_s_total") or 0.0)
            print(
                f"{t['kind']:<8}{prov_n:<14}{target[:22]:<24}{t['ok']:>6}{t['api_total']:>+10}{t['real_total']:>+10}"
                f"{api_ms:>9.0f}{human(delay_s):>8}  {t.get('last_error') or '-'}"
            )
        print(
            f"FL thực tăng: +{total_follow_real} | FL API báo: +{total_follow_api} | "
            f"Like thực tăng: +{total_like_real} (API +{total_like_api}) | "
            f"View thực tăng: +{total_view_real} (API +{total_view_api}) | Tổng request: {requests_made} | "
            f"Delay tổng: {human(total_delay)} | Lỗi cuối: {len(err_tasks)} | Đã lưu: {path}"
        )


_WEB_NUM = {
    "2": "tikfollowers",
    "3": "tikfames",
    "4": "leofame",
    "5": "tikyfree",
    "6": "mefreesocial",
    "7": "fameviso",
    "8": "naizop",
    "9": "sitefame",
    "10": "heyfreefollowers",
}
_WEB_ALIAS = {
    "tf": "tikfollowers",
    "fm": "tikfames",
    "lf": "leofame",
    "ty": "tikyfree",
    "tiky": "tikyfree",
    "mf": "mefreesocial",
    "mefree": "mefreesocial",
    "fv": "fameviso",
    "fame": "fameviso",
    "nz": "naizop",
    "naiz": "naizop",
    "sf": "sitefame",
    "hf": "heyfreefollowers",
    "hey": "heyfreefollowers",
}


def _web_alias_map() -> dict[str, str]:
    m = dict(_WEB_NUM)
    for k, meta in PROVIDERS.items():
        m[k.lower()] = k
        m[str(meta.get("short", "")).lower()] = k
        m[str(meta.get("name", "")).lower()] = k
    m.update(_WEB_ALIAS)
    return m


def _parse_web_tokens(web_opt: str) -> list[str]:
    w = (web_opt or "").strip().lower()
    all_active = [k for k, meta in PROVIDERS.items() if meta.get("in_all", True)]
    if w in ("", "ask", "all", "both", "1"):
        return list(all_active)
    alias = _web_alias_map()
    out: list[str] = []
    for tok in (t for t in re.split(r"[\s,;+]+", w) if t):
        if tok in ("all", "both", "1"):
            for p in all_active:
                if p not in out:
                    out.append(p)
            continue
        p = alias.get(tok)
        if p and p not in out:
            out.append(p)
    return out


def resolve_web_providers(web_opt: str) -> list[str]:
    raw = (web_opt or "ask").strip().lower()
    picked = _parse_web_tokens(raw)
    if not picked:
        picked = [k for k, meta in PROVIDERS.items() if meta.get("in_all", True)]
    return picked


def resolve_video_mode(mode_opt: str, entries: list[str]) -> str:
    return "like"


def main() -> int:
    ap = argparse.ArgumentParser(description="TikTok Boost")
    ap.add_argument(
        "-m",
        "--mode",
        choices=("auto", "follow", "like", "view", "like+view"),
        default="auto",
        help="auto / follow / like / view / like+view",
    )
    ap.add_argument(
        "--web",
        default="all",
        help="1/all | 2..10 | tên/alias (tf fm lf ty mf fv nz sf hf) | combo vd 5,7",
    )
    ap.add_argument("-u", "--user", help="username hoặc link TikTok (cách nhau dấu phẩy)")
    ap.add_argument("-f", "--file", default="", help=f"file danh sách mục tiêu (mặc định {LIST_FILE})")
    ap.add_argument("-a", "--amount", type=int, default=0, help="số lượng mỗi lần (0 = server tự chọn)")
    ap.add_argument("-w", "--workers", type=int, default=60, help="số luồng worker (mặc định 60)")
    ap.add_argument(
        "-c",
        "--concurrency",
        type=int,
        default=0,
        help="request API song song (0 = tự động)",
    )
    ap.add_argument(
        "--pace",
        type=float,
        default=-1.0,
        help="giãn nhịp giữa các lần gửi cùng IP (giây; -1 = tự động)",
    )
    ap.add_argument(
        "-p",
        "--proxy-file",
        default="",
        help=f"file proxy (mặc định {PROXY_FILE})",
    )
    ap.add_argument("--no-proxy", action="store_true", help="bỏ qua file proxy")
    ap.add_argument(
        "--no-sync",
        dest="sync",
        action="store_false",
        help="mỗi mục tiêu chạy độc lập",
    )
    ap.add_argument("--cooldown", type=float, default=900, help="nghỉ (giây) nếu server không trả giờ")
    ap.add_argument("--token", default=DEFAULT_TOKEN, help="x-request-token thủ công")
    ap.add_argument("--cookie", default=DEFAULT_COOKIE, help="cookie request_binding")
    ap.add_argument("--plain", action="store_true", help="log thường (không dùng bảng Rich)")
    ap.add_argument("--split", action="store_true", help="tách mỗi web thành 1 dòng riêng")
    ap.add_argument("--fresh", action="store_true", help="bỏ qua tik_state.json cũ")
    ap.add_argument(
        "--turnstile",
        choices=("auto", "patchright", "camoufox", "ez", "ez-service", "capmonster", "relay", "off"),
        default=os.getenv("TIK_TURNSTILE", "auto"),
        help="backend giải Turnstile: auto / patchright / camoufox / ez / ez-service / capmonster / relay / off",
    )
    ap.add_argument(
        "--capmonster-key",
        default=os.getenv("CAPMONSTER_API_KEY", ""),
        help="API key CapMonster Cloud",
    )
    ap.add_argument(
        "--ezsolver-url",
        default=os.getenv("EZSOLVER_URL", ""),
        help="URL EzSolver service",
    )
    ap.add_argument(
        "--turnstile-timeout",
        type=float,
        default=float(os.getenv("TIK_TURNSTILE_TIMEOUT", "60")),
        help="timeout mỗi lần giải Turnstile (giây, mặc định 60)",
    )
    ap.add_argument(
        "--turnstile-headless",
        action="store_true",
        help="chạy Chrome headless",
    )
    ap.add_argument(
        "--turnstile-show",
        action="store_true",
        default=os.getenv("TIK_TURNSTILE_SHOW", "").strip().lower() in ("1", "true", "yes", "on"),
        help="hiện cửa sổ Chrome của solver",
    )
    ap.add_argument(
        "--turnstile-workers",
        type=int,
        default=int(os.getenv("TIK_TURNSTILE_WORKERS", "0") or 0),
        help="số cửa sổ Chrome ẩn giải Turnstile song song (0 = tự động)",
    )
    ap.add_argument("--base", default=BASE, help=argparse.SUPPRESS)
    opts = ap.parse_args()
    opts.workers = max(1, opts.workers)
    opts.turnstile_workers = max(0, opts.turnstile_workers)

    if not opts.no_proxy and not opts.proxy_file and os.path.exists(PROXY_FILE):
        opts.proxy_file = PROXY_FILE
    proxies = [] if opts.no_proxy else read_proxies(opts.proxy_file)
    if opts.concurrency <= 0:
        if len(proxies) > 1:
            opts.concurrency = min(opts.workers, max(4, len(proxies)))
        elif len(proxies) == 1:
            opts.concurrency = min(opts.workers, 2)
        else:
            opts.concurrency = min(opts.workers, 4)
    if opts.pace < 0:
        opts.pace = max(0.05, 1.5 / len(proxies)) if len(proxies) > 1 else (1.0 if len(proxies) == 1 else 1.5)

    if not opts.file and not opts.user and os.path.exists(LIST_FILE):
        opts.file = LIST_FILE
    if not opts.user and not opts.file:
        opts.file = LIST_FILE

    opts.providers = resolve_web_providers(opts.web)
    entries = read_entries(opts)
    if not entries and not opts.file:
        print("Không có username hoặc link nào hợp lệ.")
        return 1
    opts.video_mode = resolve_video_mode(opts.mode, entries)

    ez_url = opts.ezsolver_url.strip()
    if opts.turnstile == "ez-service" and not ez_url:
        ez_url = "http://127.0.0.1:8191"
    try:
        hc_solver = TurnstileSolver(
            mode=opts.turnstile,
            capmonster_key=opts.capmonster_key,
            ezsolver_url=ez_url,
            timeout=opts.turnstile_timeout,
            headless=opts.turnstile_headless,
            hidden=not opts.turnstile_show,
            workers=opts.turnstile_workers,
        )
    except RuntimeError as e:
        print(f"Lỗi Turnstile: {e}")
        return 1
    atexit.register(hc_solver.close)
    if hc_solver.enabled:
        say(f"Turnstile solver: {hc_solver.describe()}", "info")
    else:
        say("Turnstile solver đang tắt (--turnstile off) — API sẽ trả human_check", "warn")

    CLIENTS.clear()
    active_providers: list[str] = []
    pool_sz = max(64, opts.workers * 2) if len(proxies) > 1 else max(8, opts.concurrency * 4)
    for prov in opts.providers:
        meta = PROVIDERS[prov]
        if prov == "leofame":
            CLIENTS["leofame"] = LeofameTik(proxies=proxies, pool=max(8, opts.concurrency * 4) if len(proxies) <= 1 else max(32, opts.workers))
            active_providers.append("leofame")
            continue
        if prov in ("tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame", "heyfreefollowers"):
            if prov in ("tikyfree", "mefreesocial"):
                api_base = "https://api.takipkit.com" if prov == "tikyfree" else "https://api.mefreesocial.com"
                cli = FreeApiTik(
                    prov,
                    api_base,
                    prov,
                    proxies=proxies,
                    pool=pool_sz,
                    timeout=25,
                    hc_solver=hc_solver,
                )
            elif prov == "fameviso":
                cli = FameVisoTik(proxies=proxies, pool=pool_sz, timeout=25, hc_solver=hc_solver)
            elif prov == "naizop":
                cli = NaizopTik(proxies=proxies, pool=pool_sz, timeout=25, hc_solver=hc_solver)
            elif prov == "sitefame":
                cli = SiteFameTik(proxies=proxies, pool=pool_sz, timeout=25, hc_solver=hc_solver)
            else:
                cli = HeyFreeTik(proxies=proxies, pool=pool_sz, timeout=25, hc_solver=hc_solver)
            CLIENTS[prov] = cli
            active_providers.append(prov)
            if prov in ("tikyfree", "mefreesocial", "fameviso") and not hc_solver.enabled:
                say(f"{meta['name']}: cần Turnstile solver nhưng đang tắt (--turnstile off)", "warn")
            continue
        cli = Tik(
            base=opts.base if (opts.base != BASE and len(opts.providers) == 1) else meta["base"],
            token=opts.token,
            cookie=opts.cookie,
            proxies=proxies,
            pool=pool_sz,
            provider=prov,
            landings=meta["landings"],
            hc_solver=hc_solver,
        )
        say(
            f"{meta['name']}: lấy token... ({len(proxies)} proxy)"
            if proxies
            else f"{meta['name']}: lấy token... (1 IP, giới hạn {opts.concurrency} req/web)",
            "info",
        )
        try:
            cli.token()
            CLIENTS[prov] = cli
            active_providers.append(prov)
        except RuntimeError as e:
            if opts.token:
                cli.set_fallback_token(opts.token)
                CLIENTS[prov] = cli
                active_providers.append(prov)
                say(f"{meta['name']}: không lấy được token mới, dùng token đã truyền", "warn")
            else:
                msg_low = str(e).lower()
                if "429" in msg_low:
                    pause_reason = "Chờ lấy token lại (429 rate limit)"
                elif "403" in msg_low or "waf" in msg_low:
                    pause_reason = "Chờ lấy token lại (Cloudflare chặn)"
                else:
                    pause_reason = "Chờ lấy token lại"
                ep_cool = max((getattr(ep, "_tok_cool_until", 0.0) for ep in cli.endpoints), default=0.0)
                wake = ep_cool if ep_cool > time.time() else time.time() + 120.0
                STAT_SKIP_UNTIL[prov] = wake
                with PAUSE_LOCK:
                    p_st = PROVIDER_PAUSES.setdefault(
                        prov, {"until": 0.0, "reason": "", "consec_503": 0, "breaker": 0}
                    )
                    p_st["until"] = wake
                    p_st["reason"] = pause_reason
                CLIENTS[prov] = cli
                active_providers.append(prov)
                say(f"{meta['name']}: [token] {e} — giữ trong danh sách và tự thử lại lúc {clock(wake)}", "warn")

    if not active_providers:
        return 1
    opts.providers = active_providers

    if not HAS_RICH or opts.plain:
        web_lbl = " + ".join(PROVIDERS[p]["name"] for p in opts.providers)
        print(
            f"=== TIKTOK BOOST | web: {web_lbl} | mode: {opts.mode} | file: {opts.file or '-'} | "
            f"workers: {opts.workers} | concurrency: {opts.concurrency} | sync: {opts.sync} ==="
        )

    tasks = run(CLIENTS, opts)
    total_req = sum(c.requests_made for c in CLIENTS.values())
    if tasks:
        summary(tasks, total_req)
    else:
        print(f"Tổng request: {total_req}")
    return 0


if __name__ == "__main__":
    sys.exit(main())