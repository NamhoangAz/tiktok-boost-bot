"""Smoke test OFFLINE cho tiktok-boost (không gọi mạng ra web TikTok / Telegram).

Chạy từ thư mục gốc dự án:
    python tests/smoke_test.py

Kiểm tra: import + cấu hình, sổ tài khoản (mỗi acc 1 dòng), danh sách mục tiêu,
quy tắc + hạn mức, Store (export/import/CSV), BoostEngine (dựng endpoint + start/stop
với run() được giả lập), web panel (healthz, auth, api state/action/backup),
bot Telegram (gating admin, lệnh, callback, backup/csv không cần mạng),
và sự hiện diện của file deploy (render.yaml, Dockerfile, README…).
"""
from __future__ import annotations

import csv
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
os.environ.pop("RENDER_EXTERNAL_URL", None)
os.environ["DATA_DIR"] = str(TMP)
os.environ["PANEL_TOKEN"] = "test-panel-token-123"
os.environ["BOT_TOKEN"] = ""
os.environ["ADMIN_IDS"] = "8249205817,8898990568"
os.environ["PUBLIC_URL"] = "https://example.onrender.com"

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
from app import accounts, config, engine, rules, store, targets, telegram_bot, tik_core, web  # noqa: E402
from app.accounts import Account  # noqa: E402
from app.engine import BoostEngine, format_report, state_as_tasks, totals_from_rows  # noqa: E402
from app.rules import RuleHolder, Rules  # noqa: E402
from app.store import Store  # noqa: E402
from app.telegram_bot import TelegramBot  # noqa: E402

check("config.DATA_DIR theo env", Path(config.DATA_DIR) == TMP, f"{config.DATA_DIR} != {TMP}")
check("config.ADMIN_IDS có 8249205817 + 8898990568", config.ADMIN_IDS == [8249205817, 8898990568], str(config.ADMIN_IDS))
check("config.DEFAULT_ADMINS có chủ bot thật 8249205817", "8249205817" in config.DEFAULT_ADMINS and "8898990568" in config.DEFAULT_ADMINS)
check("config.PANEL_TOKEN theo env", config.PANEL_TOKEN == "test-panel-token-123")
check("config.PORT theo env", config.PORT == PORT, f"{config.PORT} != {PORT}")
check("config.PUBLIC_URL theo env", config.PUBLIC_URL == "https://example.onrender.com")
check("tik_core.PROVIDERS đủ 3 web", set(tik_core.PROVIDERS) == {"tikfollowers", "tikfames", "leofame"})

# =====================================================================
section("2. accounts — mỗi tài khoản 1 dòng")
a = accounts.parse_account_line("tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100")
check("parse full: provider/name", a.provider == "tikfollowers" and a.name == "tk1")
check("parse full: proxy/cap", a.proxy == "http://user:pass@1.2.3.4:8000" and a.daily_cap == 100)
check("usage_key", a.usage_key == "tikfollowers:tk1")
check("to_line roundtrip", a.to_line() == "tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100", a.to_line())

a2 = accounts.parse_account_line("tikfames|tk2")
check("parse ngắn: provider|ten", a2.provider == "tikfames" and a2.name == "tk2" and a2.daily_cap is None)
check("to_line ngắn gọn", a2.to_line() == "tikfames|tk2", a2.to_line())

a3 = accounts.parse_account_line("leofame|leo1||cookie=abc|1.2.3.4:8000|0")
check("proxy host:port -> http://", a3.proxy == "http://1.2.3.4:8000", a3.proxy)
check("cap 0 nghĩa là không giới hạn", a3.daily_cap == 0)

a4 = accounts.parse_account_line("leofame|leo2|||user:pass@1.2.3.4:8000")
check("proxy user:pass@host:port -> http://", a4.proxy == "http://user:pass@1.2.3.4:8000", a4.proxy)
a5 = accounts.parse_account_line("leofame|leo3|||1.2.3.4:8000:user:pass")
check("proxy host:port:user:pass -> http://user:pass@host:port", a5.proxy == "http://user:pass@1.2.3.4:8000", a5.proxy)
a6 = accounts.parse_account_line("leofame|leo4|||socks5://1.2.3.4:1080")
check("proxy có scheme giữ nguyên", a6.proxy == "socks5://1.2.3.4:1080", a6.proxy)

