# TikTok Boost Bot — bản web service cho Render

Bộ công cụ tăng Follow / Like / View TikTok (nhân từ `tik.py`) được đóng gói thành **một web service duy nhất**:
bot Telegram (chỉ admin điều khiển) + bảng điều khiển web + engine chạy nền, tất cả **dùng chung một kho dữ liệu**.
Mỗi **tài khoản** là một dòng, mỗi **mục tiêu** là một dòng — thêm/sửa/xoá hàng loạt bằng tin nhắn hoặc trên web.

- Bot: `@bufftittot_bot` (token đặt qua biến môi trường `BOT_TOKEN`, **không** lưu trong repo)
- Admin mặc định: Telegram ID `8249205817` (Forestsenk) + `8898990568` dự phòng (đổi bằng `ADMIN_IDS`)
- Chạy tốt trên **Render free** (1 web service, 1 tiến trình Python, chỉ cần `requests` + `rich`)

---

## 1. Tính năng & cách các phần nối nhau

```
              ┌───────────────────────────── Store (data/) ─────────────────────────────┐
              │ accounts.txt · targets.txt · settings.json · tik_state.json · usage.json│
              └───────▲───────────────────────▲─────────────────────────▲──────────────┘
                      │                       │                         │
      Telegram Bot (app/telegram_bot.py)   Web panel / API (app/web.py)  │
      /add /acc /set /run /status ...      /  /api/state /api/action    │
      /report /csv /logs /panel            /api/backup  /healthz        │
      /backup /restore /resetusage             │                         │
                      │                        │                         │
                      └────────────┬───────────┘                         │
                                   ▼                                     │
                    BoostEngine (app/engine.py) ◄── đọc rules/accounts/targets
                                   │  dựng client theo web (mỗi acc = 1 Endpoint)
                                   ▼
               tik_core.run() (app/tik_core.py) — worker nền
                 • quét targets.txt mỗi 5 giây (thêm mục tiêu khi đang chạy vẫn nhận)
                 • xoay Endpoint theo tài khoản, tôn trọng hạn mức ngày từng acc / web / tổng
                 • ghi tiến độ vào tik_state.json, bộ đếm vào usage.json
                                   │
                                   ▼
                     Báo cáo (/report) · CSV (/csv) · Trạng thái web/bot
```

| Module | Vai trò |
|---|---|
| `app/config.py` | Đọc biến môi trường (`BOT_TOKEN`, `ADMIN_IDS`, `PANEL_TOKEN`, `PORT`, `DATA_DIR`, `PUBLIC_URL`/`RENDER_EXTERNAL_URL`). Tự sinh `PANEL_TOKEN` vào `data/panel.json` nếu chưa đặt. |
| `app/accounts.py` | `AccountBook` — **mỗi tài khoản 1 dòng** `provider\|tên\|token\|cookie\|proxy\|hạn_mức_ngày`. Chuẩn hoá proxy, kiểm tra tên/provider/cap. |
| `app/targets.py` | `TargetBook` — **mỗi mục tiêu 1 dòng**: `@username`, link profile, link video, Video ID, hoặc tiền tố `follow: like: view: both:`. Tự nhận loại theo `mode` / `video_mode`. |
| `app/rules.py` | `Rules` + `RuleHolder` — toàn bộ quy tắc vận hành (xem bảng mục 5), kiểm tra miền giá trị, lưu `settings.json`. |
| `app/store.py` | `Store` — một nguồn sự thật dùng chung cho bot + web + engine; xuất CSV, export/import bundle sao lưu. |
| `app/engine.py` | `BoostEngine` — dựng client theo web đang bật, mỗi tài khoản thành 1 `Endpoint` (cookie/proxy/cap riêng), chạy `tik_core.run()` trong luồng nền, cung cấp `status()` cho bot/web. |
| `app/tik_core.py` | Engine gốc từ `tik.py` (đã bỏ tự cài pip, thêm hạn mức ngày + chọn endpoint theo tài khoản, log giới hạn 300 dòng). |
| `app/telegram_bot.py` | Bot Telegram dùng Bot API trực tiếp (long polling), chặn mọi user không nằm trong `ADMIN_IDS`, **bảng nút cố định (ReplyKeyboard) bấm là chạy + menu inline + đầy đủ lệnh**. |
| `app/web.py` | HTTP server thuần stdlib: bảng điều khiển HTML, API JSON, `/healthz` cho Render, `/api/backup`. |
| `app/main.py` | Điểm khởi động: `Store → BoostEngine → web server → bot polling`. |

