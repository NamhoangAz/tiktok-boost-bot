# TikTok Boost Bot

Bot Telegram điều khiển tăng follow / like / view TikTok qua nhiều web provider
(`tikfollowers`, `tikfames`, `leofame`, `tikyfree`, `mefreesocial`, `fameviso`, `naizop`, `sitefame`, `heyfreefollowers`), chạy engine dựng sẵn trong `app/tik_core.py`.

- Điều khiển hoàn toàn bằng **bảng nút ReplyKeyboard** trong Telegram — bấm là chạy, không cần nhớ lệnh.
- **Không giới hạn** số mục tiêu, số tài khoản hay hạn mức ngày.
- **Duyệt người dùng**: ai nhắn bot lần đầu sẽ được bot xin phép admin; admin bấm **Duyệt / Từ chối** ngay trong Telegram (mục 👥 Người dùng hoặc lệnh `/users`).
- Engine chạy nền 24/7, watchdog tự khởi động lại khi lỗi; không còn web panel / export CSV / backup / logs.

## Mục lục

1. [Cấu hình](#1-cấu-hình)
2. [Chạy nhanh](#2-chạy-nhanh)
3. [Mục tiêu — mỗi dòng 1 mục tiêu](#3-mục-tiêu--mỗi-dòng-1-mục-tiêu)
4. [Tài khoản — mỗi dòng 1 tài khoản](#4-tài-khoản--mỗi-dòng-1-tài-khoản)
5. [Quy tắc](#5-quy-tắc)
6. [Bảng nút Telegram](#6-bảng-nút-telegram)
7. [Người dùng và duyệt quyền](#7-người-dùng-và-duyệt-quyền)
8. [Lệnh Telegram](#8-lệnh-telegram)
9. [HTTP tối giản](#9-http-tối-giản)
10. [Chạy 24/7 trên Windows](#10-chạy-247-trên-windows)
11. [Deploy Render](#11-deploy-render)
12. [Cấu trúc thư mục](#12-cấu-trúc-thư-mục)
13. [Test](#13-test)
14. [Xử lý sự cố](#14-xử-lý-sự-cố)
15. [Relay Turnstile — giải Cloudflare từ máy operator](#15-relay-turnstile--giải-cloudflare-từ-máy-operator)
16. [Swarm gateway — bản tinh giản của cfbot-swarm](#16-swarm-gateway--bản-tinh-giản-của-cfbot-swarm)
17. [VPS Ubuntu — thay máy operator](#17-vps-ubuntu--thay-máy-operator)

---

## 1. Cấu hình

Biến môi trường (không bắt buộc tất cả):

| Biến | Ý nghĩa | Mặc định |
|------|---------|----------|
| `BOT_TOKEN` | Token BotFather (BẮT BUỘC, không commit) | đọc `data/bot_token.txt` khi chạy local |
| `ADMIN_IDS` | Danh sách Telegram user id admin, cách nhau dấu phẩy | `8249205817,8898990568` |
| `PORT` | Cổng HTTP `/healthz` | `8080` |
| `DATA_DIR` | Thư mục dữ liệu runtime | `./data` |
| `TIK_TURNSTILE` | Cách giải Turnstile: `auto` / `ez` / `capmonster` / `ez-service` / `camoufox` / `patchright` / `relay` / `swarm` / `off` | `auto` |
| `TIK_TURNSTILE_TIMEOUT` | Giây chờ tối đa mỗi token Turnstile | `60` |
| `TIK_TURNSTILE_HEADLESS` | `1`/`0` = ép headless; trống = tự bật khi không có `DISPLAY` (Render/Linux) | tự động |
| `TIK_TURNSTILE_SHOW` | `1` = hiện cửa sổ Chrome khi giải (mặc định ẩn) | `0` |
| `TIK_TURNSTILE_WORKERS` | Số cửa sổ Chrome giải song song, `0` = tự tính | `0` |
| `CAPMONSTER_API_KEY` | Key CapMonster Cloud (khi `TIK_TURNSTILE=capmonster` hoặc `auto`) | trống |
| `EZSOLVER_URL` | URL EzSolver service (khi `TIK_TURNSTILE=ez-service` hoặc `auto`) | trống |
| `RELAY_URL` | URL relay Turnstile trên máy operator (vd `https://xxx.trycloudflare.com`); trống = tự đọc `relay.json` ở nhánh `relay` của repo | trống |
| `TIK_SWARM_URL` | URL Swarm gateway (`scripts/swarm_gateway.py`) trên máy operator (vd `https://xxx.trycloudflare.com`); đặt khi dùng `TIK_TURNSTILE=swarm`, hoặc để `auto` trên Linux/Render tự chọn khi gateway sống | trống |
| `TIK_PROXY` | Proxy egress mặc định khi account không có proxy riêng: `/api/token`, Turnstile `human_check` (patchright) và POST API đều đi cùng IP dân cư (vd `ip:port:user:pass` hoặc `http://user:pass@ip:port`). Đặt trên Render, không commit | trống |
| `PLAYWRIGHT_BROWSERS_PATH` | Đặt `0` trên Render để Chromium của patchright nằm trong package (site-packages, persist qua build → runtime) thay vì `~/.cache` (mất sau build) | trống |

- `BOT_TOKEN` **không bao giờ** được ghi vào repo/file công khai. Khi chạy trên máy này, `scripts/start_local.ps1` lưu token vào `data/bot_token.txt` (thư mục `data/` đã nằm trong `.gitignore`) và `watchdog` đọc lại từ đó sau khi reboot.
- Admin mặc định trong `app/config.py`: `DEFAULT_ADMINS = "8249205817,8898990568"` (chủ bot `8249205817`).
- Không còn token bảng web, URL public, hạn mức ngày hay giới hạn số mục tiêu — đã bỏ hoàn toàn.
- Bot và engine đặt `trust_env = False` (bỏ qua `HTTP_PROXY`/`HTTPS_PROXY` của máy); `start_local.ps1` và `watchdog.ps1` cũng xoá các biến proxy trước khi chạy bot. Nhờ vậy `getUpdates` đi thẳng tới `api.telegram.org`, không bị proxy tạm làm `ReadTimeout`.
- Với `TIK_TURNSTILE=auto`, thứ tự ưu tiên: có `CAPMONSTER_API_KEY` → CapMonster; có `EZSOLVER_URL` → EzSolver service; trên Linux/Render, nếu relay trong `relay.json` đang sống → `relay` (xem mục 15); nếu `TIK_SWARM_URL` đang sống → `swarm` (xem mục 16); còn lại → `camoufox` → `patchright` (Chromium stealth, tự cài trong build Render) → Chrome local qua `nodriver`. Trên Windows `auto` giải local như cũ (Chrome nhà). Đặt `TIK_TURNSTILE=off` nếu muốn tắt hẳn solver.

## 2. Chạy nhanh

Yêu cầu: Python 3.10+ (Render dùng 3.12.7). Trên Render, `render.yaml` cài sẵn `patchright` + Chromium (`python -m patchright install chromium`) để giải Turnstile headless; vẫn có thể dùng CapMonster (`CAPMONSTER_API_KEY`) / EzSolver service (`EZSOLVER_URL`) / tắt bằng `TIK_TURNSTILE=off`.
Lưu ý Render: phải có `PLAYWRIGHT_BROWSERS_PATH=0` (Chromium nằm trong site-packages, persist qua build → runtime; `~/.cache/ms-playwright` của bước build KHÔNG có ở runtime) và không đặt `TIK_TURNSTILE=off` (để `auto`/trống). Solver `patchright` xếp hàng 1 Chromium/lần theo `TIK_TURNSTILE_WORKERS` để không OOM instance free 512MB. Kiểm tra: `GET /diag?probe=1` (thêm `&sk=<sitekey>&su=<page_url>` để thử giải thật).

```powershell
python -m pip install -r requirements.txt
$env:BOT_TOKEN = "<token BotFather>"    # không commit
python -m app.main
```

Hoặc dùng script local (tự ghi `data/bot_token.txt`, dừng bot cũ, bật watchdog ẩn):

```powershell
.\scripts\start_local.ps1 -BotToken "<token BotFather>"
# hoặc nếu data\bot_token.txt đã có:
.\scripts\start_local.ps1
```

## 3. Mục tiêu — mỗi dòng 1 mục tiêu

File `data/targets.txt` (hoặc thêm trực tiếp qua nút **➕ Thêm mục tiêu** / lệnh `/add`). Mỗi dòng một mục tiêu, dòng bắt đầu bằng `#` là ghi chú:

```text
# username hoặc link profile -> Follow
@username
https://www.tiktok.com/@username

# link video hoặc video id -> Like (hoặc View theo video_mode)
https://www.tiktok.com/@user/video/7412345678901234567
7412345678901234567
like:7412345678901234567
view:7412345678901234567
both:https://vt.tiktok.com/ZSxxxxxxx/

# ép chế độ
follow:@username
```

- **Không giới hạn** số dòng / số mục tiêu — thêm bao nhiêu cũng được.
- Trùng lặp tự động bỏ qua; dòng lỗi được báo lại theo dòng.
- Tiền tố `follow:`, `like:`, `view:`, `both:` ép đúng loại tương tác (`both` = Like + View).

Provider theo loại:

| Loại | Web provider |
|------|--------------|
| follow | cả 9 web |
| like | `tikfollowers`, `tikfames`, `tikyfree`, `mefreesocial`, `fameviso`, `naizop`, `sitefame`, `heyfreefollowers` |
| view | `leofame`, `tikyfree`, `mefreesocial`, `fameviso`, `naizop`, `sitefame`, `heyfreefollowers` |

## 4. Tài khoản — mỗi dòng 1 tài khoản

File `data/accounts.txt`. Mỗi dòng 1 tài khoản, cột cách nhau bởi `|`:

```text
provider|tên|token|cookie|proxy
```

Ví dụ:

```text
tikfollowers|tk1|token_tuy_chon|cookie_tuy_chon|http://user:pass@1.2.3.4:8000
tikfames|tk2
leofame|leo1||cookie=abc|1.2.3.4:10800
```

- 5 cột; cột trống được phép (vd `tikfames|tk2`).
- `proxy` nhận `http://...`, `socks5://...`, `host:port`, `user:pass@host:port`, `host:port:user:pass` — script tự chuẩn hoá.
- Tên tài khoản không trùng nhau; provider phải là một trong 9 web trên.
- Không còn cột hạn mức ngày.

## 5. Quy tắc

Bảng quy tắc trong `data/settings.json`, sửa bằng nút **⚙️ Quy tắc** hoặc `/set <khoá> <giá trị>`:

| Khoá | Ý nghĩa | Mặc định |
|------|---------|----------|
| `mode` | `auto` / `follow` / `like` / `view` / `like+view` | `auto` |
| `video_mode` | `like` hoặc `view` cho link video | `like` |
| `providers` | Danh sách web bật, cách nhau dấu phẩy | 8 web (tất cả trừ `heyfreefollowers`) |
| `workers` | Số luồng xử lý (1–64) | `8` |
| `concurrency` | Số request đồng thời mỗi web (1–8) | `2` |
| `pace` | Giây nghỉ giữa 2 request (0.2–10) | `1.5` |
| `amount` | Số lượng mỗi lượt, 0 = tối đa | `0` |
| `cooldown_sec` | Giây chờ khi web báo quá tải | `900` |
| `sync` | `true` / `false` — đồng bộ follow/like giữa các web | `true` |

Không còn hạn mức ngày (global / provider / tài khoản) và không giới hạn số mục tiêu. Engine vẫn tôn trọng rate-limit/429/5xx thật của web bằng `cooldown_sec`.

## 6. Bảng nút Telegram

Bảng nút cố định (ReplyKeyboard) hiện dưới ô nhập, bấm là gửi:

| Hàng | Admin | Người dùng thường |
|------|-------|-------------------|
| 1 | `▶️ Chạy` · `⏹ Dừng` | giống |
| 2 | `📊 Trạng thái` · `📈 Báo cáo` | giống |
| 3 | `🎯 Mục tiêu` · `👤 Tài khoản` | giống |
| 4 | `➕ Thêm mục tiêu` · `➕ Thêm tài khoản` | giống |
| 5 | `⚙️ Quy tắc` · `🧩 Web` | giống |
| 6 | `👥 Người dùng` · `❓ Hướng dẫn` | `❓ Hướng dẫn` |

Người dùng thường dùng chung `Store`/engine với admin nhưng **không** thấy và không mở được mục quản lý **👥 Người dùng** (chỉ admin).

## 7. Người dùng và duyệt quyền

Sổ người dùng lưu ở `data/users.json` (do `app/users.py` quản lý).

1. Người lạ nhắn bot → bot báo họ đã gửi yêu cầu và chuyển tiếp tới **tất cả admin** kèm 2 nút `Duyệt` (`usr:ok:<id>`) / `Từ chối` (`usr:no:<id>`).
2. Admin bấm **Duyệt** → người đó nhận thông báo kèm bảng nút và dùng bot được ngay.
3. Admin bấm **Từ chối** → người đó nhận thông báo bị từ chối; yêu cầu bị khoá tạm 1 giờ.
4. Admin mở **👥 Người dùng** hoặc `/users` để xem danh sách chờ duyệt / đã duyệt và bấm **Thu hồi** (có xác nhận `usr:rvyes:<id>`).
5. Mọi callback `usr:*`, `m:users` đều kiểm tra `from.id` phải là admin.

## 8. Lệnh Telegram

Gõ `/` vẫn dùng được (bot đã gọi `deleteMyCommands` để gợi ý lệnh không che bảng nút):

| Lệnh | Việc |
|------|------|
| `/start` | Menu chính + bảng nút |
| `/help` | Hướng dẫn nhanh |
| `/add <dòng>` | Thêm 1 hoặc nhiều mục tiêu (mỗi dòng 1 mục tiêu) |
| `/list` | Liệt kê mục tiêu + nút xoá |
| `/del <#|mục tiêu>` | Xoá mục tiêu |
| `/acc add <dòng>` | Thêm tài khoản |
| `/acc list` | Liệt kê tài khoản + nút xoá |
| `/acc del <tên>` | Xoá tài khoản |
| `/rules` | Bảng quy tắc + nút sửa |
| `/set <khoá> <giá trị>` | Sửa quy tắc |
| `/providers` | Bật/tắt web provider |
| `/run` | Chạy engine |
| `/stop` | Dừng engine |
| `/status` | Trạng thái |
| `/report` | Báo cáo tiến độ |
| `/users` | (Admin) Quản lý người dùng |

Một số lệnh cũ không còn dùng (export CSV, sao lưu/khôi phục, nhật ký, bảng web, reset usage) đã được bỏ.

## 9. HTTP tối giản

Chỉ còn đường dẫn healthcheck (Render / watchdog) + chẩn đoán solver:

- `GET /healthz` → `200 ok`
- `GET /` → `200 ok`
- `GET /diag` → JSON chẩn đoán solver, backend, khối `relay` (url/alive). Tham số: `?api=1` thử `GET /api/token` trực tiếp từ IP Render; `?e2e=1&target=<user>` chạy probe end-to-end qua relay (`token()` → `human_check()` → `POST /api/search`, chỉ đọc, không đặt đơn); `?bg=1&sk=<sitekey>&su=<page>&be=relay` test giải Turnstile ở nền.

Không còn bảng điều khiển web, API trạng thái, sao lưu/khôi phục hay HTML.

## 10. Chạy 24/7 trên Windows

File trong `scripts/` (PowerShell 5.1, ASCII):

```powershell
# 1) Khởi động bot ẩn + watchdog (tự restart sau 5s nếu crash)
.\scripts\start_local.ps1 -BotToken "<token>"

# 2) Cài autostart khi đăng nhập Windows (Scheduled Task, độc lập với OpenCode/terminal)
.\scripts\install_autostart.ps1

# Gỡ autostart
.\scripts\install_autostart.ps1 -Remove
```

Cơ chế:

- `scripts/start_local.ps1`: ghi `data/bot_token.txt`, dừng watchdog/bot cũ (không bao giờ đụng PID 2136), chạy `watchdog.ps1` ẩn; xoá `PUBLIC_URL`/`RENDER_EXTERNAL_URL` và các biến proxy trước khi chạy.
- `scripts/watchdog.ps1`: đảm bảo 1 instance (`data/watchdog.pid`), chạy `python -m app.main` ẩn, ghi `data/bot.pid`, log ra `data/watchdog.log`; nếu bot thoát/crash thì chờ 5 giây rồi chạy lại. Token lấy từ `$env:BOT_TOKEN` hoặc `data/bot_token.txt`. Cũng xoá biến proxy để bot không bị `ReadTimeout` khi gọi Telegram.
- `scripts/install_autostart.ps1`: tạo Scheduled Task `TikTokBoostBot` (trigger AtLogOn) chạy `watchdog.ps1` ẩn qua `powershell.exe -WindowStyle Hidden`; task chạy dưới Task Scheduler (`svchost`) nên **không bị kill khi đóng OpenCode/terminal**, và tự xoá shortcut Startup cũ để tránh 2 watchdog. `-Remove` xoá task + shortcut.
- `scripts/start_local.ps1`: nếu đã có Scheduled Task `TikTokBoostBot` thì khởi động lại qua `Start-ScheduledTask` (không buộc watchdog vào tiến trình shell hiện tại); nếu chưa có task thì fallback `Start-Process` như cũ.

Healthcheck local: `http://127.0.0.1:8080/healthz` → `ok`. Watchdog tự lo phần treo/crash trên máy; **UptimeRobot không thể monitor `localhost`** — muốn dùng UptimeRobot phải có URL công khai (xem mục 11).

Dừng hẳn:

```powershell
Stop-Process -Id (Get-Content .\data\watchdog.pid) -Force
Stop-Process -Id (Get-Content .\data\bot.pid) -Force
```

Lưu ý: bot chỉ chạy khi máy bật/không ngủ. Máy tắt hoặc sleep thì bot dừng theo (watchdog chỉ sống trong phiên Windows).

## 11. Deploy Render

[Deploy to Render](https://render.com/deploy?repo=https://github.com/NamhoangAz/tiktok-boost-bot) — dùng Blueprint `render.yaml`:

- Runtime Python 3.12.7, chạy `python -m app.main`, healthcheck `/healthz`.
- Blueprint hỏi `BOT_TOKEN` khi deploy (`sync: false`), `ADMIN_IDS` mặc định `8249205817,8898990568`, `DATA_DIR=./data`.
- **Plan free** tự ngủ sau ~15 phút không có request → không phù hợp treo 24/7 thật sự.
- Muốn chạy **24/7** trên Render: nâng plan trả phí (Starter+) và bật disk (bỏ comment khối `disk` trong `render.yaml`, đổi `DATA_DIR=/var/data`) để giữ `data/` sau restart.
- Deploy tự động bằng API (tùy chọn): `.\scripts\deploy_render.ps1 -RenderApiKey "rnd_xxx" -BotToken "<token>"`.
- Build chạy `pip install -r requirements.txt && python -m patchright install chromium` để có Chromium headless giải Turnstile. Với `TIK_TURNSTILE=auto` trên Render (không có `DISPLAY`), solver tự chọn `patchright` headless nếu không có `CAPMONSTER_API_KEY`/`EZSOLVER_URL`.
- **UptimeRobot** (chỉ khi có URL công khai): tạo HTTP(s) monitor trỏ tới `https://<service>.onrender.com/healthz`, chu kỳ 5 phút. Monitor này giữ service Render free không ngủ; nó **không** trỏ được vào `127.0.0.1`/`localhost` của máy Windows. Có thể đặt thêm `TIK_TURNSTILE=capmonster` (kèm `CAPMONSTER_API_KEY`) hoặc `ez-service` (kèm `EZSOLVER_URL`) nếu muốn dùng dịch vụ ngoài.

## 12. Cấu trúc thư mục

```text
app/
  main.py          # entrypoint: HTTP /healthz + bot Telegram
  config.py        # đọc env (BOT_TOKEN, ADMIN_IDS, PORT, DATA_DIR)
  telegram_bot.py  # bot: bảng nút, lệnh, duyệt người dùng
  users.py         # UserBook: pending/approved/rejected -> data/users.json
  store.py         # gom Rules + AccountBook + TargetBook + state/usage
  rules.py         # quy tắc (9 khoá, không hạn mức)
  accounts.py      # AccountBook: mỗi dòng 1 tài khoản
  targets.py       # TargetBook: mỗi dòng 1 mục tiêu, không giới hạn
  engine.py        # BoostEngine: dựng client, solver Turnstile, start/stop, báo cáo
  tik_core.py      # engine gốc (HTTP client, worker, usage, TurnstileSolver)
  web.py           # HTTP tối giản /healthz
scripts/
  start_local.ps1       # chạy local ẩn + watchdog
  watchdog.ps1          # tự restart bot 24/7 (đọc data/bot_token.txt)
  install_autostart.ps1 # cài/gỡ shortcut Startup
  deploy_render.ps1     # tạo service Render qua API (tùy chọn)
  swarm_gateway.py      # relay Turnstile + gateway gọn: /v1/fetch, /v1/turnstile/solve (nodriver), /solve /token /api (Chrome máy operator)
  relay_up.py           # bật swarm_gateway + cloudflared tunnel + đẩy relay.json lên nhánh `relay`
  vps_setup.sh          # Ubuntu VPS: cài Chrome/Xvfb/venv + probe Turnstile (+ --serve: gateway + cloudflared)
  vps_probe.py          # probe thật /api/token -> Turnstile -> /api/search từ IP VPS (PASS/FAIL)
data/                    # dữ liệu runtime (gitignore)
render.yaml / Dockerfile / requirements.txt
legacy/                  # CLI một file bản cũ (tik.py, tik_full.py) — không dùng khi chạy bot
tests/smoke_test.py      # test offline toàn bộ
```

## 13. Test

```powershell
python -m compileall -q app tests
python -X utf8 tests\smoke_test.py
```

Test offline (không gọi mạng TikTok/Telegram) kiểm tra cấu hình, accounts, rules, targets không giới hạn, Store, duyệt người dùng, engine start/stop, HTTP `/healthz`, bot (nút, lệnh, callback, duyệt/thu hồi/từ chối), sự hiện diện file deploy/script và quét token thật trong repo.

## 14. Xử lý sự cố

| Triệu chứng | Cách xử lý |
|-------------|------------|
| Bot không trả lời | Xem `data/bot.log` và `data/watchdog.log`; kiểm tra `data/bot.pid` còn sống |
| Bot lúc được lúc không, log `ReadTimeout` | Proxy tạm của máy (`HTTP_PROXY`/`HTTPS_PROXY`) chặn `api.telegram.org`; chạy lại `.\scripts\start_local.ps1` (script đã xoá proxy env, bot đặt `trust_env=False`) |
| `409 Conflict` | Có 2 poller cùng token — chạy lại `.\scripts\start_local.ps1` để dừng bản cũ |
| Bot chết liên tục | `watchdog` tự chạy lại sau 5 giây; xem lỗi trong `data/bot.err.log` |
| `GET /healthz` không lên | Cổng `PORT` bị chiếm; đổi `-Port` khi chạy `start_local.ps1` |
| Turnstile không có token | Kiểm tra Chromium của `patchright` đã cài (`python -m patchright install chromium`), hoặc đặt `CAPMONSTER_API_KEY` / `EZSOLVER_URL`; tắt bằng `TIK_TURNSTILE=off` |
| UptimeRobot báo down / không tạo được monitor localhost | UptimeRobot cần URL công khai; dùng URL Render `https://<service>.onrender.com/healthz` hoặc bỏ qua vì watchdog đã tự restart local |
| Render free bị ngủ | Nâng plan Starter+ và bật disk như mục 11; hoặc UptimeRobot ping `/healthz` mỗi 5 phút (ngủ theo chính sách free vẫn có thể xảy ra) |
| Muốn thu hồi quyền ai đó | Admin bấm **👥 Người dùng** → chọn **Thu hồi** |
| Render báo Turnstile lỗi `600010` / `human_check` thất bại | IP datacenter của Render bị Turnstile chặn — bật relay trên máy operator: `python -X utf8 scripts\relay_up.py` rồi xem `/diag` (`relay.alive=true`, `backend=relay`) — xem mục 15 |

## 15. Relay Turnstile — giải Cloudflare từ máy operator

Vì sao: IP datacenter của Render (AWS Singapore) bị Turnstile trả `600010` sau ~6 giây bất kể đã spoof fingerprint Windows; cùng code đó chạy trên IP nhà (Chrome thật) giải trong ~3–7 giây, không cần click. Token Turnstile **không gắn IP**, nên máy operator giải rồi trả token cho Render qua cloudflared quick tunnel — và khi gửi API thì chính Chrome máy operator gửi request same-origin (IP nhà, cookie thật, kèm `x-request-token` + `x-human-check`).

Chạy trên máy operator (Windows, đã có `cloudflared` + Chrome):

```powershell
# bật relay + tunnel + đẩy URL vào relay.json trên nhánh `relay` (KHÔNG phải main -> không deploy Render)
python -X utf8 scripts\relay_up.py

python -X utf8 scripts\relay_up.py --status   # health local + public, PID, URL
python -X utf8 scripts\relay_up.py --stop     # tắt relay + tunnel (đóng Chrome ẩn qua /shutdown)
```

Cơ chế:

- `scripts/swarm_gateway.py` (relay server duy nhất — `token_relay.py` cũ đã bỏ): HTTP server local `127.0.0.1:8791` bọc `_LocalEzTurnstile` (`spoof=win`, 1 cửa sổ Chrome ẩn): `GET /health`/`/healthz`, `POST /solve`, `POST /token` (`/api/token?scope=tools` same-origin), `POST /api` (POST API same-origin kèm cookie + header), `POST /shutdown` (chỉ loopback). Allowlist host: `tikfollowers.com`; sitekey phải khớp `0x4…`.
- `scripts/relay_up.py`: dừng bản cũ (status + relay bật tay trên cổng), bật `swarm_gateway.py --port 8791` + `cloudflared tunnel --url http://127.0.0.1:8791`, đọc URL `https://*.trycloudflare.com`, ghi `relay.json` lên nhánh `relay` bằng git plumbing (`hash-object` → `mktree` → `commit-tree` → `push -f origin <commit>:refs/heads/relay`), lưu `%TEMP%\tik_relay\status.json`.
- Render (`app/tik_core.py`): `TIK_TURNSTILE=auto` trên Linux chọn `relay` khi relay sống — đọc `https://raw.githubusercontent.com/NamhoangAz/tiktok-boost-bot/relay/relay.json?t=<ts>` (cache 15 s), health check cache 4 s (sống) / 10 s (chết, chết thì đọc lại pointer ngay). `solve()` → `POST /solve`; `token()` → `POST /token`; `_browser_post()` → `POST /api`. Relay chết giữa chừng → tự rơi về `ez-local` như cũ.
- URL tunnel đổi mỗi lần bật lại → `relay_up.py` đẩy pointer mới; Render tự nhận (thấy URL cũ chết thì refetch pointer ngay). DNS của host `*.trycloudflare.com` mới có thể mất 1–2 phút mới resolve công khai — `relay_up.py` vẫn trả `exit 0` khi pointer đã đẩy.
- Kiểm chứng: `GET /diag` → `relay.alive=true`, `backend=relay`; `GET /diag?e2e=1&target=tiktok` → `result.search.ok=true` + `followers_count` (đọc user, không đặt đơn; server trả `403 human_check` nếu thiếu header → chứng minh Turnstile được chấp nhận thật).
- Relay tắt → bot Render rơi về `ez-local` (sẽ lại `600010` trên IP Render). Bật lại bằng `relay_up.py`.

## 16. Swarm gateway — bản tinh giản của cfbot-swarm

`cfbot-swarm` gốc (từng ở `D:\test\cfbot-swarm`, đã xoá sau khi tinh giản) kéo Scrapling 0.5 + FastAPI + patchright solver (~1.5k dòng, `.venv` riêng). Khi chạy thật: solver patchright **không giải được** tikfollowers (`window.turnstile` undefined, `/pat/` 401, `brunhild.challenges.cloudflare.com` NXDOMAIN, cả Chromium bundled lẫn Chrome thật, headless/headful); phần còn dùng được chỉ là fetch HTTP (`/v1/fetch`, 200 trong 0.75s). Bản trong bot (`scripts/swarm_gateway.py`) bỏ hết phần chết, **không thêm dependency**:

- Bỏ: Scrapling, FastAPI/uvicorn/pydantic, patchright solver (mint/click), pool/jar/detect/adapter, `.venv` riêng.
- Giữ: `/v1/fetch` (requests, `trust_env=False`), `/v1/turnstile/solve` dùng chính `_LocalEzTurnstile` của bot (nodriver + Chrome thật, giải sitekey tikfollowers ~6.5s, token ~752 ký tự), `/healthz` + protocol relay `/solve`, `/token`, `/api` — `relay_up.py` dùng chính file này làm relay server (mục 15), `token_relay.py` đã bỏ.
- Chỉ 1 file, stdlib HTTP server như `web.py`; allowlist host mặc định `tikfollowers.com`.

Chạy trên máy operator (Windows, IP nhà):

```powershell
python -X utf8 scripts\swarm_gateway.py --port 8191
# hoặc đưa ra internet bằng cloudflared rồi đặt TIK_SWARM_URL=https://xxx.trycloudflare.com trên Render
cloudflared tunnel --url http://127.0.0.1:8191
```

| Endpoint | Body | Trả về |
|---|---|---|
| `GET /healthz` | — | `{ok, service: "tik-swarm-gateway", engine: "nodriver", busy, chrome, stats...}` |
| `POST /v1/turnstile/solve` | `{site_url, site_key, action, timeout_s}` | `{ok, token, elapsed_ms, strategy: "nodriver", error}` |
| `POST /v1/fetch` | `{url, method?, headers?, timeout_ms?, return_html?}` | `{ok, status, mode_used: "http", challenge, elapsed_ms, url, bytes, html?, error}` |
| `POST /solve` | `{sitekey, siteurl, action, timeout}` | `{ok, token, ms, diag}` (protocol relay) |
| `POST /token`, `POST /api` | protocol relay | JSON same-origin từ Chrome |

Phía bot: `TurnstileSolver` thêm backend `swarm` (env `TIK_SWARM_URL`); `TIK_TURNSTILE=swarm` dùng trực tiếp, `auto` trên Linux/Render chọn `swarm` khi `/healthz` trả `tik-swarm` và relay không sống; lỗi giữa chừng rơi về `ez-local` như relay. `/diag` có `env.HAS_SWARM_URL` và `swarm: {url, alive}`; `code_ver` thêm `+swarm`. Kiểm chứng offline trong `tests/smoke_test.py` (mục 2c).

## 17. VPS Ubuntu — thay máy operator

Được về kỹ thuật: bot và `scripts/swarm_gateway.py` là Python thuần + Chrome/nodriver, chạy nguyên trên Ubuntu (`_lowmem_linux_args`, `xvfb`, `google-chrome-stable` đều đã có trong code — cùng đường Render dùng). **Điều kiện duy nhất quyết định là IP egress của VPS**: Turnstile chặn IP datacenter (Render AWS Singapore dính `600010` sau ~6 s), VPS thường cũng là datacenter nên phải probe thật, không đoán theo nhà cung cấp. IP dân cư (máy operator, Viettel `171.225.203.250`): `/api/token` 69 ký tự ~2.7 s → Turnstile 752 ký tự ~6.0 s → `/api/search` 200 (`followers=98,292,084`) = PASS.

Cấu hình gợi ý: Ubuntu 22.04/24.04 amd64, ≥1 vCPU (nên 2), RAM ≥1.5–2 GB (Chrome ~400–700 MB + bot), disk ≥5 GB.

```bash
git clone https://github.com/NamhoangAz/tiktok-boost-bot && cd tiktok-boost-bot
bash scripts/vps_setup.sh            # apt deps + Google Chrome + venv + probe (xvfb-run, ~2-4 phút)
# PASS -> thấy dòng "PASS: IP VPS này giải được Turnstile..." ; FAIL -> 600010 / WAF / human_check
bash scripts/vps_setup.sh --serve    # probe lại rồi bật gateway 127.0.0.1:8791 (--show, LOWMEM=0) + cloudflared, in SWARM URL
```

- `scripts/vps_setup.sh`: cài `python3-venv xvfb fonts-liberation ...` + `google-chrome-stable_current_amd64.deb`, tạo `.venv-vps`, chạy `xvfb-run -a .venv-vps/bin/python scripts/vps_probe.py`. `--probe` = chỉ probe lại; `--serve` = sau khi PASS thì bật `swarm_gateway.py --port 8791 --allow-host tikfollowers.com --show` (cửa sổ Chrome trên Xvfb, `TIK_TURNSTILE_LOWMEM=0` vì VPS nhiều RAM) + `cloudflared tunnel --url http://127.0.0.1:8791 --no-autoupdate`, ghi `/tmp/tik-vps/{gateway.log,tunnel.log,url.txt,status.json}` và in URL `https://*.trycloudflare.com`.
- `scripts/vps_probe.py`: đi đúng đường production, không mock — Chrome thật gọi `/api/token?scope=tools` same-origin → sitekey lấy từ header `X-Human-Check` → giải Turnstile (`action=api`, nodriver) → `POST /api/search` `{input, type: getUserDetails, tool: followers}` kèm `x-request-token` + `x-human-check`. Endpoint đọc, không đặt đơn. Exit 0 = PASS, 1 = FAIL. Chạy trực tiếp: `xvfb-run -a .venv-vps/bin/python scripts/vps_probe.py` (thêm `--skip-search` nếu chỉ muốn thử Turnstile, `--lowmem` để thử cờ giống Render).
- Có URL VPS: đặt `TIK_SWARM_URL=https://xxx.trycloudflare.com` trên Render (env), kiểm `GET /diag` → `swarm.alive=true`; `TIK_TURNSTILE=swarm` nếu muốn ép dùng VPS (mặc định `auto`: relay PC sống thì ưu tiên relay, relay tắt → swarm). Sau đó tắt relay PC (`python -X utf8 scripts\relay_up.py --stop`) và xoá thư mục local nếu muốn.
- Nếu probe FAIL `600010`: IP VPS bị Turnstile chặn — VPS chỉ dùng được khi cài proxy dân cư (`TIK_PROXY`), còn không thì giữ relay ở máy PC. Muốn chạy luôn bot Telegram trên VPS (thay Render): `BOT_TOKEN=... DATA_DIR=./data TIK_TURNSTILE=ez python3 -m app.main` (cùng điều kiện IP sạch; `ez` giải local bằng Chrome trên Xvfb).