check("provider lạ bị từ chối", raises(lambda: accounts.parse_account_line("bogus|acc1"), ValueError))
check("tên có khoảng trắng bị từ chối", raises(lambda: accounts.parse_account_line("tikfames|bad name"), ValueError))
check("hạn mức không phải số bị từ chối", raises(lambda: accounts.parse_account_line("tikfames|okname|||1.2.3.4:80|abc"), ValueError))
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
check("add_many: báo 2 lỗi", len(errors) == 2, str(errors))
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
section("3. rules — quy tắc & hạn mức")
r = Rules()
check("mặc định workers/concurrency/pace", (r.workers, r.concurrency, r.pace) == (8, 2, 1.5), str((r.workers, r.concurrency, r.pace)))
check("mặc định providers bật cả 3", r.providers == ["tikfollowers", "tikfames", "leofame"])
check("mặc định hạn mức", (r.account_daily_cap, r.provider_daily_cap, r.global_daily_cap) == (150, 300, 600))
check("mặc định cooldown/sync/amount", (r.cooldown_sec, r.sync, r.amount) == (900, True, 0))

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
check("toggle_provider tắt web", rh2.toggle_provider("leofame") == "tikfollowers,tikfames")
check("toggle_provider bật lại web", rh2.toggle_provider("leofame") == "tikfollowers,tikfames,leofame")
rh2.set("providers", "leofame")
check("toggle_provider: không tắt được web cuối", raises(lambda: rh2.toggle_provider("leofame"), ValueError))

# =====================================================================
section("4. targets — mỗi mục tiêu 1 dòng")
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
check("providers_for_kind follow = cả 3", targets.providers_for_kind("follow", auto) == ["tikfollowers", "tikfames", "leofame"])
check("providers_for_kind like = tikfollowers,tikfames", targets.providers_for_kind("like", auto) == ["tikfollowers", "tikfames"])
check("providers_for_kind view = leofame", targets.providers_for_kind("view", auto) == ["leofame"])

tb = targets.TargetBook(TMP / "targets_unit.txt")
added, skipped, errors = tb.add_many(
    "# note\n@user1\n@user2\n@user1\nkhong phai username!!\nlike:7412345678901234567\n", auto
)
check("TargetBook add_many: thêm 3", len(added) == 3, str(added))
check("TargetBook add_many: bỏ trùng 1", len(skipped) == 1, str(skipped))
check("TargetBook add_many: lỗi 1", len(errors) == 1, str(errors))
check("TargetBook lưu file", (TMP / "targets_unit.txt").exists())
n_removed, msg = tb.remove("#2")
check("remove #2", n_removed == 1 and tb.list() == ["@user1", "like:7412345678901234567"], str(tb.list()))
tb2 = targets.TargetBook(TMP / "targets_unit.txt")
check("TargetBook reload", tb2.list() == ["@user1", "like:7412345678901234567"])

lim = Rules(max_targets=2)
tbl = targets.TargetBook(TMP / "targets_limit.txt")
added, skipped, errors = tbl.add_many("@a1\n@a2\n@a3", lim)
check("max_targets chặn dòng vượt", len(added) == 2 and len(errors) == 1, f"{added} {errors}")
check("clear() trả số đã xoá", tbl.clear() == 2 and tbl.list() == [])