**Liên thông:** mọi thay đổi từ bot hay web đều ghi vào cùng `Store`. Ví dụ: `/acc add` trên Telegram → `accounts.txt` → lần `/run` kế tiếp engine dựng thêm Endpoint; đổi quy tắc trên web → `settings.json` → bot `/rules` thấy ngay; engine ghi tiến độ → `/report` (bot) và thẻ "Task đang chạy" (web) cùng đọc một nguồn.

---

## 2. Chạy thử trên máy (local)

Yêu cầu: Python 3.10+ (Render dùng 3.12.7).

```powershell
cd C:\Users\anhnh\Downloads\tiktok\tiktok-boost
python -m pip install -r requirements.txt

$env:BOT_TOKEN   = "<BOT_TOKEN_TU_BOTFATHER>"  # token bot của bạn
$env:ADMIN_IDS   = "8249205817,8898990568"
$env:PANEL_TOKEN = "ma-tu-dat-tu-do"
$env:PORT        = "8080"
$env:DATA_DIR    = "./data"
python -m app.main
```

- Bot bắt đầu polling; bảng điều khiển ở `http://localhost:8080/` (nhập `PANEL_TOKEN`), health check `http://localhost:8080/healthz`.
- Không có `BOT_TOKEN`: web panel vẫn chạy để thao tác dữ liệu, bot không hoạt động.
- Không đặt `PANEL_TOKEN`: mã được tự sinh trong `data/panel.json`, xem bằng lệnh `/panel` sau khi bot chạy.
- Có thể chạy bằng Docker: `docker build -t tiktok-boost .` → `docker run -p 8080:8080 -v tiktok-data:/app/data -e BOT_TOKEN=... -e PANEL_TOKEN=... tiktok-boost`.

### Biến môi trường

| Biến | Bắt buộc | Mặc định | Ý nghĩa |
|---|---|---|---|
| `BOT_TOKEN` | Có (để bot chạy) | — | Token BotFather. **Không commit.** |
| `ADMIN_IDS` | Không | `8249205817,8898990568` | Danh sách Telegram user ID được điều khiển, cách nhau bởi dấu phẩy. |
| `PANEL_TOKEN` | Nên đặt | tự sinh trong `data/panel.json` | Mã truy cập bảng web/API (`X-Panel-Token` hoặc `?token=`). |
| `PORT` | Không | `8080` | Render tự gán. |
| `DATA_DIR` | Không | `./data` | Thư mục dữ liệu (`accounts.txt`, `targets.txt`, `settings.json`, `tik_state.json`, `usage.json`, `panel.json`). |
| `PUBLIC_URL` | Không | lấy `RENDER_EXTERNAL_URL` | URL công khai để `/panel` in link mở nhanh. |

---

## 3. Tài khoản — mỗi tài khoản một dòng

Định dạng (các trường ngăn bằng `|`, trường trống được phép bỏ ở cuối):

```
provider|ten|token|cookie|proxy|han_muc_ngay
```

