"""Danh sách mục tiêu — MỖI MỤC TIÊU MỘT DÒNG trong data/targets.txt.

Nhận tự động:
- @username hoặc link profile TikTok            -> Follow
- link video/photo TikTok hoặc Video ID (số)    -> Like (hoặc View theo video_mode)
- Tiền tố ép chế độ: follow: | like: | view: | both:
  (both = Like + View cho video)

Ví dụ:
    @akarz29
    https://www.tiktok.com/@shopvideo83
    like:https://www.tiktok.com/@user/video/7412345678901234567
    view:7412345678901234567
    both:https://vt.tiktok.com/ZSxxxxxxx/
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from . import tik_core
from .rules import Rules

HEADER = """# Mỗi mục tiêu là một dòng (dòng bắt đầu bằng # là ghi chú)
# Ví dụ:
# @username
# https://www.tiktok.com/@username
# like:https://www.tiktok.com/@user/video/7412345678901234567
# view:7412345678901234567
"""

USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,24}$")
TIKTOK_HOST_RE = re.compile(r"(?:^|//|\.)(tiktok\.com|vt\.tiktok\.com|vm\.tiktok\.com)(/|$)", re.I)


def clean_entry(raw: str) -> str:
    return (raw or "").strip()


def check_entry(raw: str) -> tuple[bool, str]:
    """Trả ( hợp_lệ, lỗi ). Không phụ thuộc quy tắc."""
    s = clean_entry(raw)
    if not s:
        return False, "dòng trống"
    if len(s) > 300:
        return False, "quá dài"
    _, body = tik_core.split_entry_prefix(s)
    body = body.strip()
    if not body:
        return False, "thiếu nội dung sau tiền tố"
    low = body.lower()
    if low.startswith("http"):
        if not TIKTOK_HOST_RE.search(low):
            return False, "link không phải TikTok"
        if "tiktok.com/@" in low or tik_core.is_video_entry(body):
            return True, ""
        return False, "link TikTok không nhận diện được (cần profile hoặc video)"
    if tik_core.video_id(body):
        return True, ""
    uname = tik_core.clean_name(body)
    if USERNAME_RE.match(uname):
        return True, ""
    return False, "không phải username / link TikTok hợp lệ"


def kinds_for(raw: str, rules: Rules) -> list[str]:
    kinds, _ = tik_core.detect_kinds(raw, rules.mode, rules.video_mode)
    return kinds


def providers_for_kind(kind: str, rules: Rules, rules_all: bool = False) -> list[str]:
    pool = list(rules.providers)
    return [
        p
        for p in pool
        if kind in tik_core.PROVIDERS.get(p, {}).get("kinds", ("follow", "like"))
    ]


class TargetBook:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._items: list[str] = []
        self.reload()

    def reload(self) -> None:
        with self._lock:
            items: list[str] = []
            seen: set[str] = set()
            if self.path.exists():
                for raw in self.path.read_text(encoding="utf-8").splitlines():
                    s = raw.strip()
                    if not s or s.startswith("#"):
                        continue
                    key = s.lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append(s)
            self._items = items

    def _save_locked(self) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        body = "".join(x + "\n" for x in self._items)
        tmp.write_text(HEADER + body, encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[str]:
        with self._lock:
            return list(self._items)

    def add_many(self, text: str, rules: Rules) -> tuple[list[str], list[str], list[str]]:
        """Trả (đã thêm, bỏ qua do trùng, lỗi)."""
        added: list[str] = []
        skipped: list[str] = []
        errors: list[str] = []
        max_n = max(1, int(rules.max_targets))
        with self._lock:
            existing = {x.lower() for x in self._items}
            for idx, raw in enumerate((text or "").splitlines(), 1):
                s = raw.strip()
                if not s or s.startswith("#"):
                    continue
                ok, err = check_entry(s)
                if not ok:
                    errors.append(f"dòng {idx}: '{s[:50]}' — {err}")
                    continue
                if len(self._items) >= max_n:
                    errors.append(f"dòng {idx}: vượt giới hạn {max_n} mục tiêu (đổi bằng /set max_targets)")
                    break
                if s.lower() in existing:
                    skipped.append(s)
                    continue
                self._items.append(s)
                existing.add(s.lower())
                added.append(s)
            if added:
                self._save_locked()
        return added, skipped, errors

    def remove(self, what: str) -> tuple[int, str]:
        """what: 'all' | '#<số thứ tự>' | đúng nội dung mục tiêu."""
        w = (what or "").strip()
        if not w:
            return 0, "thiếu mục tiêu cần xoá"
        with self._lock:
            if w.lower() == "all":
                n = len(self._items)
                self._items = []
                self._save_locked()
                return n, f"đã xoá toàn bộ {n} mục tiêu"
            if w.startswith("#") and w[1:].isdigit():
                idx = int(w[1:]) - 1
                if 0 <= idx < len(self._items):
                    removed = self._items.pop(idx)
                    self._save_locked()
                    return 1, f"đã xoá: {removed}"
                return 0, f"số thứ tự ngoài phạm vi (1..{len(self._items)})"
            low = w.lower()
            for i, x in enumerate(self._items):
                if x.lower() == low:
                    self._items.pop(i)
                    self._save_locked()
                    return 1, f"đã xoá: {x}"
            return 0, "không tìm thấy mục tiêu trong danh sách"

    def clear(self) -> int:
        with self._lock:
            n = len(self._items)
            self._items = []
            if n:
                self._save_locked()
            return n

    def lines(self) -> list[str]:
        with self._lock:
            return list(self._items)
