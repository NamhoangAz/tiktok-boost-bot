"""Bot Telegram — cổng điều khiển chính.

- Admin (ADMIN_IDS) luôn dùng được.
- Người lạ nhắn bot → bot gửi yêu cầu cho admin kèm nút Duyệt / Từ chối.
- Admin duyệt qua nút 👥 Người dùng (hoặc /users), có thể thu hồi quyền.

Chức năng: Mục tiêu + Tài khoản + Quy tắc/Web → Chạy/Dừng → Trạng thái → Báo cáo.
Không giới hạn hạn mức ngày / số mục tiêu.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import random
import re
import time
import unicodedata

import requests

from . import config
from .engine import BoostEngine, format_report, state_as_tasks
from .rules import RULES_SPEC, VALID_MODES, VALID_VIDEO_MODES
from .store import Store
from .targets import kinds_for, providers_for_kind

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
    "users": "👥 Người dùng",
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
    "users": ("nguoi dung", "users", "user", "duyet"),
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


def _dmhm(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%d/%m %H:%M")


class TelegramBot:
    def __init__(self, token: str, store: Store, engine: BoostEngine):
        self.token = (token or "").strip()
        self.base = f"{TG_API}/bot{self.token}"
        self.store = store
        self.engine = engine
        self._session = requests.Session()
        # Bỏ proxy env (vd HTTP_PROXY=127.0.0.1:42987) — proxy tạm trên máy làm getUpdates ReadTimeout.
        self._session.trust_env = False
        self._stop = False
        self._pending: dict[int, dict] = {}   # chat_id -> {"mode": "targets"|"accounts"|"rule", "key": ..., "expires": ts}
        self._last_log: dict[str, float] = {}

    # ================= Bot API cơ bản =================
    def _redact(self, text: str) -> str:
        s = str(text)
        if self.token:
            s = s.replace(self.token, "<BOT_TOKEN>")
        return s

    def _log(self, key: str, msg: str, interval: float = 30.0) -> None:
        now = time.time()
        if interval > 0 and now - self._last_log.get(key, 0.0) < interval:
            return
        self._last_log[key] = now
        print(self._redact(msg), flush=True)

    @staticmethod
    def _tmo(timeout: float | tuple[float, float]) -> tuple[float, float]:
        if isinstance(timeout, (tuple, list)) and len(timeout) == 2:
            return float(timeout[0]), float(timeout[1])
        t = float(timeout)
        return min(8.0, t), max(t, 5.0)

    def call(
        self,
        method: str,
        payload: dict | None = None,
        timeout: float | tuple[float, float] = (6.0, 20.0),
    ) -> dict | None:
        if not self.token:
            return None
        try:
            r = self._session.post(f"{self.base}/{method}", json=payload or {}, timeout=self._tmo(timeout))
            return r.json()
        except Exception as e:  # noqa: BLE001
            self._log(f"call:{method}", f"[bot] lỗi gọi {method}: {type(e).__name__}: {e}", 30.0)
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
        self.call("deleteMyCommands", {})   # tắt gợi ý lệnh khi gõ "/" — chỉ dùng bảng nút
        self.call("deleteWebhook", {"drop_pending_updates": False})   # chỉ poll, tránh webhook cũ chặn getUpdates
        me = self.call("getMe") or {}
        uname = (me.get("result") or {}).get("username", "?")
        print(f"[bot] @{uname} online · admin={config.ADMIN_IDS}", flush=True)
        offset = 0
        fails = 0
        while not self._stop:
            try:
                res = self.call(
                    "getUpdates",
                    {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                    timeout=(8.0, 40.0),
                )
                if not res or not res.get("ok"):
                    fails += 1
                    code = (res or {}).get("error_code") or "?"
                    desc = self._redact(str((res or {}).get("description") or "không có phản hồi"))
                    if code == 409:
                        delay = min(20.0, 4.0 + fails) + random.uniform(0.0, 1.5)
                        self._log("poll:409", f"[bot] getUpdates 409 (trùng poller cùng token?): {desc} — thử lại sau {delay:.0f}s", 45.0)
                    elif code == 401:
                        delay = 60.0
                        self._log("poll:401", f"[bot] getUpdates 401 (BOT_TOKEN sai?): {desc}", 60.0)
                    elif code == 502 or code == 503 or code == 504:
                        delay = min(20.0, 2.0 + fails * 1.5) + random.uniform(0.0, 1.0)
                        self._log(f"poll:{code}", f"[bot] Telegram {code}: {desc} — thử lại sau {delay:.0f}s", 20.0)
                    else:
                        delay = min(30.0, 1.5 * (1.6 ** min(fails, 6))) + random.uniform(0.0, 0.8)
                        self._log(f"poll:{code}", f"[bot] getUpdates lỗi {code}: {desc} — thử lại sau {delay:.0f}s (lần {fails})", 15.0)
                    time.sleep(delay)
                    continue
                if fails:
                    self._log("poll:recovered", f"[bot] Telegram ổn định lại sau {fails} lần lỗi", 0.0)
                    fails = 0
                for upd in res.get("result") or []:
                    offset = max(offset, int(upd.get("update_id", 0)) + 1)
                    try:
                        if "message" in upd:
                            self._on_message(upd["message"])
                        elif "callback_query" in upd:
                            self._on_callback(upd["callback_query"])
                    except Exception as e:  # noqa: BLE001
                        self._log("update:err", f"[bot] lỗi xử lý update: {type(e).__name__}: {e}", 5.0)
            except Exception as e:  # noqa: BLE001
                fails += 1
                delay = min(15.0, 1.5 * (1.5 ** min(fails, 5))) + random.uniform(0.0, 0.5)
                self._log("poll:loop", f"[bot] vòng polling lỗi: {type(e).__name__}: {e} — thử lại sau {delay:.0f}s", 20.0)
                time.sleep(delay)

    # ================= quyền truy cập =================
    @staticmethod
    def _is_admin(user_id: int) -> bool:
        return user_id in config.ADMIN_IDS

    def _is_allowed(self, user_id: int) -> bool:
        return self._is_admin(user_id) or self.store.users.is_approved(user_id)

    @staticmethod
    def _user_label(rec: dict) -> str:
        name = rec.get("name") or "?"
        un = rec.get("username") or ""
        return f"{name}" + (f" (@{un})" if un else "") + f" — {rec.get('id')}"

    def _handle_access_request(self, chat_id: int, user_id: int, msg: dict) -> None:
        frm = msg.get("from") or {}
        name = " ".join(x for x in (frm.get("first_name"), frm.get("last_name")) if x).strip() or "?"
        username = (frm.get("username") or "").strip()
        outcome = self.store.users.request(user_id, name, username, chat_id)
        if outcome == "new":
            self.send(chat_id, "⏳ Đã gửi yêu cầu truy cập tới admin. Chờ được duyệt rồi bấm /start nhé.")
            label = f"{name}" + (f" (@{username})" if username else "") + f"\n🆔 {user_id}"
            kb = {"inline_keyboard": [[
                {"text": "✅ Duyệt", "callback_data": f"usr:ok:{user_id}"},
                {"text": "❌ Từ chối", "callback_data": f"usr:no:{user_id}"},
            ]]}
            for admin_id in config.ADMIN_IDS:
                if admin_id != user_id:
                    self.send(admin_id, f"🔔 YÊU CẦU TRUY CẬP MỚI\n👤 {label}", kb)
        elif outcome == "pending":
            self.send(chat_id, "⏳ Yêu cầu của bạn đang chờ admin duyệt.")
        elif outcome == "rejected":
            self.send(chat_id, "❌ Yêu cầu của bạn đã bị từ chối. Thử lại sau ít phút.")
        elif outcome == "approved":
            self.send(chat_id, "✅ Bạn đã được duyệt — bấm /start để dùng bot.", self._reply_kb(chat_id))

    # ================= bàn phím / màn hình =================
    def _reply_kb(self, chat_id: int | None = None) -> dict:
        """Bảng nút cố định dưới ô nhập. Nút Người dùng chỉ hiện với admin."""
        rows = [
            [BTN["run"], BTN["stop"]],
            [BTN["status"], BTN["report"]],
            [BTN["targets"], BTN["accounts"]],
            [BTN["add_targets"], BTN["add_accounts"]],
            [BTN["rules"], BTN["providers"]],
        ]
        if chat_id is None or chat_id in config.ADMIN_IDS:
            rows.append([BTN["users"], BTN["help"]])
        else:
            rows.append([BTN["help"]])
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
            "Không giới hạn hạn mức ngày / số mục tiêu.\n"
            "Bảng nút bên dưới luôn hiện — chỉ cần bấm nút:\n"
            "➕ Thêm mục tiêu / ➕ Thêm tài khoản → ▶️ Chạy → 📊 Trạng thái → 📈 Báo cáo."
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
        lines.append(f"📦 Hôm nay ({usage['day']}): {usage['global']:,} request · không giới hạn")
        lines.append("")
        lines.append("🧩 Web:")
        for p in st["providers"]:
            mark = "🟢" if p["enabled"] else "⚪"
            extra = ""
            if p["paused_until"] > now:
                extra = f" · ⏸ tới {_hhmmss(p['paused_until'])}"
                if p["paused_reason"]:
                    extra += f" ({p['paused_reason'][:60]})"
            lines.append(f"{mark} {p['name']}: {p['used']} request hôm nay · {p['accounts']} tk{extra}")
        tasks = st["tasks"]
        if tasks:
            lines.append("")
            lines.append(f"📋 Task (hiện {min(15, len(tasks))}/{len(tasks)}):")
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
            f"🎯 MỤC TIÊU ({len(items)}) — không giới hạn",
            "Mỗi dòng 1 mục tiêu. Bấm ➕ Thêm mục tiêu (hoặc /add @username):",
            "/add @username",
            "/add like:https://www.tiktok.com/@user/video/7412345678901234567",
            "/add view:7412345678901234567",
            "/add both:<link video>",
            "",
        ]
        if not items:
            lines.append("(danh sách trống)")
        for i, raw in enumerate(items, 1):
            kinds = kinds_for(raw, rules)
            ok = any(providers_for_kind(k, rules) for k in kinds)
            tags = "+".join(k.upper() for k in kinds)
            flag = "" if ok else "  ⚠ chưa có web bật hỗ trợ"
            lines.append(f"{i}. [{tags}] {raw[:80]}{flag}")
        lines.append("")
        lines.append("Nút ❌ bên dưới xoá nhanh 20 mục đầu · /del <nội dung> · /del #<số> · /del all")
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
        usage = self.engine.status()["usage"]
        usage_acc = usage.get("accounts") or {}
        lines = [
            f"👤 TÀI KHOẢN ({len(accs)})",
            "Mỗi tài khoản 1 dòng: provider|tên|token|cookie|proxy",
            "Thêm: bấm ➕ Thêm tài khoản (gửi nhiều dòng để thêm hàng loạt)",
            "Xoá: bấm nút ❌ bên dưới · /acc del <tên> · /acc del all",
            "",
        ]
        if not accs:
            lines.append("(chưa có tài khoản — mỗi web bật sẽ tự dùng 1 phiên ẩn danh)")
        else:
            for a in accs:
                used = int(usage_acc.get(a.usage_key, 0))
                dots = []
                if a.proxy:
                    dots.append("proxy")
                if a.token:
                    dots.append("token")
                if a.cookie:
                    dots.append("cookie")
                more = (" · " + ",".join(dots)) if dots else ""
                lines.append(f"• {a.provider} | {a.name}: {used} request hôm nay{more}")
        lines.append("")
        lines.append("Ví dụ:")
        lines.append("tikfollowers|tk1|||http://user:pass@1.2.3.4:8000")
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
        numeric = ("workers", "concurrency", "pace", "amount", "cooldown_sec")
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
                f"{p['used']} request hôm nay{extra}"
            )
        lines.append("")
        lines.append("Bấm nút bên dưới để bật/tắt web. Đổi web cần ⏹ Dừng rồi ▶️ Chạy để áp dụng.")
        return "\n".join(lines)

    def _kb_providers(self) -> dict:
        st = self.engine.status()
        rows = []
        for p in st["providers"]:
            mark = "🟢" if p["enabled"] else "⚪"
            rows.append([{"text": f"{mark} {p['name']}", "callback_data": f"prov:toggle:{p['id']}"}])
        rows.append([{"text": "⬅️ Menu", "callback_data": "m:main"}])
        return {"inline_keyboard": rows}

    def _users_text(self) -> str:
        pending = self.store.users.pending_list()
        approved = self.store.users.approved_list()
        lines = [
            "👥 NGƯỜI DÙNG BOT",
            "Admin (luôn có quyền): " + ", ".join(str(x) for x in config.ADMIN_IDS),
            "",
            f"⏳ Chờ duyệt ({len(pending)}):",
        ]
        if pending:
            for rec in pending:
                lines.append(f"• {self._user_label(rec)} · từ {_dmhm(float(rec.get('at') or 0))}")
        else:
            lines.append("(không có)")
        lines.append("")
        lines.append(f"✅ Đã duyệt ({len(approved)}):")
        if approved:
            for rec in approved:
                lines.append(f"• {self._user_label(rec)} · từ {_dmhm(float(rec.get('since') or 0))}")
        else:
            lines.append("(chưa duyệt ai)")
        lines.append("")
        lines.append("Bấm ✅ Duyệt / ❌ Từ chối cho người chờ · 🚫 Thu hồi để chặn lại.")
        return "\n".join(lines)

    def _kb_users(self) -> dict:
        rows = []
        for rec in self.store.users.pending_list():
            uid = rec["id"]
            short = (rec.get("name") or "?")[:16]
            rows.append([
                {"text": f"✅ Duyệt {short}", "callback_data": f"usr:ok:{uid}"},
                {"text": "❌ Từ chối", "callback_data": f"usr:no:{uid}"},
            ])
        for rec in self.store.users.approved_list():
            uid = rec["id"]
            short = (rec.get("name") or "?")[:14]
            rows.append([{"text": f"🚫 Thu hồi {short} ({uid})", "callback_data": f"usr:rv:{uid}"}])
        rows.append([{"text": "🔄 Tải lại", "callback_data": "m:users"},
                     {"text": "⬅️ Menu", "callback_data": "m:main"}])
        return {"inline_keyboard": rows}

    def _help_text(self) -> str:
        return (
            "🤖 HƯỚNG DẪN — TIKTOK BOOST BOT\n\n"
            "BẢNG NÚT BÊN DƯỚI LUÔN HIỆN — CHỈ CẦN BẤM, KHÔNG CẦN GÕ LỆNH:\n"
            " ▶️ Chạy · ⏹ Dừng · 📊 Trạng thái · 📈 Báo cáo\n"
            " 🎯 Mục tiêu · 👤 Tài khoản · ➕ Thêm mục tiêu · ➕ Thêm tài khoản\n"
            " ⚙️ Quy tắc (bấm nút để đổi) · 🧩 Web (bật/tắt) · 👥 Người dùng (admin) · ❓ Hướng dẫn\n\n"
            "1) MỤC TIÊU — bấm ➕ Thêm mục tiêu rồi gửi mỗi dòng 1 mục tiêu:\n"
            " @username\n"
            " like:https://www.tiktok.com/@user/video/7412345678901234567\n"
            " view:7412345678901234567\n"
            " both:<link video>  (Like + View)\n"
            " Không giới hạn số mục tiêu. /add @username · /list để xem; nút ❌ xoá 20 mục đầu,\n"
            " hoặc /del <nội dung> · /del #<số> · /del all.\n\n"
            "2) TÀI KHOẢN — bấm ➕ Thêm tài khoản rồi gửi mỗi dòng 1 tài khoản:\n"
            " provider|tên|token|cookie|proxy\n"
            " tikfollowers|tk1|||http://user:pass@ip:port\n"
            " tikfames|tk2\n"
            " Bấm 👤 Tài khoản để xem; nút ❌ xoá từng acc, 🧹 Xoá tất cả.\n"
            " Lệnh nhanh: /acc add ... · /acc list · /acc del <tên|all>\n\n"
            "3) QUY TẮC — bấm ⚙️ Quy tắc:\n"
            " • Nút 🔁 mode / video_mode / sync: bấm để xoay vòng giá trị.\n"
            " • Nút ✏️ workers, concurrency, pace, amount, cooldown_sec: bấm rồi gửi số mới.\n"
            " • Nút 🧩 Web: bật/tắt từng web.\n"
            " Lệnh nhanh: /rules · /set <khoá> <giá trị> · /providers\n\n"
            "4) NGƯỜI DÙNG — admin bấm 👥 Người dùng:\n"
            " • Người lạ nhắn bot sẽ hiện yêu cầu kèm nút ✅ Duyệt / ❌ Từ chối.\n"
            " • Người được duyệt dùng bot bình thường; admin có thể 🚫 Thu hồi bất cứ lúc nào.\n\n"
            "5) VẬN HÀNH — không giới hạn hạn mức ngày:\n"
            " ▶️ Chạy / ⏹ Dừng · 📊 Trạng thái · 📈 Báo cáo.\n"
            " • Server báo daily_limit/cooldown/429 → engine tự chờ đúng hẹn rồi chạy tiếp.\n"
            " • 5xx/timeout liên tiếp → tự giãn nhịp; mục tiêu lỗi quá nhiều tự bỏ qua.\n"
            " • Đổi quy tắc/web/tài khoản khi đang chạy: ⏹ Dừng rồi ▶️ Chạy.\n"
            " • Bot chạy nền 24/24 trên máy hoặc Render (xem README)."
        )

    # ================= xử lý tin nhắn =================
    def _on_message(self, msg: dict) -> None:
        chat_id = int(msg["chat"]["id"])
        user_id = int((msg.get("from") or {}).get("id") or 0)
        if not self._is_allowed(user_id):
            print(f"[bot] yêu cầu truy cập user {user_id} tại chat {chat_id}", flush=True)
            self._handle_access_request(chat_id, user_id, msg)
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
            self._on_command(chat_id, cmd, arg, user_id)
            return

        # 2) Nút bấm trên bảng (ReplyKeyboard gửi nhãn nút về như tin nhắn)
        key = self._button_key(text)
        if key:
            self._pending.pop(chat_id, None)
            self._on_action(chat_id, key, user_id)
            return

        # 3) Đang chờ nhập liệu (thêm mục tiêu / tài khoản / giá trị quy tắc)
        pend = self._pending.get(chat_id)
        if pend:
            if pend.get("expires", 0) < time.time():
                self._pending.pop(chat_id, None)
                self.send(chat_id, "⌛ Phiên nhập đã hết hạn. Bấm lại nút để thao tác.", self._reply_kb(chat_id))
                return
            self._on_input(chat_id, pend, text)
            return

        # 4) Văn bản lạ
        self.send(chat_id, "Bấm nút trên bảng điều khiển bên dưới để thao tác (hoặc /menu).", self._reply_kb(chat_id))

    def _on_command(self, chat_id: int, cmd: str, arg: str, user_id: int = 0) -> None:
        if cmd in ("/start", "/menu"):
            self.send(chat_id, self._main_text(), self._reply_kb(chat_id))
        elif cmd == "/help":
            self.send(chat_id, self._help_text(), self._reply_kb(chat_id))
        elif cmd == "/run":
            self._on_action(chat_id, "run", user_id)
        elif cmd == "/stop":
            self._on_action(chat_id, "stop", user_id)
        elif cmd == "/status":
            self._on_action(chat_id, "status", user_id)
        elif cmd == "/report":
            self._on_action(chat_id, "report", user_id)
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
        elif cmd == "/users":
            if not self._is_admin(user_id):
                self.send(chat_id, "⛔ Chỉ admin quản lý người dùng.", self._reply_kb(chat_id))
            else:
                self.send(chat_id, self._users_text(), self._kb_users())
        else:
            self.send(chat_id, "Không hiểu lệnh này. Bấm /menu hoặc nút ❓ Hướng dẫn.", self._reply_kb(chat_id))

    def _on_action(self, chat_id: int, key: str, user_id: int = 0) -> None:
        if key == "run":
            _ok, out = self.engine.start()
            self.send(chat_id, out, self._reply_kb(chat_id))
        elif key == "stop":
            _ok, out = self.engine.stop()
            self.send(chat_id, out, self._reply_kb(chat_id))
        elif key == "status":
            self.send(chat_id, self._status_text(), self._reply_kb(chat_id))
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
        elif key == "users":
            if not self._is_admin(user_id):
                self.send(chat_id, "⛔ Chỉ admin quản lý người dùng.", self._reply_kb(chat_id))
            else:
                self.send(chat_id, self._users_text(), self._kb_users())
        elif key == "help":
            self.send(chat_id, self._help_text(), self._reply_kb(chat_id))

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
            "Không giới hạn số mục tiêu. Bấm nút bất kỳ trên bảng để huỷ.",
            self._reply_kb(chat_id),
        )

    def _start_add_accounts(self, chat_id: int) -> None:
        self._pending[chat_id] = {"mode": "accounts", "expires": time.time() + 600}
        self.send(
            chat_id,
            "➕ THÊM TÀI KHOẢN\n"
            "Gửi tin nhắn tiếp theo, mỗi dòng 1 tài khoản:\n"
            " provider|tên|token|cookie|proxy\n"
            " tikfollowers|tk1|||http://user:pass@1.2.3.4:8000\n"
            " tikfames|tk2\n"
            " leofame|leo1|||http://user:pass@5.6.7.8:8000\n\n"
            "Bấm nút bất kỳ trên bảng để huỷ.",
            self._reply_kb(chat_id),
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
                self.send(chat_id, f"⚠ {e}\nGửi lại giá trị khác, hoặc bấm nút bất kỳ để huỷ.", self._reply_kb(chat_id))
                pend["expires"] = time.time() + 600
                self._pending[chat_id] = pend
                return
            self._pending.pop(chat_id, None)
            out = f"✅ {key} = {val}"
            if self.engine.running():
                out += "\n⚠ Engine đang chạy — bấm ⏹ Dừng rồi ▶️ Chạy để áp dụng."
            self.send(chat_id, out, self._reply_kb(chat_id))
            self.send(chat_id, self._rules_text(), self._kb_rules())
        else:
            self._pending.pop(chat_id, None)

    def _cmd_add(self, chat_id: int, arg: str) -> None:
        if not arg:
            self._start_add_targets(chat_id)
            return
        rules = self.store.rules.snapshot()
        added, skipped, errors = self.store.targets.add_many(arg)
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
        _n, msg_out = self.store.targets.remove(arg)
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
                "Mỗi tài khoản 1 dòng: provider|tên|token|cookie|proxy\n\n"
                "Ví dụ:\n"
                "/acc add tikfollowers|tk1|||http://user:pass@1.2.3.4:8000\n"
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
        self.send(chat_id, "Lệnh con không hợp lệ. Dùng: /acc list · /acc add ... · /acc del <tên|all>")
        self.send(chat_id, self._accounts_text(), self._kb_accounts())

    def _add_accounts(self, chat_id: int, body: str) -> None:
        added, errors = self.store.accounts.add_many(body)
        out = [f"✅ Đã thêm {len(added)} tài khoản"]
        for a in added:
            out.append(
                f"+ {a.provider} | {a.name} | proxy={'có' if a.proxy else 'không'} | "
                f"token={'có' if a.token else 'không'} | cookie={'có' if a.cookie else 'không'}"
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

    # ================= callback nút bấm =================
    def _on_callback(self, cb: dict) -> None:
        cb_id = cb.get("id") or ""
        user_id = int((cb.get("from") or {}).get("id") or 0)
        msg = cb.get("message") or {}
        chat_id = int((msg.get("chat") or {}).get("id") or 0)
        mid = int(msg.get("message_id") or 0)
        if not self._is_allowed(user_id):
            self.answer_cb(cb_id, "⛔ Chưa được duyệt")
            print(f"[bot] callback bị từ chối user {user_id}", flush=True)
            return
        data = (cb.get("data") or "").strip()
        if (data == "m:users" or data.startswith("usr:")) and not self._is_admin(user_id):
            self.answer_cb(cb_id, "⛔ Chỉ admin quản lý người dùng")
            return
        try:
            if data == "m:main":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._main_text(), {"inline_keyboard": []})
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
            elif data == "m:users":
                self.answer_cb(cb_id)
                self.edit(chat_id, mid, self._users_text(), self._kb_users())
            elif data == "act:add_targets":
                self.answer_cb(cb_id, "Gửi danh sách mục tiêu…")
                self._start_add_targets(chat_id)
            elif data == "act:add_accounts":
                self.answer_cb(cb_id, "Gửi danh sách tài khoản…")
                self._start_add_accounts(chat_id)
            elif data == "act:help":
                self.answer_cb(cb_id)
                self.send(chat_id, self._help_text(), self._reply_kb(chat_id))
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
                        self._reply_kb(chat_id),
                    )
            elif data == "act:run":
                ok, out = self.engine.start()
                self.answer_cb(cb_id, "▶️ Đang chạy" if ok else "⚠ Không chạy được")
                self.send(chat_id, out, self._reply_kb(chat_id))
            elif data == "act:stop":
                _ok, out = self.engine.stop()
                self.answer_cb(cb_id, "⏹ Đã dừng" if _ok else "Engine đang dừng sẵn")
                self.send(chat_id, out, self._reply_kb(chat_id))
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
            elif data.startswith("usr:"):
                self._on_user_callback(cb_id, data, chat_id, mid)
            else:
                self.answer_cb(cb_id, "Nút không còn hiệu lực")
        except Exception as e:  # noqa: BLE001
            print(f"[bot] lỗi callback {data}: {type(e).__name__}: {e}", flush=True)
            self.answer_cb(cb_id, f"Lỗi: {type(e).__name__}")

    @staticmethod
    def _cb_uid(data: str) -> int:
        try:
            return int(data.split(":")[2])
        except (ValueError, IndexError):
            return 0

    def _notify_user(self, rec: dict, text: str, with_kb: bool = False) -> None:
        target = int(rec.get("chat_id") or rec.get("id") or 0)
        if not target:
            return
        self.send(target, text, self._reply_kb(target) if with_kb else None)

    def _on_user_callback(self, cb_id: str, data: str, chat_id: int, mid: int) -> None:
        uid = self._cb_uid(data)
        if data.startswith("usr:ok:"):
            rec = self.store.users.approve(uid)
            if not rec:
                self.answer_cb(cb_id, "Người dùng không còn chờ duyệt")
            else:
                self.answer_cb(cb_id, f"Đã duyệt {uid}")
                self._notify_user(
                    rec,
                    "✅ Admin đã duyệt quyền truy cập của bạn.\nBấm /start để dùng bot.",
                    with_kb=True,
                )
            self.edit(chat_id, mid, self._users_text(), self._kb_users())
        elif data.startswith("usr:no:"):
            rec = self.store.users.deny(uid)
            if not rec:
                self.answer_cb(cb_id, "Người dùng không còn chờ duyệt")
            else:
                self.answer_cb(cb_id, f"Đã từ chối {uid}")
                self._notify_user(rec, "❌ Yêu cầu truy cập bot của bạn đã bị từ chối.")
            self.edit(chat_id, mid, self._users_text(), self._kb_users())
        elif data.startswith("usr:rv:"):
            rec = self.store.users.approved_record(uid)
            if not rec:
                self.answer_cb(cb_id, "Người dùng không còn trong danh sách")
                self.edit(chat_id, mid, self._users_text(), self._kb_users())
                return
            self.answer_cb(cb_id)
            kb = {"inline_keyboard": [
                [{"text": "✅ Xác nhận thu hồi quyền", "callback_data": f"usr:rvyes:{uid}"}],
                [{"text": "⬅️ Huỷ", "callback_data": "m:users"}],
            ]}
            self.edit(
                chat_id, mid,
                f"⚠ Thu hồi quyền truy cập của {self._user_label(rec)}?\nNgười này sẽ không dùng được bot nữa.",
                kb,
            )
        elif data.startswith("usr:rvyes:"):
            rec = self.store.users.revoke(uid)
            if not rec:
                self.answer_cb(cb_id, "Người dùng không còn trong danh sách")
            else:
                self.answer_cb(cb_id, f"Đã thu hồi quyền của {uid}")
                self._notify_user(rec, "⛔ Quyền truy cập bot của bạn đã bị thu hồi.")
            self.edit(chat_id, mid, self._users_text(), self._kb_users())
        else:
            self.answer_cb(cb_id, "Nút không còn hiệu lực")