| Trường | Ý nghĩa |
|---|---|
| `provider` | `tikfollowers` · `tikfames` · `leofame` |
| `ten` | Tên duy nhất toàn cục, chỉ `[a-z0-9._-]`, bắt đầu bằng chữ/số, tối đa 24 ký tự |
| `token` | `x-request-token` (tuỳ chọn — trống web tự cấp) |
| `cookie` | Cookie phiên (tuỳ chọn) |
| `proxy` | `http://user:pass@host:port` · `user:pass@host:port` · `host:port` · `host:port:user:pass` (tuỳ chọn) |
| `han_muc_ngay` | Số request `/api/process` mỗi ngày cho riêng acc (trống = theo `account_daily_cap`, `0` = không giới hạn) |

Rút gọn: `tikfames|tk2` là đủ. Web không có tài khoản nào sẽ chạy bằng **1 phiên ẩn danh** với cap chung `account_daily_cap`.

Ví dụ thêm hàng loạt trong bot (mỗi dòng 1 acc):

```
/acc add tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100
/acc add tikfames|tk2
/acc add leofame|leo1|||http://user:pass@5.6.7.8:8000
```

Hoặc dán nhiều dòng sau `/acc add`, hoặc dùng ô **Tài khoản** trên bảng web. Xem `accounts.example.txt`.

Lệnh quản lý: `/acc list` · `/acc del <tên>` · `/acc del all` · `/acc reload` (nạp lại từ đĩa).

---

## 4. Mục tiêu — mỗi mục tiêu một dòng

Nhận tự động:

| Nội dung dòng | Kết quả |
|---|---|
| `@username` hoặc `https://www.tiktok.com/@username` | Follow (theo web bật) |
| Link video/photo TikTok hoặc Video ID (dãy số ≥ 10 chữ số) | Like — hoặc View theo `video_mode` |
| `follow:<...>` | Ép chỉ Follow |
| `like:<...>` | Ép chỉ Like |
| `view:<...>` | Ép chỉ View |
| `both:<link video / id>` | Like + View (với username thì là Follow) |

- Web hỗ trợ loại nào thì mục tiêu tự chạy trên web đó: `tikfollowers` + `tikfames` (Follow, Like), `leofame` (Follow, View). Web không hỗ trợ loại thì bỏ qua.
- Mỗi mục tiêu chạy **một lần trên mỗi web theo loại**; kết quả lưu vào `tik_state.json`.
- Thêm khi engine đang chạy: tự nhận trong ~5 giây (worker quét lại `targets.txt`).

Ví dụ (xem thêm `targets.example.txt`):

```
@akarz29
https://www.tiktok.com/@shopvideo83
like:https://www.tiktok.com/@user/video/7412345678901234567
view:7412345678901234567
both:https://vt.tiktok.com/ZSxxxxxxx/
```

Lệnh: `/add @user` · `/add` rồi dán nhiều dòng · `/list` · `/del <nội dung>` · `/del #<số thứ tự>` · `/del all`. Giới hạn `max_targets` (mặc định 50).

---

## 5. Quy tắc vận hành & hạn mức

Lưu ở `data/settings.json`. Đổi bằng `/set <khoá> <giá trị>` trong bot hoặc thẻ **Quy tắc** trên web. **Đổi quy tắc / web / tài khoản khi engine đang chạy cần `/stop` rồi `/run` để áp dụng** (riêng `/resetusage` có hiệu lực ngay).