# =====================================================================
section("5. store — export/import/CSV dùng chung")
st_path = TMP / "store_unit"
st = Store(st_path)
st.rules.set("workers", "7")
st.accounts.add_many("tikfollowers|st1|||1.2.3.4:8000|80\ntikfames|st2")
st.targets.add_many("@stuser\nlike:7412345678901234567", st.rules.snapshot())
st.write_state({
    "follow:stuser|tikfollowers": {
        "kind": "follow", "provider": "tikfollowers", "username": "stuser", "aweme_id": "",
        "raw": "@stuser", "base_fl": 100, "cur_fl": 125, "real_total": 25, "api_total": 30,
        "ok": 2, "note": "ok",
    }
})
bundle = st.export_bundle()
check("bundle có app/version", bundle.get("app") == "tiktok-boost-bot" and bundle.get("version") == 1)
check("bundle gồm rules/accounts/targets/state",
      bundle["rules"]["workers"] == 7 and len(bundle["accounts"]) == 2 and len(bundle["targets"]) == 2 and len(bundle["tik_state"]) == 1)

st_restore = Store(TMP / "store_restore")
msg = st_restore.import_bundle(bundle)
check("import_bundle khôi phục rules", st_restore.rules.snapshot().workers == 7)
check("import_bundle khôi phục accounts", [x.name for x in st_restore.accounts.list()] == ["st1", "st2"])
check("import_bundle khôi phục targets", st_restore.targets.list() == ["@stuser", "like:7412345678901234567"])
check("import_bundle khôi phục state", len(st_restore.load_state()) == 1)
check("import_bundle báo cáo", "tài khoản" in msg and "mục tiêu" in msg, msg)
check("import_bundle từ chối file lạ", raises(lambda: st_restore.import_bundle({"app": "khac"}), ValueError))

csv_path = st.export_csv()
with open(csv_path, encoding="utf-8-sig", newline="") as f:
    rows = list(csv.reader(f))
check("export_csv header", rows[0][:4] == ["kind", "provider", "username", "aweme_id"], str(rows[0]))
check("export_csv dữ liệu", len(rows) == 2 and rows[1][2] == "stuser" and rows[1][6] == "25", str(rows[1]))

# =====================================================================
section("6. engine — dựng client, start/stop, báo cáo (run giả lập, không mạng)")
eng_store = Store(TMP / "engine_unit")
eng = BoostEngine(eng_store)
ok, msg = eng.start()
check("start khi chưa có mục tiêu -> từ chối", (not ok) and "mục tiêu" in msg.lower(), msg)

eng_store.accounts.add_line("tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100")
eng_store.accounts.add_line("leofame|leo1")
ok_t, skipped_t, errors_t = eng_store.targets.add_many(
    "@akarz29\nlike:https://www.tiktok.com/@user/video/7412345678901234567", eng_store.rules.snapshot()
)
check("chuẩn bị 2 mục tiêu", ok_t and not errors_t, str(errors_t))

snap_rules = eng_store.rules.snapshot()
clients = {}
for prov in ("tikfollowers", "tikfames", "leofame"):
    accs = eng_store.accounts.for_provider(prov) or [Account(provider=prov, name=f"{prov}-anon")]
    cli = engine._build_client(prov, accs, snap_rules)
    clients[prov] = cli
    check(f"client {prov}: số endpoint = số acc", len(cli.endpoints) == len(accs), f"{len(cli.endpoints)} vs {len(accs)}")

cl_tf = clients["tikfollowers"]
check("client tikfollowers dùng acc tk1", len(cl_tf.endpoints) == 1 and cl_tf.endpoints[0].acct_name == "tikfollowers:tk1")
check("acc tk1 cap riêng = 100", cl_tf.endpoints[0].acct_cap == 100, str(cl_tf.endpoints[0].acct_cap))
check("acc tk1 giữ proxy", cl_tf.endpoints[0].proxy == "http://user:pass@1.2.3.4:8000")
check("client tikfames fallback ẩn danh", clients["tikfames"].endpoints[0].acct_name == "tikfames:tikfames-anon")
check("acc ẩn danh dùng account_daily_cap = 150", clients["tikfames"].endpoints[0].acct_cap == 150)
check("client leofame dùng acc leo1, cap chung 150",
      clients["leofame"].endpoints[0].acct_name == "leofame:leo1" and clients["leofame"].endpoints[0].acct_cap == 150)
check("leofame endpoint có UA desktop", "Chrome" in clients["leofame"].endpoints[0].s.headers.get("user-agent", ""))

