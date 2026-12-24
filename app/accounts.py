"""Sổ tài khoản — MỖI TÀI KHOẢN LÀ MỘT DÒNG trong data/accounts.txt.

Định dạng 1 dòng (các trường phân tách bằng dấu |):
    provider|tên|token|cookie|proxy|hạn_mức_ngày

- provider : tikfollowers | tikfames | leofame
- tên      : duy nhất toàn cục, [a-z0-9][a-z0-9._-]{0,23}
- token    : x-request-token (tuỳ chọn, trống = server tự cấp)
- cookie   : cookie phiên (tuỳ chọn)
- proxy    : http://user:pass@host:port | user:pass@host:port | host:port (tuỳ chọn)
- hạn mức  : số request /api/process mỗi ngày cho riêng tài khoản này
             (trống = dùng quy tắc chung account_daily_cap, 0 = không giới hạn)

Rút gọn được: `provider|tên` là đủ cho một tài khoản mới.
Dòng bắt đầu bằng # là ghi chú, bị bỏ qua khi nạp.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path

VALID_PROVIDERS = ("tikfollowers", "tikfames", "leofame")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,23}$")

HEADER = """# Mỗi tài khoản là một dòng:
# provider|ten|token|cookie|proxy|han_muc_ngay
# provider: tikfollowers | tikfames | leofame
# Vi du:
# tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100
# leofame|leo1
"""


def normalize_proxy(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if "://" in s:
        return s
    parts = s.split(":")
    if len(parts) == 4 and "@" not in s:
        host, port, user, pwd = parts
        return f"http://{user}:{pwd}@{host}:{port}"
    return f"http://{s}"


@dataclass
class Account:
    provider: str
    name: str
    token: str = ""
    cookie: str = ""
    proxy: str = ""
    daily_cap: int | None = None  # None = theo quy tắc chung, 0 = không giới hạn

    @property
    def usage_key(self) -> str:
        """Khoá đếm sử dụng/ngày của tài khoản (duy nhất toàn cục)."""
        return f"{self.provider}:{self.name}"

    def to_line(self) -> str:
        cap = "" if self.daily_cap is None else str(int(self.daily_cap))
        return "|".join([self.provider, self.name, self.token, self.cookie, self.proxy, cap]).rstrip("|")


def parse_account_line(line: str) -> Account:
    raw = (line or "").strip()
    if not raw or raw.startswith("#"):
        raise ValueError("dòng trống/ghi chú")
    parts = raw.split("|", 5)
    if len(parts) < 2:
        raise ValueError("cần tối thiểu provider|tên (các trường ngăn bằng dấu |)")
    provider = parts[0].strip().lower()
    if provider not in VALID_PROVIDERS:
        raise ValueError(f"provider không hợp lệ: {provider or '(trống)'} (chỉ nhận {', '.join(VALID_PROVIDERS)})")
    name = parts[1].strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("tên tài khoản phải là [a-z0-9._-], bắt đầu bằng chữ/số, tối đa 24 ký tự")
    token = parts[2].strip() if len(parts) > 2 else ""
    cookie = parts[3].strip() if len(parts) > 3 else ""
    proxy = normalize_proxy(parts[4].strip() if len(parts) > 4 else "")
    cap_s = parts[5].strip() if len(parts) > 5 else ""
    cap: int | None = None
    if cap_s != "":
        if not cap_s.isdigit():
            raise ValueError("hạn mức ngày phải là số nguyên >= 0 (hoặc để trống)")
        cap = int(cap_s)
    return Account(provider=provider, name=name, token=token, cookie=cookie, proxy=proxy, daily_cap=cap)


class AccountBook:
    """Danh sách tài khoản lưu dạng văn bản, mỗi dòng một tài khoản."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._items: list[Account] = []
        self.reload()

    def reload(self) -> None:
        with self._lock:
            items: list[Account] = []
            seen: set[str] = set()
            if self.path.exists():
                for raw in self.path.read_text(encoding="utf-8").splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    try:
                        acc = parse_account_line(line)
                    except ValueError:
                        continue
                    if acc.name in seen:
                        continue
                    seen.add(acc.name)
                    items.append(acc)
            self._items = items

    def _save_locked(self) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        body = "".join(acc.to_line() + "\n" for acc in self._items)
        tmp.write_text(HEADER + body, encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[Account]:
        with self._lock:
            return list(self._items)

    def for_provider(self, provider: str) -> list[Account]:
        with self._lock:
            return [a for a in self._items if a.provider == provider]

    def get(self, name: str) -> Account | None:
        key = (name or "").strip().lower()
        with self._lock:
            for a in self._items:
                if a.name == key:
                    return a
        return None

    def add_line(self, line: str) -> Account:
        acc = parse_account_line(line)
        with self._lock:
            if any(a.name == acc.name for a in self._items):
                raise ValueError(f"tên tài khoản '{acc.name}' đã tồn tại")
            self._items.append(acc)
            self._save_locked()
        return acc

    def add_many(self, text: str) -> tuple[list[Account], list[str]]:
        added: list[Account] = []
        errors: list[str] = []
        for idx, raw in enumerate((text or "").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                added.append(self.add_line(line))
            except ValueError as e:
                errors.append(f"dòng {idx}: {e}")
        return added, errors

    def remove(self, name: str) -> bool:
        key = (name or "").strip().lower()
        with self._lock:
            keep = [a for a in self._items if a.name != key]
            if len(keep) == len(self._items):
                return False
            self._items = keep
            self._save_locked()
            return True

    def clear(self, provider: str = "") -> int:
        prov = (provider or "").strip().lower()
        with self._lock:
            before = len(self._items)
            if prov:
                self._items = [a for a in self._items if a.provider != prov]
            else:
                self._items = []
            removed = before - len(self._items)
            if removed:
                self._save_locked()
            return removed

    def lines(self) -> list[str]:
        with self._lock:
            return [a.to_line() for a in self._items]