| Khoá | Mặc định | Miền | Ý nghĩa |
|---|---|---|---|
| `mode` | `auto` | `auto` `follow` `like` `view` `like+view` | Chế độ cho mục tiêu không ghi tiền tố. `auto`: username → follow, video → theo `video_mode`. |
| `video_mode` | `like` | `like` `view` `like+view` | Chế độ cho link video không ghi tiền tố. |
| `providers` | cả 3 web | danh sách trong `tikfollowers,tikfames,leofame` | Web đang bật (phải còn ít nhất 1). |
| `workers` | `8` | 1–64 | Số luồng worker tối đa. Render free yếu: nên 6–12. |
| `concurrency` | `2` | 1–16 | Số request song song mỗi web. 1 IP nên 1–2. |
| `pace` | `1.5` | 0.05–30 giây | Giãn cách giữa 2 lần gửi cùng web. 1 IP nên 1.5–3.0. |
| `amount` | `0` | 0–200 | Số lượng mỗi lần gửi (0 = server tự chọn). |
| `cooldown_sec` | `900` | 60–86400 | Chờ sau khi gửi xong / khi server bắt cooldown. |
| `sync` | `true` | `true`/`false` | Xuất phát đồng loạt các task cùng đợt. |
| `max_targets` | `50` | 1–500 | Tối đa số mục tiêu trong danh sách. |
| `account_daily_cap` | `150` | 0–100000 | Hạn mức request `/api/process` mỗi tài khoản mỗi ngày (0 = không giới hạn). |
| `provider_daily_cap` | `300` | 0–100000 | Hạn mức mỗi web mỗi ngày. |
| `global_daily_cap` | `600` | 0–100000 | Hạn mức tổng mọi web mỗi ngày. |

**Cách luật được thực thi trong engine:**

- `workers` → giới hạn tổng luồng worker; `concurrency` → semaphore theo web; `pace` → khoảng cách tối thiểu giữa 2 request cùng web; `amount` → số lượng gửi mỗi request; `cooldown_sec` → thời gian chờ mặc định sau khi xong / khi server yêu cầu.
- **Hạn mức ngày 3 tầng: tổng → web → tài khoản.** Trước mỗi lần gửi, engine kiểm tra cả ba; chạm ngưỡng nào thì nghỉ tới 00:10 hôm sau (và ghi log lý do). Tài khoản chạm cap bị loại khỏi vòng xoay Endpoint; hết tài khoản thì web tạm nghỉ.
- Server báo `daily_limit` → nghỉ web tới hôm sau; `cooldown/429` → chờ đúng hẹn; `5xx/timeout` liên tiếp → breaker giãn nhịp luỹ tiến.
- Bộ đếm lưu ở `data/usage.json`, tự cuộn theo ngày; `/resetusage` (hoặc nút web) đặt lại bộ đếm hôm nay về 0 cho tổng + web + tài khoản.
- Chỉ user trong `ADMIN_IDS` điều khiển được bot (cả tin nhắn lẫn nút bấm); người khác nhận "⛔ Bạn không có quyền…".

Ví dụ:

```
/set workers 6
/set concurrency 2
/set pace 2
/set amount 0
/set cooldown_sec 900
/set sync true
/set mode auto
/set video_mode like
/set providers tikfollowers,tikfames,leofame
/set account_daily_cap 150
/set provider_daily_cap 300
/set global_daily_cap 600
/set max_targets 50
```

---

## 6. Bot Telegram (chỉ admin): bảng nút + lệnh

### Bảng nút cố định — bấm là gửi, không cần gõ lệnh

Sau `/start` (hoặc `/menu`), dưới ô nhập luôn hiện **bảng nút cố định** (ReplyKeyboard, `is_persistent`). Bấm nút nào là Telegram gửi đúng nhãn nút đó; bot tự nhận diện nhãn (kể cả không dấu, vd `them muc tieu`, `quy tac`) và chạy hành động — **không cần gõ lệnh**.
Gợi ý lệnh khi gõ `/` đã tắt: mỗi lần khởi động bot gọi `deleteMyCommands` (không đăng ký `setMyCommands` nữa); lệnh slash vẫn gõ tay được nếu cần.

