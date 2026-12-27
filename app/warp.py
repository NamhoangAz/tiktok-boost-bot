# language: Python, file: app/warp.py, target: Render free (Linux) + Chrome/nodriver
"""Cloudflare WARP egress cho Chrome tren Render (AWS SG datacenter IP -> Turnstile 600010).

Chuoi:
  bin/wgcf register --accept-tos   -> dang ky thiet bi WARP free (WireGuard)
  bin/wgcf generate                -> wgcf-profile.conf ([Interface] + [Peer])
  bin/wireproxy -c wireproxy.conf  -> SOCKS5 127.0.0.1:<TIK_WARP_PORT> exit qua WARP
  Chrome --proxy-server=socks5://127.0.0.1:<port>

Kiem chung: GET https://www.cloudflare.com/cdn-cgi/trace qua socks5 -> warp=on + IP khac IP truc tiep.
Moi thu nam trong <DATA_DIR>/warp (ephemeral tren Render; dang ky lai moi lan boot).
"""
from __future__ import annotations

import atexit
import os
import re
import socket
import subprocess
import threading
import time

_LOCK = threading.Lock()
_STATE: dict = {
    "checked": False,
    "proxy": "",
    "error": "",
    "ts": 0.0,
    "proc": None,
    "log_path": "",
}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_DIR = os.path.join(ROOT, "bin")


def _warp_dir() -> str:
    data = (os.getenv("DATA_DIR") or "data").strip() or "data"
    if not os.path.isabs(data):
        data = os.path.join(ROOT, data)
    d = os.path.join(data, "warp")
    os.makedirs(d, exist_ok=True)
    return d


def warp_port() -> int:
    try:
        p = int((os.getenv("TIK_WARP_PORT") or "25344").strip())
        return p if 1024 <= p <= 65535 else 25344
    except ValueError:
        return 25344


def warp_enabled() -> bool:
    if os.name == "nt":
        # Duong WARP chi dung cho container Linux (Render); local Windows di truc tiep.
        return False
    v = (os.getenv("TIK_WARP") or "1").strip().lower()
    return v not in ("0", "off", "false", "no")


def proxy_url() -> str:
    return f"socks5://127.0.0.1:{warp_port()}"


def local_port() -> int:
    """Cong HTTP proxy noi bo (resolve A-only) ma Chrome dung lam --proxy-server."""
    return warp_port() + 2


def localproxy_url() -> str:
    return f"http://127.0.0.1:{local_port()}"


# Endpoint WARP du phong: handshake that bai o endpoint dau thi xoay sang cai ke tiep.
_WARP_ENDPOINTS = [
    "162.159.192.1:2408",
    "162.159.193.1:2408",
    "162.159.195.1:2408",
    "162.159.204.1:2408",
    "188.114.96.1:2408",
    "188.114.97.1:2408",
    "188.114.98.1:2408",
    "188.114.99.1:2408",
]


def _bin(name: str) -> str:
    return os.path.join(BIN_DIR, name)


# Fallback tai binary luc runtime neu build khong chay fetch_warp.py (buildCommand cu).
_WGCF_URL = "https://github.com/ViRb3/wgcf/releases/download/v2.3.1/wgcf_2.3.1_linux_amd64"
_WIREPROXY_URL = "https://github.com/pufferffish/wireproxy/releases/download/v1.1.3/wireproxy_linux_amd64.tar.gz"
_USQUE_URL = "https://github.com/Diniboy1123/usque/releases/download/v5.0.0/usque_5.0.0_linux_amd64.zip"