# --- hạn mức ngày: tài khoản chạm cap thì endpoint bị loại ---
tik_core.USAGE_FILE = str(eng_store.usage_path)
tik_core.usage_reset_today("all")
check("usage reset: toàn 0", tik_core.usage_snapshot()["global"] == 0)
ep = cl_tf.endpoints[0]
check("endpoint chưa chạm cap", ep.capped() is False and cl_tf.has_capacity() is True)
for _ in range(100):
    tik_core._usage_inc_account("tikfollowers:tk1")
check("đếm đủ 100 request acc", tik_core.usage_snapshot()["accounts"]["tikfollowers:tk1"] == 100)
check("endpoint chạm cap -> capped()", ep.capped() is True)
check("client hết capacity khi mọi endpoint capped", cl_tf.has_capacity() is False)
ep.acct_cap = 0
check("acct_cap = 0 nghĩa là không giới hạn", ep.capped() is False)
ep.acct_cap = 100
snap = tik_core.usage_snapshot()
check("usage_snapshot giữ hạn mức đã đếm", snap["accounts"]["tikfollowers:tk1"] == 100)
tik_core._usage_inc_provider("tikfollowers")
tik_core._usage_inc_global()
check("usage đếm web + tổng", tik_core.usage_snapshot()["providers"]["tikfollowers"] == 1 and tik_core.usage_snapshot()["global"] == 1)
tik_core.usage_save(force=True)
check("usage_save ghi file", eng_store.usage_path.exists())
saved_usage = json.loads(eng_store.usage_path.read_text(encoding="utf-8"))
check("file usage lưu đúng số", saved_usage["accounts"].get("tikfollowers:tk1") == 100 and saved_usage["global"] == 1)
tik_core.usage_reset_today("all")
check("reset usage đưa tổng/web/acc về 0",
      tik_core.usage_snapshot()["global"] == 0 and tik_core.usage_snapshot()["providers"] == {})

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
    deadline = time.time() + 3
    while "opts" not in run_calls and time.time() < deadline:
        time.sleep(0.02)
    check("run() nhận đủ 3 web", set(run_calls.get("clients", {})) == {"tikfollowers", "tikfames", "leofame"})
    opts = run_calls.get("opts")
    check("opts lấy từ rules (workers/pace/cooldown)",
          opts is not None and (opts.workers, opts.pace, opts.cooldown) == (8, 1.5, 900.0))
    check("opts.file trỏ tới targets.txt của Store", opts is not None and opts.file == str(eng_store.targets.path))
    check("opts hạn mức chuyển vào core",
          opts is not None and (opts.account_daily_cap, opts.provider_daily_cap, opts.global_daily_cap) == (150, 300, 600))
    check("opts mục tiêu: mode/video_mode/providers",
          opts is not None and opts.mode == "auto" and opts.video_mode == "like"
          and opts.providers == ["tikfollowers", "tikfames", "leofame"])
    check("thread engine đặt tên boost-engine", run_calls.get("thread") == "boost-engine")
    ok2, msg2 = eng.start()
    check("start lần 2 khi đang chạy -> từ chối", (not ok2) and "đang chạy" in msg2.lower(), msg2)
    st = eng.status()
    check("status running + targets_count", st["running"] is True and st["targets_count"] == 2)
    check("status rules khớp snapshot", st["rules"]["workers"] == 8 and st["rules"]["mode"] == "auto")
    check("status accounts có used/cap", any(x["name"] == "tk1" and x["cap"] == 100 for x in st["accounts"]))
    check("status providers đủ 3 + enabled", len(st["providers"]) == 3 and all(p["enabled"] for p in st["providers"]))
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
section("7. web panel — healthz, auth, api state/action/backup")
srv = web.start_web(eng, eng_store, port=PORT)
base = f"http://127.0.0.1:{PORT}"
import requests  # noqa: E402


