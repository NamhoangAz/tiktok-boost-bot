"""Cấu hình chung — đọc từ biến môi trường (đặt trên Render dashboard).

BOT_TOKEN ưu tiên env; nếu chạy local không có env thì đọc data/bot_token.txt
(file này nằm trong data/ đã .gitignore, không bao giờ commit).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR") or (BASE_DIR / "data")).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _load_bot_token() -> str:
    env = (os.getenv("BOT_TOKEN") or "").strip()
    if env:
        return env
    try:
        return (DATA_DIR / "bot_token.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


BOT_TOKEN = _load_bot_token()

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