def _download(url: str, timeout: float = 90.0) -> bytes:
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _ensure_bins() -> str:
    """Tra '' neu ca 2 binary san sang; nguoc lai tra thong bao loi."""
    wgcf = _bin("wgcf")
    wpx = _bin("wireproxy")
    try:
        os.makedirs(BIN_DIR, exist_ok=True)
    except Exception as e:  # noqa: BLE001
        return f"khong tao duoc {BIN_DIR}: {e}"
    if not (os.path.exists(wgcf) and os.path.getsize(wgcf) > 1_000_000):
        data = _download(_WGCF_URL)
        if len(data) < 1_000_000:
            return f"wgcf download qua nho: {len(data)}"
        with open(wgcf + ".part", "wb") as f:
            f.write(data)
        os.replace(wgcf + ".part", wgcf)
        os.chmod(wgcf, 0o755)
    if not (os.path.exists(wpx) and os.path.getsize(wpx) > 1_000_000):
        import io
        import tarfile

        blob = _download(_WIREPROXY_URL)
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            m = next((x for x in tf.getmembers() if x.isfile() and os.path.basename(x.name) == "wireproxy"), None)
            if m is None:
                return "khong thay wireproxy trong tar.gz"
            fobj = tf.extractfile(m)
            data = fobj.read() if fobj is not None else b""
        if len(data) < 1_000_000:
            return f"wireproxy qua nho: {len(data)}"
        with open(wpx + ".part", "wb") as f:
            f.write(data)
        os.replace(wpx + ".part", wpx)
        os.chmod(wpx, 0o755)
    usq = _bin("usque")
    if not (os.path.exists(usq) and os.path.getsize(usq) > 1_000_000):
        import io
        import zipfile

        blob = _download(_USQUE_URL)
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            name = next((n for n in zf.namelist() if os.path.basename(n) == "usque"), "")
            if not name:
                return "khong thay usque trong zip"
            data = zf.read(name)
        if len(data) < 1_000_000:
            return f"usque qua nho: {len(data)}"
        with open(usq + ".part", "wb") as f:
            f.write(data)
        os.replace(usq + ".part", usq)
        os.chmod(usq, 0o755)
    return ""


def _parse_profile(text: str) -> dict:
    # wgcf-profile.conf: [Interface] PrivateKey/Address, [Peer] PublicKey/Endpoint
    out: dict = {}
    sec = ""
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln or ln.startswith(("#", ";")):
            continue
        if ln.startswith("[") and ln.endswith("]"):
            sec = ln.strip("[]").strip().lower()
            continue
        if "=" not in ln:
            continue
        k, v = [p.strip() for p in ln.split("=", 1)]
        if sec == "interface":
            if k.lower() == "privatekey":
                out["private_key"] = v
            elif k.lower() == "address":
                out.setdefault("addresses", []).append(v)
            elif k.lower() == "dns":
                out.setdefault("dns", []).append(v)
        elif sec == "peer":
            if k.lower() == "publickey":
                out["public_key"] = v
            elif k.lower() == "endpoint":
                out["endpoint"] = v
    return out


def _resolve_endpoint(ep: str) -> str:
    # wireproxy nhan IP:port; resolve hostname (engage.cloudflareclient.com) o day.
    ep = (ep or "").strip()
    if not ep:
        return ""
    host, _, port = ep.rpartition(":")
    if not host:
        return ep
    try:
        socket.inet_aton(host)
        return ep
    except OSError:
        pass
    try:
        infos = socket.getaddrinfo(host, int(port or 2408), proto=socket.IPPROTO_UDP)
        for fam, _, _, _, sa in infos:
            if fam == socket.AF_INET:
                return f"{sa[0]}:{port or 2408}"
        return f"{infos[0][4][0]}:{port or 2408}"
    except Exception:  # noqa: BLE001
        return ep