| Hàng | Nút | Việc bot làm |
|---|---|---|
| 1 | ▶️ Chạy · ⏹ Dừng | Bật / tắt engine |
| 2 | 📊 Trạng thái · 📈 Báo cáo | Trạng thái + hạn mức · báo cáo từng mục tiêu |
| 3 | 🎯 Mục tiêu · 👤 Tài khoản | Xem danh sách + nút ❌ xoá từng mục / 🧹 Xoá tất cả (có xác nhận) |
| 4 | ➕ Thêm mục tiêu · ➕ Thêm tài khoản | Bot mở phiên nhập (10 phút): tin nhắn kế tiếp, mỗi dòng 1 mục / 1 acc → tự thêm hàng loạt |
| 5 | ⚙️ Quy tắc · 🧩 Web | Bảng quy tắc có nút xoay vòng (`mode`, `video_mode`, `sync`), nút ✏️ sửa số (bấm rồi gửi số), nút bật/tắt từng web |
| 6 | 📜 Log · 📤 CSV | 40 dòng log gần nhất · file CSV kết quả |
| 7 | 🌐 Bảng web · 💾 Sao lưu | Link + mã bảng web · file JSON sao lưu |
| 8 | ♻️ Reset hạn mức · ❓ Hướng dẫn | Hỏi xác nhận ✅/⬅️ rồi đặt lại bộ đếm hôm nay · hướng dẫn đầy đủ |

- **Thêm nhanh bằng nút:** bấm ➕ Thêm mục tiêu → gửi tin nhắn chứa nhiều dòng (mỗi dòng 1 mục tiêu) → bot tự thêm và báo số lượng. Tương tự ➕ Thêm tài khoản.
- **Huỷ phiên nhập:** bấm bất kỳ nút nào khác trên bảng (hoặc gõ lệnh `/...`).
- **Văn bản lạ:** bot nhắc "Bấm nút trên bảng điều khiển bên dưới…" và gửi lại bảng nút.
- **Xoá từng mục:** trong danh sách 🎯 / 👤 bấm nút ❌ cạnh dòng đó (mã hash ngắn, bấm là xoá ngay); 🧹 Xoá tất cả luôn hỏi xác nhận trước.
- **Sửa quy tắc bằng nút:** ⚙️ Quy tắc → bấm nút ✏️ `workers` → gửi số mới → bot lưu và hiện lại bảng. Các nút 🔁 tự xoay vòng giá trị. Engine đang chạy thì cần ⏹ Dừng rồi ▶️ Chạy để áp dụng.
- **♻️ Reset hạn mức** qua nút luôn hỏi xác nhận (khác lệnh `/resetusage` áp dụng ngay).
- Mọi callback nút đều kiểm tra `ADMIN_IDS`; callback của người khác bị từ chối.

### Bảng lệnh (vẫn dùng được đầy đủ)

| Lệnh | Chức năng |
|---|---|
| `/start` · `/menu` | Menu chính + bảng nút cố định + nút inline (Chạy, Dừng, Trạng thái, Báo cáo, Mục tiêu, Tài khoản, Web, Quy tắc, Log, CSV, Bảng web, Sao lưu) |
| `/help` | Hướng dẫn đầy đủ + quy tắc bắt buộc |
| `/add <...>` | Thêm mục tiêu (1 dòng hoặc nhiều dòng) |
| `/list` · `/targets` | Danh sách mục tiêu kèm loại (FOLLOW/LIKE/VIEW) và cảnh báo nếu chưa có web hỗ trợ |
| `/del <nội dung\|#số\|all>` | Xoá mục tiêu |
| `/acc list` · `/acc add <dòng>` · `/acc del <tên\|all>` · `/acc reload` | Quản lý tài khoản (mỗi dòng 1 acc) |
| `/rules` | Xem quy tắc hiện tại + mô tả từng khoá |
| `/set <khoá> <giá trị>` | Đổi quy tắc |
| `/providers` | Xem web + nút bật/tắt từng web |
| `/run` · `/stop` | Chạy / dừng engine |
| `/status` | Trạng thái engine, tiến độ thực tăng, hạn mức hôm nay, task đang chạy, trạng thái từng web |
| `/report` | Báo cáo chi tiết từng mục tiêu (thực tăng / API / số lần / ghi chú) |
| `/csv` | Gửi file CSV kết quả (`ket_qua_*.csv`) |
| `/logs` | 40 dòng log gần nhất |
| `/panel` | Link bảng web + mã truy cập |
| `/backup` | Gửi file JSON sao lưu (quy tắc + tài khoản + mục tiêu + tiến độ) |
| `/restore` | Gửi kèm file `.json` bản sao lưu để khôi phục (nhớ `/stop` trước) |
| `/resetusage` | Đặt lại bộ đếm hạn mức hôm nay |

