#!/usr/bin/env python3
# language: Python, file: scripts/vps_probe.py, runtime: Python 3.10+ (Ubuntu VPS), deps: requirements.txt + Chrome
"""Probe Turnstile tikfollowers từ IP của VPS — quyết định VPS có thay được máy operator không.

Đi đúng đường production của bot (không mock):
  1. Chrome thật (nodriver) mở https://tikfollowers.com/free-tiktok-followers
  2. GET /api/token?scope=tools same-origin (cookie thật) -> x-request-token + sitekey ở header X-Human-Check
  3. Giải Turnstile (sitekey đó, action=api) -> token
  4. POST /api/search {input, type: getUserDetails, tool: followers} kèm x-request-token + x-human-check
     (endpoint đọc thông tin user, KHÔNG đặt đơn) -> 200 = IP VPS được server chấp nhận.

Trên Ubuntu không có màn hình: chạy qua xvfb-run (vps_setup.sh tự làm):
    xvfb-run -a .venv-vps/bin/python scripts/vps_probe.py
Exit code: 0 = PASS, 1 = FAIL (dính 600010/WAF/... thì VPS cần proxy dân cư).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FALLBACK_SITEKEY = "0x4AAAAAAG_jpXIdDZYT0yVP"
PAGE = "https://tikfollowers.com/free-tiktok-followers"


def _ip_info() -> dict:
    try:
        import requests

        s = requests.Session()
        s.trust_env = False
        d = s.get("https://ipinfo.io/json", timeout=8).json()
        return {k: d.get(k) for k in ("ip", "org", "country", "city")}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def _print_diag(solver) -> None:
    loc = getattr(solver, "_local", None)
    d = getattr(loc, "last_diag", None) if loc is not None else None
    if not isinstance(d, dict):
        return
    keep = {k: d.get(k) for k in ("errs", "evs", "clicks", "spoof", "fp") if d.get(k) not in (None, "", [], {}, 0)}
    if keep:
        print("diag:", json.dumps(keep, ensure_ascii=False)[:1200])


def main() -> int:
    ap = argparse.ArgumentParser(description="Probe Turnstile tikfollowers từ IP VPS")
    ap.add_argument("--target", default="tiktok", help="username đọc thử qua /api/search (chỉ đọc)")
    ap.add_argument("--headless", action="store_true", help="ép Chrome headless (mặc định cần DISPLAY/Xvfb)")
    ap.add_argument("--lowmem", action="store_true", help="bật cờ lowmem giống Render (mặc định tắt)")
    ap.add_argument("--timeout", type=float, default=90.0, help="giây chờ mỗi lần giải Turnstile")
    ap.add_argument("--skip-search", action="store_true", help="chỉ giải Turnstile, không gọi /api/search")
    a = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="tik-vps-probe-")
    os.chdir(tmp)  # tik_token_cache.json (nếu có) nằm trong tmp, không rơi vào repo
    os.environ["TIK_TURNSTILE_LOWMEM"] = "1" if a.lowmem else "0"
    sol = None
    try:
        from app import tik_core as tc

        print("== IP VPS ==")
        print(json.dumps(_ip_info(), ensure_ascii=False))

        has_display = bool((os.environ.get("DISPLAY") or "").strip())
        headless = bool(a.headless or (os.name != "nt" and not has_display))
        hidden = os.name == "nt"  # Windows: ẩn như production; Linux/Xvfb: để cửa sổ trên màn hình ảo
        if os.name != "nt" and not has_display and not a.headless:
            print("(!) không có DISPLAY -> chạy headless; trên VPS nên: xvfb-run -a ... (vps_setup.sh tự làm)")
        print(f"== solver: ez-local (nodriver Chrome) headless={headless} hidden={hidden} lowmem={a.lowmem} ==")

        sol = tc.TurnstileSolver(
            mode="ez", timeout=a.timeout, headless=headless, hidden=hidden,
            workers=1, use_warp=False,
        )
        print("backend:", sol.backend)
        ep = tc.Endpoint(
            base="https://tikfollowers.com", default_referer="/free-tiktok-followers",
            hc_solver=sol, timeout=25,
        )
        # bỏ token cache (nếu có) để /api/token đi qua Chrome thật như production
        ep._tok = None
        ep._deadline = 0.0
        ep._tok_cool_until = 0.0

        # 1) /api/token?scope=tools qua Chrome (cookie thật, same-origin)
        t0 = time.time()
        try:
            tok = ep.token()
        except Exception as e:  # noqa: BLE001
            print(f"FAIL /api/token: {e}")
            _print_diag(sol)
            return 1
        print(
            f"OK /api/token len={len(tok or '')} ms={int((time.time() - t0) * 1000)} "
            f"x-human-check(sitekey)={ep.hc_sitekey or '(trống)'}"
        )

        # 2) giải Turnstile trực tiếp
        sk = ep.hc_sitekey if tc._is_turnstile_sitekey(ep.hc_sitekey) else FALLBACK_SITEKEY
        if not tc._is_turnstile_sitekey(ep.hc_sitekey):
            ep.hc_sitekey = sk
            print(f"(!) /api/token không trả sitekey ở header X-Human-Check -> thử sitekey mặc định {sk}")
        t1 = time.time()
        try:
            ttok = sol.solve(sk, PAGE, tc.TURNSTILE_ACTION, timeout=a.timeout)
        except Exception as e:  # noqa: BLE001
            print(f"FAIL turnstile ({int((time.time() - t1) * 1000)} ms): {type(e).__name__}: {e}")
            _print_diag(sol)
            print("=> IP VPS bị Turnstile chặn (thường 600010) — cần proxy dân cư hoặc giữ relay ở máy PC.")
            return 1
        print(f"OK turnstile len={len(ttok)} ms={int((time.time() - t1) * 1000)}")

        if a.skip_search:
            print("PASS (chỉ Turnstile, bỏ qua /api/search)")
            return 0

        # 3) POST /api/search kèm x-request-token + x-human-check (endpoint đọc, không đặt đơn)
        t2 = time.time()
        try:
            resp = ep.post(
                "/api/search",
                {"input": a.target, "type": "getUserDetails", "tool": "followers"},
                referer="/free-tiktok-followers", retries=0, timeout=25.0,
            )
        except tc.ApiError as e:
            print(
                f"FAIL /api/search status={e.status} code={e.code} "
                f"message={str(e.message)[:200]} human_check={bool(e.human_check)}"
            )
            _print_diag(sol)
            print("=> token có nhưng API từ chối — IP VPS có thể bị đánh dấu; xem message ở trên.")
            return 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL /api/search: {type(e).__name__}: {e}")
            _print_diag(sol)
            return 1
        ms = int((time.time() - t2) * 1000)
        fl = None
        keys: list[str] = []
        if isinstance(resp, dict):
            keys = sorted(str(k) for k in resp.keys())[:12]
            for k in ("followers_count", "follower_count", "followerCount"):
                if k in resp:
                    fl = resp.get(k)
                    break
        print(f"OK /api/search ms={ms} followers={fl} keys={keys}")
        print("PASS: IP VPS này giải được Turnstile và API chấp nhận token.")
        return 0
    finally:
        if sol is not None:
            try:
                sol.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
