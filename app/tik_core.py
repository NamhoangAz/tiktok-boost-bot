#!/usr/bin/env python3
"""Tăng Follow & Like TikTok đa luồng (gộp fl.py + vd.py).

Tự nhận diện mục tiêu:
- Username / link profile TikTok -> tăng Follow
- Link video / photo / Video ID -> tăng Like
Có thể ép chế độ bằng `-m follow` hoặc `-m like`.
"""
from __future__ import annotations

import argparse
from collections import deque
import csv
import datetime as dt
import json
import os
import random
import re
import sys
import threading
import time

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
}
STATE_FILE = "tik_state.json"
LIST_FILE = "tt.txt"
PROXY_FILE = "proxies.txt"
DEFAULT_COOKIE = os.getenv("TIK_COOKIE", "")
DEFAULT_TOKEN = os.getenv("TIK_TOKEN", "")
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
LOGS: deque[tuple[str, str, str]] = deque(maxlen=300)
LIVE_MODE = False
START_TIME = time.time()
CONSOLE = Console(force_terminal=True, legacy_windows=False) if HAS_RICH else None
WORKER_SEM: threading.Semaphore | None = None
INFLIGHT_SEM: threading.Semaphore | None = None
STAT_SEM = threading.Semaphore(6)

# ---------- hạn mức sử dụng trong ngày (luật cục bộ) ----------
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
    healthy = [c for c in cands if STAT_SKIP_UNTIL.get(c.provider, 0.0) <= now]
    skipped = [c for c in cands if STAT_SKIP_UNTIL.get(c.provider, 0.0) > now]
    return healthy + skipped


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
        STOP.wait(min(epoch - time.time(), 1))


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
    t["ready_at"] = max(t["ready_at"], wake)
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
    token_bad = property(lambda s: s.code in ("token_missing", "token_invalid", "token_expired") or s.status == 401)
    not_found = property(
        lambda s: s.code in ("not_found", "user_not_found", "video_not_found", "bad_video") or s.status == 404
    )
    wake_at = property(lambda s: as_epoch(s.body.get("retry_at") or s.body.get("next_at")))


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


