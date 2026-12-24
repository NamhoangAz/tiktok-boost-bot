"""Cấu hình chung — đọc từ biến môi trường (đặt trên Render dashboard)."""
from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR") or (BASE_DIR / "data")).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)

BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()

# Danh sách admin (Telegram user id), phân tách bằng dấu phẩy.
# 8249205817 = Forestsenk (tài khoản Telegram đang nhắn bot); 8898990568 = admin dự phòng.
DEFAULT_ADMINS = "8249205817,8898990568"
ADMIN_IDS = [
    int(x)
    for x in re.split(r"[,\s]+", (os.getenv("ADMIN_IDS") or DEFAULT_ADMINS).strip())
    if x.isdigit()
]
if not ADMIN_IDS:
    ADMIN_IDS = [8249205817, 8898990568]

PORT = int(os.getenv("PORT") or "8080")
PUBLIC_URL = (os.getenv("RENDER_EXTERNAL_URL") or os.getenv("PUBLIC_URL") or "").rstrip("/")


def _load_panel_token() -> str:
    env = (os.getenv("PANEL_TOKEN") or "").strip()
    if env:
        return env
    path = DATA_DIR / "panel.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("token"):
            return str(data["token"])
    except Exception:
        pass
    tok = secrets.token_hex(12)
    try:
        path.write_text(json.dumps({"token": tok}, indent=2), encoding="utf-8")
    except OSError:
        pass
    return tok


PANEL_TOKEN = _load_panel_token()
