"""Kho dữ liệu dùng chung — một nguồn sự thật cho engine và bot Telegram.

Cấu trúc data/:
    accounts.txt     mỗi tài khoản 1 dòng
    targets.txt      mỗi mục tiêu 1 dòng
    settings.json    quy tắc vận hành
    tik_state.json   tiến độ từng mục tiêu (engine tự ghi)
    usage.json       bộ đếm request theo ngày (chỉ để xem)
    users.json       người dùng được admin duyệt / đang chờ duyệt
"""
from __future__ import annotations

import json
from pathlib import Path

from . import config
from .accounts import AccountBook
from .rules import RuleHolder
from .targets import TargetBook
from .users import UserBook


class Store:
    def __init__(self, data_dir: Path | None = None):
        self.dir = Path(data_dir or config.DATA_DIR)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.rules = RuleHolder(self.dir / "settings.json")
        self.accounts = AccountBook(self.dir / "accounts.txt")
        self.targets = TargetBook(self.dir / "targets.txt")
        self.users = UserBook(self.dir / "users.json")
        self.state_path = self.dir / "tik_state.json"
        self.usage_path = self.dir / "usage.json"

    # ---------- đọc trạng thái tiến độ ----------
    def load_state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def write_state(self, data: dict) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)