class Endpoint:
    """Một phiên làm việc độc lập (có thể gắn proxy, cookie và token riêng)."""

    def __init__(
        self,
        base: str,
        token: str = "",
        cookie: str = "",
        proxy: str | None = None,
        pool: int = 64,
        timeout: int = 25,
        default_referer: str = "/free-tiktok-followers",
    ):
        self.base, self.timeout = base.rstrip("/"), timeout
        self.proxy = proxy
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.s.headers.update(origin=self.base, referer=self.base + default_referer)
        if cookie.strip():
            self.s.headers["cookie"] = cookie.strip()
        if proxy:
            self.s.proxies.update({"http": proxy, "https": proxy})
        ad = HTTPAdapter(pool_connections=pool, pool_maxsize=pool, max_retries=0)
        self.s.mount("https://", ad)
        self.s.mount("http://", ad)
        self._tok = (token or "").strip() or None
        self._deadline = 0.0
        self._lock = threading.Lock()
        self.cool_until = 0.0
        self.err_streak = 0
        self.provider = ""
        self.acct_name = ""
        self.acct_cap = 0

    def capped(self) -> bool:
        """Tài khoản đã chạm hạn mức ngày (acct_cap) chưa."""
        if not self.acct_name or not self.acct_cap or self.acct_cap <= 0:
            return False
        usage_roll()
        with USAGE_LOCK:
            used = int(USAGE["accounts"].get(self.acct_name, 0))
        return used >= self.acct_cap

    def token(self, bad: str | None = None) -> str:
        with self._lock:
            if self._tok and bad != self._tok and (not self._deadline or time.time() < self._deadline):
                return self._tok
            for i in range(4):
                try:
                    r = self.s.get(f"{self.base}/api/token", params={"scope": "tools"}, timeout=self.timeout)
                    r.raise_for_status()
                    d = r.json()
                    self._tok = str(d.get("token") or d.get("x_request_token") or d["request_token"])
                    self._deadline = time.time() + max(30.0, float(d.get("expires_in") or 1800) - 60)
                    return self._tok
                except (requests.RequestException, KeyError, ValueError) as e:
                    if i == 3:
                        raise RuntimeError(
                            f"Không lấy được token ({e}). Nếu cần, truyền --token hoặc đặt TIK_TOKEN / TIK_COOKIE."
                        ) from e
                    STOP.wait(2 + i * 3)
        raise RuntimeError("Không lấy được token")

    def post(
        self,
        path: str,
        payload: dict,
        referer: str | None = None,
        on_request=None,
        retries: int = 1,
        timeout: float | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict:
        req_timeout = self.timeout if timeout is None else timeout
        for i in range(retries + 1):
            tok = self.token()
            hdrs = {"x-request-token": tok}
            if referer:
                hdrs["referer"] = self.base + referer
            if extra_headers:
                hdrs.update(extra_headers)
            try:
                r = self.s.post(self.base + path, json=payload, headers=hdrs, timeout=req_timeout)
                if on_request:
                    on_request()
                if path == "/api/process" and self.acct_name:
                    _usage_inc_account(self.acct_name)
            except requests.RequestException as e:
                if i == retries:
                    raise RuntimeError(f"Lỗi mạng: {e}") from e
                STOP.wait(2 * (i + 1))
                continue
            try:
                body = r.json() if r.text else None
            except ValueError:
                body = None
            if r.ok:
                self.err_streak = 0
                return body or {}
            err = ApiError(r.status_code, body, r.text)
            if err.token_bad and i < retries:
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
        timeout=25,
        provider: str = "tikfollowers",
        landings: dict[str, str] | None = None,
    ):
        self.base, self.timeout = base.rstrip("/"), timeout
        self.provider = provider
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
                )
            ]

        self.web = requests.Session()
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

    def _inc_req(self) -> None:
        with self._req_lock:
            self.requests_made += 1

    def _pick_endpoint(self) -> Endpoint:
        eps = self.endpoints
        if len(eps) > 1:
            avail = [ep for ep in eps if not ep.capped()]
            if avail:
                eps = avail
        if len(eps) == 1:
            return eps[0]
        now = time.time()
        with self._ep_lock:
            for step in range(len(eps)):
                ep = eps[(self._ep_idx + step) % len(eps)]
                if ep.cool_until <= now:
                    self._ep_idx = (self._ep_idx + step + 1) % len(eps)
                    return ep
            # Nếu mọi endpoint đều đang backoff, chọn endpoint sắp hồi sớm nhất
            ep = min(eps, key=lambda x: x.cool_until)
            self._ep_idx = (self._ep_idx + 1) % len(eps)
            return ep

    def has_capacity(self) -> bool:
        return any(not ep.capped() for ep in self.endpoints)

    def token(self, bad: str | None = None) -> str:
        return self._pick_endpoint().token(bad=bad)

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
        )

    def pace_send(self, gap: float) -> None:
        if gap <= 0:
            return
        with self._pace_lock:
            wait = self._last_send_at + gap - time.time()
            if wait > 0:
                STOP.wait(wait)
            self._last_send_at = time.time()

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
        )
        accounts = resp.get("accounts") if isinstance(resp, dict) else None
        if isinstance(accounts, list):
            for acc in accounts:
                if isinstance(acc, dict) and str(acc.get("username") or "").strip().lower() == uname:
                    return acc
        return None

    def _web_get_text(self, url: str, headers: dict | None = None) -> str:
        proxies = None
        if self.has_proxies:
            ep = self._pick_endpoint()
            if ep.proxy:
                proxies = {"http": ep.proxy, "https": ep.proxy}
        r = self.web.get(url, headers=headers, proxies=proxies, timeout=min(self.timeout, 6))
        return r.text if r.ok else ""

    def _pace_stat(self) -> None:
        global LAST_STAT_AT
        gap = 0.05 if self.has_proxies else 0.12
        with STAT_PACE_LOCK:
            wait = LAST_STAT_AT + gap - time.time()
            if wait > 0:
                STOP.wait(wait)
            LAST_STAT_AT = time.time()

    def check_followers_detail(self, username: str, ttl: float = 45.0, force: bool = False) -> tuple[int | None, bool]:
        """Trả (follower_count, is_exact). Có singleflight chống check trùng đồng thời và skip nguồn chậm."""
        uname = clean_name(username).lower()
        if not uname:
            return None, False
        now = time.time()
        if not force:
            with FL_CACHE_LOCK:
                cached = FL_CACHE.get(uname)
                if cached and cached[1] is not None and now - cached[0] < ttl:
                    return cached[1], cached[2]

        with _flight_lock(FL_INFLIGHT, uname):
            if not force:
                now2 = time.time()
                with FL_CACHE_LOCK:
                    cached = FL_CACHE.get(uname)
                    if cached and cached[1] is not None and now2 - cached[0] < ttl:
                        return cached[1], cached[2]

            val: int | None = None
            is_exact = False
            with STAT_SEM:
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

            if val is not None:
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
                if cached and cached[1] is not None and now - cached[0] < ttl:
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

        with _flight_lock(VIDEO_INFLIGHT, flight_key):
            if not force and cache_key:
                now2 = time.time()
                with LIKE_CACHE_LOCK:
                    cached = LIKE_CACHE.get(cache_key)
                    if cached and cached[1] is not None and now2 - cached[0] < ttl:
                        m_vid, m_user = VIDEO_META_CACHE.get(base_ck, (vid, ""))
                        return cached[1], m_vid or vid, m_user

            with STAT_SEM:
                self._pace_stat()
                # 1) Nguồn chính xác nhất: API /api/search (type=videoDetails), ưu tiên web khỏe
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

                # 2) Fallback 1: TikWM public API
                if counts[stat_kind] is None and not STOP.is_set():
                    try:
                        rw = self.web.get(
                            "https://www.tikwm.com/api/",
                            params={"url": lookup_input},
                            timeout=min(self.timeout, 6),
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

            store_ids = [s for s in dict.fromkeys((found_vid, base_ck)) if s]
            if store_ids:
                ts_now = time.time()
                with LIKE_CACHE_LOCK:
                    for sid in store_ids:
                        if found_vid or found_user:
                            VIDEO_META_CACHE[sid] = (found_vid or sid, found_user)
                        for sk, sv in counts.items():
                            if sv is not None:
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
                        timeout=18.0,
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

    def __init__(self, proxies: list[str] | None = None, pool: int = 32, timeout: int = 25):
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
            if ep.capped():
                capped_wake = next_midnight()
                if last_cooldown_wake is None or capped_wake < last_cooldown_wake:
                    last_cooldown_wake = capped_wake
                last_cooldown_msg = "Tài khoản Leofame đã chạm hạn mức hôm nay"
                continue
            with self._lf_lock:
                cd_until = self._vid_cd.get((ep_i, lock_key), 0.0)
            if cd_until > now:
                if last_cooldown_wake is None or cd_until < last_cooldown_wake:
                    last_cooldown_wake = cd_until
                continue

            page_url = f"{self.base}{path}"
            r_get = ep.s.get(page_url, timeout=self.timeout)
            self._inc_req()
            if not r_get.ok:
                raise ApiError(r_get.status_code, None, r_get.text[:200])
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
                timeout=self.timeout,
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
                _usage_inc_account(getattr(ep, "acct_name", ""))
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


def save_state(force: bool = False) -> None:
    global LAST_SAVE_AT
    now = time.time()
    with STATE_LOCK:
        if not force and now - LAST_SAVE_AT < 3.0:
            return
        data = {k: {f: t.get(f) for f in SAVE_FIELDS} for k, t in list(TASKS.items())}
        try:
            tmp = f"{STATE_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, STATE_FILE)
            LAST_SAVE_AT = now
        except Exception:
            pass


def read_entries(opts) -> list[str]:
    items: list[str] = []
    if opts.user:
        items.extend(x.strip() for x in re.split(r"[,\s]+", opts.user) if x.strip())
    if opts.file and os.path.exists(opts.file):
        try:
            with open(opts.file, encoding="utf-8-sig") as f:
                for line in f:
                    s = line.strip()
                    if s and not s.startswith("#"):
                        items.append(s)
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
            shared = {
                "base_fl": int(base_fl) if isinstance(base_fl, int) else None,
                "cur_fl": int(cur_fl) if isinstance(cur_fl, int) else None,
                "exact_stat": exact_stat,
                "boot_checked": False,
                "look_tries": 0,
                "aweme_id": st.get("aweme_id") or (video_id(cleaned_raw) if kind in ("like", "view") else ""),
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
    if cli.has_proxies:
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
    t["phase"] = "sending"

    sem = INFLIGHT_SEM.get(cli.provider) if isinstance(INFLIGHT_SEM, dict) else INFLIGHT_SEM
    if sem:
        sem.acquire()
    try:
        cli.pace_send(opts.pace)
        if STOP.is_set():
            return
        # --- luật cục bộ: hạn mức ngày (tổng / web / tài khoản) ---
        gcap = int(getattr(opts, "global_daily_cap", 0) or 0)
        pcap = int(getattr(opts, "provider_daily_cap", 0) or 0)
        usage_roll()
        with USAGE_LOCK:
            g_used = int(USAGE["global"])
            p_used = int(USAGE["providers"].get(cli.provider, 0))
        if gcap and g_used >= gcap:
            why = f"Đã chạm hạn mức tổng {gcap}/ngày - nghỉ tới {clock(next_midnight())}"
            t["note"] = "Hết hạn mức tổng"
            say(why, "warn")
            defer(t, next_midnight(), False, why)
            return
        if pcap and p_used >= pcap:
            why = f"{cli.provider_name} đã chạm hạn mức {pcap}/ngày - nghỉ tới {clock(next_midnight())}"
            t["note"] = "Hết hạn mức web"
            say(why, "warn")
            defer(t, next_midnight(), True, why)
            return
        if not cli.has_capacity():
            why = f"{cli.provider_name} hết hạn mức tài khoản hôm nay"
            t["note"] = "Hết hạn mức acc"
            say(f"{why} - nghỉ tới {clock(next_midnight())}", "warn")
            defer(t, next_midnight(), False, why)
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
        try:
            if kind == "follow":
                resp = cli.send_follow(t["username"], opts.amount)
            else:
                resp = cli.send_video(unit, t["username"], t["aweme_id"], opts.amount, raw_url=t["raw"])
        except ApiError as e:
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
                    f"{label}: lỗi server {e.status} {e.code or '-'} {e.message} (chờ {human(backoff)}, lần {t['err_streak']})",
                    "warn",
                )
            return
        except Exception as e:
            t["last_api"] = 0
            t["last_real"] = 0
            msg_low = str(e).lower()
            is_net_timeout = any(k in msg_low for k in ("lỗi mạng", "timed out", "timeout", "connection", "reset", "eof"))
            if is_net_timeout:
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
                    say(f"{label}: lỗi {e} (chờ {human(wait_sec)})", "warn")
            return
    finally:
        if sem:
            sem.release()

    _reset_503_breaker(cli.provider, kind)
    t["err_streak"] = 0
    limit_kind = _classify_body_limit(resp)
    if limit_kind == "daily":
        t["last_api"] = 0
        t["last_real"] = 0
        wake = as_epoch(resp.get("retry_at") or resp.get("next_at")) or next_midnight()
        t["note"] = "Hết lượt hôm nay"
        say(f"{label}: server báo hết lượt hôm nay — nghỉ tới {clock(wake)}", "warn")
        defer(t, wake, True, f"{cli.provider_name} ({kind.upper()}) hết lượt hôm nay")
        return
    if limit_kind == "cooldown":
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
    say(f"{label}: API báo +{gave} — chờ đo số thật rồi nghỉ tới {clock(wake)}", "ok")
    defer(t, wake, False, "Nghỉ sau khi gửi")


def refresh_stat(cli: Tik, t: dict, is_final_verify: bool = False) -> None:
    kind = t["kind"]
    label = task_label(t)
    pre = t.get("verify_pre") if is_final_verify else t.get("cur_fl")
    gave = t.get("verify_expected") or t.get("last_api") or 0
    if kind == "follow":
        latest, is_exact = cli.check_followers_detail(t["username"], ttl=8.0, force=False)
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
                t["raw"], stat=stat_kind, aweme_id=t["aweme_id"], ttl=8.0, force=False
            )
            if aid and not t["aweme_id"]:
                t["aweme_id"] = aid
            if uname and not t["username"]:
                t["username"] = uname
        except Exception:
            latest_val = None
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
                    barrier.wait(timeout=20)
                except threading.BrokenBarrierError:
                    pass
                barrier = None
            if t["dead"] or (t["kind"] in ("like", "view") and not t["aweme_id"]) or t["ready_at"] > time.time():
                continue
            if WORKER_SEM:
                WORKER_SEM.acquire()
            try:
                send_one(cli, t, opts)
            finally:
                if WORKER_SEM:
                    WORKER_SEM.release()
            save_state()
        except Exception as e:
            t["note"] = f"{type(e).__name__}"
            say(f"Luồng lỗi {t['key']}: {type(e).__name__}: {e}", "err")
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
                        TASKS[k] = t
                        new.append(t)
                        tag = _KIND_UI.get(kind, ("Like", ""))[0]
                        say(f"Thêm [{tag} · {PROVIDERS[prov]['name']}]: {task_label(t)}", "info")
        barrier = threading.Barrier(len(new)) if first and opts.sync and len(new) > 1 else None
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
                        save_state()
                        live.update(build_dashboard(clients, opts), refresh=True)
                        STOP.wait(1.0)
            finally:
                LIVE_MODE = False
        else:
            say(f"Sẵn sàng — {len(read_entries(opts))} mục tiêu × {len(clients)} web — chạy tới khi bấm Ctrl+C", "info")
            last_scan = 0.0
            while not STOP.is_set():
                if time.time() - last_scan >= 5:
                    scan_targets()
                    last_scan = time.time()
                save_state()
                STOP.wait(1.0)
    except KeyboardInterrupt:
        STOP.set()
        LIVE_MODE = False
        say("Đang dừng — chờ các luồng lưu kết quả...", "warn")
    finally:
        LIVE_MODE = False

    STOP.set()
    usage_save(force=True)
    for th in threads:
        th.join(timeout=2)
    save_state(force=True)
    return list(TASKS.values())


