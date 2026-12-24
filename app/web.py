"""Bảng điều khiển web + API JSON (chạy cùng tiến trình với bot, phục vụ /healthz cho Render).

Tất cả thao tác đều gọi chung một Store + BoostEngine với bot Telegram
=> thay đổi từ web hiện ngay trong bot và ngược lại.

Xác thực: header `X-Panel-Token` hoặc query `?token=` trùng config.PANEL_TOKEN.
"""
from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config, tik_core
from .engine import BoostEngine
from .store import Store

ENGINE: BoostEngine | None = None
STORE: Store | None = None

INDEX_HTML = """<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TikTok Boost — Bảng điều khiển</title>
<style>
:root{--bg:#0b1020;--card:#141b31;--line:#243056;--tx:#e6ecff;--mut:#8ea0c9;--ok:#34d399;--warn:#fbbf24;--bad:#f87171;--acc:#60a5fa}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:14px 18px;border-bottom:1px solid var(--line);background:#0e1428;position:sticky;top:0;z-index:5}
h1{font-size:16px;margin:0 12px 0 0} .pill{padding:4px 10px;border-radius:99px;font-weight:700;font-size:12px;background:#1e293b}
.pill.run{background:#064e3b;color:var(--ok)} .pill.stop{background:#334155;color:var(--mut)}
button{cursor:pointer;border:1px solid var(--line);background:#1b2547;color:var(--tx);padding:7px 12px;border-radius:8px;font-weight:600}
button:hover{border-color:var(--acc)} button.primary{background:#1d4ed8;border-color:#1d4ed8} button.danger{background:#7f1d1d;border-color:#991b1b}
button:disabled{opacity:.5;cursor:default}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px;padding:14px 18px 40px;max-width:1500px;margin:auto}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.card h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:0 0 10px}
.kpis{display:flex;gap:10px;flex-wrap:wrap}.kpi{flex:1;min-width:90px;background:#0f1730;border:1px solid var(--line);border-radius:10px;padding:10px}
.kpi b{display:block;font-size:20px;color:var(--ok)}.kpi span{color:var(--mut);font-size:11px;text-transform:uppercase}
textarea,input,select{width:100%;background:#0f1730;color:var(--tx);border:1px solid var(--line);border-radius:8px;padding:8px;font:inherit}
textarea{min-height:86px;font-family:ui-monospace,Consolas,monospace;font-size:12px}
label{display:block;color:var(--mut);font-size:12px;margin:8px 0 3px}
.row{display:flex;gap:8px;align-items:center;margin-top:8px;flex-wrap:wrap}.row>*{flex:1}
.row button{flex:0 0 auto}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:8px}
ul.list{list-style:none;margin:10px 0 0;padding:0;max-height:230px;overflow:auto;border:1px solid var(--line);border-radius:8px}
ul.list li{display:flex;justify-content:space-between;gap:8px;padding:6px 8px;border-bottom:1px solid #1a2444;font-size:12px;word-break:break-all}
ul.list li:last-child{border-bottom:0} ul.list button{padding:2px 8px;font-size:11px;background:#3b1d1d;border-color:#5b2626}
table{width:100%;border-collapse:collapse;font-size:12px}th,td{text-align:left;padding:5px 6px;border-bottom:1px solid #1c2748;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:220px}
th{color:var(--mut);font-weight:600}
pre{background:#0b1226;border:1px solid var(--line);border-radius:8px;padding:8px;font-size:11px;max-height:210px;overflow:auto;white-space:pre-wrap;margin:0}
.tag{display:inline-block;background:#1e293b;border-radius:6px;padding:1px 6px;font-size:11px;margin-right:4px}
.tag.ok{color:var(--ok)}.tag.bad{color:var(--bad)}.tag.warn{color:var(--warn)}
#toast{position:fixed;right:14px;bottom:14px;background:#0f1730;border:1px solid var(--acc);padding:10px 14px;border-radius:10px;display:none;max-width:420px;z-index:20}
#gate{position:fixed;inset:0;background:rgba(5,8,18,.95);display:flex;align-items:center;justify-content:center;z-index:30}
#gate .box{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px;width:min(420px,92vw)}
.hint{color:var(--mut);font-size:12px;margin-top:6px}
</style>
</head>
<body>
<div id="gate"><div class="box">
  <h2 style="margin-top:0">TikTok Boost — đăng nhập</h2>
  <p class="hint">Nhập mã truy cập (lệnh /panel trong bot Telegram).</p>
  <input id="gateToken" placeholder="Mã truy cập" autocomplete="off">
  <div class="row"><button class="primary" onclick="saveToken()">Vào bảng điều khiển</button></div>
  <div class="hint" id="gateErr"></div>
</div></div>
<header>
  <h1>⚡ TikTok Boost</h1>
  <span class="pill stop" id="statePill">…</span>
  <span id="upTime" class="hint"></span>
  <span style="flex:1"></span>
  <button class="primary" onclick="act('start')">▶️ Chạy</button>
  <button class="danger" onclick="act('stop')">⏹ Dừng</button>
  <button onclick="loadState()">🔄 Làm mới</button>
</header>
<main>
  <section class="card">
    <h2>Tổng quan</h2>
    <div class="kpis">
      <div class="kpi"><b id="kFollow">0</b><span>Follow thực</span></div>
      <div class="kpi"><b id="kLike">0</b><span>Like thực</span></div>
      <div class="kpi"><b id="kView">0</b><span>View thực</span></div>
      <div class="kpi"><b id="kReq">0</b><span>Request</span></div>
    </div>
    <div class="hint" id="usageLine" style="margin-top:10px"></div>
    <div class="hint" id="errLine"></div>
    <h2 style="margin-top:14px">Web (provider)</h2>
    <table><thead><tr><th>Web</th><th>Bật</th><th>Loại</th><th>Acc</th><th>Hôm nay</th><th>Tạm nghỉ</th></tr></thead>
    <tbody id="provBody"></tbody></table>
  </section>

  <section class="card">
    <h2>Mục tiêu (mỗi dòng 1 mục tiêu)</h2>
    <textarea id="tgtIn" placeholder="@username&#10;like:https://www.tiktok.com/@user/video/7412345678901234567&#10;view:7412345678901234567&#10;both:https://vt.tiktok.com/ZSxxxx/"></textarea>
    <div class="row"><button class="primary" onclick="addTargets()">➕ Thêm mục tiêu</button><button class="danger" onclick="clearTargets()">Xoá tất cả</button></div>
    <ul class="list" id="tgtList"></ul>
    <div class="hint" id="tgtCount"></div>
  </section>

  <section class="card">
    <h2>Tài khoản (mỗi tài khoản 1 dòng)</h2>
    <textarea id="accIn" placeholder="provider|ten|token|cookie|proxy|han_muc_ngay&#10;tikfollowers|tk1|||http://user:pass@1.2.3.4:8000|100&#10;tikfames|tk2&#10;leofame|leo1"></textarea>
    <div class="row"><button class="primary" onclick="addAccounts()">➕ Thêm tài khoản</button><button class="danger" onclick="clearAccounts()">Xoá tất cả</button></div>
    <ul class="list" id="accList"></ul>
    <div class="hint">Web không có tài khoản sẽ dùng 1 phiên ẩn danh theo hạn mức chung.</div>
  </section>

  <section class="card">
    <h2>Quy tắc</h2>
    <div class="grid2">
      <div><label>mode</label><select id="r_mode"></select></div>
      <div><label>video_mode</label><select id="r_video_mode"></select></div>
      <div><label>workers</label><input id="r_workers" type="number"></div>
      <div><label>concurrency</label><input id="r_concurrency" type="number"></div>
      <div><label>pace (giây)</label><input id="r_pace" type="number" step="0.1"></div>
      <div><label>amount (0 = server chọn)</label><input id="r_amount" type="number"></div>
      <div><label>cooldown_sec</label><input id="r_cooldown_sec" type="number"></div>
      <div><label>max_targets</label><input id="r_max_targets" type="number"></div>
      <div><label>account_daily_cap</label><input id="r_account_daily_cap" type="number"></div>
      <div><label>provider_daily_cap</label><input id="r_provider_daily_cap" type="number"></div>
      <div><label>global_daily_cap</label><input id="r_global_daily_cap" type="number"></div>
      <div><label>sync</label><select id="r_sync"><option value="true">true</option><option value="false">false</option></select></div>
    </div>
    <label>Web bật</label>
    <div id="provToggles" class="row"></div>
    <div class="row" style="margin-top:10px">
      <button class="primary" onclick="saveRules()">💾 Lưu quy tắc</button>
      <button onclick="act('reset_usage')">♻️ Đặt lại bộ đếm hôm nay</button>
    </div>
    <div class="hint">Đổi quy tắc/web/tài khoản khi engine đang chạy cần Dừng rồi Chạy lại để áp dụng.</div>
  </section>

  <section class="card">
    <h2>Task đang chạy</h2>
    <div style="max-height:300px;overflow:auto">
    <table><thead><tr><th>Loại</th><th>Mục tiêu</th><th>Web</th><th>Thực</th><th>API</th><th>Lần</th><th>Trạng thái</th></tr></thead>
    <tbody id="taskBody"></tbody></table>
    </div>
  </section>

  <section class="card">
    <h2>Log gần đây</h2>
    <pre id="logBox">(chưa có)</pre>
    <div class="row"><button onclick="downloadBackup()">💾 Tải bản sao lưu (.json)</button></div>
  </section>
</main>
<div id="toast"></div>
<script>
const MODES=["auto","follow","like","view","like+view"], VMODES=["like","view","like+view"];
let TOKEN=localStorage.getItem("panel_token")||new URLSearchParams(location.search).get("token")||"";
let STATE=null, RULE_DIRTY=false;
for(const id of ["mode","video_mode"]){const s=document.getElementById("r_"+id);(id==="mode"?MODES:VMODES).forEach(v=>s.add(new Option(v,v)))}
document.getElementById("gateToken").value=TOKEN;
if(TOKEN) localStorage.setItem("panel_token",TOKEN);
function showGate(err){document.getElementById("gate").style.display="flex";document.getElementById("gateErr").textContent=err||""}
function saveToken(){TOKEN=document.getElementById("gateToken").value.trim();localStorage.setItem("panel_token",TOKEN);location.reload()}
function toast(m,ms){const t=document.getElementById("toast");t.textContent=m;t.style.display="block";clearTimeout(window._tt);window._tt=setTimeout(()=>t.style.display="none",ms||3200)}
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]))}
function fmt(n){return Number(n||0).toLocaleString("vi-VN")}
function hms(sec){sec=Math.max(0,Math.floor(sec));const h=Math.floor(sec/3600),m=Math.floor(sec%3600/60),s=sec%60;return (h?h+"h ":"")+String(m).padStart(2,"0")+":"+String(s).padStart(2,"0")}
function hhmmss(ep){return new Date(ep*1000).toLocaleTimeString("vi-VN",{hour12:false})}
async function api(path,body){
  const opt=body?{method:"POST",headers:{"Content-Type":"application/json","X-Panel-Token":TOKEN},body:JSON.stringify(body)}:{headers:{"X-Panel-Token":TOKEN}};
  const r=await fetch(path,opt);
  if(r.status===401){showGate("Sai hoặc thiếu mã truy cập");throw new Error("unauthorized")}
  const j=await r.json(); if(!j.ok) throw new Error(j.message||"lỗi"); return j;
}
async function act(action,extra){
  try{const j=await api("/api/action",Object.assign({action},extra||{}));if(j.message)toast(j.message);loadState();}
  catch(e){toast("⚠ "+e.message)}
}
async function loadState(){
  if(!TOKEN) return showGate();
  try{
    const r=await fetch("/api/state",{headers:{"X-Panel-Token":TOKEN}});
    if(r.status===401) return showGate("Sai hoặc thiếu mã truy cập");
    if(!r.ok) return;
    document.getElementById("gate").style.display="none";
    STATE=await r.json(); render();
  }catch(e){}
}
function render(){
  const s=STATE; if(!s) return;
  const st=s.status, r=st.rules, tot=st.totals, u=st.usage;
  const pill=document.getElementById("statePill");
  pill.textContent=st.running?"● ĐANG CHẠY":"○ ĐANG DỪNG"; pill.className="pill "+(st.running?"run":"stop");
  document.getElementById("upTime").textContent=st.running?("⏱ "+hms(st.now-st.started_at)+" · "+st.tasks.length+" task"):"";
  document.getElementById("kFollow").textContent=fmt(tot.follow_real);
  document.getElementById("kLike").textContent=fmt(tot.like_real);
  document.getElementById("kView").textContent=fmt(tot.view_real);
  document.getElementById("kReq").textContent=fmt(st.requests_made);
  document.getElementById("usageLine").textContent="Hạn mức hôm nay ("+u.day+"): tổng "+u.global+"/"+(r.global_daily_cap||"∞")+" · mỗi web "+(r.provider_daily_cap||"∞")+" · mỗi acc "+(r.account_daily_cap||"∞");
  document.getElementById("errLine").textContent=st.last_error?("⚠ "+st.last_error):"";
  document.getElementById("provBody").innerHTML=st.providers.map(p=>{
    const paused=p.paused_until>st.now?("<span class='tag warn'>⏸ "+hhmmss(p.paused_until)+"</span> "):"";
    return "<tr><td>"+esc(p.name)+"</td><td>"+(p.enabled?"✅":"—")+"</td><td>"+esc(p.kinds.join("+"))+"</td><td>"+p.accounts+"</td><td>"+p.used+"/"+(p.cap||"∞")+"</td><td>"+paused+esc(p.paused_reason||"")+"</td></tr>"
  }).join("");
  document.getElementById("tgtCount").textContent=s.targets.length+" / "+r.max_targets+" mục tiêu";
  document.getElementById("tgtList").innerHTML=s.targets.map((t,i)=>"<li><span>"+(i+1)+". "+esc(t)+"</span><button onclick='delTarget("+JSON.stringify(t).replace(/'/g,"&#39;")+")'>Xoá</button></li>").join("")||"<li>(trống)</li>";
  document.getElementById("accList").innerHTML=s.accounts.map(a=>{
    const flags=(a.proxy?" proxy":"")+(a.has_token?" token":"")+(a.has_cookie?" cookie":"");
    return "<li><span>"+esc(a.provider)+" | "+esc(a.name)+" · "+a.used+"/"+(a.cap||"∞")+" hôm nay · "+(flags||"ẩn danh")+"</span><button onclick='delAccount("+JSON.stringify(a.name).replace(/'/g,"&#39;")+")'>Xoá</button></li>"
  }).join("")||"<li>(chưa có — mỗi web dùng 1 phiên ẩn danh)</li>";
  if(!RULE_DIRTY){
    const ids=["mode","video_mode","workers","concurrency","pace","amount","cooldown_sec","max_targets","account_daily_cap","provider_daily_cap","global_daily_cap","sync"];
    for(const k of ids){const el=document.getElementById("r_"+k); if(el) el.value=r[k]}
    document.getElementById("provToggles").innerHTML=st.providers.map(p=>"<label style='flex:0 0 auto;color:var(--tx)'><input type='checkbox' style='width:auto' "+(p.enabled?"checked":"")+" onchange=\"toggleProvider('"+p.id+"')\"> "+esc(p.name)+"</label>").join("");
  }
  document.getElementById("taskBody").innerHTML=st.tasks.map(t=>{
    const name=t.username?("@"+t.username):(t.aweme_id||String(t.raw||"").slice(0,24));
    const ph=(t.dead?"<span class='tag bad'>bỏ</span>":"")+esc(t.phase||"")+(t.note?" · "+esc(t.note):"");
    return "<tr><td><span class='tag'>"+esc((t.kind||"").toUpperCase())+"</span></td><td title='"+esc(t.raw)+"'>"+esc(name)+"</td><td>"+esc(t.provider_name||t.provider)+"</td><td>"+fmt(t.real_total)+"</td><td>"+fmt(t.api_total)+"</td><td>"+fmt(t.ok)+"</td><td title='"+esc(ph)+"'>"+ph+"</td></tr>"
  }).join("")||"<tr><td colspan='7'>(chưa có task)</td></tr>";
  document.getElementById("logBox").textContent=(st.logs||[]).slice(-40).map(x=>"["+x[0]+"] "+x[2]).join("\\n")||"(chưa có)";
}
function addTargets(){const text=document.getElementById("tgtIn").value.trim();if(!text)return toast("Nhập ít nhất 1 mục tiêu");act("add_targets",{text}).then(()=>document.getElementById("tgtIn").value="")}
function delTarget(t){act("del_target",{what:t})}
function clearTargets(){if(confirm("Xoá toàn bộ mục tiêu?"))act("clear_targets")}
function addAccounts(){const text=document.getElementById("accIn").value.trim();if(!text)return toast("Nhập ít nhất 1 tài khoản");act("add_accounts",{text}).then(()=>document.getElementById("accIn").value="")}
function delAccount(n){act("del_account",{name:n})}
function clearAccounts(){if(confirm("Xoá toàn bộ tài khoản?"))act("clear_accounts")}
function toggleProvider(id){RULE_DIRTY=true;act("toggle_provider",{provider:id}).then(()=>{RULE_DIRTY=false;loadState()})}
function saveRules(){
  const keys=["mode","video_mode","workers","concurrency","pace","amount","cooldown_sec","max_targets","account_daily_cap","provider_daily_cap","global_daily_cap","sync"];
  const rules={}; for(const k of keys) rules[k]=document.getElementById("r_"+k).value;
  api("/api/action",{action:"set_rules",rules}).then(j=>{RULE_DIRTY=false;toast(j.message||"Đã lưu quy tắc");loadState()}).catch(e=>toast("⚠ "+e.message));
}
function downloadBackup(){
  fetch("/api/backup",{headers:{"X-Panel-Token":TOKEN}}).then(r=>r.blob()).then(b=>{const a=document.createElement("a");a.href=URL.createObjectURL(b);a.download="tiktok-boost-backup.json";a.click()}).catch(()=>toast("⚠ không tải được bản sao lưu"));
}
document.querySelectorAll("input,select").forEach(el=>el.addEventListener("input",()=>{if(el.id.startsWith("r_"))RULE_DIRTY=true}));
loadState(); setInterval(loadState,5000);
</script>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    server_version = "TikTokBoost/1.0"

    def log_message(self, fmt: str, *args) -> None:  # bớt spam log
        return

    # ---------- helpers ----------
    def _authed(self, query: dict) -> bool:
        tok = self.headers.get("X-Panel-Token") or (query.get("token") or [""])[0]
        return bool(tok) and secrets.compare_digest(str(tok), config.PANEL_TOKEN)

    def _send_json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 200_000:
                return {}
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _state_payload(self) -> dict:
        st = ENGINE.status()
        accounts = [
            {
                "provider": a.provider, "name": a.name, "usage_key": a.usage_key,
                "proxy": bool(a.proxy), "has_token": bool(a.token), "has_cookie": bool(a.cookie),
            }
            for a in STORE.accounts.list()
        ]
        # ghép used/cap từ st["accounts"] (cùng thứ tự nguồn)
        used = {x["usage_key"]: x for x in st["accounts"]}
        for a in accounts:
            info = used.get(a["usage_key"]) or {}
            a["used"] = info.get("used", 0)
            a["cap"] = info.get("cap", 0)
        return {
            "ok": True,
            "status": st,
            "targets": STORE.targets.list(),
            "accounts": accounts,
        }

    # ---------- routes ----------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        if path == "/healthz":
            self.send_response(200)
            body = b"ok"
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/", "/index.html"):
            self._send_html(200, INDEX_HTML)
            return
        if path == "/api/state":
            if not self._authed(qs):
                self._send_json(401, {"ok": False, "message": "unauthorized"})
                return
            try:
                self._send_json(200, self._state_payload())
            except Exception as e:  # noqa: BLE001
                self._send_json(500, {"ok": False, "message": f"{type(e).__name__}: {e}"})
            return
        if path == "/api/backup":
            if not self._authed(qs):
                self._send_json(401, {"ok": False, "message": "unauthorized"})
                return
            body = json.dumps(STORE.export_bundle(), ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="tiktok-boost-backup.json"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._send_json(404, {"ok": False, "message": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/api/action":
            self._send_json(404, {"ok": False, "message": "not found"})
            return
        qs = parse_qs(parsed.query)
        if not self._authed(qs):
            self._send_json(401, {"ok": False, "message": "unauthorized"})
            return
        body = self._read_json()
        action = str(body.get("action") or "")
        try:
            self._send_json(200, self._do_action(action, body))
        except ValueError as e:
            self._send_json(200, {"ok": False, "message": str(e)})
        except Exception as e:  # noqa: BLE001
            self._send_json(500, {"ok": False, "message": f"{type(e).__name__}: {e}"})

    def _do_action(self, action: str, body: dict) -> dict:
        if action == "start":
            ok, msg = ENGINE.start()
            return {"ok": ok, "message": msg}
        if action == "stop":
            ok, msg = ENGINE.stop()
            return {"ok": True, "message": msg}
        if action == "add_targets":
            added, skipped, errors = STORE.targets.add_many(str(body.get("text") or ""), STORE.rules.snapshot())
            msg = f"Đã thêm {len(added)} mục tiêu" + (f", bỏ qua {len(skipped)} trùng" if skipped else "")
            if errors:
                msg += " · lỗi: " + "; ".join(errors[:3])
            return {"ok": True, "message": msg}
        if action == "del_target":
            n, msg = STORE.targets.remove(str(body.get("what") or ""))
            return {"ok": n > 0 or "xoá" in msg, "message": msg}
        if action == "clear_targets":
            n = STORE.targets.clear()
            return {"ok": True, "message": f"Đã xoá {n} mục tiêu"}
        if action == "add_accounts":
            added, errors = STORE.accounts.add_many(str(body.get("text") or ""))
            msg = f"Đã thêm {len(added)} tài khoản"
            if errors:
                msg += " · lỗi: " + "; ".join(errors[:3])
            return {"ok": True, "message": msg}
        if action == "del_account":
            ok = STORE.accounts.remove(str(body.get("name") or ""))
            return {"ok": ok, "message": "Đã xoá tài khoản" if ok else "Không tìm thấy tài khoản"}
        if action == "clear_accounts":
            n = STORE.accounts.clear()
            return {"ok": True, "message": f"Đã xoá {n} tài khoản"}
        if action == "set_rule":
            out = STORE.rules.set(str(body.get("key") or ""), body.get("value"))
            return {"ok": True, "message": f"{body.get('key')} = {out}"}
        if action == "set_rules":
            rules = body.get("rules") or {}
            if not isinstance(rules, dict):
                raise ValueError("rules phải là object")
            changed = []
            for k, v in rules.items():
                out = STORE.rules.set(str(k), v)
                changed.append(f"{k}={out}")
            extra = " · cần Dừng rồi Chạy lại để áp dụng" if ENGINE.running() else ""
            return {"ok": True, "message": "Đã lưu quy tắc: " + ", ".join(changed[:6]) + ("…" if len(changed) > 6 else "") + extra}
        if action == "toggle_provider":
            out = STORE.rules.toggle_provider(str(body.get("provider") or ""))
            return {"ok": True, "message": f"Web đang bật: {out}"}
        if action == "reset_usage":
            tik_core.usage_reset_today("all")
            return {"ok": True, "message": "Đã đặt lại bộ đếm hạn mức hôm nay"}
        raise ValueError(f"action không hỗ trợ: {action}")


def start_web(engine: BoostEngine, store: Store, port: int | None = None) -> ThreadingHTTPServer:
    global ENGINE, STORE
    ENGINE, STORE = engine, store
    srv = ThreadingHTTPServer(("0.0.0.0", int(port or config.PORT)), _Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="web-panel", daemon=True).start()
    print(f"[web] bảng điều khiển: cổng {srv.server_address[1]} · /healthz sẵn sàng", flush=True)
    return srv
