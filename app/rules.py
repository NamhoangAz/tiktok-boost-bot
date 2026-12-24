"""Quy tắc vận hành — bộ luật dùng chung cho engine, bot Telegram và bảng web.

Mọi giá trị có thể chỉnh qua lệnh /set hoặc bảng web; lưu tại data/settings.json.
"""
from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

VALID_PROVIDERS = ("tikfollowers", "tikfames", "leofame")
VALID_MODES = ("auto", "follow", "like", "view", "like+view")
VALID_VIDEO_MODES = ("like", "view", "like+view")

# key -> (kiểu, min, max, mô tả)
RULES_SPEC: dict[str, tuple[str, float, float, str]] = {
    "mode": ("choice:auto,follow,like,view,like+view", 0, 0, "chế độ cho mục tiêu không ghi tiền tố"),
    "video_mode": ("choice:like,view,like+view", 0, 0, "chế độ cho link video không ghi tiền tố"),
    "providers": ("list", 0, 0, "web bật (tikfollowers,tikfames,leofame)"),
    "workers": ("int", 1, 64, "số luồng worker tối đa (mặc định 8)"),
    "concurrency": ("int", 1, 16, "số request song song mỗi web (mặc định 2)"),
    "pace": ("float", 0.05, 30, "giây giãn cách giữa 2 lần gửi cùng web (mặc định 1.5)"),
    "amount": ("int", 0, 200, "số lượng mỗi lần gửi (0 = server tự chọn)"),
    "cooldown_sec": ("int", 60, 86400, "giây chờ sau khi gửi xong/cooldown (mặc định 900)"),
    "sync": ("bool", 0, 0, "xuất phát đồng loạt (true/false)"),
    "max_targets": ("int", 1, 500, "tối đa số mục tiêu trong danh sách"),
    "account_daily_cap": ("int", 0, 100000, "hạn mức /api/process mỗi tài khoản mỗi ngày (0 = không giới hạn)"),
    "provider_daily_cap": ("int", 0, 100000, "hạn mức /api/process mỗi web mỗi ngày (0 = không giới hạn)"),
    "global_daily_cap": ("int", 0, 100000, "hạn mức tổng mọi web mỗi ngày (0 = không giới hạn)"),
}

RULES_HINTS = {
    "amount": "vài ví dụ: follow 5, like 5, view 100–200 (0 = server tự chọn)",
    "workers": "Render free yếu: nên 6–12",
    "concurrency": "1 IP nên 1–2",
    "pace": "1 IP nên 1.5–3.0 giây/lần",
}


@dataclass
class Rules:
    mode: str = "auto"
    video_mode: str = "like"
    providers: list[str] = field(default_factory=lambda: ["tikfollowers", "tikfames", "leofame"])
    workers: int = 8
    concurrency: int = 2
    pace: float = 1.5
    amount: int = 0
    cooldown_sec: int = 900
    sync: bool = True
    max_targets: int = 50
    account_daily_cap: int = 150
    provider_daily_cap: int = 300
    global_daily_cap: int = 600

    # ---------- nạp / lưu ----------
    @classmethod
    def from_dict(cls, data: dict) -> "Rules":
        r = cls()
        for k in RULES_SPEC:
            if k in data:
                try:
                    r._assign(k, data[k], strict=False)
                except ValueError:
                    pass
        return r

    @classmethod
    def load(cls, path: Path) -> "Rules":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return cls.from_dict(data)
        except Exception:
            pass
        return cls()

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: Path) -> None:
        p = Path(path)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    # ---------- đọc / ghi giá trị có kiểm tra ----------
    def _assign(self, key: str, value, strict: bool = True) -> str:
        if key not in RULES_SPEC:
            raise ValueError(f"khoá không tồn tại: {key}. Xem /rules để biết các khoá hợp lệ")
        kind, lo, hi, _ = RULES_SPEC[key]
        if kind.startswith("choice:"):
            opts = kind.split(":", 1)[1].split(",")
            val = str(value).strip().lower()
            if val not in opts:
                raise ValueError(f"{key} chỉ nhận: {', '.join(opts)}")
            setattr(self, key, val)
            return val
        if kind == "list":
            raw = value if isinstance(value, list) else str(value).split(",")
            items: list[str] = []
            for x in raw:
                p = str(x).strip().lower()
                if not p:
                    continue
                if p not in VALID_PROVIDERS:
                    raise ValueError(f"web không hợp lệ: {p} (chỉ nhận {', '.join(VALID_PROVIDERS)})")
                if p not in items:
                    items.append(p)
            if not items:
                raise ValueError("phải bật ít nhất 1 web")
            self.providers = items
            return ",".join(items)
        if kind == "bool":
            if isinstance(value, bool):
                b = value
            else:
                s = str(value).strip().lower()
                if s in ("1", "true", "on", "yes", "co", "có", "bat", "bật"):
                    b = True
                elif s in ("0", "false", "off", "no", "khong", "không", "tat", "tắt"):
                    b = False
                else:
                    raise ValueError(f"{key} chỉ nhận true/false (on/off)")
            setattr(self, key, b)
            return "true" if b else "false"
        # int / float
        try:
            num = float(value) if kind == "float" else int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError(f"{key} phải là số")
        if num < lo or (hi and num > hi):
            raise ValueError(f"{key} phải trong khoảng {lo:g}..{hi:g}")
        setattr(self, key, float(num) if kind == "float" else int(num))
        return f"{num:g}"

    def set_value(self, key: str, value) -> str:
        return self._assign(key, value, strict=True)

    def describe(self) -> str:
        d = self  # ngắn gọn
        lines = [
            f"mode={d.mode}  video_mode={d.video_mode}",
            f"providers={','.join(d.providers)}",
            f"workers={d.workers}  concurrency={d.concurrency}  pace={d.pace:g}s",
            f"amount={d.amount}  cooldown={d.cooldown_sec}s  sync={'true' if d.sync else 'false'}",
            f"max_targets={d.max_targets}",
            f"account_daily_cap={d.account_daily_cap}  provider_daily_cap={d.provider_daily_cap}  global_daily_cap={d.global_daily_cap}",
        ]
        return "\n".join(lines)


class RuleHolder:
    """Bọc Rules với khoá luồng + tự lưu file khi thay đổi."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._rules = Rules.load(self.path)

    def snapshot(self) -> Rules:
        with self._lock:
            r = self._rules
            return Rules(**{**r.to_dict(), "providers": list(r.providers)})

    def set(self, key: str, value) -> str:
        with self._lock:
            out = self._rules.set_value(key, value)
            self._rules.save(self.path)
            return out

    def toggle_provider(self, provider: str) -> str:
        p = (provider or "").strip().lower()
        if p not in VALID_PROVIDERS:
            raise ValueError("web không hợp lệ")
        with self._lock:
            cur = list(self._rules.providers)
            if p in cur:
                if len(cur) == 1:
                    raise ValueError("phải bật ít nhất 1 web")
                cur.remove(p)
            else:
                cur.append(p)
            self._rules.providers = [x for x in VALID_PROVIDERS if x in cur]
            self._rules.save(self.path)
            return ",".join(self._rules.providers)