def summary(tasks: list[dict], requests_made: int) -> None:
    path = f"ket_qua_tik_{dt.datetime.now():%Y%m%d_%H%M%S}.csv"
    _, _, _, total_follow_real, total_follow_api, total_like_real, total_like_api, total_view_real, total_view_api = _aggregate_stats(tasks)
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
        tbl.add_column("Ghi chú", style="dim")
        for t in tasks:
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
                t["note"] or "-",
            )
        CONSOLE.print()
        CONSOLE.print(tbl)
        CONSOLE.print(
            f"[bold bright_green]FL thực tăng: +{total_follow_real:,}[/bold bright_green]  |  "
            f"[yellow]FL API báo: +{total_follow_api:,}[/yellow]  |  "
            f"[bold bright_cyan]Like thực tăng: +{total_like_real:,} (API +{total_like_api:,})[/bold bright_cyan]  |  "
            f"[bold bright_yellow]View thực tăng: +{total_view_real:,} (API +{total_view_api:,})[/bold bright_yellow]  |  "
            f"Tổng request: [bold]{requests_made}[/bold]  |  Đã lưu: [cyan]{path}[/cyan]"
        )
    else:
        print(f"\nTỔNG KẾT\n{'loại':<8}{'web':<14}{'mục tiêu':<24}{'lần':>6}{'API':>10}{'Thực':>10}")
        for t in tasks:
            target = f"@{t['username']}" if t["kind"] == "follow" else (t["aweme_id"] or t["raw"])
            prov_n = t.get("provider_name") or "TikFollowers"
            print(f"{t['kind']:<8}{prov_n:<14}{target[:22]:<24}{t['ok']:>6}{t['api_total']:>+10}{t['real_total']:>+10}")
        print(
            f"FL thực tăng: +{total_follow_real} | FL API báo: +{total_follow_api} | "
            f"Like thực tăng: +{total_like_real} (API +{total_like_api}) | "
            f"View thực tăng: +{total_view_real} (API +{total_view_api}) | Tổng request: {requests_made} | Đã lưu: {path}"
        )