def http(method: str, path: str, body=None, token: str | None = None):
    headers = {}
    data = None
    if token is not None:
        headers["X-Panel-Token"] = token
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    return requests.request(method, base + path, headers=headers, data=data, timeout=10)


r = http("GET", "/healthz")
check("GET /healthz = 200 ok", r.status_code == 200 and r.text == "ok", f"{r.status_code} {r.text[:50]}")
r = http("GET", "/")
check("GET / có HTML bảng điều khiển", r.status_code == 200 and "TikTok Boost" in r.text and "/api/state" in r.text)
r = http("GET", "/api/state")
check("GET /api/state thiếu token -> 401", r.status_code == 401, str(r.status_code))
r = http("GET", "/api/state", token="sai-token")
check("GET /api/state sai token -> 401", r.status_code == 401, str(r.status_code))
r = http("GET", "/api/state?token=test-panel-token-123")
check("GET /api/state qua query token -> 200", r.status_code == 200 and r.json().get("ok") is True)
r = http("GET", "/api/state", token="test-panel-token-123")
j = r.json()
check("state: targets + accounts + status",
      r.status_code == 200 and len(j["targets"]) == 2 and len(j["accounts"]) == 2 and "running" in j["status"])
check("state: account có used/cap", all("used" in x and "cap" in x for x in j["accounts"]))

r = http("POST", "/api/action", {"action": "add_targets", "text": "@newuser\nhttps://example.com/x"}, token="test-panel-token-123")
j = r.json()
check("action add_targets (1 hợp lệ, 1 lỗi)", j.get("ok") is True and "1 mục tiêu" in j.get("message", "") and "lỗi" in j.get("message", ""), str(j))
check("state sau add_targets có 3 mục tiêu", len(http("GET", "/api/state", token="test-panel-token-123").json()["targets"]) == 3)
r = http("POST", "/api/action", {"action": "del_target", "what": "#1"}, token="test-panel-token-123")
check("action del_target #1", r.json().get("ok") is True)
r = http("POST", "/api/action", {"action": "add_accounts", "text": "tikfames|webacc"}, token="test-panel-token-123")
check("action add_accounts", r.json().get("ok") is True)
r = http("POST", "/api/action", {"action": "set_rules", "rules": {"workers": "6", "pace": "2.0", "sync": "false"}}, token="test-panel-token-123")
check("action set_rules nhiều khoá", r.json().get("ok") is True, str(r.json()))
j = http("GET", "/api/state", token="test-panel-token-123").json()
check("rules đổi qua web hiện trong state",
      j["status"]["rules"]["workers"] == 6 and j["status"]["rules"]["pace"] == 2.0 and j["status"]["rules"]["sync"] is False)
r = http("POST", "/api/action", {"action": "set_rule", "key": "workers", "value": "0"}, token="test-panel-token-123")
check("action set_rule giá trị sai -> ok False", r.json().get("ok") is False, str(r.json()))
r = http("POST", "/api/action", {"action": "toggle_provider", "provider": "leofame"}, token="test-panel-token-123")
check("action toggle_provider tắt leofame", r.json().get("ok") is True and "leofame" not in eng_store.rules.snapshot().providers, str(r.json()))
r = http("POST", "/api/action", {"action": "toggle_provider", "provider": "leofame"}, token="test-panel-token-123")
check("action toggle_provider bật lại leofame", "leofame" in eng_store.rules.snapshot().providers)
r = http("POST", "/api/action", {"action": "del_account", "name": "webacc"}, token="test-panel-token-123")
check("action del_account", r.json().get("ok") is True and eng_store.accounts.get("webacc") is None)
r = http("POST", "/api/action", {"action": "reset_usage"}, token="test-panel-token-123")
check("action reset_usage", r.json().get("ok") is True)
r = http("POST", "/api/action", {"action": "khong_ton_tai"}, token="test-panel-token-123")
check("action lạ -> ok False", r.json().get("ok") is False, str(r.json()))
r = http("POST", "/api/action", {"action": "reset_usage"}, token="sai")
check("POST /api/action thiếu token -> 401", r.status_code == 401)
r = http("GET", "/api/backup", token="test-panel-token-123")
jb = r.json()
check("GET /api/backup trả bundle", r.status_code == 200 and jb.get("app") == "tiktok-boost-bot"
      and "rules" in jb and "accounts" in jb and "targets" in jb and "tik_state" in jb)