def _write_wireproxy_conf(wdir: str, prof: dict, endpoint: str = "") -> str:
    addr = ""
    for a in prof.get("addresses") or []:
        if ":" not in a or "." in a:  # uu tien IPv4
            addr = a
            break
    if not addr and prof.get("addresses"):
        addr = prof["addresses"][0]
    ep = (endpoint or "").strip() or _resolve_endpoint(prof.get("endpoint", ""))
    # DNS mode:
    #  - "tunnel" (default): DNS = 1.1.1.1 -> wireproxy tu resolve hostname dich qua tunnel
    #  - "system": bo DNS -> SystemDNS, Go resolver cua host (Render DNS) resolve
    dns_mode = (os.getenv("TIK_WARP_DNS") or "tunnel").strip().lower()
    dns_line = "DNS = 1.1.1.1\n" if dns_mode != "system" else ""
    conf = (
        "[Interface]\n"
        f"Address = {addr}\n"
        f"PrivateKey = {prof.get('private_key', '')}\n"
        f"{dns_line}"
        "MTU = 1280\n"
        "\n"
        "[Peer]\n"
        f"PublicKey = {prof.get('public_key', '')}\n"
        "AllowedIPs = 0.0.0.0/0\n"
        f"Endpoint = {ep}\n"
        "PersistentKeepalive = 25\n"
        "\n"
        "\n"
        "[Resolve]\n"
        "ResolveStrategy = ipv4\n"
        "\n"
        "[Socks5]\n"
        f"BindAddress = 127.0.0.1:{warp_port()}\n"
    )
    path = os.path.join(wdir, "wireproxy.conf")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(conf)
    return path


def _env() -> dict:
    e = dict(os.environ)
    e.setdefault("WGCF_TERMINAL_COLORS", "false")
    return e


