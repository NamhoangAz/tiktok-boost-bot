# legacy/ — bản CLI một file trước khi tách thành bot `tiktok-boost`

- `tik.py` — bản CLI gốc (24/12/2026, ~115 KB): tăng Follow/Like TikTok đa luồng, chưa có phần Turnstile human_check.
- `tik_full.py` — bản CLI một file đầy đủ hơn (28/12/2026, ~203 KB): có `/api/token` + `TurnstileSolver` (Camoufox/nodriver/EzSolver/CapMonster) nhúng thẳng trong file, fast path `/api/process`, livecounts.

Bot chạy trên Render dùng `app/` (`python -m app.main`), không dùng các file trong thư mục này.
