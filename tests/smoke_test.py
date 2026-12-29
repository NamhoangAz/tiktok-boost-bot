"""Smoke test OFFLINE cho tiktok-boost (không gọi mạng ra web TikTok / Telegram).

Chạy từ thư mục gốc dự án:
    python tests/smoke_test.py

Kiểm tra: import + cấu hình, sổ tài khoản (mỗi acc 1 dòng), danh sách mục tiêu
(không giới hạn), quy tắc (không hạn mức ngày), Store (users + state),
BoostEngine (dựng endpoint + start/stop với run() giả lập),
HTTP tối giản (/healthz), bot Telegram (duyệt người dùng, nút bấm, lệnh, callback),
và sự hiện diện của file deploy + tài liệu.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="tiktok-boost-test-"))
for k in ("RENDER_EXTERNAL_URL", "PUBLIC_URL", "PANEL_TOKEN", "BOT_TOKEN"):
    os.environ.pop(k, None)
os.environ["DATA_DIR"] = str(TMP)
os.environ["ADMIN_IDS"] = "8249205817,8898990568"
os.environ["TIK_TURNSTILE"] = "off"   # test offline: không dựng Chrome/CapMonster

_sock = socket.socket()
_sock.bind(("127.0.0.1", 0))
PORT = _sock.getsockname()[1]
_sock.close()
os.environ["PORT"] = str(PORT)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, cond, detail: str = "") -> None:
    if cond:
        PASS.append(name)
    else:
        FAIL.append(f"{name}: {detail}")
        print(f"  FAIL  {name}  {detail}", flush=True)


def raises(fn, exc=Exception) -> bool:
    try:
        fn()
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


def section(title: str) -> None:
    print(f"\n== {title}", flush=True)


# =====================================================================
section("1. import module + config")
from app import accounts, config, engine, rules, store, targets, telegram_bot, tik_core, users, web  # noqa: E402
from app.accounts import Account  # noqa: E402
from app.engine import BoostEngine, format_report, state_as_tasks, totals_from_rows  # noqa: E402
from app.rules import RuleHolder, Rules  # noqa: E402
from app.store import Store  # noqa: E402
from app.telegram_bot import TelegramBot  # noqa: E402

check("config.DATA_DIR theo env", Path(config.DATA_DIR) == TMP, f"{config.DATA_DIR} != {TMP}")
check("config.ADMIN_IDS có 8249205817 + 8898990568", config.ADMIN_IDS == [8249205817, 8898990568], str(config.ADMIN_IDS))
check("config.DEFAULT_ADMINS có chủ bot thật 8249205817", "8249205817" in config.DEFAULT_ADMINS and "8898990568" in config.DEFAULT_ADMINS)
check("config.PORT theo env", config.PORT == PORT, f"{config.PORT} != {PORT}")
check("không còn PANEL_TOKEN / PUBLIC_URL", not hasattr(config, "PANEL_TOKEN") and not hasattr(config, "PUBLIC_URL"))
check("tik_core.PROVIDERS đủ 9 web", set(tik_core.PROVIDERS) == {"tikfollowers", "tikfames", "leofame", "tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame", "heyfreefollowers"})

# =====================================================================
section("2. accounts — mỗi tài khoản 1 dòng, bỏ hạn mức")
a = accounts.parse_account_line("tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100")
check("parse: provider/name", a.provider == "tikfollowers" and a.name == "tk1")
check("parse: proxy", a.proxy == "http://user:pass@1.2.3.4:8000", a.proxy)
check("parse: bỏ cột 6, không còn daily_cap", not hasattr(a, "daily_cap"))
check("usage_key", a.usage_key == "tikfollowers:tk1")
check("to_line chỉ còn 5 trường", a.to_line() == "tikfollowers|tk1|||http://user:pass@1.2.3.4:8000", a.to_line())

a2 = accounts.parse_account_line("tikfames|tk2")
check("parse ngắn: provider|ten", a2.provider == "tikfames" and a2.name == "tk2")
check("to_line ngắn gọn", a2.to_line() == "tikfames|tk2", a2.to_line())

a3 = accounts.parse_account_line("leofame|leo1||cookie=abc|1.2.3.4:8000|0")
check("proxy host:port -> http://", a3.proxy == "http://1.2.3.4:8000", a3.proxy)

a4 = accounts.parse_account_line("leofame|leo2|||user:pass@1.2.3.4:8000")
check("proxy user:pass@host:port -> http://", a4.proxy == "http://user:pass@1.2.3.4:8000", a4.proxy)
a5 = accounts.parse_account_line("leofame|leo3|||1.2.3.4:8000:user:pass")
check("proxy host:port:user:pass -> http://user:pass@host:port", a5.proxy == "http://user:pass@1.2.3.4:8000", a5.proxy)
a6 = accounts.parse_account_line("leofame|leo4|||socks5://1.2.3.4:1080")
check("proxy có scheme giữ nguyên", a6.proxy == "socks5://1.2.3.4:1080", a6.proxy)

check("provider lạ bị từ chối", raises(lambda: accounts.parse_account_line("bogus|acc1"), ValueError))
check("tên có khoảng trắng bị từ chối", raises(lambda: accounts.parse_account_line("tikfames|bad name"), ValueError))
check("dòng ghi chú bị từ chối", raises(lambda: accounts.parse_account_line("# note"), ValueError))

ab_path = TMP / "accounts_unit.txt"
ab = accounts.AccountBook(ab_path)
added, errors = ab.add_many(
    "# ghi chú\n"
    "tikfollowers|acc1|||1.2.3.4:8000|50\n"
    "tikfames|acc2\n"
    "bogus|acc3\n"
    "tikfames|acc2\n"
)
check("add_many: thêm 2 acc", len(added) == 2, str(added))
check("add_many: báo 2 lỗi (provider lạ + trùng tên)", len(errors) == 2, str(errors))
ab2 = accounts.AccountBook(ab_path)
check("AccountBook lưu/đọc lại từ file", [x.name for x in ab2.list()] == ["acc1", "acc2"])
check("for_provider lọc đúng", [x.name for x in ab2.for_provider("tikfames")] == ["acc2"])
check("get theo tên", (ab2.get("ACC1") or Account("", "")).provider == "tikfollowers")
check("remove xoá đúng", ab2.remove("acc1") is True and ab2.get("acc1") is None)
check("remove tên không có -> False", ab2.remove("khongco") is False)
ab_path.write_text("# header\nbogus|bad\nleofame|leo9\n\n", encoding="utf-8")
ab2.reload()
check("reload bỏ dòng lỗi", [x.name for x in ab2.list()] == ["leo9"])
check("clear trả số lượng đã xoá", ab2.clear() == 1 and ab2.list() == [])

# =====================================================================
section("2b. env proxy TIK_PROXY — egress mặc định cho Endpoint + solver")
_old_tpx = os.environ.pop("TIK_PROXY", None)
check("env_proxy trống -> None", tik_core.env_proxy() is None)
os.environ["TIK_PROXY"] = "1.2.3.4:8000:u:p"
check("env_proxy normalize ip:port:user:pass", tik_core.env_proxy() == "http://u:p@1.2.3.4:8000", str(tik_core.env_proxy()))
_ep_env = tik_core.Endpoint("https://tikfollowers.com")
check("Endpoint lấy proxy từ env TIK_PROXY", _ep_env.proxy == "http://u:p@1.2.3.4:8000", str(_ep_env.proxy))
check("session Endpoint có proxies env", _ep_env.s.proxies.get("https") == "http://u:p@1.2.3.4:8000", str(_ep_env.s.proxies))
_ep_own = tik_core.Endpoint("https://tikfollowers.com", proxy="http://9.9.9.9:1")
check("proxy riêng của account ghi đè env", _ep_own.proxy == "http://9.9.9.9:1", str(_ep_own.proxy))
_sol_env = tik_core.TurnstileSolver(mode="off")
check("TurnstileSolver lấy proxy từ env TIK_PROXY", _sol_env.proxy == "http://u:p@1.2.3.4:8000", str(_sol_env.proxy))
_sol_own = tik_core.TurnstileSolver(mode="off", proxy="http://8.8.8.8:2")
check("TurnstileSolver proxy riêng ghi đè env", _sol_own.proxy == "http://8.8.8.8:2", str(_sol_own.proxy))
if _old_tpx is None:
    os.environ.pop("TIK_PROXY", None)
else:
    os.environ["TIK_PROXY"] = _old_tpx
check("dọn TIK_PROXY sau test", "TIK_PROXY" not in os.environ)

# =====================================================================
section("2c. swarm gateway — bản tinh giản của cfbot-swarm (fetch HTTP + Turnstile nodriver)")
import importlib.util as _ilu  # noqa: E402
from http.server import BaseHTTPRequestHandler as _BHR, ThreadingHTTPServer as _THS  # noqa: E402
import requests  # noqa: E402

_old_sw = os.environ.pop("TIK_SWARM_URL", None)
check("_swarm_url trống -> ''", tik_core._swarm_url() == "", tik_core._swarm_url())
check("_swarm_alive không URL -> False", tik_core._swarm_alive() is False)
check("mode=swarm thiếu TIK_SWARM_URL -> RuntimeError",
      raises(lambda: tik_core.TurnstileSolver(mode="swarm"), RuntimeError))

_gw_path = ROOT / "scripts" / "swarm_gateway.py"
check("tồn tại scripts/swarm_gateway.py", _gw_path.exists())
_gw_spec = _ilu.spec_from_file_location("swarm_gateway_test", _gw_path)
_gw_mod = _ilu.module_from_spec(_gw_spec)
_gw_spec.loader.exec_module(_gw_mod)
_gw_src = _gw_path.read_text(encoding="utf-8")
_gw_imports = "\n".join(ln.strip().lower() for ln in _gw_src.splitlines() if ln.strip().startswith(("import ", "from ")))
check("gateway: SERVICE tik-swarm-gateway + engine nodriver, không import scrapling/fastapi/patchright",
      _gw_mod.SERVICE == "tik-swarm-gateway" and _gw_mod.ENGINE == "nodriver"
      and all(x not in _gw_imports for x in ("scrapling", "fastapi", "patchright", "uvicorn")))


class _FakeLocal:
    """Đứng thay _LocalEzTurnstile — test offline, không dựng Chrome."""

    def __init__(self):
        self.last_diag = {}
        self.closed = False

    def solve(self, sitekey, siteurl, action, timeout=None):
        self.last_diag = {"fp": "fake"}
        return "tok-fake-123"

    def fetch_api_token(self, siteurl, timeout=20.0):
        return {"status": 200, "body": '{"token":"t1"}', "x_human_check": "x"}

    def fetch_api(self, siteurl, path, payload=None, method="POST", headers=None, referrer="", timeout=20.0):
        return {"status": 200, "body": "{}"}

    def close(self):
        self.closed = True


_gw = _gw_mod.Gateway(("tikfollowers.com",), timeout=30, local=_FakeLocal())
_gw_srv = _gw_mod.GatewayServer(("127.0.0.1", 0), _gw_mod.make_handler(_gw))
_gw_base = f"http://127.0.0.1:{_gw_srv.server_address[1]}"
threading.Thread(target=_gw_srv.serve_forever, daemon=True).start()


class _PlainHandler(_BHR):
    def log_message(self, *a):
        return

    def do_GET(self):  # noqa: N802
        body = b"<html><body>plain-ok</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


_plain_srv = _THS(("127.0.0.1", 0), _PlainHandler)
_plain_base = f"http://127.0.0.1:{_plain_srv.server_address[1]}"
threading.Thread(target=_plain_srv.serve_forever, daemon=True).start()

_gw_http = requests.Session()
_gw_http.trust_env = False
_r = _gw_http.get(_gw_base + "/healthz", timeout=5)
_h = _r.json() if _r.ok else {}
check("gateway GET /healthz -> service + engine + chrome",
      _r.status_code == 200 and _h.get("service") == _gw_mod.SERVICE and _h.get("engine") == "nodriver" and _h.get("chrome") is True,
      f"{_r.status_code} {_h}")
check("_relay_probe_health chấp nhận gateway (tik-swarm-gateway)", tik_core._relay_probe_health(_gw_base) is True)
check("đã xoá scripts/token_relay.py (gateway là relay server duy nhất)", not (ROOT / "scripts" / "token_relay.py").exists())
_ru_src = (ROOT / "scripts" / "relay_up.py").read_text(encoding="utf-8")
check("relay_up.py bật swarm_gateway.py + nhận service tik-swarm-gateway",
      "swarm_gateway.py" in _ru_src and "tik-swarm-gateway" in _ru_src and "token_relay.py" not in _ru_src)
_r = _gw_http.post(_gw_base + "/v1/turnstile/solve", json={
    "site_url": "https://tikfollowers.com/free-tiktok-followers",
    "site_key": "0x4AAAAAAG_jpXIdDZYT0yVP", "action": "api", "timeout_s": 30}, timeout=10)
_d = _r.json() if _r.ok else {}
check("POST /v1/turnstile/solve -> ok/token/strategy nodriver",
      _r.status_code == 200 and _d.get("ok") is True and _d.get("token") == "tok-fake-123"
      and _d.get("strategy") == "nodriver", f"{_r.status_code} {_d}")
_r = _gw_http.post(_gw_base + "/v1/turnstile/solve", json={
    "site_url": "https://tikfollowers.com/", "site_key": "bad-key"}, timeout=10)
check("solve sitekey sai -> 400", _r.status_code == 400, str(_r.status_code))
_r = _gw_http.post(_gw_base + "/v1/turnstile/solve", json={
    "site_url": "https://example.com/", "site_key": "0x4AAAAAAG_jpXIdDZYT0yVP"}, timeout=10)
check("solve host ngoài allowlist -> 400", _r.status_code == 400, str(_r.status_code))
_r = _gw_http.post(_gw_base + "/solve", json={
    "sitekey": "0x4AAAAAAG_jpXIdDZYT0yVP", "siteurl": "https://tikfollowers.com/free-tiktok-followers",
    "action": "api", "timeout": 30}, timeout=10)
_d = _r.json() if _r.ok else {}
check("protocol relay: POST /solve -> token + ms", _r.status_code == 200 and _d.get("ok") is True and _d.get("token") == "tok-fake-123",
      f"{_r.status_code} {_d}")
_r = _gw_http.post(_gw_base + "/token", json={"siteurl": "https://tikfollowers.com/free-tiktok-followers", "timeout": 10}, timeout=10)
check("protocol relay: POST /token -> fetch_api_token", _r.status_code == 200 and _r.json().get("status") == 200, _r.text[:120])
_r = _gw_http.post(_gw_base + "/api", json={"siteurl": "https://tikfollowers.com/free-tiktok-followers",
                                            "path": "/api/search", "payload": {}, "method": "POST"}, timeout=10)
check("protocol relay: POST /api -> fetch_api", _r.status_code == 200 and _r.json().get("status") == 200, _r.text[:120])
_r = _gw_http.post(_gw_base + "/api", json={"siteurl": "https://tikfollowers.com/", "path": "/etc/passwd"}, timeout=10)
check("relay /api chặn path ngoài /api/ -> 400", _r.status_code == 400, str(_r.status_code))
_r = _gw_http.post(_gw_base + "/v1/fetch", json={"url": _plain_base + "/", "return_html": True, "timeout_ms": 5000}, timeout=10)
_d = _r.json() if _r.ok else {}
check("POST /v1/fetch -> ok/status 200/mode_used http/không challenge",
      _r.status_code == 200 and _d.get("ok") is True and _d.get("status") == 200
      and _d.get("mode_used") == "http" and _d.get("challenge") is False and "plain-ok" in (_d.get("html") or ""),
      f"{_r.status_code} {str(_d)[:200]}")
_r = _gw_http.post(_gw_base + "/v1/fetch", json={"url": "ftp://x"}, timeout=10)
check("fetch url sai -> 400", _r.status_code == 400, str(_r.status_code))

# Bot dùng gateway như backend swarm
os.environ["TIK_SWARM_URL"] = _gw_base
check("_swarm_url đọc env TIK_SWARM_URL", tik_core._swarm_url() == _gw_base, tik_core._swarm_url())
check("_swarm_alive thấy gateway", tik_core._swarm_alive(_gw_base) is True)
_sol_sw = tik_core.TurnstileSolver(mode="swarm")
check("mode=swarm -> backend swarm", _sol_sw.backend == "swarm" and _sol_sw.swarm_url == _gw_base, str((_sol_sw.backend, _sol_sw.swarm_url)))
check("describe swarm nêu Swarm gateway + nodriver", "Swarm gateway" in _sol_sw.describe() and "nodriver" in _sol_sw.describe(), _sol_sw.describe())
_tok = _sol_sw.solve("0x4AAAAAAG_jpXIdDZYT0yVP", "https://tikfollowers.com/free-tiktok-followers", "api", timeout=30)
check("TurnstileSolver.solve qua swarm -> token", _tok == "tok-fake-123", str(_tok))
check("last_diag ghi base swarm", ((_sol_sw.last_diag or {}).get("swarm") or {}).get("base") == _gw_base, str(_sol_sw.last_diag))
_ft = _sol_sw.fetch_token("https://tikfollowers.com/free-tiktok-followers", timeout=10)
check("fetch_token swarm -> /token gateway", isinstance(_ft, dict) and _ft.get("status") == 200, str(_ft))
_fa = _sol_sw.fetch_api("https://tikfollowers.com/free-tiktok-followers", "/api/search", {"a": 1}, timeout=10)
check("fetch_api swarm -> /api gateway", isinstance(_fa, dict) and _fa.get("status") == 200, str(_fa))
_sol_sw.close()

_sock2 = socket.socket()
_sock2.bind(("127.0.0.1", 0))
_dead_port = _sock2.getsockname()[1]
_sock2.close()
os.environ["TIK_SWARM_URL"] = f"http://127.0.0.1:{_dead_port}"
_sol_dead = tik_core.TurnstileSolver(mode="swarm")
check("mode=swarm gateway chết -> RuntimeError (không fallback khi chỉ định rõ)",
      raises(lambda: _sol_dead.solve("0x4AAAAAAG_jpXIdDZYT0yVP", "https://tikfollowers.com/", "api", timeout=10), RuntimeError))
_sol_dead.close()
if _old_sw is None:
    os.environ.pop("TIK_SWARM_URL", None)
else:
    os.environ["TIK_SWARM_URL"] = _old_sw
check("dọn TIK_SWARM_URL sau test", "TIK_SWARM_URL" not in os.environ)
_gw_srv.shutdown()
_gw_srv.server_close()
_plain_srv.shutdown()
_plain_srv.server_close()
_gw.close()
_gw_http.close()

# =====================================================================
section("3. rules — quy tắc, không còn hạn mức ngày")
r = Rules()
check("mặc định workers/concurrency/pace", (r.workers, r.concurrency, r.pace) == (8, 2, 1.5), str((r.workers, r.concurrency, r.pace)))
check("mặc định providers bật 8 web", r.providers == ["tikfollowers", "tikfames", "leofame", "tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame"])
check("mặc định cooldown/sync/amount", (r.cooldown_sec, r.sync, r.amount) == (900, True, 0))
check("không còn cap/max_targets", not hasattr(r, "account_daily_cap") and not hasattr(r, "provider_daily_cap")
      and not hasattr(r, "global_daily_cap") and not hasattr(r, "max_targets"))
check("RULES_SPEC không còn khoá hạn mức",
      not any(k in rules.RULES_SPEC for k in ("account_daily_cap", "provider_daily_cap", "global_daily_cap", "max_targets")))
check("RULES_SPEC đúng 9 khoá", set(rules.RULES_SPEC) == {"mode", "video_mode", "providers", "workers", "concurrency", "pace", "amount", "cooldown_sec", "sync"})

check("set workers hợp lệ", r.set_value("workers", "12") == "12" and r.workers == 12)
check("set pace float", r.set_value("pace", "2.5") == "2.5" and r.pace == 2.5)
check("set sync false", r.set_value("sync", "off") == "false" and r.sync is False)
check("set mode like+view", r.set_value("mode", "like+view") == "like+view" and r.mode == "like+view")
check("set providers danh sách", r.set_value("providers", "leofame, tikfames") == "leofame,tikfames")
check("set providers giữ đúng thứ tự đã nhập", r.providers == ["leofame", "tikfames"], str(r.providers))
check("workers 0 bị từ chối", raises(lambda: r.set_value("workers", "0"), ValueError))
check("workers 999 bị từ chối", raises(lambda: r.set_value("workers", "999"), ValueError))
check("mode lạ bị từ chối", raises(lambda: r.set_value("mode", "bogus"), ValueError))
check("providers rỗng bị từ chối", raises(lambda: r.set_value("providers", ""), ValueError))
check("providers web lạ bị từ chối", raises(lambda: r.set_value("providers", "tiktok"), ValueError))
check("khoá lạ bị từ chối", raises(lambda: r.set_value("khongco", "1"), ValueError))
check("bool lạ bị từ chối", raises(lambda: r.set_value("sync", "maybe"), ValueError))

rh_path = TMP / "settings_unit.json"
rh = RuleHolder(rh_path)
rh.set("workers", "6")
rh.set("concurrency", "3")
check("RuleHolder lưu file + snapshot", rh.snapshot().workers == 6 and rh.snapshot().concurrency == 3)
rh2 = RuleHolder(rh_path)
check("RuleHolder đọc lại từ file", rh2.snapshot().workers == 6 and rh2.snapshot().concurrency == 3)
check("toggle_provider tắt web", rh2.toggle_provider("leofame") == "tikfollowers,tikfames,tikyfree,mefreesocial,fameviso,naizop,sitefame")
check("toggle_provider bật lại web", rh2.toggle_provider("leofame") == "tikfollowers,tikfames,leofame,tikyfree,mefreesocial,fameviso,naizop,sitefame")
rh2.set("providers", "leofame")
check("toggle_provider: không tắt được web cuối", raises(lambda: rh2.toggle_provider("leofame"), ValueError))

# =====================================================================
section("4. targets — mỗi mục tiêu 1 dòng, không giới hạn số lượng")
valid_entries = [
    "@akarz29",
    "https://www.tiktok.com/@shopvideo83",
    "https://www.tiktok.com/@user/video/7412345678901234567",
    "7412345678901234567",
    "like:7412345678901234567",
    "view:7412345678901234567",
    "both:https://vt.tiktok.com/ZSxxxxxxx/",
    "follow:{0}".format("@someone"),
]
for e in valid_entries:
    ok, err = targets.check_entry(e)
    check(f"check_entry hợp lệ: {e[:42]}", ok, err)

invalid_entries = [
    "",
    "https://example.com/foo",
    "khong phai username!!",
    "https://www.tiktok.com/",
    "follow:",
]
for e in invalid_entries:
    ok, err = targets.check_entry(e)
    check(f"check_entry từ chối: {e!r}", not ok, err)

auto = Rules()
vm_view = Rules(video_mode="view")
m_follow = Rules(mode="follow")
check("kinds: @user -> follow", targets.kinds_for("@akarz29", auto) == ["follow"])
check("kinds: link video -> like", targets.kinds_for(valid_entries[2], auto) == ["like"])
check("kinds: video_mode=view -> view", targets.kinds_for(valid_entries[2], vm_view) == ["view"])
check("kinds: both:video -> like+view", targets.kinds_for(valid_entries[6], auto) == ["like", "view"])
check("kinds: mode=follow ép follow", targets.kinds_for(valid_entries[2], m_follow) == ["follow"])
check("providers_for_kind follow = cả 8", targets.providers_for_kind("follow", auto) == ["tikfollowers", "tikfames", "leofame", "tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame"])
check("providers_for_kind like = 7 web", targets.providers_for_kind("like", auto) == ["tikfollowers", "tikfames", "tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame"])
check("providers_for_kind view = 6 web", targets.providers_for_kind("view", auto) == ["leofame", "tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame"])

tb = targets.TargetBook(TMP / "targets_unit.txt")
added, skipped, errors = tb.add_many(
    "# note\n@user1\n@user2\n@user1\nkhong phai username!!\nlike:7412345678901234567\n"
)
check("TargetBook add_many: thêm 3", len(added) == 3, str(added))
check("TargetBook add_many: bỏ trùng 1", len(skipped) == 1, str(skipped))
check("TargetBook add_many: lỗi 1", len(errors) == 1, str(errors))
check("TargetBook lưu file", (TMP / "targets_unit.txt").exists())
n_removed, msg = tb.remove("#2")
check("remove #2", n_removed == 1 and tb.list() == ["@user1", "like:7412345678901234567"], str(tb.list()))
tb2 = targets.TargetBook(TMP / "targets_unit.txt")
check("TargetBook reload", tb2.list() == ["@user1", "like:7412345678901234567"])
many = "\n".join(f"@user{i}" for i in range(100, 160))
added, skipped, errors = tb.add_many(many)
check("TargetBook không giới hạn: thêm 60 mục cùng lúc", len(tb.list()) == 62 and len(added) == 60 and not errors,
      f"{len(tb.list())} {len(added)} {errors[:2]}")
check("clear() trả số đã xoá", tb.clear() == 62 and tb.list() == [])

# =====================================================================
section("5. store — users duyệt, state dùng chung")
st_path = TMP / "store_unit"
st = Store(st_path)
st.rules.set("workers", "7")
st.accounts.add_many("tikfollowers|st1|||1.2.3.4:8000\ntikfames|st2")
st.targets.add_many("@stuser\nlike:7412345678901234567")
st.write_state({
    "follow:stuser|tikfollowers": {
        "kind": "follow", "provider": "tikfollowers", "username": "stuser", "aweme_id": "",
        "raw": "@stuser", "base_fl": 100, "cur_fl": 125, "real_total": 25, "api_total": 30,
        "ok": 2, "note": "ok",
    }
})
check("Store đọc lại rules", st.rules.snapshot().workers == 7)
check("Store state load/write", len(st.load_state()) == 1)
check("Store không còn export/import backup", not hasattr(st, "export_bundle") and not hasattr(st, "import_bundle") and not hasattr(st, "export_csv"))

ub_path = st_path / "users_unit.json"
ub = users.UserBook(ub_path)
check("UserBook: ban đầu chưa duyệt", not ub.is_approved(42) and ub.status(42) == "none")
check("UserBook.request lần đầu -> new", ub.request(42, "Lan", "lanx", 4200) == "new" and ub.status(42) == "pending")
check("UserBook.request lần 2 -> pending", ub.request(42, "Lan", "lanx", 4200) == "pending")
rec = ub.approve(42)
check("UserBook.approve -> approved", rec is not None and ub.is_approved(42) and ub.status(42) == "approved" and rec.get("name") == "Lan")
ub2 = users.UserBook(ub_path)
check("UserBook lưu file, đọc lại", ub2.is_approved(42) and len(ub2.approved_list()) == 1)
check("UserBook.revoke -> hết quyền", ub2.revoke(42) is not None and not ub2.is_approved(42))
check("UserBook.deny ghi rejected", ub2.request(43, "Minh", "", 4300) == "new"
      and ub2.deny(43) is not None and ub2.status(43) == "rejected")

# =====================================================================
section("6. engine — không hạn mức, dựng client, start/stop, báo cáo (run giả lập, không mạng)")
eng_store = Store(TMP / "engine_unit")
eng = BoostEngine(eng_store)
ok, msg = eng.start()
check("start khi chưa có mục tiêu -> từ chối", (not ok) and "mục tiêu" in msg.lower(), msg)

eng_store.accounts.add_line("tikfollowers|tk1|||http://user:pass@1.2.3.4:8000")
eng_store.accounts.add_line("leofame|leo1")
ok_t, skipped_t, errors_t = eng_store.targets.add_many(
    "@akarz29\nlike:https://www.tiktok.com/@user/video/7412345678901234567"
)
check("chuẩn bị 2 mục tiêu", ok_t and not errors_t and not skipped_t, str(errors_t))

snap_rules = eng_store.rules.snapshot()
clients = {}
for prov in ("tikfollowers", "tikfames", "leofame"):
    accs = eng_store.accounts.for_provider(prov) or [Account(provider=prov, name=f"{prov}-anon")]
    cli = engine._build_client(prov, accs, snap_rules)
    clients[prov] = cli
    check(f"client {prov}: số endpoint = số acc", len(cli.endpoints) == len(accs), f"{len(cli.endpoints)} vs {len(accs)}")

cl_tf = clients["tikfollowers"]
check("client tikfollowers dùng acc tk1", len(cl_tf.endpoints) == 1 and cl_tf.endpoints[0].acct_name == "tikfollowers:tk1")
check("acc tk1 không bị đặt cap", getattr(cl_tf.endpoints[0], "acct_cap", 0) == 0)
check("Endpoint mới không còn capped()/has_capacity()", not hasattr(cl_tf.endpoints[0], "capped") and not hasattr(cl_tf, "has_capacity"))
check("acc tk1 giữ proxy", cl_tf.endpoints[0].proxy == "http://user:pass@1.2.3.4:8000")
check("session bỏ proxy env (trust_env=False)",
      tik_core._LC_SESSION.trust_env is False and cl_tf.endpoints[0].s.trust_env is False
      and cl_tf.web.trust_env is False and clients["leofame"].endpoints[0].s.trust_env is False)
sol_off = engine._make_solver()
check("_make_solver đọc TIK_TURNSTILE=off", sol_off.backend == "off" and not sol_off.enabled and "tắt" in sol_off.describe())
sol_off.close()
check("client tikfames fallback ẩn danh", clients["tikfames"].endpoints[0].acct_name == "tikfames:tikfames-anon")
check("client leofame dùng acc leo1", clients["leofame"].endpoints[0].acct_name == "leofame:leo1")
check("leofame endpoint có UA desktop", "Chrome" in clients["leofame"].endpoints[0].s.headers.get("user-agent", ""))

# usage vẫn đếm để báo cáo (không chặn)
tik_core.USAGE_FILE = str(eng_store.usage_path)
tik_core.usage_reset_today("all")
check("usage reset: toàn 0", tik_core.usage_snapshot()["global"] == 0)
tik_core._usage_inc_account("tikfollowers:tk1")
tik_core._usage_inc_provider("tikfollowers")
tik_core._usage_inc_global()
check("usage đếm acc/web/tổng", tik_core.usage_snapshot()["accounts"]["tikfollowers:tk1"] == 1
      and tik_core.usage_snapshot()["providers"]["tikfollowers"] == 1 and tik_core.usage_snapshot()["global"] == 1)
tik_core.usage_save(force=True)
check("usage_save ghi file", eng_store.usage_path.exists())
tik_core.usage_reset_today("all")

# --- start/stop với tik_core.run được giả lập ---
orig_run = tik_core.run
run_calls: dict = {}


def fake_run(cli_map, opts):
    run_calls["clients"] = cli_map
    run_calls["opts"] = opts
    run_calls["thread"] = threading.current_thread().name
    while not tik_core.STOP.is_set():
        time.sleep(0.05)
    return []


tik_core.run = fake_run
try:
    ok, msg = eng.start()
    check("engine.start() thành công với run giả lập", ok and eng.running(), msg)
    check("engine.start() ghi chú Turnstile", "Turnstile" in msg and "tắt" in msg, msg)
    check("engine.start() đặt TOKEN_CACHE_FILE vào data dir",
          tik_core.TOKEN_CACHE_FILE == str(eng_store.dir / "tik_token_cache.json"), tik_core.TOKEN_CACHE_FILE)
    deadline = time.time() + 3
    while "opts" not in run_calls and time.time() < deadline:
        time.sleep(0.02)
    check("run() nhận đủ 8 web", set(run_calls.get("clients", {})) == {"tikfollowers", "tikfames", "leofame", "tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame"})
    opts = run_calls.get("opts")
    check("opts lấy từ rules (workers/pace/cooldown)",
          opts is not None and (opts.workers, opts.pace, opts.cooldown) == (8, 1.5, 900.0))
    check("opts.file trỏ tới targets.txt của Store", opts is not None and opts.file == str(eng_store.targets.path))
    check("opts không còn hạn mức ngày",
          opts is not None and not hasattr(opts, "account_daily_cap") and not hasattr(opts, "global_daily_cap")
          and not hasattr(opts, "provider_daily_cap"))
    check("opts mục tiêu: mode/video_mode/providers",
          opts is not None and opts.mode == "auto" and opts.video_mode == "like"
          and opts.providers == ["tikfollowers", "tikfames", "leofame", "tikyfree", "mefreesocial", "fameviso", "naizop", "sitefame"])
    check("thread engine đặt tên boost-engine", run_calls.get("thread") == "boost-engine")
    ok2, msg2 = eng.start()
    check("start lần 2 khi đang chạy -> từ chối", (not ok2) and "đang chạy" in msg2.lower(), msg2)
    st = eng.status()
    check("status running + targets_count", st["running"] is True and st["targets_count"] == 2)
    check("status rules khớp snapshot", st["rules"]["workers"] == 8 and st["rules"]["mode"] == "auto")
    check("status accounts không còn cap", any(x["name"] == "tk1" and "cap" not in x for x in st["accounts"]))
    check("status providers đủ 9 + 8 bật", len(st["providers"]) == 9 and sum(1 for p in st["providers"] if p["enabled"]) == 8)
    ok3, msg3 = eng.stop()
    check("engine.stop() dừng sạch", ok3 and not eng.running(), msg3)
finally:
    tik_core.run = orig_run
    tik_core.STOP.clear()
ok4, msg4 = eng.stop()
check("stop khi đã dừng -> báo không chạy", (not ok4) and "không chạy" in msg4.lower(), msg4)

# --- báo cáo + tổng hợp từ state đã lưu ---
eng_store.write_state({
    "follow:akarz29|tikfollowers": {
        "kind": "follow", "provider": "tikfollowers", "provider_name": "TikFollowers",
        "target_id": "follow:akarz29", "username": "akarz29", "aweme_id": "", "raw": "@akarz29",
        "base_fl": 100, "cur_fl": 140, "real_total": 40, "api_total": 45, "ok": 3, "note": "ổn",
    },
    "like:7412345678901234567|tikfames": {
        "kind": "like", "provider": "tikfames", "provider_name": "TikFames",
        "target_id": "like:7412345678901234567", "username": "user", "aweme_id": "7412345678901234567",
        "raw": "like:https://www.tiktok.com/@user/video/7412345678901234567",
        "base_fl": None, "cur_fl": None, "real_total": 12, "api_total": 15, "ok": 2, "note": "",
    },
    "view:7412345678901234999|leofame": {
        "kind": "view", "provider": "leofame", "provider_name": "Leofame",
        "target_id": "like:7412345678901234999", "username": "user2", "aweme_id": "7412345678901234999",
        "raw": "view:7412345678901234999", "base_fl": None, "cur_fl": None,
        "real_total": 200, "api_total": 200, "ok": 1, "note": "",
    },
})
rows = state_as_tasks(eng_store)
check("state_as_tasks đọc 3 bản ghi", len(rows) == 3)
tot = totals_from_rows(rows)
check("totals: follow/like/view real",
      (tot["follow_real"], tot["like_real"], tot["view_real"]) == (40, 12, 200), str(tot))
check("totals: api theo loại", (tot["follow_api"], tot["like_api"], tot["view_api"]) == (45, 15, 200), str(tot))
report = format_report(rows, tik_core.usage_snapshot(), False)
check("format_report có tiêu đề + số liệu", "BÁO CÁO TIẾN ĐỘ" in report and "+40" in report and "TikFollowers" in report, report[:200])

# =====================================================================
section("7. HTTP tối giản — chỉ /healthz (bảng web đã bỏ)")
srv = web.start_web(PORT)
base = f"http://127.0.0.1:{PORT}"
import requests  # noqa: E402

r = requests.get(base + "/healthz", timeout=5)
check("GET /healthz = 200 ok", r.status_code == 200 and r.text.strip() == "ok", f"{r.status_code} {r.text[:50]}")
r = requests.get(base + "/", timeout=5)
check("GET / = 200 ok", r.status_code == 200 and r.text.strip() == "ok")
r = requests.get(base + "/api/state", timeout=5)
check("GET /api/state đã bỏ -> 404", r.status_code == 404, str(r.status_code))
r = requests.get(base + "/khong-ton-tai", timeout=5)
check("đường dẫn lạ -> 404", r.status_code == 404, str(r.status_code))
r = requests.head(base + "/healthz", timeout=5)
check("HEAD /healthz -> 200", r.status_code == 200)
srv.shutdown()
srv.server_close()

# =====================================================================
section("8. bot Telegram — duyệt người dùng, nút bấm, lệnh, callback (không gọi mạng)")
bot_store = Store(TMP / "bot_unit")
bot_engine = BoostEngine(bot_store)
bot = TelegramBot("TEST-TOKEN", bot_store, bot_engine)
check("bot session bỏ proxy env", bot._session.trust_env is False)
check("bot redact token khỏi log", bot.token not in bot._redact(f"POST https://api.telegram.org/bot{bot.token}/getUpdates"))
check("bot _tmo đổi float -> (connect, read)", bot._tmo(40) == (8.0, 40.0) and bot._tmo((3, 9)) == (3.0, 9.0))

sent: list[tuple] = []
calls: list[str] = []
edits: list[tuple] = []
answers: list[tuple] = []

bot.send = lambda chat_id, text, reply_markup=None: sent.append((chat_id, text, reply_markup))
bot.call = lambda method, payload=None, timeout=40: (calls.append(method), {"ok": True, "result": []})[1]
bot.edit = lambda chat_id, message_id, text, reply_markup=None: edits.append((chat_id, message_id, text, reply_markup))
bot.answer_cb = lambda cb_id, text="": answers.append((cb_id, text))

check("_chunk chia nhỏ văn bản dài", all(len(c) <= 50 for c in TelegramBot._chunk("dòng\n" * 40, 50)) and len(TelegramBot._chunk("dòng\n" * 40, 50)) > 1)
check("_dur định dạng giờ:phút:giây", telegram_bot._dur(3725) == "01:02:05" and telegram_bot._dur(65) == "01:05")
check("_help_text nói không giới hạn + có /add + Người dùng",
      "không giới hạn" in bot._help_text().lower() and "/add" in bot._help_text()
      and "Người dùng" in bot._help_text() and "provider|tên|token|cookie|proxy" in bot._help_text())
check("_help_text không còn /backup /csv /panel",
      all(x not in bot._help_text() for x in ("/backup", "/csv", "/panel", "/restore", "/logs")))
check("_status_text có trạng thái + web + không giới hạn", "TRẠNG THÁI" in bot._status_text()
      and "Leofame" in bot._status_text() and "không giới hạn" in bot._status_text())
check("_rules_text có khoá workers", "workers" in bot._rules_text())
check("_targets_text hướng dẫn /add", "/add @username" in bot._targets_text() and "không giới hạn" in bot._targets_text().lower())
check("_accounts_text ví dụ không còn cột hạn mức", "provider|tên|token|cookie|proxy" in bot._accounts_text()
      and "hạn_mức" not in bot._accounts_text())
check("_providers_text liệt kê 3 web", all(n in bot._providers_text() for n in ("TikFollowers", "TikFames", "Leofame")))

# --- ReplyKeyboard ---
rk_admin = bot._reply_kb(8249205817)
rk_user = bot._reply_kb(555001)
check("_reply_kb admin: 6 hàng x 2 cột, cố định", len(rk_admin.get("keyboard") or []) == 6
      and all(len(row) == 2 for row in rk_admin["keyboard"]) and rk_admin.get("is_persistent") is True
      and rk_admin.get("resize_keyboard") is True)
admin_labels = [cell for row in rk_admin["keyboard"] for cell in row]
check("_reply_kb admin có đủ nút", all(lbl in admin_labels for lbl in (
    "▶️ Chạy", "⏹ Dừng", "📊 Trạng thái", "📈 Báo cáo", "🎯 Mục tiêu", "👤 Tài khoản",
    "➕ Thêm mục tiêu", "➕ Thêm tài khoản", "⚙️ Quy tắc", "🧩 Web", "👥 Người dùng", "❓ Hướng dẫn")))
check("_reply_kb user thường không có nút Người dùng", len(rk_user["keyboard"]) == 6
      and len(rk_user["keyboard"][-1]) == 1 and "👥 Người dùng" not in json.dumps(rk_user, ensure_ascii=False))
check("_button_key nhận nhãn có emoji", bot._button_key("📊 Trạng thái") == "status" and bot._button_key("▶️ Chạy") == "run")
check("_button_key nhận nhãn không dấu", bot._button_key("them muc tieu") == "add_targets"
      and bot._button_key("QUY TAC") == "rules" and bot._button_key("nguoi dung") == "users")
check("_button_key trả rỗng với chữ lạ", bot._button_key("hello world") == "")

admin = {"id": 8898990568, "first_name": "Admin"}
msg = lambda uid, text, extra=None: {"chat": {"id": uid}, "from": {"id": uid}, "text": text, **(extra or {})}

# --- người lạ xin truy cập -> admin duyệt/từ chối/thu hồi ---
STRANGER = 555001
sent.clear()
bot._on_message({"chat": {"id": STRANGER}, "from": {"id": STRANGER, "first_name": "Lan", "username": "lanx"}, "text": "hi"})
check("người lạ nhắn -> tạo yêu cầu chờ duyệt", bot_store.users.status(STRANGER) == "pending")
check("người lạ nhận thông báo đã gửi yêu cầu", sent and sent[0][0] == STRANGER and "yêu cầu" in sent[0][1].lower(), str(sent[:1]))
admin_notices = [x for x in sent if x[0] == 8249205817 and x[2] is not None]
check("admin nhận thông báo kèm nút Duyệt/Từ chối", bool(admin_notices)
      and f"usr:ok:{STRANGER}" in json.dumps(admin_notices[-1][2]) and f"usr:no:{STRANGER}" in json.dumps(admin_notices[-1][2]))

sent.clear()
bot._on_message({"chat": {"id": STRANGER}, "from": {"id": STRANGER, "first_name": "Lan"}, "text": "hi"})
check("người lạ nhắn lại -> báo đang chờ duyệt", sent and "đang chờ admin duyệt" in sent[-1][1].lower(), str(sent[-1:]))

# chưa duyệt thì callback bị chặn
edits.clear(); answers.clear()
bot._on_callback({"id": "cbx", "from": {"id": STRANGER}, "message": {"chat": {"id": STRANGER}, "message_id": 5}, "data": "act:status"})
check("callback người chưa duyệt bị chặn", answers and "Chưa được duyệt" in answers[-1][1], str(answers))

# admin duyệt qua nút
edits.clear(); answers.clear(); sent.clear()
bot._on_callback({"id": "cbu1", "from": {"id": 8249205817}, "message": {"chat": {"id": 8249205817}, "message_id": 30}, "data": f"usr:ok:{STRANGER}"})
check("callback usr:ok duyệt người dùng", bot_store.users.is_approved(STRANGER) and answers and f"Đã duyệt {STRANGER}" in answers[-1][1], str(answers))
check("người được duyệt nhận thông báo kèm bàn phím nút", any(x[0] == STRANGER and x[2] and "keyboard" in x[2] for x in sent), str(sent[:2]))
check("màn Người dùng cập nhật sau duyệt", edits and "NGƯỜI DÙNG BOT" in edits[-1][2] and "Lan" in edits[-1][2])

sent.clear()
bot._on_message(msg(STRANGER, "/status"))
check("người được duyệt dùng /status được", sent and "TRẠNG THÁI" in sent[-1][1])

# người thường không được quản lý users
edits.clear(); answers.clear()
bot._on_callback({"id": "cbx2", "from": {"id": STRANGER}, "message": {"chat": {"id": STRANGER}, "message_id": 6}, "data": "m:users"})
check("người thường không mở được m:users", answers and "Chỉ admin" in answers[-1][1], str(answers))
sent.clear()
bot._on_message(msg(STRANGER, "/users"))
check("người thường /users bị từ chối", sent and "Chỉ admin" in sent[-1][1], str(sent[-1:]))

# admin thu hồi quyền
edits.clear(); answers.clear()
bot._on_callback({"id": "cbu2", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 31}, "data": f"usr:rv:{STRANGER}"})
check("callback usr:rv hỏi xác nhận thu hồi", edits and f"usr:rvyes:{STRANGER}" in json.dumps(edits[-1][3]))
edits.clear(); answers.clear(); sent.clear()
bot._on_callback({"id": "cbu3", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 31}, "data": f"usr:rvyes:{STRANGER}"})
check("callback usr:rvyes thu hồi quyền", not bot_store.users.is_approved(STRANGER) and answers and f"thu hồi quyền của {STRANGER}" in answers[-1][1])
check("người bị thu hồi nhận thông báo", any(x[0] == STRANGER and "thu hồi" in x[1].lower() for x in sent))

# từ chối người khác
STRANGER2 = 555002
bot_store.users.request(STRANGER2, "Minh", "minhz", STRANGER2)
edits.clear(); answers.clear(); sent.clear()
bot._on_callback({"id": "cbu4", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 31}, "data": f"usr:no:{STRANGER2}"})
check("callback usr:no từ chối", bot_store.users.status(STRANGER2) == "rejected" and answers and f"Đã từ chối {STRANGER2}" in answers[-1][1])
check("người bị từ chối nhận thông báo", any(x[0] == STRANGER2 and "từ chối" in x[1].lower() for x in sent))

# --- lệnh admin ---
sent.clear()
bot._on_message(msg(8898990568, "/start"))
check("/start trả menu chính + bàn phím", sent and "TIKTOK BOOST BOT" in sent[-1][1]
      and sent[-1][2] and "keyboard" in sent[-1][2])

sent.clear()
bot._on_message(msg(8898990568, "/add @botuser\nlike:7412345678901234567"))
check("/add thêm 2 mục tiêu", len(bot_store.targets.list()) == 2 and "Đã thêm 2" in sent[-1][1], sent[-1][1][:120])

sent.clear()
bot._on_message(msg(8898990568, "/add @botuser"))
check("/add trùng bị bỏ qua", "bỏ qua trùng 1" in sent[-1][1].lower(), sent[-1][1][:120])

sent.clear()
bot._on_message(msg(8898990568, "/list"))
check("/list hiện mục tiêu", "MỤC TIÊU" in sent[-1][1] and "@botuser" in sent[-1][1])

sent.clear()
bot._on_message(msg(8898990568, "/del #1"))
check("/del #1 xoá mục tiêu đầu", len(bot_store.targets.list()) == 1 and "xoá" in sent[-1][1].lower(), sent[-1][1])

sent.clear()
bot._on_message(msg(8898990568, "/acc add tikfollowers|b1|||1.2.3.4:8000\ntikfames|b2"))
check("/acc add thêm 2 tài khoản", len(bot_store.accounts.list()) == 2 and "Đã thêm 2 tài khoản" in sent[-1][1], sent[-1][1][:150])

sent.clear()
bot._on_message(msg(8898990568, "/acc add leofame|b1"))
check("/acc add tên trùng báo lỗi", "Lỗi" in sent[-1][1] and len(bot_store.accounts.list()) == 2, sent[-1][1][:150])

sent.clear()
bot._on_message(msg(8898990568, "/acc list"))
check("/acc list hiện tài khoản", "TÀI KHOẢN (2)" in sent[-1][1] and "b1" in sent[-1][1], sent[-1][1][:200])

sent.clear()
bot._on_message(msg(8898990568, "/acc del b2"))
check("/acc del xoá đúng", bot_store.accounts.get("b2") is None and "b2" in sent[-1][1])

sent.clear()
bot._on_message(msg(8898990568, "/set workers 6"))
check("/set workers 6", bot_store.rules.snapshot().workers == 6 and "workers = 6" in sent[-1][1], sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/set workers 0"))
check("/set giá trị sai bị chặn", bot_store.rules.snapshot().workers == 6 and "⚠" in sent[-1][1], sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/set account_daily_cap 100"))
check("/set khoá hạn mức cũ bị từ chối", "không tồn tại" in sent[-1][1].lower(), sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/rules"))
check("/rules hiện bảng quy tắc", "QUY TẮC" in sent[-1][1] and "workers" in sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/providers"))
check("/providers có nút bật/tắt", sent and sent[-1][2] is not None and "prov:toggle:" in json.dumps(sent[-1][2]))
sent.clear()
bot._on_message(msg(8898990568, "/status"))
check("/status trả trạng thái", "TRẠNG THÁI" in sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/report"))
check("/report trả báo cáo", "BÁO CÁO TIẾN ĐỘ" in sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/users"))
check("/users (admin) mở màn người dùng", "NGƯỜI DÙNG BOT" in sent[-1][1] and sent[-1][2] is not None)
sent.clear()
bot._on_message(msg(8898990568, "/backup"))
check("lệnh /backup đã bỏ -> báo không hiểu", "Không hiểu lệnh" in sent[-1][1])

# --- nút bấm ReplyKeyboard ---
sent.clear()
bot._on_message(msg(8249205817, "📊 Trạng thái"))
check("admin 8249205817 bấm nút được nhận", sent and "TRẠNG THÁI" in sent[-1][1]
      and sent[-1][2] and "keyboard" in sent[-1][2], str(sent[-1:])[:200])

sent.clear()
n_before = len(bot_store.targets.list())
bot._on_message(msg(8249205817, "➕ Thêm mục tiêu"))
check("nút ➕ Thêm mục tiêu mở phiên nhập", "THÊM MỤC TIÊU" in sent[-1][1] and 8249205817 in bot._pending)
bot._on_message(msg(8249205817, "@btn_target\nview:7412345678901234567"))
check("gửi danh sách sau nút tự thêm mục tiêu", len(bot_store.targets.list()) == n_before + 2
      and "Đã thêm 2 mục tiêu" in sent[-1][1] and 8249205817 not in bot._pending, sent[-1][1][:160])

sent.clear()
n_acc = len(bot_store.accounts.list())
bot._on_message(msg(8249205817, "➕ Thêm tài khoản"))
check("nút ➕ Thêm tài khoản mở phiên nhập", "THÊM TÀI KHOẢN" in sent[-1][1] and 8249205817 in bot._pending)
bot._on_message(msg(8249205817, "leofame|btnacc1|||1.2.3.4:9000"))
check("gửi danh sách sau nút tự thêm tài khoản", len(bot_store.accounts.list()) == n_acc + 1
      and bot_store.accounts.get("btnacc1") is not None and 8249205817 not in bot._pending)

bot._on_message(msg(8249205817, "➕ Thêm mục tiêu"))
bot._on_message(msg(8249205817, "❓ Hướng dẫn"))
check("bấm nút khác huỷ phiên nhập", 8249205817 not in bot._pending and "HƯỚNG DẪN" in sent[-1][1])

sent.clear()
bot._on_message(msg(8249205817, "xin chao bot"))
check("văn bản lạ nhắc bấm bảng nút", "Bấm nút" in sent[-1][1] and sent[-1][2] and "keyboard" in sent[-1][2])

# --- callback quy tắc / xoá hash ---
kb_rules_json = json.dumps(bot._kb_rules())
check("_kb_rules có nút xoay vòng + sửa số (không khoá cap)", "cyc:mode" in kb_rules_json
      and "rule:edit:workers" in kb_rules_json and "daily_cap" not in kb_rules_json)
edits.clear(); answers.clear()
mode_before = bot_store.rules.snapshot().mode
bot._on_callback({"id": "cbc", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 12}, "data": "cyc:mode"})
mode_after = bot_store.rules.snapshot().mode
check("callback cyc:mode xoay vòng mode", mode_after != mode_before and edits and "QUY TẮC" in edits[-1][2],
      f"{mode_before} -> {mode_after}")

edits.clear(); answers.clear(); sent.clear()
bot._on_callback({"id": "cbe", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 12}, "data": "rule:edit:workers"})
check("callback rule:edit:workers mở phiên nhập số", 8898990568 in bot._pending
      and bot._pending[8898990568].get("key") == "workers" and sent and "workers" in sent[-1][1])
bot._on_message(msg(8898990568, "abc"))
check("nhập số sai giữ phiên và báo lỗi", 8898990568 in bot._pending and "⚠" in sent[-1][1])
bot._on_message(msg(8898990568, "5"))
check("nhập số sau nút sửa quy tắc cập nhật workers",
      bot_store.rules.snapshot().workers == 5 and 8898990568 not in bot._pending)

targets_now = bot_store.targets.list()
check("_kb_targets có nút xoá theo hash", bool(targets_now)
      and f"tgt:del:{telegram_bot._h(targets_now[0])}" in json.dumps(bot._kb_targets()))
hit = targets_now[0]
edits.clear(); answers.clear()
bot._on_callback({"id": "cbd", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 13},
                  "data": f"tgt:del:{telegram_bot._h(hit)}"})
check("callback tgt:del hash xoá đúng mục tiêu", hit not in bot_store.targets.list()
      and len(bot_store.targets.list()) == len(targets_now) - 1 and edits and "tgt:del:" in json.dumps(edits[-1][3]))

accs_now = bot_store.accounts.list()
check("_kb_accounts có nút xoá theo hash", bool(accs_now)
      and f"acc:del:{telegram_bot._h(accs_now[0].name)}" in json.dumps(bot._kb_accounts()))
ahit = accs_now[0].name
edits.clear(); answers.clear()
bot._on_callback({"id": "cba", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 14},
                  "data": f"acc:del:{telegram_bot._h(ahit)}"})
check("callback acc:del hash xoá đúng tài khoản", bot_store.accounts.get(ahit) is None
      and len(bot_store.accounts.list()) == len(accs_now) - 1)

_orig_run_bot = tik_core.run


def _forbid_run_bot(clients, opts):
    raise RuntimeError("run() bị gọi trong test bot — cấm gọi mạng")


tik_core.run = _forbid_run_bot   # lưới an toàn: mọi lần engine chạy thật trong phần bot đều bị chặn
sent.clear()
bot_store.targets.clear()
bot._on_message(msg(8898990568, "/run"))
check("/run khi chưa có target -> từ chối an toàn", "Chưa có mục tiêu" in sent[-1][1] and not bot_engine.running(), sent[-1][1][:120])
sent.clear()
bot._on_message(msg(8898990568, "/khonghieu"))
check("lệnh lạ trả gợi ý", "Không hiểu lệnh" in sent[-1][1])

# callback khác
edits.clear(); answers.clear()
bot._on_callback({"id": "cb1", "from": {"id": STRANGER2}, "message": {"chat": {"id": STRANGER2}, "message_id": 9}, "data": "act:run"})
check("callback người bị từ chối vẫn bị chặn", answers and "Chưa được duyệt" in answers[-1][1] and not bot_engine.running(), str(answers))
edits.clear(); answers.clear()
bot._on_callback({"id": "cb2", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 9}, "data": "act:status"})
check("callback act:status sửa tin nhắn thành trạng thái", edits and "TRẠNG THÁI" in edits[-1][2])
edits.clear(); answers.clear()
bot._on_callback({"id": "cb3", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 9}, "data": "prov:toggle:tikfames"})
check("callback prov:toggle:tikfames tắt web", "tikfames" not in bot_store.rules.snapshot().providers, str(bot_store.rules.snapshot().providers))
bot._on_callback({"id": "cb4", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 9}, "data": "prov:toggle:tikfames"})
check("callback prov:toggle bật lại web", "tikfames" in bot_store.rules.snapshot().providers)
edits.clear(); answers.clear()
bot._on_callback({"id": "cb5", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 9}, "data": "m:main"})
check("callback m:main về menu", edits and "TIKTOK BOOST BOT" in edits[-1][2])
edits.clear(); answers.clear()
bot._on_callback({"id": "cb6", "from": admin, "message": {"chat": {"id": 8898990568}, "message_id": 9}, "data": "usage:reset_yes"})
check("callback cũ usage:reset_yes không còn hiệu lực", answers and "không còn hiệu lực" in answers[-1][1].lower(), str(answers))

# --- vòng polling: xoá gợi ý lệnh, không đăng ký setMyCommands ---
calls.clear()
bot._stop = True
bot.run_forever()
bot._stop = False
check("run_forever xoá gợi ý lệnh / (deleteMyCommands), không setMyCommands",
      "deleteMyCommands" in calls and "setMyCommands" not in calls and "getMe" in calls, str(calls))
tik_core.run = _orig_run_bot   # trả lại run() gốc sau khi xong phần bot
tik_core.STOP.clear()

# =====================================================================
section("9. file deploy + tài liệu + scripts 24/7")
for rel in ("render.yaml", "Dockerfile", "requirements.txt", ".gitignore", ".gitattributes", "README.md",
            "accounts.example.txt", "targets.example.txt", "scripts/start_local.ps1",
            "scripts/watchdog.ps1", "scripts/install_autostart.ps1",
            "scripts/vps_setup.sh", "scripts/vps_probe.py"):
    check(f"tồn tại {rel}", (ROOT / rel).exists(), "thiếu file")

ry = (ROOT / "render.yaml").read_text(encoding="utf-8")
for needle in ("runtime: python", "plan: free", "region: singapore", "buildCommand: pip install -r requirements.txt",
               "startCommand: python -m app.main", "healthCheckPath: /healthz", "key: BOT_TOKEN", "sync: false",
               "key: ADMIN_IDS", "value: \"8249205817,8898990568\"", "key: DATA_DIR"):
    check(f"render.yaml có: {needle}", needle in ry, "không thấy")
check("render.yaml đã bỏ PANEL_TOKEN", "PANEL_TOKEN" not in ry)

gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
check(".gitignore bỏ qua data/", "data/" in gi)
check(".gitignore bỏ qua .env", ".env" in gi)

readme = (ROOT / "README.md").read_text(encoding="utf-8")
for needle in ("render.com/deploy", "BOT_TOKEN", "ADMIN_IDS", "/healthz", "/acc add", "/add", "/set",
               "/users", "8249205817", "8898990568", "ReplyKeyboard", "không giới hạn",
               "Người dùng", "watchdog", "24/7", "bot_token.txt"):
    check(f"README có: {needle}", needle in readme, "không thấy")
check("README không còn hướng dẫn bảng web/backup cũ",
      all(x not in readme for x in ("PANEL_TOKEN", "/backup", "/restore", "/panel", "account_daily_cap")))
check("README có mục VPS Ubuntu (vps_setup.sh + vps_probe.py + 600010 + TIK_SWARM_URL)",
      all(x in readme for x in ("## 17. VPS Ubuntu", "vps_setup.sh", "vps_probe.py", "600010", "TIK_SWARM_URL")))

_vps_sh = (ROOT / "scripts" / "vps_setup.sh").read_text(encoding="utf-8")
check("vps_setup.sh: cài Chrome .deb + xvfb-run + swarm_gateway + cloudflared + --serve",
      "google-chrome-stable_current_amd64.deb" in _vps_sh and "xvfb-run" in _vps_sh
      and "swarm_gateway.py" in _vps_sh and "cloudflared" in _vps_sh and "--serve" in _vps_sh)
check("vps_setup.sh: shebang bash + LF (không CRLF) + gateway chạy --show, LOWMEM=0",
      _vps_sh.startswith("#!/usr/bin/env bash") and "\r" not in _vps_sh
      and "--show" in _vps_sh and "TIK_TURNSTILE_LOWMEM=0" in _vps_sh)
_vps_py = (ROOT / "scripts" / "vps_probe.py").read_text(encoding="utf-8")
try:
    compile(_vps_py, "vps_probe.py", "exec")
    _vps_py_ok = True
except SyntaxError:
    _vps_py_ok = False
check("vps_probe.py: syntax OK + probe thật (/api/token, Turnstile, /api/search), ez-local, không WARP",
      _vps_py_ok and "/api/token" in _vps_py and "/api/search" in _vps_py
      and 'mode="ez"' in _vps_py and "use_warp=False" in _vps_py and "171.225.203.250" not in _vps_py)
_gattr = (ROOT / ".gitattributes").read_text(encoding="utf-8")
check(".gitattributes ép *.sh dùng LF", "*.sh text eol=lf" in _gattr)

req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
check("requirements có requests + rich + nodriver", "requests" in req and "rich" in req and "nodriver" in req)
check("requirements bỏ curl_cffi/websocket-client cũ", "curl_cffi" not in req and "websocket" not in req)
check("đã xoá app/cf_proxy.py + cf_turnstile.py cũ", not (ROOT / "app" / "cf_proxy.py").exists() and not (ROOT / "app" / "cf_turnstile.py").exists())

wd = (ROOT / "scripts" / "watchdog.ps1").read_text(encoding="utf-8")
check("watchdog đọc bot_token.txt + tự khởi động lại", "bot_token.txt" in wd and "WaitForExit" in wd and "Start-Process" in wd)
check("watchdog không chứa token thật", not __import__("re").search(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b", wd))
for pname in ("watchdog.ps1", "start_local.ps1"):
    txt = (ROOT / "scripts" / pname).read_text(encoding="utf-8")
    check(f"{pname} xoá proxy env trước khi chạy bot", "HTTP_PROXY" in txt and "HTTPS_PROXY" in txt and "Remove-Item" in txt)

# không được có secret thật (bot token dạng <số>:<chuỗi>) trong bất kỳ file repo nào
import re as _re
token_re = _re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b")
leaks = []
for p in ROOT.rglob("*"):
    if not p.is_file():
        continue
    parts = set(p.relative_to(ROOT).parts)
    if parts & {".git", "__pycache__", "data"} or p.suffix in {".pyc", ".png", ".jpg", ".zip"}:
        continue
    try:
        text = p.read_text(encoding="utf-8")
    except Exception:
        continue
    if token_re.search(text):
        leaks.append(str(p.relative_to(ROOT)))
check("không nhúng BOT_TOKEN thật vào file repo", not leaks, f"lộ ở: {leaks}")

# =====================================================================
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n==== KẾT QUẢ: {len(PASS)} pass, {len(FAIL)} fail ====", flush=True)
for f in FAIL:
    print("  FAIL:", f)
sys.exit(1 if FAIL else 0)
