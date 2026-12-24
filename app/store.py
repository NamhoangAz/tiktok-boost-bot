"""Kho dữ liệu dùng chung — một nguồn sự thật cho engine, bot Telegram và web panel.

Cấu trúc data/:
    accounts.txt     mỗi tài khoản 1 dòng
    targets.txt      mỗi mục tiêu 1 dòng
    settings.json    quy tắc vận hành
    tik_state.json   tiến độ từng mục tiêu (engine tự ghi)
    usage.json       bộ đếm hạn mức theo ngày
    panel.json       mã truy cập bảng web (tự sinh nếu chưa đặt PANEL_TOKEN)
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import config
from .accounts import AccountBook, parse_account_line
from .rules import Rules, RuleHolder
from .targets import TargetBook


class Store:
    def __init__(self, data_dir: Path | None = None):
        self.dir = Path(data_dir or config.DATA_DIR)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.rules = RuleHolder(self.dir / "settings.json")
        self.accounts = AccountBook(self.dir / "accounts.txt")
        self.targets = TargetBook(self.dir / "targets.txt")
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

    # ---------- CSV ----------
    def export_csv(self) -> Path:
        import csv

        state = self.load_state()
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self.dir / f"ket_qua_{stamp}.csv"
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([
                "kind", "provider", "username", "aweme_id",
                "base", "cur", "delta", "api_total", "real_total", "requests_ok", "note",
            ])
            for t in state.values():
                if not isinstance(t, dict):
                    continue
                base, cur = t.get("base_fl"), t.get("cur_fl")
                delta = (cur - base) if isinstance(base, int) and isinstance(cur, int) else ""
                w.writerow([
                    t.get("kind", ""), t.get("provider", ""), t.get("username", ""), t.get("aweme_id", ""),
                    base if base is not None else "", cur if cur is not None else "", delta,
                    t.get("api_total", 0), t.get("real_total", 0), t.get("ok", 0), t.get("note", ""),
                ])
        return path

    # ---------- sao lưu / khôi phục ----------
    def export_bundle(self) -> dict:
        return {
            "app": "tiktok-boost-bot",
            "version": 1,
            "exported_at": dt.datetime.now().isoformat(timespec="seconds"),
            "rules": self.rules.snapshot().to_dict(),
            "accounts": self.accounts.lines(),
            "targets": self.targets.lines(),
            "tik_state": self.load_state(),
        }

    def import_bundle(self, data: dict) -> str:
        if not isinstance(data, dict) or data.get("app") != "tiktok-boost-bot":
            raise ValueError("file không phải bản sao lưu của tiktok-boost-bot")
        notes: list[str] = []

        rules_in = data.get("rules")
        if isinstance(rules_in, dict):
            r = Rules.from_dict(rules_in)
            r.save(self.dir / "settings.json")
            self.rules = RuleHolder(self.dir / "settings.json")
            notes.append("quy tắc: đã khôi phục")

        accs = data.get("accounts")
        if isinstance(accs, list):
            self.accounts.clear()
            added, errors = self.accounts.add_many("\n".join(str(x) for x in accs))
            notes.append(f"tài khoản: {len(added)} dòng" + (f", {len(errors)} lỗi" if errors else ""))

        tgts = data.get("targets")
        if isinstance(tgts, list):
            self.targets.clear()
            added, skipped, errors = self.targets.add_many("\n".join(str(x) for x in tgts), self.rules.snapshot())
            notes.append(f"mục tiêu: {len(added)} dòng" + (f", {len(skipped)} trùng" if skipped else "") + (f", {len(errors)} lỗi" if errors else ""))

        state_in = data.get("tik_state")
        if isinstance(state_in, dict):
            self.write_state(state_in)
            notes.append(f"tiến độ: {len(state_in)} bản ghi")

        return "\n".join(notes) if notes else "không có gì để khôi phục"