---

## 7. Bảng điều khiển web

- Mở `https://<service>.onrender.com/` → nhập mã `PANEL_TOKEN` (hoặc `/panel` trong bot để lấy link `/?token=...`).
- Xem tổng quan (Follow/Like/View thực, request, bảng web + hạn mức + tạm nghỉ), thêm/xoá mục tiêu, thêm/xoá tài khoản, sửa & lưu quy tắc, bật/tắt web, Chạy/Dừng, task đang chạy, log gần đây, tải sao lưu.
- API (cần header `X-Panel-Token: <PANEL_TOKEN>` hoặc `?token=`):

| Method | Đường dẫn | Mô tả |
|---|---|---|
| GET | `/healthz` | Health check cho Render — trả `ok` (không cần token) |
| GET | `/` | Bảng điều khiển HTML |
| GET | `/api/state` | Toàn bộ trạng thái: `status` (rules, totals, usage, task, providers, logs…), `targets`, `accounts` |
| POST | `/api/action` | `{"action": "..."}`: `start`, `stop`, `add_targets` (`text`), `del_target` (`what`), `clear_targets`, `add_accounts` (`text`), `del_account` (`name`), `clear_accounts`, `set_rule` (`key`,`value`), `set_rules` (`rules`), `toggle_provider` (`provider`), `reset_usage` |
| GET | `/api/backup` | Tải bundle JSON sao lưu |

---

## 8. Triển khai lên Render

Repo GitHub: `https://github.com/NamhoangAz/tiktok-boost-bot` (nhánh `main`).
**Token bot không nằm trong repo** — chỉ đặt trên Render.

### Cách A — Render Blueprint (khuyến nghị, một bấm)

1. Mở: **https://render.com/deploy?repo=https://github.com/NamhoangAz/tiktok-boost-bot**
2. Render đọc `render.yaml`, hiện form điền biến `sync: false`:
   - `BOT_TOKEN` = token bot của bạn (BotFather)
   - `PANEL_TOKEN` = mã tự đặt (dài, khó đoán) — nếu bỏ trống Render sẽ để rỗng và app tự sinh vào `data/panel.json` (mất khi redeploy → khi đó xem `/panel` sau mỗi lần deploy)
3. Bấm **Apply / Deploy**. Render tự build `pip install -r requirements.txt` và chạy `python -m app.main`, health check `/healthz`, region `singapore`, plan `free`, `ADMIN_IDS=8249205817,8898990568`, `DATA_DIR=./data`.
4. Đợi deploy xanh → mở Telegram, nhắn `/start` cho `@bufftittot_bot` → thấy bảng nút bên dưới ô nhập. Nếu chat cũ chưa hiện bảng nút: gõ `/start` một lần (hoặc xoá chat/restart Telegram) để Telegram vẽ lại bàn phím.

### Cách B — tự tạo Web Service thủ công

- New → Web Service → kết nối repo → Branch `main`, Runtime **Python 3**, Region Singapore, Instance **Free**.
- Build Command: `pip install -r requirements.txt`
- Start Command: `python -m app.main`
- Health Check Path: `/healthz`
- Environment: `BOT_TOKEN` (secret) · `ADMIN_IDS=8249205817,8898990568` · `PANEL_TOKEN` (secret) · `DATA_DIR=./data` · `PYTHON_VERSION=3.12.7`

### Cách C — Render API (tuỳ chọn)

```powershell
.\scripts\deploy_render.ps1 -RenderApiKey "rnd_..." -BotToken "<BOT_TOKEN_TU_BOTFATHER>" -PanelToken "ma-tu-dat"
```

