"""Sổ người dùng được duyệt — data/users.json.

Admin (config.ADMIN_IDS) luôn có quyền, không nằm trong file này.
Người lạ nhắn bot sẽ được ghi vào `pending`; admin bấm Duyệt/Từ chối trong Telegram.
Từ chối tạm thời 1 giờ để tránh spam thông báo cho admin.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

REJECT_TTL = 3600.0


class UserBook:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, dict] = {"approved": {}, "pending": {}, "rejected": {}}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for section in ("approved", "pending", "rejected"):
                    part = data.get(section)
                    self._data[section] = dict(part) if isinstance(part, dict) else {}
        except Exception:
            pass

    def _save_locked(self) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _key(user_id) -> str:
        return str(int(user_id))

    @staticmethod
    def _record(rec: dict) -> dict:
        out = dict(rec)
        out["id"] = int(out.get("id") or 0)
        return out

    def is_approved(self, user_id: int) -> bool:
        with self._lock:
            return self._key(user_id) in self._data["approved"]

    def status(self, user_id: int) -> str:
        """approved | pending | rejected | none"""
        key = self._key(user_id)
        with self._lock:
            if key in self._data["approved"]:
                return "approved"
            if key in self._data["pending"]:
                return "pending"
            rej = self._data["rejected"].get(key)
            if rej and time.time() - float(rej.get("at") or 0) < REJECT_TTL:
                return "rejected"
            return "none"

    def request(self, user_id: int, name: str, username: str, chat_id: int) -> str:
        """Trả: new (vừa tạo yêu cầu) | pending | rejected | approved."""
        key = self._key(user_id)
        now = time.time()
        with self._lock:
            cur = self.status(user_id)
            if cur != "none":
                return cur
            self._data["rejected"].pop(key, None)
            self._data["pending"][key] = {
                "id": int(user_id),
                "name": (name or "").strip() or "?",
                "username": (username or "").strip().lstrip("@"),
                "chat_id": int(chat_id),
                "at": now,
            }
            self._save_locked()
            return "new"

    def approved_record(self, user_id: int) -> dict | None:
        with self._lock:
            rec = self._data["approved"].get(self._key(user_id))
            return self._record(rec) if rec else None

    def approve(self, user_id: int) -> dict | None:
        key = self._key(user_id)
        with self._lock:
            rec = self._data["pending"].pop(key, None)
            if rec is None:
                return None
            rec = dict(rec)
            rec["since"] = time.time()
            self._data["approved"][key] = rec
            self._data["rejected"].pop(key, None)
            self._save_locked()
            return self._record(rec)

    def deny(self, user_id: int) -> dict | None:
        key = self._key(user_id)
        with self._lock:
            rec = self._data["pending"].pop(key, None)
            if rec is None:
                return None
            rej = dict(rec)
            rej["at"] = time.time()
            self._data["rejected"][key] = rej
            self._save_locked()
            return self._record(rej)

    def revoke(self, user_id: int) -> dict | None:
        key = self._key(user_id)
        with self._lock:
            rec = self._data["approved"].pop(key, None)
            if rec is None:
                return None
            self._save_locked()
            return self._record(rec)

    def pending_list(self) -> list[dict]:
        with self._lock:
            return [self._record(v) for v in self._data["pending"].values()]

    def approved_list(self) -> list[dict]:
        with self._lock:
            items = [self._record(v) for v in self._data["approved"].values()]
        return sorted(items, key=lambda r: float(r.get("since") or 0))