check("backup có attachment header", "attachment" in (r.headers.get("Content-Disposition") or ""))
r = http("GET", "/khong-ton-tai")
check("đường dẫn lạ -> 404", r.status_code == 404)

# start/stop qua web với run giả lập (tuyệt đối không gọi mạng thật trong test)
orig_run2 = tik_core.run
tik_core.run = fake_run
try:
    r = http("POST", "/api/action", {"action": "start"}, token="test-panel-token-123")
    j = r.json()
    check("action start qua web chạy engine (run giả lập)", j.get("ok") is True and eng.running(), str(j))
    st_live = http("GET", "/api/state", token="test-panel-token-123").json()
    check("state khi engine chạy: running=True", st_live["status"]["running"] is True)
    r = http("POST", "/api/action", {"action": "stop"}, token="test-panel-token-123")
    check("action stop qua web dừng engine", r.json().get("ok") is True and not eng.running(), str(r.json()))
finally:
    tik_core.run = orig_run2
    tik_core.STOP.clear()

srv.shutdown()
srv.server_close()

# =====================================================================
section("8. bot Telegram — gating admin, lệnh, callback (không gọi mạng)")
bot_store = Store(TMP / "bot_unit")
bot_engine = BoostEngine(bot_store)
bot = TelegramBot("TEST-TOKEN", bot_store, bot_engine)

sent: list[tuple] = []
calls: list[str] = []
edits: list[tuple] = []
answers: list[tuple] = []
docs: list[tuple] = []

bot.send = lambda chat_id, text, reply_markup=None: sent.append((chat_id, text, reply_markup))
bot.call = lambda method, payload=None, timeout=40: (calls.append(method), {"ok": True, "result": []})[1]
bot.edit = lambda chat_id, message_id, text, reply_markup=None: edits.append((chat_id, message_id, text, reply_markup))
bot.answer_cb = lambda cb_id, text="": answers.append((cb_id, text))
bot.send_document = lambda chat_id, path, caption: docs.append((chat_id, Path(path), caption))

check("_chunk chia nhỏ văn bản dài", all(len(c) <= 50 for c in TelegramBot._chunk("dòng\n" * 40, 50)) and len(TelegramBot._chunk("dòng\n" * 40, 50)) > 1)
check("_dur định dạng giờ:phút:giây", telegram_bot._dur(3725) == "01:02:05" and telegram_bot._dur(65) == "01:05")
check("_help_text có /add + hạn mức", "/add" in bot._help_text() and "account_daily_cap" in bot._help_text())
check("_status_text có trạng thái + web", "TRẠNG THÁI" in bot._status_text() and "Leofame" in bot._status_text())
check("_rules_text có khoá workers", "workers" in bot._rules_text())
check("_targets_text hướng dẫn /add", "/add @username" in bot._targets_text())
check("_accounts_text có ví dụ định dạng dòng", "provider|tên|token|cookie|proxy|hạn_mức_ngày" in bot._accounts_text())
check("_providers_text liệt kê 3 web", all(n in bot._providers_text() for n in ("TikFollowers", "TikFames", "Leofame")))
check("_panel_text chứa PUBLIC_URL + token", "https://example.onrender.com" in bot._panel_text() and config.PANEL_TOKEN in bot._panel_text())
check("_kb_main có nút Chạy/Dừng", any("Chạy" in b["text"] for row in bot._kb_main()["inline_keyboard"] for b in row)
      and any("Dừng" in b["text"] for row in bot._kb_main()["inline_keyboard"] for b in row))

admin = {"id": 8898990568}
stranger = {"id": 123456}
msg = lambda uid, text, extra=None: {"chat": {"id": uid}, "from": {"id": uid}, "text": text, **(extra or {})}

