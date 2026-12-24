"""Bot Telegram — cổng điều khiển chính (chỉ admin trong ADMIN_IDS được dùng).

Mọi chức năng đều nối chung một Store + BoostEngine:
    Mục tiêu (/add) + Tài khoản (/acc) + Quy tắc (/set) → Chạy (/run)
    → Trạng thái (/status) → Báo cáo (/report) → CSV (/csv) → Sao lưu (/backup)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
import unicodedata

import requests

from . import config, tik_core
from .accounts import VALID_PROVIDERS
from .engine import BoostEngine, format_report, state_as_tasks
from .rules import RULES_SPEC, VALID_MODES, VALID_VIDEO_MODES
from .store import Store
from .targets import check_entry, kinds_for, providers_for_kind

TG_API = "https://api.telegram.org"

# Bảng nút cố định (ReplyKeyboard) — bấm là gửi, bot tự nhận diện theo nhãn.
BTN = {
    "run": "▶️ Chạy",
    "stop": "⏹ Dừng",
    "status": "📊 Trạng thái",
    "report": "📈 Báo cáo",
    "targets": "🎯 Mục tiêu",
    "accounts": "👤 Tài khoản",
    "add_targets": "➕ Thêm mục tiêu",
    "add_accounts": "➕ Thêm tài khoản",
    "rules": "⚙️ Quy tắc",
    "providers": "🧩 Web",
    "logs": "📜 Log",
    "csv": "📤 CSV",
    "panel": "🌐 Bảng web",
    "backup": "💾 Sao lưu",
    "resetusage": "♻️ Reset hạn mức",
    "help": "❓ Hướng dẫn",
}

_BTN_ALIASES = {
    "run": ("chay", "run", "bat dau", "start"),
    "stop": ("dung", "stop"),
    "status": ("trang thai", "status"),
    "report": ("bao cao", "report"),
    "targets": ("muc tieu", "targets", "list"),
    "accounts": ("tai khoan", "accounts", "acc"),
    "add_targets": ("them muc tieu", "add targets", "add target"),
    "add_accounts": ("them tai khoan", "add accounts", "add account", "them acc"),
    "rules": ("quy tac", "rules", "cai dat"),
    "providers": ("web", "providers", "provider"),
    "logs": ("log", "logs"),
    "csv": ("csv", "xuat csv"),
    "panel": ("bang web", "panel"),
    "backup": ("sao luu", "backup"),
    "resetusage": ("reset han muc", "reset usage", "resetusage"),
    "help": ("huong dan", "help", "menu"),
}


def _norm_label(s: str) -> str:
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "D").lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _build_btn_lookup() -> dict[str, str]:
    table: dict[str, str] = {}
    for key, label in BTN.items():
        table[_norm_label(label)] = key
        for alias in _BTN_ALIASES.get(key, ()):
            table.setdefault(_norm_label(alias), key)
    return table


BTN_LOOKUP = _build_btn_lookup()


def _h(raw: str) -> str:
    """Mã ngắn ổn định để gắn nút xoá với đúng mục (callback_data ≤ 64 byte)."""
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _dur(sec: float) -> str:
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _hhmmss(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%H:%M:%S")


class TelegramBot:
    def __init__(self, token: str, store: Store, engine: BoostEngine):
        self.token = (token or "").strip()
        self.base = f"{TG_API}/bot{self.token}"
        self.file_base = f"{TG_API}/file/bot{self.token}"
        self.store = store
        self.engine = engine
        self._session = requests.Session()
        self._stop = False
        self._pending: dict[int, dict] = {}   # chat_id -> {"mode": "targets"|"accounts"|"rule", "key": ..., "expires": ts}

    # ================= Bot API cơ bản =================
    def call(self, method: str, payload: dict | None = None, timeout: float = 40) -> dict | None:
        if not self.token:
            return None
        try:
            r = self._session.post(f"{self.base}/{method}", json=payload or {}, timeout=timeout)
            return r.json()
        except Exception as e:  # noqa: BLE001
            print(f"[bot] lỗi gọi {method}: {type(e).__name__}: {e}", flush=True)
            return None

    def send(self, chat_id: int, text: str, reply_markup: dict | None = None) -> None:
        chunks = self._chunk(text, 3800)
        for i, chunk in enumerate(chunks):
            payload: dict = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
            if reply_markup and i == len(chunks) - 1:
                payload["reply_markup"] = reply_markup
            self.call("sendMessage", payload)

    def edit(self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None) -> None:
        text = self._chunk(text, 3800)[0]
        payload: dict = {
            "chat_id": chat_id, "message_id": message_id, "text": text,
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        res = self.call("editMessageText", payload)
        if res and not res.get("ok") and "not modified" not in str(res.get("description", "")).lower():
            self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
            self.send(chat_id, text, reply_markup)

    def answer_cb(self, cb_id: str, text: str = "") -> None:
        if cb_id:
            self.call("answerCallbackQuery", {"callback_query_id": cb_id, "text": text[:190]})

    def send_document(self, chat_id: int, path, caption: str) -> None:
        try:
            with open(path, "rb") as fh:
                r = self._session.post(
                    f"{self.base}/sendDocument",
                    data={"chat_id": str(chat_id), "caption": caption[:900]},
                    files={"document": (path.name, fh, "application/octet-stream")},
                    timeout=60,
                )
            print(f"[bot] sendDocument {path.name} -> HTTP {r.status_code}", flush=True)
        except Exception as e:  # noqa: BLE001
            self.send(chat_id, f"Không gửi được tệp: {type(e).__name__}")

    @staticmethod
    def _chunk(text: str, size: int) -> list[str]:
        text = text or "(trống)"
        if len(text) <= size:
            return [text]
        out: list[str] = []
        cur = ""
        for line in text.splitlines(keepends=True):
            while len(line) > size:
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(line[:size])
                line = line[size:]
            if len(cur) + len(line) > size:
                out.append(cur)
                cur = line
            else:
                cur += line
        if cur:
            out.append(cur)
        return out

    # ================= vòng lặp polling =================
    def run_forever(self) -> None:
        if not self.token:
            print("[bot] thiếu BOT_TOKEN — không chạy bot", flush=True)
            return
        self._register_commands()
        me = self.call("getMe") or {}
        uname = (me.get("result") or {}).get("username", "?")
        print(f"[bot] @{uname} online · admin={config.ADMIN_IDS}", flush=True)
        offset = 0
        last_warn = 0.0
        while not self._stop:
            try:
                res = self.call(
                    "getUpdates",
                    {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                    timeout=40,
                )
                if not res or not res.get("ok"):
                    now = time.time()
                    if now - last_warn > 30:
                        desc = (res or {}).get("description") or "không có phản hồi"
                        code = (res or {}).get("error_code") or "?"
                        print(f"[bot] getUpdates lỗi {code}: {desc}", flush=True)
                        last_warn = now
                    time.sleep(3)
                    continue
                for upd in res.get("result") or []:
                    offset = max(offset, int(upd.get("update_id", 0)) + 1)
                    try:
                        if "message" in upd:
                            self._on_message(upd["message"])
                        elif "callback_query" in upd:
                            self._on_callback(upd["callback_query"])
                    except Exception as e:  # noqa: BLE001
                        print(f"[bot] lỗi xử lý update: {type(e).__name__}: {e}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[bot] vòng polling lỗi: {type(e).__name__}: {e}", flush=True)
                time.sleep(2)

    def _register_commands(self) -> None:
        cmds = [
            ("start", "Mở menu điều khiển"),
            ("help", "Hướng dẫn sử dụng & quy tắc"),
            ("status", "Trạng thái engine"),
            ("run", "Chạy engine"),
            ("stop", "Dừng engine"),
            ("add", "Thêm mục tiêu (mỗi dòng 1 mục tiêu)"),
            ("list", "Danh sách mục tiêu"),
            ("del", "Xoá mục tiêu"),
            ("acc", "Quản lý tài khoản"),
            ("rules", "Xem quy tắc"),
            ("set", "Đổi quy tắc: /set khoá giá_trị"),
            ("providers", "Bật/tắt web"),
            ("report", "Báo cáo tiến độ"),
            ("csv", "Xuất CSV"),
            ("logs", "Log gần đây"),
            ("panel", "Bảng điều khiển web"),
            ("backup", "Sao lưu dữ liệu"),
            ("restore", "Khôi phục bản sao lưu (.json)"),
            ("resetusage", "Đặt lại bộ đếm hạn mức hôm nay"),
        ]
        self.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in cmds]})

    # ================= bàn phím / màn hình =================
    def _kb_main(self) -> dict:
        return {
            "inline_keyboard": [
                [{"text": "▶️ Chạy", "callback_data": "act:run"}, {"text": "⏹ Dừng", "callback_data": "act:stop"}],
                [{"text": "📊 Trạng thái", "callback_data": "act:status"}, {"text": "📈 Báo cáo", "callback_data": "act:report"}],
                [{"text": "🎯 Mục tiêu", "callback_data": "m:targets"}, {"text": "👤 Tài khoản", "callback_data": "m:accounts"}],
                [{"text": "➕ Thêm mục tiêu", "callback_data": "act:add_targets"}, {"text": "➕ Thêm tài khoản", "callback_data": "act:add_accounts"}],
                [{"text": "🧩 Web", "callback_data": "m:providers"}, {"text": "⚙️ Quy tắc", "callback_data": "m:rules"}],
                [{"text": "📜 Log", "callback_data": "act:logs"}, {"text": "📤 CSV", "callback_data": "act:csv"}],
                [{"text": "🌐 Bảng web", "callback_data": "act:panel"}, {"text": "💾 Sao lưu", "callback_data": "act:backup"}],
                [{"text": "♻️ Reset hạn mức", "callback_data": "act:reset_usage"}, {"text": "❓ Hướng dẫn", "callback_data": "act:help"}],
            ]
        }

    def _reply_kb(self) -> dict:
        """Bảng nút cố định dưới ô nhập — bấm là gửi nhãn, bot tự nhận diện."""
        rows = [
            [BTN["run"], BTN["stop"]],
            [BTN["status"], BTN["report"]],
            [BTN["targets"], BTN["accounts"]],
            [BTN["add_targets"], BTN["add_accounts"]],
            [BTN["rules"], BTN["providers"]],
            [BTN["logs"], BTN["csv"]],
            [BTN["panel"], BTN["backup"]],
            [BTN["resetusage"], BTN["help"]],
        ]
        return {
            "keyboard": rows,
            "resize_keyboard": True,
            "is_persistent": True,
            "input_field_placeholder": "Bấm nút bên dưới để thao tác…",
        }

    @staticmethod
    def _button_key(text: str) -> str:
        return BTN_LOOKUP.get(_norm_label(text), "")

    def _kb_back(self) -> dict:
        return {"inline_keyboard": [[{"text": "⬅️ Menu", "callback_data": "m:main"}]]}

    def _main_text(self) -> str:
        st = self.engine.status()
        state = "🟢 ĐANG CHẠY" if st["running"] else "⚪ ĐANG DỪNG"
        r = st["rules"]
        return (
            f"🤖 TIKTOK BOOST BOT — {state}\n"
            f"🎯 {st['targets_count']} mục tiêu · 👤 {len(st['accounts'])} tài khoản · 🧩 {len(r['providers'])} web\n"
            f"⚙️ workers={r['workers']} · concurrency={r['concurrency']} · pace={r['pace']}s · amount={r['amount']}\n\n"
            "Bảng nút bên dưới luôn hiện — chỉ cần bấm nút, không cần gõ lệnh:\n"
            "➕ Thêm mục tiêu / ➕ Thêm tài khoản → điền danh sách → ▶️ Chạy → 📊 Trạng thái → 📈 Báo cáo.\n"
            "Gõ /help để xem hướng dẫn đầy đủ."
        )

    def _status_text(self) -> str:
        st = self.engine.status()
        r = st["rules"]
        tot = st["totals"]
        usage = st["usage"]
        now = time.time()
        state = "🟢 ĐANG CHẠY" if st["running"] else "⚪ DỪNG"
        lines = [f"📊 TRẠNG THÁI: {state}"]
        if st["running"]:
            lines.append(f"⏱ {_dur(now - st['started_at'])} · {len(st['tasks'])} task · {st['requests_made']} request")
        elif st["finished_at"]:
            lines.append(f"⏱ Kết thúc lúc {_hhmmss(st['finished_at'])}")
        if st["last_error"]:
            lines.append(f"⚠ Lỗi: {st['last_error']}")
        lines.append(f"🎯 Mục tiêu: {st['targets_count']} · 👤 Tài khoản: {len(st['accounts'])}")
        lines.append(
            f"📈 Thực tăng: FL +{tot['follow_real']:,} · Like +{tot['like_real']:,} · View +{tot['view_real']:,}"
        )
        lines.append(
            f"📦 Hạn mức hôm nay ({usage['day']}): tổng {usage['global']}/{r['global_daily_cap'] or '∞'} · "
            f"mỗi web {r['provider_daily_cap'] or '∞'} · mỗi acc {r['account_daily_cap'] or '∞'}"
        )
        lines.append("")
        lines.append("🧩 Web:")
        for p in st["providers"]:
            mark = "🟢" if p["enabled"] else "⚪"
            extra = ""
            if p["paused_until"] > now:
                extra = f" · ⏸ tới {_hhmmss(p['paused_until'])}"
                if p["paused_reason"]:
                    extra += f" ({p['paused_reason'][:60]})"
            lines.append(
                f"{mark} {p['name']}: {p['used']}/{p['cap'] or '∞'} · {p['accounts']} tk{extra}"
            )
        tasks = st["tasks"]
        if tasks:
            lines.append("")
            lines.append("📋 Task (tối đa 15):")
            for t in tasks[:15]:
                tag = {"follow": "FL", "like": "LIKE", "view": "VIEW"}.get(t.get("kind"), "?")
                name = f"@{t['username']}" if t.get("username") else (t.get("aweme_id") or str(t.get("raw") or "")[:24])
                phase = t.get("phase") or "-"
                note = t.get("note") or ""
                lines.append(
                    f"• [{tag}] {name} @{t.get('provider_name') or t.get('provider')}: "
                    f"+{int(t.get('real_total') or 0)} thực · {phase}" + (f" · {note}" if note else "")
                )
            if len(tasks) > 15:
                lines.append(f"… và {len(tasks) - 15} task nữa")
        return "\n".join(lines)

    def _targets_text(self) -> str:
        items = self.store.targets.list()
        rules = self.store.rules.snapshot()
        lines = [
            f"🎯 MỤC TIÊU ({len(items)}/{rules.max_targets})",
            "Mỗi dòng 1 mục tiêu. Bấm ➕ Thêm mục tiêu (hoặc /add @username):",
            "/add @username",
            "/add like:https://www.tiktok.com/@user/video/7412345678901234567",
            "/add view:7412345678901234567",
            "/add both:<link video>",
            "",
        ]
        if not items:
            lines.append("(danh sách trống)")
        for i, raw in enumerate(items[:30], 1):
            kinds = kinds_for(raw, rules)
            ok = any(providers_for_kind(k, rules) for k in kinds)
            tags = "+".join(k.upper() for k in kinds)
            flag = "" if ok else "  ⚠ chưa có web bật hỗ trợ"
            lines.append(f"{i}. [{tags}] {raw[:80]}{flag}")
        if len(items) > 30:
            lines.append(f"… và {len(items) - 30} mục tiêu nữa — /list xem đủ hoặc /csv")
        lines.append("")
        lines.append("Bấm nút ❌ bên dưới để xoá từng mục · /del <nội dung> · /del #<số> · /del all")
        return "\n".join(lines)

    def _kb_targets(self) -> dict:
        items = self.store.targets.list()
        rows = [
            [{"text": "➕ Thêm mục tiêu", "callback_data": "tgt:add"},
             {"text": "🔄 Tải lại", "callback_data": "m:targets"}],
            [{"text": "🧹 Xoá tất cả", "callback_data": "tgt:clear"},
             {"text": "⬅️ Menu", "callback_data": "m:main"}],
        ]
        for raw in items[:20]:
            rows.append([{"text": "❌ " + raw[:48], "callback_data": f"tgt:del:{_h(raw)}"}])
        return {"inline_keyboard": rows}

    def _accounts_text(self) -> str:
        accs = self.store.accounts.list()
        st = self.engine.status()
        usage = st["usage"]
        rules = st["rules"]
        lines = [
            f"👤 TÀI KHOẢN ({len(accs)})",
            "Mỗi tài khoản 1 dòng: provider|tên|token|cookie|proxy|hạn_mức_ngày",
            "Thêm: bấm ➕ Thêm tài khoản (gửi nhiều dòng để thêm hàng loạt)",
            "Xoá: bấm nút ❌ bên dưới · /acc del <tên> · /acc del all",
            "",
        ]
        if not accs:
            lines.append("(chưa có tài khoản — mỗi web bật sẽ tự dùng 1 phiên ẩn danh)")
        else:
            usage_acc = usage.get("accounts") or {}
            for a in accs:
                cap = a.daily_cap if a.daily_cap is not None else rules["account_daily_cap"]
                used = int(usage_acc.get(a.usage_key, 0))
                dots = []
                if a.proxy:
                    dots.append("proxy")
                if a.token:
                    dots.append("token")
                if a.cookie:
                    dots.append("cookie")
                more = (" · " + ",".join(dots)) if dots else ""
                lines.append(
                    f"• {a.provider} | {a.name}: {used}/{cap if cap else '∞'} hôm nay{more}"
                )
        lines.append("")
        lines.append("Ví dụ:")
        lines.append("tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100")
        lines.append("tikfames|tk2")
        lines.append("leofame|leo1|||http://user:pass@5.6.7.8:8000")
        return "\n".join(lines)

    def _kb_accounts(self) -> dict:
        accs = self.store.accounts.list()
        rows = [
            [{"text": "➕ Thêm tài khoản", "callback_data": "acc:add"},
             {"text": "🔄 Tải lại", "callback_data": "m:accounts"}],
            [{"text": "🧹 Xoá tất cả", "callback_data": "acc:clear"},
             {"text": "⬅️ Menu", "callback_data": "m:main"}],
        ]
        for a in accs[:20]:
            rows.append([{"text": f"❌ {a.provider}|{a.name}", "callback_data": f"acc:del:{_h(a.name)}"}])
        return {"inline_keyboard": rows}

    def _rules_text(self) -> str:
        rules = self.store.rules.snapshot()
        lines = [
            "⚙️ QUY TẮC HIỆN TẠI",
            rules.describe(),
            "",
            "Bấm nút bên dưới để đổi bằng tay (không cần gõ lệnh).",
            "Vẫn gõ được: /set <khoá> <giá trị> · ví dụ: /set workers 6",
            "",
        ]
        for k, (_kind, _lo, _hi, desc) in RULES_SPEC.items():
            lines.append(f"• {k}: {desc}")
        lines.append("")
        lines.append("Mẹo: mode nhận auto/follow/like/view/like+view · providers nhận danh sách web cách nhau bởi dấu phẩy.")
        if self.engine.running():
            lines.append("⚠ Engine đang chạy — bấm ⏹ Dừng rồi ▶️ Chạy để áp dụng quy tắc mới.")
        return "\n".join(lines)

    def _kb_rules(self) -> dict:
        rules = self.store.rules.snapshot()
        rows = [
            [{"text": f"🔁 mode: {rules.mode}", "callback_data": "cyc:mode"},
             {"text": f"🔁 video_mode: {rules.video_mode}", "callback_data": "cyc:video_mode"}],
            [{"text": f"🔁 sync: {'true' if rules.sync else 'false'}", "callback_data": "cyc:sync"},
             {"text": "🧩 Bật/tắt web", "callback_data": "m:providers"}],
        ]
        numeric = ("workers", "concurrency", "pace", "amount", "cooldown_sec", "max_targets",
                   "account_daily_cap", "provider_daily_cap", "global_daily_cap")
        for k in numeric:
            if k in RULES_SPEC:
                rows.append([{"text": f"✏️ {k} = {getattr(rules, k)}", "callback_data": f"rule:edit:{k}"}])
        rows.append([{"text": "🔄 Tải lại", "callback_data": "m:rules"},
                     {"text": "⬅️ Menu", "callback_data": "m:main"}])
        return {"inline_keyboard": rows}

    def _providers_text(self) -> str:
        st = self.engine.status()
        now = time.time()
        lines = ["🧩 WEB (PROVIDER)", ""]
        for p in st["providers"]:
            mark = "🟢 bật" if p["enabled"] else "⚪ tắt"
            kinds = "+".join(k.upper() for k in p["kinds"])
            extra = ""
            if p["paused_until"] > now:
                extra = f" · ⏸ tới {_hhmmss(p['paused_until'])}"
            lines.append(
                f"{p['name']} ({p['id']}): {mark} · hỗ trợ {kinds} · {p['accounts']} tài khoản · "
                f"{p['used']}/{p['cap'] or '∞'} hôm nay{extra}"
            )
        lines.append("")
        lines.append("Bấm nút bên dưới để bật/tắt web. Đổi web cần /stop rồi /run để áp dụng.")
        return "\n".join(lines)

    def _kb_providers(self) -> dict:
        st = self.engine.status()
        rows = []
        for p in st["providers"]:
            mark = "🟢" if p["enabled"] else "⚪"
            rows.append([{"text": f"{mark} {p['name']}", "callback_data": f"prov:toggle:{p['id']}"}])
        rows.append([{"text": "⬅️ Menu", "callback_data": "m:main"}])
        return {"inline_keyboard": rows}

    def _logs_text(self) -> str:
        logs = list(tik_core.LOGS)[-40:]
        if not logs:
            return "📜 LOG\n(chưa có log — engine chưa chạy hoặc vừa khởi động)"
        lines = ["📜 LOG (40 dòng gần nhất)"]
        for ts, level, msg in logs:
            lines.append(f"[{ts}] {msg}")
        return "\n".join(lines)

    def _help_text(self) -> str:
        return (
            "🤖 HƯỚNG DẪN — TIKTOK BOOST BOT\n\n"
            "BẢNG NÚT BÊN DƯỚI LUÔN HIỆN — CHỈ CẦN BẤM, KHÔNG CẦN GÕ LỆNH:\n"
            " ▶️ Chạy · ⏹ Dừng · 📊 Trạng thái · 📈 Báo cáo\n"
            " 🎯 Mục tiêu · 👤 Tài khoản · ➕ Thêm mục tiêu · ➕ Thêm tài khoản\n"
            " ⚙️ Quy tắc (bấm nút để đổi) · 🧩 Web (bật/tắt) · 📜 Log · 📤 CSV\n"
            " 🌐 Bảng web · 💾 Sao lưu · ♻️ Reset hạn mức · ❓ Hướng dẫn\n\n"
            "1) MỤC TIÊU — bấm ➕ Thêm mục tiêu rồi gửi mỗi dòng 1 mục tiêu:\n"
            " @username\n"
            " like:https://www.tiktok.com/@user/video/7412345678901234567\n"
            " view:7412345678901234567\n"
            " both:<link video>  (Like + View)\n"
            " Bấm 🎯 Mục tiêu để xem danh sách; bấm nút ❌ để xoá từng mục hoặc 🧹 Xoá tất cả.\n"
            " Lệnh nhanh: /add ... · /list · /del <nội dung|#số|all>\n\n"
            "2) TÀI KHOẢN — bấm ➕ Thêm tài khoản rồi gửi mỗi dòng 1 tài khoản:\n"
            " Định dạng: provider|tên|token|cookie|proxy|hạn_mức_ngày\n"
            " tikfollowers|tk1|||http://user:pass@ip:port|100\n"
            " tikfames|tk2\n"
            " Bấm 👤 Tài khoản để xem; nút ❌ xoá từng tài khoản, 🧹 Xoá tất cả.\n"
            " Lệnh nhanh: /acc add ... · /acc list · /acc del <tên|all>\n\n"
            "3) QUY TẮC — bấm ⚙️ Quy tắc:\n"
            " • Nút 🔁 mode / video_mode / sync: bấm để xoay vòng giá trị.\n"
            " • Nút ✏️ workers, concurrency, pace, amount, cooldown_sec, max_targets,\n"
            "   account_daily_cap, provider_daily_cap, global_daily_cap: bấm rồi gửi số mới.\n"
            " • Nút 🧩 Bật/tắt web: bấm từng web để bật/tắt.\n"
            " Lệnh nhanh: /rules · /set <khoá> <giá trị> · /providers\n\n"
            "4) VẬN HÀNH\n"
            " ▶️ Chạy / ⏹ Dừng · 📊 Trạng thái · 📈 Báo cáo · 📜 Log\n"
            " 📤 CSV · 🌐 Bảng web (link + mã truy cập) · 💾 Sao lưu\n"
            " ♻️ Reset hạn mức (có xác nhận) · /restore (gửi kèm file .json)\n\n"
            "QUY TẮC BẮT BUỘC\n"
            " • Chỉ admin trong ADMIN_IDS được điều khiển.\n"
            " • Mỗi mục tiêu chạy một lần trên mỗi web theo loại (FOLLOW/LIKE/VIEW); web không hỗ trợ loại thì bỏ qua.\n"
            " • Hạn mức ngày: tổng → web → tài khoản; chạm là nghỉ tới 00:10 hôm sau.\n"
            " • Server báo daily_limit → cả web nghỉ; cooldown/429 → chờ đúng hẹn; 5xx/timeout → giãn nhịp luỹ tiến.\n"
            " • Đổi quy tắc/web/tài khoản khi đang chạy cần ⏹ Dừng rồi ▶️ Chạy.\n"
            " • Render free có ổ đĩa tạm — bấm 💾 Sao lưu thường xuyên; khôi phục bằng /restore.\n"
        )

    def _panel_text(self) -> str:
        base = config.PUBLIC_URL or f"http://localhost:{config.PORT}"
        return (
            "🌐 BẢNG ĐIỀU KHIỂN WEB\n"
            f"Địa chỉ: {base}/\n"
            f"Mã truy cập: {config.PANEL_TOKEN}\n\n"
            f"Mở nhanh: {base}/?token={config.PANEL_TOKEN}\n"
            "Bảng web dùng chung dữ liệu với bot: xem trạng thái, thêm/xoá mục tiêu, tài khoản, đổi quy tắc, chạy/dừng."
        )

    # ================= xử lý tin nhắn =================
    def _on_message(self, msg: dict) -> None:
        chat_id = int(msg["chat"]["id"])
        user_id = int((msg.get("from") or {}).get("id") or 0)
        if user_id not in config.ADMIN_IDS:
            print(f"[bot] từ chối user {user_id} tại chat {chat_id}", flush=True)
            self.send(chat_id, "⛔ Bạn không có quyền điều khiển bot này.")
            return

        if msg.get("document") and not msg.get("text"):
            doc = msg["document"]
            cap = (msg.get("caption") or "").strip().lower()
            if cap.startswith("/restore") or (doc.get("file_name") or "").lower().endswith(".json"):
                self._restore_document(chat_id, doc)
            return

        text = (msg.get("text") or "").strip()
        if not text:
            return

        # 1) Lệnh slash (/start, /run, ...)
        if text.startswith("/"):
            self._pending.pop(chat_id, None)
            parts = text.split(None, 1)
            cmd = parts[0].split("@")[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            self._on_command(chat_id, cmd, arg)
            return

        # 2) Nút bấm trên bảng (ReplyKeyboard gửi nhãn nút về như tin nhắn)
        key = self._button_key(text)
        if key:
            self._pending.pop(chat_id, None)
            self._on_action(chat_id, key)
            return

        # 3) Đang chờ nhập liệu (thêm mục tiêu / tài khoản / giá trị quy tắc)
        pend = self._pending.get(chat_id)
        if pend:
            if pend.get("expires", 0) < time.time():
                self._pending.pop(chat_id, None)
                self.send(chat_id, "⌛ Phiên nhập đã hết hạn. Bấm lại nút để thao tác.", self._reply_kb())
                return
            self._on_input(chat_id, pend, text)
            return

        # 4) Văn bản lạ
        self.send(chat_id, "Bấm nút trên bảng điều khiển bên dưới để thao tác (hoặc /menu).", self._reply_kb())

    def _on_command(self, chat_id: int, cmd: str, arg: str) -> None:
        if cmd in ("/start", "/menu"):
            self.send(chat_id, self._main_text(), self._reply_kb())
        elif cmd == "/help":
            self.send(chat_id, self._help_text(), self._reply_kb())
        elif cmd == "/run":
            self._on_action(chat_id, "run")
        elif cmd == "/stop":
            self._on_action(chat_id, "stop")
        elif cmd == "/status":
            self._on_action(chat_id, "status")
        elif cmd == "/report":
            self._on_action(chat_id, "report")
        elif cmd == "/add":
            self._cmd_add(chat_id, arg)
        elif cmd == "/del":
            self._cmd_del(chat_id, arg)
        elif cmd in ("/list", "/targets"):
            self.send(chat_id, self._targets_text(), self._kb_targets())
        elif cmd == "/acc":
            self._cmd_acc(chat_id, arg)
        elif cmd == "/rules":
            self.send(chat_id, self._rules_text(), self._kb_rules())
        elif cmd == "/set":
            self._cmd_set(chat_id, arg)
        elif cmd == "/providers":
            self.send(chat_id, self._providers_text(), self._kb_providers())
        elif cmd == "/csv":
            self._send_csv(chat_id)
        elif cmd == "/logs":
            self.send(chat_id, self._logs_text(), self._reply_kb())
        elif cmd == "/panel":
            self.send(chat_id, self._panel_text(), self._reply_kb())
        elif cmd == "/backup":
            self._send_backup(chat_id)
        elif cmd == "/restore":
            self.send(chat_id, "♻️ Hãy gửi kèm file .json (caption /restore hoặc chỉ cần đính kèm file .json). Nhớ bấm ⏹ Dừng trước khi khôi phục.")
        elif cmd == "/resetusage":
            tik_core.usage_reset_today("all")
            self.send(chat_id, "♻️ Đã đặt lại bộ đếm hạn mức hôm nay (tổng + web + tài khoản).", self._reply_kb())
        else:
            self.send(chat_id, "Không hiểu lệnh này. Bấm /menu hoặc nút ❓ Hướng dẫn.", self._reply_kb())

    def _on_action(self, chat_id: int, key: str) -> None:
        if key == "run":
            _ok, out = self.engine.start()
            self.send(chat_id, out, self._reply_kb())
        elif key == "stop":
            _ok, out = self.engine.stop()
            self.send(chat_id, out, self._reply_kb())
        elif key == "status":
            self.send(chat_id, self._status_text(), self._reply_kb())
        elif key == "report":
            self._send_report(chat_id)
        elif key == "targets":
            self.send(chat_id, self._targets_text(), self._kb_targets())
        elif key == "accounts":
            self.send(chat_id, self._accounts_text(), self._kb_accounts())
        elif key == "add_targets":
            self._start_add_targets(chat_id)
        elif key == "add_accounts":
            self._start_add_accounts(chat_id)
        elif key == "rules":
            self.send(chat_id, self._rules_text(), self._kb_rules())
        elif key == "providers":
            self.send(chat_id, self._providers_text(), self._kb_providers())
        elif key == "logs":
            self.send(chat_id, self._logs_text(), self._reply_kb())
        elif key == "csv":
            self._send_csv(chat_id)
        elif key == "panel":
            self.send(chat_id, self._panel_text(), self._reply_kb())
        elif key == "backup":
            self._send_backup(chat_id)
        elif key == "resetusage":
            self._ask_reset_usage(chat_id)
        elif key == "help":
            self.send(chat_id, self._help_text(), self._reply_kb())

    def _ask_reset_usage(self, chat_id: int) -> None:
        self.send(
            chat_id,
            "♻️ Đặt lại bộ đếm hạn mức HÔM NAY (tổng + web + tài khoản)?",
            {"inline_keyboard": [
                [{"text": "✅ Xác nhận reset", "callback_data": "usage:reset_yes"}],
                [{"text": "⬅️ Huỷ", "callback_data": "usage:reset_no"}],
            ]},
        )

    def _start_add_targets(self, chat_id: int) -> None:
        self._pending[chat_id] = {"mode": "targets", "expires": time.time() + 600}
        self.send(
            chat_id,
            "➕ THÊM MỤC TIÊU\n"
            "Gửi tin nhắn tiếp theo, mỗi dòng 1 mục tiêu:\n"
            " @username\n"
            " like:https://www.tiktok.com/@user/video/7412345678901234567\n"
            " view:7412345678901234567\n"
            " both:<link video>  (Like + View)\n\n"
            "Bấm nút bất kỳ trên bảng để huỷ.",
            self._reply_kb(),
        )

    def _start_add_accounts(self, chat_id: int) -> None:
        self._pending[chat_id] = {"mode": "accounts", "expires": time.time() + 600}
        self.send(
            chat_id,
            "➕ THÊM TÀI KHOẢN\n"
            "Gửi tin nhắn tiếp theo, mỗi dòng 1 tài khoản:\n"
            " provider|tên|token|cookie|proxy|hạn_mức_ngày\n"
            " tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100\n"
            " tikfames|tk2\n"
            " leofame|leo1|||http://user:pass@5.6.7.8:8000\n\n"
            "Bấm nút bất kỳ trên bảng để huỷ.",
            self._reply_kb(),
        )

    def _on_input(self, chat_id: int, pend: dict, text: str) -> None:
        mode = pend.get("mode")
        if mode == "targets":
            self._pending.pop(chat_id, None)
            self._cmd_add(chat_id, text)
        elif mode == "accounts":
            self._pending.pop(chat_id, None)
            self._add_accounts(chat_id, text)
        elif mode == "rule":
            key = str(pend.get("key") or "")
            try:
                val = self.store.rules.set(key, text.strip())
            except (ValueError, KeyError) as e:
                self.send(chat_id, f"⚠ {e}\nGửi lại giá trị khác, hoặc bấm nút bất kỳ để huỷ.", self._reply_kb())
                pend["expires"] = time.time() + 600
                self._pending[chat_id] = pend
                return
            self._pending.pop(chat_id, None)
            out = f"✅ {key} = {val}"
            if self.engine.running():
                out += "\n⚠ Engine đang chạy — bấm ⏹ Dừng rồi ▶️ Chạy để áp dụng."
            self.send(chat_id, out, self._reply_kb())
            self.send(chat_id, self._rules_text(), self._kb_rules())
        else:
            self._pending.pop(chat_id, None)

    def _cmd_add(self, chat_id: int, arg: str) -> None:
        if not arg:
            self._start_add_targets(chat_id)
            return
        rules = self.store.rules.snapshot()
        added, skipped, errors = self.store.targets.add_many(arg, rules)
        rules2 = self.store.rules.snapshot()
        out = [f"✅ Đã thêm {len(added)} mục tiêu" + (" · bỏ qua trùng " + str(len(skipped)) if skipped else "")]
        warns = []
        for raw in added:
            kinds = kinds_for(raw, rules2)
            tags = "+".join(k.upper() for k in kinds)
            if not any(providers_for_kind(k, rules2) for k in kinds):
                warns.append(f"⚠ {raw[:60]} [{tags}] — chưa có web nào bật hỗ trợ loại này")
            else:
                out.append(f"+ [{tags}] {raw[:80]}")
        if skipped:
            out.append("Bỏ qua (đã có): " + ", ".join(s[:40] for s in skipped[:10]))
        if errors:
            out.append("Lỗi:")
            out.extend(errors[:15])
        out.extend(warns[:10])
        if added and self.engine.running():
            out.append("Engine đang chạy — mục tiêu mới sẽ được nhận trong ~5 giây.")
        self.send(chat_id, "\n".join(out), self._kb_back())

    def _cmd_del(self, chat_id: int, arg: str) -> None:
        if not arg:
            self.send(chat_id, "Cách dùng: /del <đúng nội dung mục tiêu> · /del #<số thứ tự> · /del all")
            return
        n, msg_out = self.store.targets.remove(arg)
        self.send(chat_id, f"🧹 {msg_out}", self._kb_back())

    def _cmd_acc(self, chat_id: int, arg: str) -> None:
        low = arg.strip().lower()
        if not low or low in ("list", "ls", "xem"):
            self.send(chat_id, self._accounts_text(), self._kb_accounts())
            return
        if low.startswith("help") or low == "huongdan":
            self.send(
                chat_id,
                "👤 THÊM TÀI KHOẢN\n"
                "Mỗi tài khoản 1 dòng: provider|tên|token|cookie|proxy|hạn_mức_ngày\n\n"
                "Ví dụ:\n"
                "/acc add tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100\n"
                "/acc add tikfames|tk2\n"
                "/acc add leofame|leo1|||http://user:pass@5.6.7.8:8000\n\n"
                "Có thể gửi nhiều dòng sau /acc add để thêm hàng loạt.\n"
                "Xoá: /acc del <tên> · /acc del all",
                self._kb_back(),
            )
            return
        if low.startswith("add"):
            body = arg.strip()[3:].strip()
            if not body:
                self._start_add_accounts(chat_id)
                return
            self._add_accounts(chat_id, body)
            return
        if low.startswith("del") or low.startswith("remove") or low.startswith("xoa"):
            body = arg.strip().split(None, 1)
            if len(body) < 2:
                self.send(chat_id, "Cách dùng: /acc del <tên> hoặc /acc del all")
                return
            target = body[1].strip()
            if target.lower() == "all":
                n = self.store.accounts.clear()
                self.send(chat_id, f"🧹 Đã xoá toàn bộ {n} tài khoản.", self._kb_back())
                return
            ok = self.store.accounts.remove(target)
            self.send(chat_id, f"🧹 Đã xoá tài khoản '{target}'." if ok else f"Không tìm thấy tài khoản '{target}'.")
            return
        if low == "reload":
            self.store.accounts.reload()
            self.send(chat_id, f"🔄 Đã nạp lại {len(self.store.accounts.list())} tài khoản từ đĩa.", self._kb_back())
            return
        self.send(chat_id, "Lệnh con không hợp lệ. Dùng: /acc list · /acc add ... · /acc del <tên|all>")
        self.send(chat_id, self._accounts_text(), self._kb_accounts())

    def _add_accounts(self, chat_id: int, body: str) -> None:
        added, errors = self.store.accounts.add_many(body)
        out = [f"✅ Đã thêm {len(added)} tài khoản"]
        for a in added:
            out.append(
                f"+ {a.provider} | {a.name} | proxy={'có' if a.proxy else 'không'} | "
                f"cap={'mặc định' if a.daily_cap is None else a.daily_cap}"
            )
        if errors:
            out.append("Lỗi:")
            out.extend(errors[:15])
        if added and self.engine.running():
            out.append("Engine đang chạy — bấm ⏹ Dừng rồi ▶️ Chạy để nạp tài khoản mới.")
        self.send(chat_id, "\n".join(out), self._kb_back())

    def _cmd_set(self, chat_id: int, arg: str) -> None:
        if not arg:
            self.send(chat_id, self._rules_text(), self._kb_back())
            return
        parts = arg.split(None, 1)
        if len(parts) < 2:
            self.send(chat_id, "Cách dùng: /set <khoá> <giá trị>. Ví dụ: /set workers 6")
            return
        key, value = parts[0].strip().lower(), parts[1].strip()
        if key not in RULES_SPEC:
            self.send(chat_id, f"Khoá '{key}' không tồn tại. Các khoá hợp lệ:\n" + ", ".join(RULES_SPEC.keys()))
            return
        try:
            new_val = self.store.rules.set(key, value)
        except ValueError as e:
            self.send(chat_id, f"⚠ {e}")
            return
        msg_out = f"✅ {key} = {new_val}"
        if key == "mode":
            msg_out += f" (chỉ nhận: {', '.join(VALID_MODES)})"
        if key == "video_mode":
            msg_out += f" (chỉ nhận: {', '.join(VALID_VIDEO_MODES)})"
        if self.engine.running():
            msg_out += "\n⚠ Engine đang chạy — /stop rồi /run để áp dụng."
        self.send(chat_id, msg_out, self._kb_back())

    def _send_report(self, chat_id: int) -> None:
        if self.engine.running():
            tasks = self.engine.tasks_snapshot()
        else:
            tasks = state_as_tasks(self.store)
        st = self.engine.status()
        text = format_report(tasks, st["usage"], self.engine.running())
        self.send(chat_id, text, self._kb_back())

    def _send_csv(self, chat_id: int) -> None:
        try:
            path = self.store.export_csv()
        except Exception as e:  # noqa: BLE001
            self.send(chat_id, f"Không xuất được CSV: {type(e).__name__}: {e}")
            return
        self.send_document(chat_id, path, "📤 CSV tiến độ các mục tiêu")

    def _send_backup(self, chat_id: int) -> None:
        try:
            bundle = self.store.export_bundle()
            path = self.store.dir / f"backup_{dt.datetime.now():%Y%m%d_%H%M%S}.json"
            path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            self.send(chat_id, f"Không tạo được bản sao lưu: {type(e).__name__}: {e}")
            return
        self.send_document(
            chat_id, path,
            "💾 Bản sao lưu: quy tắc + tài khoản + mục tiêu + tiến độ.\nKhôi phục: /restore rồi gửi kèm file này.",
        )

    def _restore_document(self, chat_id: int, doc: dict) -> None:
        if self.engine.running():
            self.send(chat_id, "⏹ Engine đang chạy — bấm nút ⏹ Dừng trước khi khôi phục bản sao lưu.")
            return
        try:
            info = self.call("getFile", {"file_id": doc.get("file_id")}) or {}
            fpath = ((info.get("result") or {}).get("file_path") or "").strip()
            if not fpath:
                self.send(chat_id, "Không tải được file từ Telegram.")
                return
            r = requests.get(f"{self.file_base}/{fpath}", timeout=45)
            r.raise_for_status()
            data = json.loads(r.content.decode("utf-8"))
            msg_out = self.store.import_bundle(data)
            self.send(chat_id, "♻️ Khôi phục xong:\n" + msg_out + "\n\nBấm ▶️ Chạy trên bảng nút để tiếp tục.", self._kb_main())
        except Exception as e:  # noqa: BLE001
            self.send(chat_id, f"♻️ Khôi phục thất bại: {type(e).__name__}: {e}")

    # ================= callback nút bấm =================
    def _on_callback(self, cb: dict) -> None:
        cb_id = cb.get("id") or ""
        user_id = int((cb.get("from") or {}).get("id") or 0)
        msg = cb.get("message") or {}
        chat_id = int((msg.get("chat") or {}).get("id") or 0)
        mid = int(msg.get("message_id") or 0)
        if user_id not in config.ADMIN_IDS:
            self.answer_cb(cb_id, "⛔ Không có quyền")
            print(f"[bot] callback bị từ chối user {user_id}", flush=True)
            return
        data = (cb.get("data") or "").strip()
        try:
            if data == "m:main":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._main_text(), self._kb_main())
            elif data == "m:targets":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._targets_text(), self._kb_targets())
            elif data == "m:accounts":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._accounts_text(), self._kb_accounts())
            elif data == "m:providers":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._providers_text(), self._kb_providers())
            elif data == "m:rules":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._rules_text(), self._kb_rules())
            elif data == "act:add_targets":
                self.answer_cb(cb_id, "Gửi danh sách mục tiêu…")
                self._start_add_targets(chat_id)
            elif data == "act:add_accounts":
                self.answer_cb(cb_id, "Gửi danh sách tài khoản…")
                self._start_add_accounts(chat_id)
            elif data == "act:reset_usage":
                self.answer_cb(cb_id)
                self._ask_reset_usage(chat_id)
            elif data == "act:help":
                self.answer_cb(cb_id)
                self.send(chat_id, self._help_text(), self._reply_kb())
            elif data == "usage:reset_yes":
                tik_core.usage_reset_today("all")
                self.answer_cb(cb_id, "Đã reset hạn mức")
                self.edit(chat_id, mid, "♻️ Đã đặt lại bộ đếm hạn mức hôm nay (tổng + web + tài khoản).", self._kb_back())
            elif data == "usage:reset_no":
                self.answer_cb(cb_id, "Đã huỷ")
                self.edit(chat_id, mid, "Đã huỷ reset hạn mức.", self._kb_back())
            elif data.startswith("cyc:"):
                key = data.split(":", 1)[1]
                rules = self.store.rules.snapshot()
                if key == "mode":
                    opts, cur = VALID_MODES, rules.mode
                elif key == "video_mode":
                    opts, cur = VALID_VIDEO_MODES, rules.video_mode
                elif key == "sync":
                    opts, cur = ("true", "false"), ("true" if rules.sync else "false")
                else:
                    opts, cur = (), ""
                if not opts:
                    self.answer_cb(cb_id, "Khoá lạ")
                else:
                    nxt = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else opts[0]
                    val = self.store.rules.set(key, nxt)
                    self.answer_cb(cb_id, f"✅ {key} = {val}")
                    self.edit(chat_id, mid, self._rules_text(), self._kb_rules())
            elif data.startswith("rule:edit:"):
                key = data.split(":", 2)[2]
                spec = RULES_SPEC.get(key)
                if not spec or spec[0] not in ("int", "float"):
                    self.answer_cb(cb_id, "Khoá này không sửa bằng ô nhập")
                else:
                    kind, lo, hi, _desc = spec
                    cur = getattr(self.store.rules.snapshot(), key)
                    self._pending[chat_id] = {"mode": "rule", "key": key, "expires": time.time() + 600}
                    self.answer_cb(cb_id, f"Nhập {key}")
                    self.send(
                        chat_id,
                        f"✏️ Nhập giá trị mới cho {key} (hiện tại {cur}, khoảng {lo:g}..{hi:g}).\n"
                        "Gửi số trong tin nhắn tiếp theo — bấm nút bất kỳ để huỷ.",
                        self._reply_kb(),
                    )
            elif data == "act:run":
                ok, out = self.engine.start()
                self.answer_cb(cb_id, "▶️ Đang chạy" if ok else "⚠ Không chạy được")
                self.send(chat_id, out, self._kb_main())
            elif data == "act:stop":
                _ok, out = self.engine.stop()
                self.answer_cb(cb_id, "⏹ Đã dừng" if _ok else "Engine đang dừng sẵn")
                self.send(chat_id, out, self._kb_main())
            elif data == "act:status":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._status_text(), self._kb_back())
            elif data == "act:report":
                self.answer_cb(cb_id)
                if self.engine.running():
                    tasks = self.engine.tasks_snapshot()
                else:
                    tasks = state_as_tasks(self.store)
                st = self.engine.status()
                self.send(chat_id, format_report(tasks, st["usage"], self.engine.running()), self._kb_back())
            elif data == "act:logs":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._logs_text(), self._kb_back())
            elif data == "act:csv":
                self.answer_cb(cb_id, "Đang xuất CSV…")
                self._send_csv(chat_id)
            elif data == "act:backup":
                self.answer_cb(cb_id, "Đang tạo bản sao lưu…")
                self._send_backup(chat_id)
            elif data == "act:panel":
                self.answer_cb(cb_id, "Đang lấy thông tin bảng web…")
                self.send(chat_id, self._panel_text(), self._kb_back())
            elif data.startswith("prov:toggle:"):
                prov = data.split(":")[-1]
                try:
                    out = self.store.rules.toggle_provider(prov)
                    self.answer_cb(cb_id, f"Web đang bật: {out}")
                except ValueError as e:
                    self.answer_cb(cb_id, str(e))
                self.edit(chat_id, mid, self._providers_text(), self._kb_providers())
            elif data == "tgt:add":
                self.answer_cb(cb_id, "Gửi danh sách mục tiêu…")
                self._start_add_targets(chat_id)
            elif data == "acc:add":
                self.answer_cb(cb_id, "Gửi danh sách tài khoản…")
                self._start_add_accounts(chat_id)
            elif data.startswith("tgt:del:"):
                h = data.split(":", 2)[2]
                hit = next((raw for raw in self.store.targets.list() if _h(raw) == h), None)
                if hit is None:
                    self.answer_cb(cb_id, "Mục tiêu không còn trong danh sách")
                else:
                    self.store.targets.remove(hit)
                    self.answer_cb(cb_id, f"Đã xoá: {hit[:40]}")
                self.edit(chat_id, mid, self._targets_text(), self._kb_targets())
            elif data.startswith("acc:del:"):
                h = data.split(":", 2)[2]
                hit = next((a.name for a in self.store.accounts.list() if _h(a.name) == h), None)
                if hit is None:
                    self.answer_cb(cb_id, "Tài khoản không còn trong danh sách")
                else:
                    self.store.accounts.remove(hit)
                    self.answer_cb(cb_id, f"Đã xoá tài khoản: {hit}")
                self.edit(chat_id, mid, self._accounts_text(), self._kb_accounts())
            elif data == "tgt:clear":
                self.answer_cb(cb_id)
                kb = {"inline_keyboard": [
                    [{"text": "✅ Xác nhận xoá hết mục tiêu", "callback_data": "tgt:clear_yes"}],
                    [{"text": "⬅️ Huỷ", "callback_data": "m:targets"}],
                ]}
                self.edit(chat_id, mid, "⚠ Bấm xác nhận để xoá TOÀN BỘ mục tiêu khỏi danh sách.", kb)
            elif data == "tgt:clear_yes":
                n = self.store.targets.clear()
                self.answer_cb(cb_id, f"Đã xoá {n} mục tiêu")
                self.edit(chat_id, mid, self._targets_text(), self._kb_targets())
            elif data == "acc:clear":
                self.answer_cb(cb_id)
                kb = {"inline_keyboard": [
                    [{"text": "✅ Xác nhận xoá hết tài khoản", "callback_data": "acc:clear_yes"}],
                    [{"text": "⬅️ Huỷ", "callback_data": "m:accounts"}],
                ]}
                self.edit(chat_id, mid, "⚠ Bấm xác nhận để xoá TOÀN BỘ tài khoản khỏi danh sách.", kb)
            elif data == "acc:clear_yes":
                n = self.store.accounts.clear()
                self.answer_cb(cb_id, f"Đã xoá {n} tài khoản")
                self.edit(chat_id, mid, self._accounts_text(), self._kb_accounts())
            else:
                self.answer_cb(cb_id, "Nút không còn hiệu lực")
        except Exception as e:  # noqa: BLE001
            print(f"[bot] lỗi callback {data}: {type(e).__name__}: {e}", flush=True)
            self.answer_cb(cb_id, f"Lỗi: {type(e).__name__}")