### Lưu ý quan trọng với Render free

- **Ngủ sau ~15 phút không có request.** Web service free spin down → bot Telegram offline theo. Bật keepalive ping `https://<service>.onrender.com/healthz` mỗi 5–10 phút bằng cron-job.org / UptimeRobot / GitHub Actions schedule (1 workflow ping `/healthz` mỗi 10 phút là đủ đánh thức vừa kịp). Khi tỉnh, bot tự polling tiếp.
- **Ổ đĩa tạm thời (ephemeral).** Mỗi lần deploy/restart/spin-down, thư mục `data/` trở về rỗng: mất danh sách tài khoản, mục tiêu, quy tắc, tiến độ và bộ đếm hạn mức. Cách xử lý:
  1. Sau khi cấu hình xong, gõ `/backup` để nhận file JSON và lưu lại (hoặc tải ở nút **Tải bản sao lưu** trên web).
  2. Sau mỗi lần deploy/restart, gửi lại file đó cho bot kèm `/restore` (hoặc caption `/restore`).
  3. Muốn giữ dữ liệu vĩnh viễn: nâng plan Starter rồi bỏ chú thích khối `disk` trong `render.yaml` (mount `/var/data`) và đổi `DATA_DIR=/var/data`.
- Render free có giới hạn ~750 instance-hour/tháng cho toàn tài khoản; một service chạy 24/7 vừa chạm mức đó.

---

## 9. Sao lưu / khôi phục & CSV

- `/backup` → file `backup_YYYYMMDD_HHMMSS.json` chứa `rules`, `accounts`, `targets`, `tik_state`. Tải về hoặc chuyển tiếp vào chat.
- `/restore` (gửi kèm file `.json`, chỉ khi engine đã `/stop`) → nạp lại quy tắc, tài khoản, mục tiêu, tiến độ. Bot báo lại số dòng đã nạp.
- `/csv` → file `ket_qua_*.csv` (UTF-8 BOM, mở Excel tiếng Việt không lỗi font): `kind, provider, username, aweme_id, base, cur, delta, api_total, real_total, requests_ok, note`.

---

## 10. Bảo mật

- **Không bao giờ** commit `BOT_TOKEN`, `PANEL_TOKEN` hay thư mục `data/` (`.gitignore` đã chặn `data/`, `.env`, `backup_*.json`, `ket_qua_*.csv`). Nếu token bot từng bị lộ, mở BotFather → `/revoke` rồi cập nhật `BOT_TOKEN` trên Render.
- Bot chỉ phục vụ các ID trong `ADMIN_IDS`; tin nhắn và callback từ người khác bị từ chối và ghi log phía server.
- Bảng web/API yêu cầu `PANEL_TOKEN` (so sánh hằng thời gian). Dùng token dài; đổi bằng cách sửa env `PANEL_TOKEN` trên Render rồi redeploy.
- `accounts.txt` chứa token/cookie/proxy của bạn — chỉ nằm trong `data/` trên server hoặc trong file backup bạn tự giữ.

---

## 11. Kiểm thử & cấu trúc thư mục

```powershell
python -m compileall -q app tests
python tests/smoke_test.py
```

Smoke test chạy **hoàn toàn offline** (không gửi request tới web TikTok/Telegram): kiểm tra parse tài khoản/mục tiêu, quy tắc + hạn mức, export/import + CSV, dựng Endpoint theo tài khoản, `start/stop` engine với `run()` giả lập, các endpoint web (`/healthz`, 401, `/api/state`, `/api/action`, `/api/backup`), lệnh + callback bot (chặn người lạ, thêm/xoá, backup/csv), **bảng nút ReplyKeyboard (nhận diện nhãn có/không dấu, bấm nút thêm hàng loạt, sửa quy tắc, xoá theo hash, reset có xác nhận, admin `8249205817`)**, và sự hiện diện của file deploy.