def _run(args: list[str], cwd: str, timeout: float = 45.0) -> tuple[int, str]:
    try:
        p = subprocess.run(
            args,
            cwd=cwd,
            env=_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        return p.returncode, (p.stdout or b"").decode("utf-8", "replace")[-600:]
    except Exception as e:  # noqa: BLE001
        return -1, f"{type(e).__name__}: {e}"


def _port_open(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _socks_probe(port: int, url: str, timeout: float = 10.0) -> str:
    import requests

    s = requests.Session()
    s.trust_env = False
    px = f"socks5h://127.0.0.1:{port}"
    s.proxies = {"http": px, "https": px}
    r = s.get(url, timeout=timeout)
    r.raise_for_status()
    return r.text


def _trace_via(port: int) -> dict:
    try:
        txt = _socks_probe(port, "https://www.cloudflare.com/cdn-cgi/trace", timeout=8.0)
    except Exception:  # noqa: BLE001
        # Fallback IP literal: tunnel song ke ca khi DNS noi bo cua wireproxy hong
        txt = _socks_probe(port, "https://1.1.1.1/cdn-cgi/trace", timeout=8.0)
    tr = dict(ln.split("=", 1) for ln in txt.splitlines() if "=" in ln)
    org = ""
    try:
        ij = _socks_probe(port, "https://ipinfo.io/json", timeout=8.0)
        m = re.search(r'"org"\s*:\s*"([^"]*)"', ij)
        org = (m.group(1) if m else "")[:60]
    except Exception:  # noqa: BLE001
        pass
    return {
        "ip": tr.get("ip", ""),
        "loc": tr.get("loc", ""),
        "colo": tr.get("colo", ""),
        "warp": tr.get("warp", ""),
        "org": org,
    }


def _tls_probe(port: int, host: str, to: float = 5.0) -> dict:
    """Tach rieng thoi gian SOCKS/TCP connect vs TLS handshake vs HTTP tra loi."""
    import ssl

    out: dict = {}
    t0 = time.time()
    try:
        import socks

        s = socks.socksocket()
        s.set_proxy(socks.SOCKS5, "127.0.0.1", port, rdns=True)
        s.settimeout(to)
        s.connect((host, 443))
        out["tcp_ms"] = int((time.time() - t0) * 1000)
    except Exception as e:  # noqa: BLE001
        out["tcp_err"] = f"{type(e).__name__}: {str(e)[:80]}"
        out["tcp_ms"] = int((time.time() - t0) * 1000)
        return out
    t1 = time.time()
    try:
        ctx = ssl.create_default_context()
        ss = ctx.wrap_socket(s, server_hostname=host)
        out["tls_ms"] = int((time.time() - t1) * 1000)
    except Exception as e:  # noqa: BLE001
        out["tls_err"] = f"{type(e).__name__}: {str(e)[:80]}"
        out["tls_ms"] = int((time.time() - t1) * 1000)
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass
        return out
    t2 = time.time()
    try:
        ss.sendall(f"HEAD / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
        first = ss.recv(120).decode("latin1", "replace").splitlines()[0] if True else ""
        out["http_ms"] = int((time.time() - t2) * 1000)
        out["status"] = first[:40]
    except Exception as e:  # noqa: BLE001
        out["http_err"] = f"{type(e).__name__}: {str(e)[:80]}"
    try:
        ss.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def _tcp_probe(port: int, host: str, dport: int, to: float = 4.0) -> dict:
    """SOCKS5 CONNECT toi host:dport, chi do buoc TCP (khong TLS)."""
    import socks

    t0 = time.time()
    try:
        s = socks.socksocket()
        s.set_proxy(socks.SOCKS5, "127.0.0.1", port, rdns=True)
        s.settimeout(to)
        s.connect((host, dport))
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "ms": int((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "ms": int((time.time() - t0) * 1000), "e": f"{type(e).__name__}:{str(e)[:60]}"}


def _wg_metrics() -> dict:
    """Doc /metrics cua wireproxy (-i 127.0.0.1:<port+1>): handshake + tx/rx bytes."""
    import urllib.request

    url = f"http://127.0.0.1:{warp_port() + 1}/metrics"
    try:
        with urllib.request.urlopen(url, timeout=2.5) as r:
            txt = r.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:80]}"}
    out: dict = {}
    for ln in txt.splitlines():
        s = ln.strip()
        for k in ("endpoint", "last_handshake_time_sec", "last_handshake_time_nsec", "tx_bytes", "rx_bytes"):
            if s.startswith(k + "="):
                out[k] = s.split("=", 1)[1][:48]
    return out


def _stop_proc() -> None:
    p = _STATE.get("proc")
    if p is None:
        return
    try:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except Exception:  # noqa: BLE001
                p.kill()
    except Exception:  # noqa: BLE001
        pass
    _STATE["proc"] = None


atexit.register(_stop_proc)


def _log_tail(path: str, n: int = 300) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()[-n:].strip()
    except Exception:  # noqa: BLE001
        return ""


def _start_usque_locked() -> str:
    """WARP MASQUE (usque): register + socks5 (QUIC, fallback --http2) + localproxy A-only."""
    wdir = _warp_dir()
    ub = _bin("usque")
    if not (os.path.exists(ub) and os.path.getsize(ub) > 1_000_000):
        berr = _ensure_bins()
        if berr:
            _STATE["error"] = berr[:200]
            return ""
    try:
        os.chmod(ub, 0o755)
    except Exception:  # noqa: BLE001
        pass
    uconf = os.path.join(wdir, "usque-config.json")
    port = warp_port()
    if not (os.path.exists(uconf) and os.path.getsize(uconf) > 100):
        for _ in (1, 2):
            rc, out = _run([ub, "register", "-a", "-c", uconf], wdir, timeout=45)
            if rc == 0 and os.path.exists(uconf) and os.path.getsize(uconf) > 100:
                _STATE["error"] = ""
                break
            _STATE["error"] = f"usque register rc={rc}: {out[-200:]}"
            try:
                os.remove(uconf)
            except Exception:  # noqa: BLE001
                pass
    if not (os.path.exists(uconf) and os.path.getsize(uconf) > 100):
        return ""

    log_path = os.path.join(wdir, "usque.log")
    _STATE["log_path"] = log_path
    env_h2 = (os.getenv("TIK_USQUE_H2") or "").strip().lower()
    if env_h2 in ("1", "on", "true", "yes"):
        modes = ["http2"]
    elif env_h2 in ("0", "off", "false", "no"):
        modes = ["quic"]
    else:
        modes = ["quic", "http2"]
    tr: dict = {}
    err = ""
    for mode in modes:
        _stop_proc()
        args = [ub, "socks", "-c", uconf, "-b", "127.0.0.1", "-p", str(port)]
        if mode == "http2":
            args.append("--http2")
        try:
            lf = open(log_path, "wb")
        except Exception:  # noqa: BLE001
            lf = subprocess.DEVNULL  # type: ignore[assignment]
        try:
            proc = subprocess.Popen(
                args,
                cwd=wdir,
                env=_env(),
                stdout=lf,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as e:  # noqa: BLE001
            err = f"usque spawn: {type(e).__name__}: {e}"
            try:
                if lf is not subprocess.DEVNULL:
                    lf.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass
            continue
        finally:
            try:
                if lf is not subprocess.DEVNULL:
                    lf.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass
        _STATE["proc"] = proc
        dl = time.time() + 18.0
        while time.time() < dl:
            if proc.poll() is not None:
                err = f"usque exited rc={proc.returncode}: {_log_tail(log_path, 220)}"
                break
            if _port_open(port):
                try:
                    txt = _socks_probe(port, "https://1.1.1.1/cdn-cgi/trace", timeout=6.0)
                    t2 = dict(ln.split("=", 1) for ln in txt.splitlines() if "=" in ln)
                    if t2.get("warp") == "on" and t2.get("ip"):
                        tr = t2
                        _STATE["usque_mode"] = mode
                        break
                    err = f"usque trace chua qua WARP: {t2}"
                except Exception as e:  # noqa: BLE001
                    err = f"{type(e).__name__}: {str(e)[:120]}"
            time.sleep(0.7)
        if tr.get("warp") == "on" and tr.get("ip"):
            break
        _STATE["last_diag"] = {"backend": "usque", "mode": mode, "err": err, "log": _log_tail(log_path, 700)}
        _stop_proc()
    if tr.get("warp") != "on" or not tr.get("ip"):
        _STATE["error"] = err or f"usque khong len; log: {_log_tail(log_path, 240)}"
        return ""
    _STATE["error"] = ""
    _STATE["backend"] = "usque"
    try:
        from . import localproxy as _lp

        if _lp.start(local_port(), port):
            return localproxy_url()
    except Exception as e:  # noqa: BLE001
        _STATE["lp_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    return proxy_url()


def _start_locked() -> str:
    """Uu tien usque (MASQUE QUIC/HTTP2; Cloudflare da chan WireGuard o mot so region), fallback wireproxy."""
    try:
        r = _start_usque_locked()
        if r:
            return r
    except Exception as e:  # noqa: BLE001
        _STATE["usque_error"] = f"{type(e).__name__}: {e}"
    err_u = _STATE.get("error") or ""
    r2 = _start_wireproxy_locked()
    if r2:
        _STATE["backend"] = "wireproxy"
        return r2
    if err_u:
        _STATE["error"] = f"usque: {err_u} | wireproxy: {_STATE.get('error') or ''}"[:400]
    return ""


def _start_wireproxy_locked() -> str:
    """Dang ky WARP + chay wireproxy + verify trace. Tra proxy url hoac ''."""
    wdir = _warp_dir()
    wgcf = _bin("wgcf")
    wpx = _bin("wireproxy")
    berr = ""
    for b in (wgcf, wpx):
        if not (os.path.exists(b) and os.path.getsize(b) > 1_000_000):
            berr = _ensure_bins()
            break
    if berr:
        _STATE["error"] = berr[:200]
        return ""
    for b in (wgcf, wpx):
        try:
            os.chmod(b, 0o755)
        except Exception:  # noqa: BLE001
            pass

    prof_path = os.path.join(wdir, "wgcf-profile.conf")
    acct_path = os.path.join(wdir, "wgcf-account.toml")
    if not (os.path.exists(prof_path) and os.path.getsize(prof_path) > 100):
        for attempt in (1, 2):
            if not (os.path.exists(acct_path) and os.path.getsize(acct_path) > 100):
                rc, out = _run([wgcf, "register", "--accept-tos"], wdir, timeout=45)
                if rc != 0:
                    _STATE["error"] = f"wgcf register rc={rc}: {out[-160:]}"
                    try:
                        os.remove(acct_path)
                    except Exception:  # noqa: BLE001
                        pass
                    continue
            rc, out = _run([wgcf, "generate"], wdir, timeout=45)
            if rc == 0 and os.path.exists(prof_path) and os.path.getsize(prof_path) > 100:
                _STATE["error"] = ""
                break
            _STATE["error"] = f"wgcf generate rc={rc}: {out[-160:]}"
            for f in (acct_path, prof_path):
                try:
                    os.remove(f)
                except Exception:  # noqa: BLE001
                    pass
    if not (os.path.exists(prof_path) and os.path.getsize(prof_path) > 100):
        return ""

    with open(prof_path, "r", encoding="utf-8", errors="replace") as f:
        prof = _parse_profile(f.read())
    if not prof.get("private_key") or not prof.get("public_key") or not prof.get("endpoint"):
        _STATE["error"] = "profile thieu PrivateKey/PublicKey/Endpoint"
        return ""
    prof_ep = _resolve_endpoint(prof.get("endpoint", ""))
    cands: list[str] = []
    for ep in [prof_ep] + _WARP_ENDPOINTS:
        ep = (ep or "").strip()
        if ep and ep not in cands:
            cands.append(ep)

    port = warp_port()
    log_path = os.path.join(wdir, "wireproxy.log")
    _STATE["log_path"] = log_path
    tr: dict = {}
    err = ""
    last_diag: dict = {}
    for ep in cands[:6]:
        conf = _write_wireproxy_conf(wdir, prof, endpoint=ep)
        _stop_proc()
        try:
            lf = open(log_path, "wb")
        except Exception:  # noqa: BLE001
            lf = subprocess.DEVNULL  # type: ignore[assignment]
        try:
            proc = subprocess.Popen(
                [wpx, "-c", conf, "-i", f"127.0.0.1:{port + 1}"],
                cwd=wdir,
                env=_env(),
                stdout=lf,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as e:  # noqa: BLE001
            err = f"wireproxy spawn: {type(e).__name__}: {e}"
            break
        finally:
            try:
                if lf is not subprocess.DEVNULL:
                    lf.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass
        _STATE["proc"] = proc

        # 1) Cho handshake (metrics last_handshake_time_sec != 0) toi da ~4.5s
        hs_ok = False
        dl = time.time() + 4.5
        while time.time() < dl:
            if proc.poll() is not None:
                err = f"wireproxy exited rc={proc.returncode}: {_log_tail(log_path, 200)}"
                break
            m = _wg_metrics()
            if str(m.get("last_handshake_time_sec", "0")) not in ("", "0"):
                hs_ok = True
                break
            time.sleep(0.4)
        if not hs_ok:
            last_diag = {"endpoint": ep, "metrics": _wg_metrics(), "log": _log_tail(log_path, 500)}
            err = err or f"no handshake @ {ep}"
            _stop_proc()
            continue

        # 2) Da co handshake -> thu trace qua IP literal 1.1.1.1 (khong can DNS)
        tr = {}
        dl2 = time.time() + 6.0
        while time.time() < dl2:
            try:
                txt = _socks_probe(port, "https://1.1.1.1/cdn-cgi/trace", timeout=5.0)
                t2 = dict(ln.split("=", 1) for ln in txt.splitlines() if "=" in ln)
                if t2.get("warp") == "on" and t2.get("ip"):
                    tr = t2
                    break
                err = f"1.1.1.1 trace chua qua WARP: {t2}"
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {str(e)[:120]}"
            time.sleep(0.5)
        if tr.get("warp") == "on" and tr.get("ip"):
            _STATE["endpoint"] = ep
            break
        last_diag = {"endpoint": ep, "metrics": _wg_metrics(), "log": _log_tail(log_path, 500)}
        _stop_proc()

    if tr.get("warp") != "on" or not tr.get("ip"):
        _STATE["error"] = err or f"WARP khong len; log: {_log_tail(log_path, 240)}"
        # Luu metrics + log truoc khi kill de /diag thay handshake co len khong
        try:
            _STATE["last_diag"] = last_diag or {"metrics": _wg_metrics(), "log": _log_tail(log_path, 1200)}
        except Exception:  # noqa: BLE001
            pass
        _stop_proc()
        return ""
    _STATE["error"] = ""
    # 3) HTTP proxy noi bo (resolve A-only -> SOCKS5 wireproxy bang IP literal)
    try:
        from . import localproxy as _lp

        if _lp.start(local_port(), port):
            return localproxy_url()
    except Exception as e:  # noqa: BLE001
        _STATE["lp_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    return proxy_url()


def ensure_warp() -> str:
    """Tra proxy url cho Chrome (http://127.0.0.1:<port+2>, fallback socks5://...) neu WARP song; '' neu khong bat/tat/loi."""
    if not warp_enabled():
        return ""
    with _LOCK:
        if _STATE["checked"]:
            if _STATE["proxy"] and _STATE["proc"] is not None and _STATE["proc"].poll() is None:
                return _STATE["proxy"]
            if not _STATE["proxy"] and (time.time() - float(_STATE["ts"] or 0.0)) < 180.0:
                return ""
        _STATE["checked"] = True
        _STATE["ts"] = time.time()
        try:
            _STATE["proxy"] = _start_locked()
        except Exception as e:  # noqa: BLE001
            _STATE["error"] = f"{type(e).__name__}: {e}"
            _STATE["proxy"] = ""
        _STATE["ts"] = time.time()
        return _STATE["proxy"]


def warp_info(ensure: bool = False, check_url: str = "") -> dict:
    """Trang thai WARP cho /diag (khong spawn tru khi ensure=True)."""
    if ensure and warp_enabled():
        ensure_warp()
    chk: dict = {}
    proc = _STATE.get("proc")
    running = bool(proc is not None and proc.poll() is None)
    info: dict = {
        "enabled": warp_enabled(),
        "proxy": _STATE.get("proxy") or "",
        "port": warp_port(),
        "running": running,
        "error": _STATE.get("error") or "",
        "dns_mode": (os.getenv("TIK_WARP_DNS") or "tunnel").strip().lower(),
        "endpoint": _STATE.get("endpoint") or "",
        "backend": _STATE.get("backend") or "",
        "usque_mode": _STATE.get("usque_mode") or "",
    }
    if ensure:
        try:
            from . import localproxy as _lp

            info["lp"] = _lp.stats()
        except Exception:  # noqa: BLE001
            pass
    if ensure:
        try:
            with open("/etc/resolv.conf", encoding="utf-8", errors="replace") as _f:
                info["resolv"] = " | ".join(_f.read().splitlines()[:6])
        except Exception:  # noqa: BLE001
            pass
    port = warp_port()
    if running and _STATE.get("backend") == "wireproxy" and _port_open(port + 1):
        info["metrics"] = _wg_metrics()
    if running and _port_open(port):
        # Thu IP literal (khong can DNS): phan biet tunnel chet vs DNS hong
        for key, url in (("raw_http", "http://1.1.1.1/cdn-cgi/trace"), ("raw_https", "https://1.1.1.1/cdn-cgi/trace")):
            try:
                txt = _socks_probe(port, url, timeout=6.0)
                tr = dict(ln.split("=", 1) for ln in txt.splitlines() if "=" in ln)
                info[key] = {"ip": tr.get("ip", ""), "warp": tr.get("warp", ""), "loc": tr.get("loc", ""), "colo": tr.get("colo", "")}
            except Exception as e:  # noqa: BLE001
                info[key] = {"error": f"{type(e).__name__}: {str(e)[:100]}"}
        try:
            info["via"] = _trace_via(port)
        except Exception as e:  # noqa: BLE001
            info["via_error"] = f"{type(e).__name__}: {str(e)[:120]}"
        if check_url and check_url.startswith("http"):
            # 1) qua localproxy (duong Chrome THUC SU dung: resolve A-only -> SOCKS IP literal)
            t0 = time.time()
            try:
                import requests as _rq

                _ls = _rq.Session()
                _ls.trust_env = False
                _lpx = localproxy_url()
                _ls.proxies = {"http": _lpx, "https": _lpx}
                _lr = _ls.get(check_url, timeout=12.0)
                info["lp_check"] = {
                    "ok": _lr.status_code < 400,
                    "status": _lr.status_code,
                    "len": len(_lr.text),
                    "ms": int((time.time() - t0) * 1000),
                }
            except Exception as e:  # noqa: BLE001
                info["lp_check"] = {"ok": False, "ms": int((time.time() - t0) * 1000), "error": f"{type(e).__name__}: {str(e)[:140]}"}
            # 2) qua socks5 truc tiep (wireproxy tu resolve hostname - duong cu, bi treo voi AAAA)
            t0 = time.time()
            try:
                body = _socks_probe(port, check_url, timeout=14.0)
                chk = {"ok": True, "len": len(body), "ms": int((time.time() - t0) * 1000)}
            except Exception as e:  # noqa: BLE001
                chk = {"ok": False, "ms": int((time.time() - t0) * 1000), "error": f"{type(e).__name__}: {str(e)[:140]}"}
            info["check"] = chk
        if ensure:
            # Pham vi tunnel: dich CF-proxied/khac + DNS host thay gi
            tg: dict = {}
            for u in (
                "https://www.cloudflare.com/cdn-cgi/trace",
                "https://tikfollowers.com/robots.txt",
                "http://104.21.36.168/",
                "http://172.67.197.152/",
                "https://example.com/",
                "https://discord.com/",
            ):
                t0 = time.time()
                try:
                    b = _socks_probe(port, u, timeout=6.0)
                    tg[u] = {"ok": True, "len": len(b), "ms": int((time.time() - t0) * 1000)}
                except Exception as e:  # noqa: BLE001
                    tg[u] = {"ok": False, "ms": int((time.time() - t0) * 1000), "e": f"{type(e).__name__}:{str(e)[-60:]}"}
            info["targets"] = tg
            try:
                info["dns"] = sorted({ai[4][0] for ai in socket.getaddrinfo("tikfollowers.com", 443, type=socket.SOCK_STREAM)})
            except Exception as e:  # noqa: BLE001
                info["dns"] = f"{type(e).__name__}: {e}"
            info["tls"] = {h: _tls_probe(port, h) for h in ("tikfollowers.com", "discord.com", "www.cloudflare.com")}
            info["tcp"] = {
                "tik:80": _tcp_probe(port, "tikfollowers.com", 80),
                "tik:443": _tcp_probe(port, "tikfollowers.com", 443),
                "104.21.36.168:443": _tcp_probe(port, "104.21.36.168", 443),
                "172.67.197.152:443": _tcp_probe(port, "172.67.197.152", 443),
                "discord:443": _tcp_probe(port, "discord.com", 443),
                "www.cloudflare.com:443": _tcp_probe(port, "www.cloudflare.com", 443),
                # A-only hostname (nip.io tra A, khong AAAA): neu cai nay OK thi loi la AAAA
                "104.21.36.168.nip.io:443": _tcp_probe(port, "104.21.36.168.nip.io", 443),
                # IPv6 literal: neu treo thi dial IPv6 qua tunnel chet
                "v6:443": _tcp_probe(port, "2606:4700:3035::6815:24a8", 443),
            }
            # DoH AAAA qua tunnel (IP literal 1.1.1.1): WARP DNS co tra AAAA khong
            try:
                import requests as _rq

                _s = _rq.Session()
                _s.trust_env = False
                _px = f"socks5h://127.0.0.1:{port}"
                _s.proxies = {"http": _px, "https": _px}
                _r = _s.get(
                    "https://1.1.1.1/dns-query?name=tikfollowers.com&type=AAAA",
                    headers={"accept": "application/dns-json"},
                    timeout=8.0,
                )
                _j = _r.json()
                info["doh_aaaa"] = {
                    "status": _j.get("Status"),
                    "ans": [a.get("data") for a in (_j.get("Answer") or [])][:4],
                }
            except Exception as e:  # noqa: BLE001
                info["doh_aaaa"] = {"error": f"{type(e).__name__}: {str(e)[:100]}"}
    if not running and _STATE.get("last_diag"):
        info["last_diag"] = _STATE["last_diag"]
    lp = _STATE.get("log_path") or ""
    if lp and running:
        tail = _log_tail(lp, 1200)
        if tail:
            info["log"] = tail
    return info