sent.clear()
bot._on_message(msg(123456, "/status"))
check("người lạ bị từ chối", sent and "không có quyền" in sent[-1][1].lower(), str(sent[-1:]))

sent.clear()
bot._on_message(msg(8898990568, "/start"))
check("/start trả menu chính", sent and "TIKTOK BOOST BOT" in sent[-1][1] and sent[-1][2] is not None)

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
bot._on_message(msg(8898990568, "/acc add tikfollowers|b1|||1.2.3.4:8000|70\ntikfames|b2"))
check("/acc add thêm 2 tài khoản", len(bot_store.accounts.list()) == 2 and "Đã thêm 2 tài khoản" in sent[-1][1], sent[-1][1][:150])

sent.clear()
bot._on_message(msg(8898990568, "/acc add leofame|b1"))
check("/acc add tên trùng báo lỗi", "Lỗi" in sent[-1][1] and len(bot_store.accounts.list()) == 2, sent[-1][1][:150])

sent.clear()
bot._on_message(msg(8898990568, "/acc list"))
check("/acc list hiện tài khoản", "TÀI KHOẢN (2)" in sent[-1][1] and "b1" in sent[-1][1] and "70" in sent[-1][1], sent[-1][1][:200])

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
bot._on_message(msg(8898990568, "/set khongco 1"))
check("/set khoá lạ bị chặn", "không tồn tại" in sent[-1][1].lower(), sent[-1][1])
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
bot._on_message(msg(8898990568, "/logs"))
check("/logs không lỗi khi chưa có log", "LOG" in sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/panel"))
check("/panel trả link + mã", "example.onrender.com" in sent[-1][1] and config.PANEL_TOKEN in sent[-1][1])
sent.clear()
bot._on_message(msg(8898990568, "/resetusage"))
check("/resetusage phản hồi", "đặt lại" in sent[-1][1].lower(), sent[-1][1])

# --- bảng nút ReplyKeyboard: bấm là gửi, bot tự nhận diện ---
rk = bot._reply_kb()
check("_reply_kb là bảng nút 8 hàng x 2 cột, cố định", len(rk.get("keyboard") or []) == 8
      and all(len(row) == 2 for row in rk["keyboard"]) and rk.get("is_persistent") is True
      and rk.get("resize_keyboard") is True)
all_labels = [cell for row in rk["keyboard"] for cell in row]
check("_reply_kb có đủ nút chính", all(lbl in all_labels for lbl in (
    "▶️ Chạy", "⏹ Dừng", "📊 Trạng thái", "➕ Thêm mục tiêu", "➕ Thêm tài khoản", "⚙️ Quy tắc", "❓ Hướng dẫn")))
check("_button_key nhận nhãn có emoji", bot._button_key("📊 Trạng thái") == "status" and bot._button_key("▶️ Chạy") == "run")
check("_button_key nhận nhãn không dấu", bot._button_key("them muc tieu") == "add_targets"
      and bot._button_key("QUY TAC") == "rules" and bot._button_key("bang web") == "panel")
check("_button_key trả rỗng với chữ lạ", bot._button_key("hello world") == "")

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
bot._on_message(msg(8249205817, "leofame|btnacc1|||1.2.3.4:9000|50"))
check("gửi danh sách sau nút tự thêm tài khoản", len(bot_store.accounts.list()) == n_acc + 1
      and bot_store.accounts.get("btnacc1") is not None and 8249205817 not in bot._pending)

bot._on_message(msg(8249205817, "➕ Thêm mục tiêu"))
bot._on_message(msg(8249205817, "❓ Hướng dẫn"))
check("bấm nút khác huỷ phiên nhập", 8249205817 not in bot._pending and "HƯỚNG DẪN" in sent[-1][1])

sent.clear()
bot._on_message(msg(8249205817, "xin chao bot"))
check("văn bản lạ nhắc bấm bảng nút", "Bấm nút" in sent[-1][1] and sent[-1][2] and "keyboard" in sent[-1][2])

sent.clear()
bot._on_message(msg(8249205817, "♻️ Reset hạn mức"))
check("nút Reset hạn mức hỏi xác nhận", sent and "usage:reset_yes" in json.dumps(sent[-1][2]))
edits.clear(); answers.clear()
bot._on_callback({"id": "cbr", "from": {"id": 8249205817},
                  "message": {"chat": {"id": 8249205817}, "message_id": 11}, "data": "usage:reset_yes"})
check("callback usage:reset_yes đặt lại bộ đếm", edits and "Đã đặt lại" in edits[-1][2])

# --- callback bảng quy tắc / xoá theo hash ---
kb_rules_json = json.dumps(bot._kb_rules())
check("_kb_rules có nút xoay vòng + sửa số", "cyc:mode" in kb_rules_json and "rule:edit:workers" in kb_rules_json)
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
bot_store.targets.clear()          # không còn mục tiêu nào -> /run phải từ chối
bot._on_message(msg(8898990568, "/run"))
check("/run khi chưa có target -> từ chối an toàn", "Chưa có mục tiêu" in sent[-1][1] and not bot_engine.running(), sent[-1][1][:120])
sent.clear()
bot._on_message(msg(8898990568, "/khonghieu"))
check("lệnh lạ trả menu gợi ý", "Không hiểu lệnh" in sent[-1][1])

docs.clear()
bot._on_message(msg(8898990568, "/csv"))
check("/csv gửi file CSV tồn tại", docs and docs[-1][1].exists() and docs[-1][1].suffix == ".csv", str(docs))
docs.clear()
bot._on_message(msg(8898990568, "/backup"))
check("/backup gửi file JSON đúng chuẩn", docs and docs[-1][1].exists()
      and json.loads(docs[-1][1].read_text(encoding="utf-8")).get("app") == "tiktok-boost-bot", str(docs))

# --- callback ---
edits.clear(); answers.clear()
bot._on_callback({"id": "cb1", "from": stranger, "message": {"chat": {"id": 123456}, "message_id": 9}, "data": "act:run"})
check("callback người lạ bị từ chối", answers and "Không có quyền" in answers[-1][1] and not bot_engine.running(), str(answers))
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
calls.clear()
bot._stop = True
bot.run_forever()
bot._stop = False
check("run_forever xoá gợi ý lệnh / (deleteMyCommands), không setMyCommands",
      "deleteMyCommands" in calls and "setMyCommands" not in calls and "getMe" in calls, str(calls))
tik_core.run = _orig_run_bot   # trả lại run() gốc sau khi xong phần bot
tik_core.STOP.clear()

# =====================================================================
section("9. file deploy + tài liệu")
for rel in ("render.yaml", "Dockerfile", "requirements.txt", ".gitignore", "README.md",
            "accounts.example.txt", "targets.example.txt", "scripts/deploy_render.ps1"):
    check(f"tồn tại {rel}", (ROOT / rel).exists(), "thiếu file")

ry = (ROOT / "render.yaml").read_text(encoding="utf-8")
for needle in ("runtime: python", "plan: free", "region: singapore", "buildCommand: pip install -r requirements.txt",
               "startCommand: python -m app.main", "healthCheckPath: /healthz", "key: BOT_TOKEN", "sync: false",
               "key: ADMIN_IDS", "value: \"8249205817,8898990568\"", "key: PANEL_TOKEN", "key: DATA_DIR"):
    check(f"render.yaml có: {needle}", needle in ry, "không thấy")

gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
check(".gitignore bỏ qua data/", "data/" in gi)
check(".gitignore bỏ qua .env", ".env" in gi)

readme = (ROOT / "README.md").read_text(encoding="utf-8")
for needle in ("render.com/deploy", "BOT_TOKEN", "PANEL_TOKEN", "/healthz", "/acc add", "/add", "/set",
               "/backup", "/restore", "/panel", "8249205817", "8898990568", "account_daily_cap", "ReplyKeyboard"):
    check(f"README có: {needle}", needle in readme, "không thấy")

req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
check("requirements có requests + rich", "requests" in req and "rich" in req)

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