```
tiktok-boost/
├── app/
│   ├── __init__.py
│   ├── config.py          # env + PANEL_TOKEN
│   ├── accounts.py        # mỗi acc 1 dòng
│   ├── targets.py         # mỗi mục tiêu 1 dòng
│   ├── rules.py           # quy tắc + hạn mức
│   ├── store.py           # kho dùng chung + backup/CSV
│   ├── engine.py          # BoostEngine (client/endpoint, start/stop, status)
│   ├── tik_core.py        # engine gốc từ tik.py (đã vá hạn mức + endpoint)
│   ├── telegram_bot.py    # bot Telegram (chỉ admin)
│   ├── web.py             # bảng web + API + /healthz
│   └── main.py            # entrypoint: python -m app.main
├── tests/smoke_test.py
├── scripts/deploy_render.ps1
├── render.yaml            # Render Blueprint
├── Dockerfile             # tuỳ chọn (local/VPS)
├── requirements.txt       # requests, rich
├── accounts.example.txt
├── targets.example.txt
├── .gitignore
└── README.md
```

Dữ liệu sinh ra khi chạy (không commit): `data/accounts.txt`, `data/targets.txt`, `data/settings.json`, `data/tik_state.json`, `data/usage.json`, `data/panel.json`, `data/ket_qua_*.csv`, `data/backup_*.json`.

---

## 12. Xử lý sự cố nhanh

| Hiện tượng | Kiểm tra |
|---|---|
| Bot không trả lời `/start` | Service trên Render có đang chạy không (mở `/healthz` trên URL thật của service); log Render có dòng `[bot] @bufftittot_bot online` không; `BOT_TOKEN` đúng chưa; Telegram ID của bạn có trong `ADMIN_IDS` không (log in `[bot] từ chối user ...` hoặc `[bot] getUpdates lỗi ...`). |
| Không thấy bảng nút dưới ô nhập | Gõ `/start` hoặc `/menu` một lần để bot gửi lại ReplyKeyboard; kiểm tra đúng chat với `@bufftittot_bot`; nếu chat quá cũ, xoá chat hoặc restart Telegram. |
| Gõ `/` vẫn hiện danh sách lệnh cũ | Bot đã gọi `deleteMyCommands` khi khởi động (kiểm tra log/khởi động lại service); Telegram client caches — đóng/mở lại chat hoặc restart app. |
| Bấm nút mà bot không phản hồi | Xem log Render: service có đang ngủ/spin down không, hay `getUpdates` báo lỗi (sai token, trùng polling với tiến trình khác). |
| Web trả 401 | Nhập đúng `PANEL_TOKEN`; nếu chưa từng đặt env → xem `/panel` trong bot hoặc file `data/panel.json`. |
| `/set` xong nhưng engine vẫn chạy như cũ | Cần `/stop` rồi `/run` (trừ `/resetusage`). |
| Log "Chưa có mục tiêu" / "Chưa bật web nào" | Thêm mục tiêu `/add ...`; kiểm tra `/providers` còn ít nhất 1 web bật. |
| Ghi chú "Hết hạn mức …" | Chạm `account_daily_cap` / `provider_daily_cap` / `global_daily_cap`; chờ sang ngày (tự cuộn) hoặc `/resetusage` / tăng cap. |
| Web báo tạm nghỉ tới HH:MM | Server trả `daily_limit` / `cooldown` / quá tải 5xx — engine tự chờ, hết giờ tự chạy lại. |
| Deploy/restart xong mất dữ liệu | Đúng hành vi đĩa tạm của Render free — `/backup` thường xuyên, khôi phục bằng `/restore`, hoặc gắn disk trả phí. |
| Token/cookie acc có vấn đề | `/acc add` acc mới kèm token/cookie/proxy riêng; acc lỗi liên tục sẽ bị engine giãn nhịp / bỏ sau 8 lần. |