def resolve_web_providers(web_opt: str) -> list[str]:
    w = (web_opt or "ask").strip().lower()
    if w == "ask" and sys.stdin.isatty():
        print(
            "Chọn chế độ web: [1] Cả 3 web (TikFollowers + TikFames + Leofame [FL+View])  "
            "[2] Chỉ TikFollowers  [3] Chỉ TikFames  [4] Chỉ Leofame (FL+View)"
        )
        try:
            ans = input("Chế độ [1/2/3/4] (1): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = "1"
        if ans in ("2", "tikfollowers"):
            w = "tikfollowers"
        elif ans in ("3", "tikfames"):
            w = "tikfames"
        elif ans in ("4", "leofame"):
            w = "leofame"
        else:
            w = "all"
    if w in ("2", "tikfollowers"):
        return ["tikfollowers"]
    if w in ("3", "tikfames"):
        return ["tikfames"]
    if w in ("4", "leofame"):
        return ["leofame"]
    return ["tikfollowers", "tikfames", "leofame"]


def resolve_video_mode(mode_opt: str, entries: list[str]) -> str:
    if mode_opt != "auto" or not sys.stdin.isatty():
        return "like"
    has_unprefixed_video = any(split_entry_prefix(r)[0] is None and is_video_entry(r) for r in entries)
    if not has_unprefixed_video:
        return "like"
    print("Link video không ghi nhãn muốn buff: [1] Like (mặc định)  [2] View  [3] Cả Like + View")
    try:
        ans = input("Chọn [1/2/3] (1): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = "1"
    if ans in ("2", "view", "views"):
        return "view"
    if ans in ("3", "both", "all", "like+view"):
        return "like+view"
    return "like"


def main() -> int:
    ap = argparse.ArgumentParser(description="Tăng Follow, Like & View TikTok đa luồng (TikFollowers + TikFames).")
    ap.add_argument(
        "-m",
        "--mode",
        choices=("auto", "follow", "like", "view", "like+view"),
        default="auto",
        help="auto / follow / like / view / like+view",
    )
    ap.add_argument(
        "--web",
        choices=("ask", "all", "both", "tikfollowers", "tikfames", "leofame", "1", "2", "3", "4"),
        default="ask",
        help="all/both (cả 3 web) / tikfollowers / tikfames / leofame",
    )
    ap.add_argument("-u", "--user", help="username hoặc link TikTok (nhiều mục tiêu cách nhau dấu phẩy)")
    ap.add_argument("-f", "--file", default="", help=f"file danh sách mục tiêu (mặc định tự đọc {LIST_FILE} nếu có)")
    ap.add_argument("-a", "--amount", type=int, default=0, help="số lượng mỗi lần (0 = server tự chọn)")
    ap.add_argument("-w", "--workers", type=int, default=60, help="số luồng worker tối đa (mặc định: 60)")
    ap.add_argument(
        "-c",
        "--concurrency",
        type=int,
        default=0,
        help="số request API chạy song song (0 = tự động: 3 nếu 1 IP, hoặc theo số proxy)",
    )
    ap.add_argument(
        "--pace",
        type=float,
        default=-1.0,
        help="giãn nhịp giữa các lần gửi cùng IP (giây; -1 = tự động: 1.2s nếu 1 IP, 0.05s nếu có proxy)",
    )
    ap.add_argument(
        "-p",
        "--proxy-file",
        default="",
        help=f"file proxy (mỗi dòng ip:port hoặc user:pass@ip:port; tự đọc {PROXY_FILE} nếu có)",
    )
    ap.add_argument("--no-proxy", action="store_true", help=f"bỏ qua {PROXY_FILE} kể cả khi có sẵn")
    ap.add_argument(
        "--no-sync",
        dest="sync",
        action="store_false",
        help="mỗi mục tiêu chạy độc lập (mặc định: xuất phát & nghỉ cùng lúc)",
    )
    ap.add_argument("--cooldown", type=float, default=900, help="nghỉ (giây) nếu server không trả giờ")
    ap.add_argument("--token", default=DEFAULT_TOKEN, help="x-request-token thủ công (hoặc biến TIK_TOKEN)")
    ap.add_argument("--cookie", default=DEFAULT_COOKIE, help="cookie request_binding (hoặc biến TIK_COOKIE)")
    ap.add_argument("--plain", action="store_true", help="dùng giao diện log thường (không dùng bảng Rich)")
    ap.add_argument("--split", action="store_true", help="tách mỗi web thành 1 dòng riêng trong bảng Rich")
    ap.add_argument("--fresh", action="store_true", help="bỏ qua tik_state.json cũ để lấy lại Gốc/Sau mới từ đầu")
    ap.add_argument("--base", default=BASE, help=argparse.SUPPRESS)
    opts = ap.parse_args()
    opts.workers = max(1, opts.workers)

    if not opts.no_proxy and not opts.proxy_file and os.path.exists(PROXY_FILE):
        opts.proxy_file = PROXY_FILE
    proxies = [] if opts.no_proxy else read_proxies(opts.proxy_file)
    if opts.concurrency <= 0:
        opts.concurrency = min(opts.workers, max(3, len(proxies))) if proxies else min(opts.workers, 2)
    if opts.pace < 0:
        opts.pace = 0.05 if proxies else 1.5

    if not opts.file and not opts.user and os.path.exists(LIST_FILE):
        opts.file = LIST_FILE

    if not opts.user and not opts.file:
        try:
            entered = input(
                f"Nhập username / link TikTok (cách nhau dấu phẩy, hoặc Enter để theo dõi file {LIST_FILE}): "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            entered = ""
        if entered:
            opts.user = entered
        else:
            opts.file = LIST_FILE

    opts.providers = resolve_web_providers(opts.web)
    entries = read_entries(opts)
    if not entries and not opts.file:
        print("Không có username hoặc link nào hợp lệ.")
        return 1
    opts.video_mode = resolve_video_mode(opts.mode, entries)

    CLIENTS.clear()
    active_providers: list[str] = []
    for prov in opts.providers:
        meta = PROVIDERS[prov]
        if prov == "leofame":
            CLIENTS["leofame"] = LeofameTik(proxies=proxies, pool=max(32, opts.workers))
            active_providers.append("leofame")
            continue
        cli = Tik(
            base=opts.base if (opts.base != BASE and len(opts.providers) == 1) else meta["base"],
            token=opts.token,
            cookie=opts.cookie,
            proxies=proxies,
            pool=max(64, opts.workers * 2),
            provider=prov,
            landings=meta["landings"],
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
                say(f"{meta['name']}: {e}", "warn")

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