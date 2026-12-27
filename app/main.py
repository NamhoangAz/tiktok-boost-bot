"""Điểm khởi động: HTTP /healthz cho Render + bot Telegram + engine dùng chung Store."""
from __future__ import annotations

import sys
import time

from . import config
from .engine import BoostEngine, ensure_timezone, ensure_virtual_display
from .store import Store


def main() -> int:
    print("[main] TikTok Boost Bot khởi động", flush=True)
    print(
        f"[main] DATA_DIR={config.DATA_DIR} · admin={config.ADMIN_IDS} · "
        f"bot={'có token' if config.BOT_TOKEN else 'THIẾU BOT_TOKEN'}",
        flush=True,
    )
    disp = ensure_virtual_display()
    if disp:
        print(f"[main] màn hình ảo Xvfb DISPLAY={disp} (Chrome headful cho Turnstile)", flush=True)
    tz = ensure_timezone()
    if tz:
        print(f"[main] TZ={tz} theo geo IP (dong bo timezone voi egress IP)", flush=True)
    store = Store()
    engine = BoostEngine(store)

    from . import web

    srv = web.start_web(config.PORT)

    if not config.BOT_TOKEN:
        print("[main] Thiếu BOT_TOKEN — chỉ chạy /healthz, bot không hoạt động", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return 0

    from .telegram_bot import TelegramBot

    bot = TelegramBot(config.BOT_TOKEN, store, engine)
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        print("[main] nhận Ctrl+C — dừng engine…", flush=True)
        engine.stop()
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
