#!/usr/bin/env bash
# language: Bash, file: scripts/vps_setup.sh, target: Ubuntu 22.04/24.04 VPS (amd64)
# Cài Chrome + Xvfb + venv rồi probe Turnstile tikfollowers từ IP của VPS.
#   bash scripts/vps_setup.sh              cài tất cả + probe (lần đầu)
#   bash scripts/vps_setup.sh --probe      chỉ probe lại (đã cài)
#   bash scripts/vps_setup.sh --serve      probe (FAIL thì dừng) -> bật gateway + cloudflared, in URL
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$ROOT/.venv-vps"
PY="$VENV/bin/python"
MODE="${1:-all}"
if [ "$(id -u)" -eq 0 ]; then SUDO=""; else SUDO="sudo"; fi

log() { printf '\n== %s ==\n' "$*"; }

need_apt() {
  command -v apt-get >/dev/null 2>&1 || { echo "Cần Ubuntu/Debian (apt)."; exit 1; }
}

apt_install() {
  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
}

install_env() {
  need_apt
  log "1/4 apt deps (python3, xvfb, fonts...)"
  $SUDO apt-get update -y
  apt_install python3 python3-venv python3-pip git curl ca-certificates xvfb fonts-liberation libu2f-udev libvulkan1

  if ! command -v google-chrome-stable >/dev/null 2>&1 && ! command -v google-chrome >/dev/null 2>&1; then
    log "2/4 cài Google Chrome stable (.deb)"
    deb="$(mktemp -d)/google-chrome-stable_current_amd64.deb"
    curl -fsSL -o "$deb" https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
    # apt tự kéo dependency của file .deb; lần đầu có thể fail vì thiếu lib -> apt-get -f rồi thử lại
    apt_install "$deb" || { $SUDO env DEBIAN_FRONTEND=noninteractive apt-get -f install -y; apt_install "$deb"; }
    rm -f "$deb"
  else
    log "2/4 Chrome đã có: $(command -v google-chrome-stable || command -v google-chrome)"
  fi

  log "3/4 venv + requirements"
  [ -x "$PY" ] || python3 -m venv "$VENV"
  "$PY" -m pip install --quiet --upgrade pip
  "$PY" -m pip install --quiet -r "$ROOT/requirements.txt"
  echo "python: $("$PY" --version) | chrome: $(google-chrome-stable --version 2>/dev/null || google-chrome --version 2>/dev/null || echo '?')"
}

run_probe() {
  log "4/4 probe Turnstile từ IP VPS (xvfb-run, ~15-60s)"
  ( cd "$ROOT" && timeout 480 xvfb-run -a -s "-screen 0 1280x900x24" "$PY" "$ROOT/scripts/vps_probe.py" )
}

start_serve() {
  if ! command -v cloudflared >/dev/null 2>&1; then
    log "cài cloudflared"
    cf="$(mktemp -d)/cloudflared-amd64.deb"
    curl -fsSL -o "$cf" https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
    apt_install "$cf" || true
    rm -f "$cf"
    command -v cloudflared >/dev/null 2>&1 || { echo "cloudflared cài lỗi — tải tay: https://github.com/cloudflare/cloudflared/releases"; exit 1; }
  fi

  mkdir -p /tmp/tik-vps
  pkill -f "scripts/swarm_gateway.py" 2>/dev/null || true
  pkill -f "cloudflared tunnel --url http://127.0.0.1:8791" 2>/dev/null || true

  log "bật gateway 127.0.0.1:8791 (Xvfb + Chrome, lowmem tắt)"
  TIK_TURNSTILE_LOWMEM=0 nohup xvfb-run -a -s "-screen 0 1280x900x24" \
    "$PY" "$ROOT/scripts/swarm_gateway.py" --host 127.0.0.1 --port 8791 --allow-host tikfollowers.com --show \
    >/tmp/tik-vps/gateway.log 2>&1 &
  echo $! > /tmp/tik-vps/gateway.pid

  for _ in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:8791/healthz >/dev/null 2>&1; then break; fi
    sleep 1
  done
  if ! curl -fsS http://127.0.0.1:8791/healthz; then
    echo "gateway không lên — xem /tmp/tik-vps/gateway.log"
    tail -n 30 /tmp/tik-vps/gateway.log
    exit 1
  fi
  echo

  log "bật cloudflared quick tunnel"
  nohup cloudflared tunnel --url http://127.0.0.1:8791 --no-autoupdate >/tmp/tik-vps/tunnel.log 2>&1 &
  echo $! > /tmp/tik-vps/tunnel.pid

  url=""
  for _ in $(seq 1 40); do
    url="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' /tmp/tik-vps/tunnel.log | head -n 1 || true)"
    [ -n "$url" ] && break
    sleep 1
  done
  if [ -z "$url" ]; then
    echo "cloudflared chưa in URL — xem /tmp/tik-vps/tunnel.log"
    tail -n 20 /tmp/tik-vps/tunnel.log
    exit 1
  fi
  printf '%s\n' "$url" > /tmp/tik-vps/url.txt
  printf '{"url": "%s", "gateway_pid": %s, "tunnel_pid": %s, "started_at": "%s"}\n' \
    "$url" "$(cat /tmp/tik-vps/gateway.pid)" "$(cat /tmp/tik-vps/tunnel.pid)" "$(date -Is)" \
    > /tmp/tik-vps/status.json

  echo
  echo "SWARM URL: $url"
  echo "Kiểm tra nhanh:"
  echo "  curl -s $url/healthz"
  echo "  curl -s -X POST $url/v1/turnstile/solve -H 'content-type: application/json' -d '{\"site_url\":\"https://tikfollowers.com/free-tiktok-followers\",\"site_key\":\"0x4AAAAAAG_jpXIdDZYT0yVP\",\"action\":\"api\",\"timeout_s\":90}'"
  echo
  echo "Bước tiếp: đặt TIK_SWARM_URL=$url trên Render (hoặc gửi URL này cho V), rồi tắt relay ở PC."
  echo "Log: /tmp/tik-vps/gateway.log | /tmp/tik-vps/tunnel.log"
}

case "$MODE" in
  --probe) run_probe ;;
  --serve) run_probe && start_serve ;;
  --all|"") install_env && run_probe ;;
  *) echo "Dùng: bash scripts/vps_setup.sh [--probe|--serve]"; exit 2 ;;
esac
