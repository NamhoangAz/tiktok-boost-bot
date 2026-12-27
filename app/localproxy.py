# language: Python, file: app/localproxy.py, target: Render free + Chrome/nodriver
"""HTTP proxy noi bo resolve hostname (A-only) roi day qua wireproxy SOCKS5 bang IP literal.

Ly do: wireproxy v1.1.3 treo o buoc resolve hostname co ban ghi AAAA (tikfollowers.com,
www.cloudflare.com, example.com) trong khi dial IP literal qua cung tunnel chi 3ms.
Proxy nay nhan request tu Chrome:

  Chrome --proxy-server=http://127.0.0.1:<TIK_WARP_PORT+2>
    -> CONNECT host:port
    -> socket.getaddrinfo(host, AF_INET)      (chi A; resolver host Render)
    -> SOCKS5 CONNECT <ip>:<port> (ATYP=1)    (IP literal -> wireproxy bo qua Resolve)
    -> pipe bytes 2 chieu

Chay trong daemon thread voi asyncio loop rieng; start() idempotent.
"""
from __future__ import annotations

import asyncio
import socket
import struct
import threading
from urllib.parse import urlsplit

_STATS: dict = {
    "up": False,
    "conns": 0,
    "ok": 0,
    "fail": 0,
    "last_error": "",
    "last_host": "",
    "port": 0,
    "socks": "",
}
_THREAD: threading.Thread | None = None
_LOCK = threading.Lock()


def _socks_addr(host: str = "127.0.0.1", port: int = 25344) -> tuple[str, int]:
    return (host, int(port))


async def _open_socks(ip: str, port: int, socks_host: str, socks_port: int, timeout: float = 10.0):
    """SOCKS5 (RFC1928) CONNECT toi IPv4 literal; wireproxy thay ATYP=1 -> dial thang."""
    r, w = await asyncio.wait_for(asyncio.open_connection(socks_host, socks_port), timeout)
    try:
        w.write(b"\x05\x01\x00")
        await w.drain()
        ver, method = await asyncio.wait_for(r.readexactly(2), timeout)
        if ver != 5 or method != 0:
            raise OSError(f"socks auth ver={ver} method={method}")
        w.write(b"\x05\x01\x00\x01" + socket.inet_aton(ip) + struct.pack("!H", port))
        await w.drain()
        hdr = await asyncio.wait_for(r.readexactly(4), timeout)
        if hdr[0] != 5:
            raise OSError(f"socks bad ver {hdr[0]}")
        if hdr[1] != 0:
            raise OSError(f"socks rep={hdr[1]}")
        atyp = hdr[3]
        if atyp == 1:
            await asyncio.wait_for(r.readexactly(6), timeout)
        elif atyp == 4:
            await asyncio.wait_for(r.readexactly(18), timeout)
        else:
            ln = (await asyncio.wait_for(r.readexactly(1), timeout))[0]
            await asyncio.wait_for(r.readexactly(ln + 2), timeout)
        return r, w
    except BaseException:
        try:
            w.close()
        except Exception:  # noqa: BLE001
            pass
        raise


async def _resolve_v4(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for _fam, _t, _p, _c, sa in infos:
        if sa[0] not in ips:
            ips.append(sa[0])
    if not ips:
        raise OSError(f"no A record for {host}")
    return ips


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:  # noqa: BLE001
        pass
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001
            pass


async def _handle(cr: asyncio.StreamReader, cw: asyncio.StreamWriter, socks_host: str, socks_port: int) -> None:
    _STATS["conns"] += 1
    try:
        try:
            head = await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), 20.0)
        except Exception:  # noqa: BLE001
            cw.close()
            return
        first = head.split(b"\r\n", 1)[0].decode("latin1")
        parts = first.split()
        if len(parts) < 3:
            raise OSError(f"bad request line: {first[:60]}")
        method = parts[0].upper()
        sp = None
        if method == "CONNECT":
            hostport = parts[1]
            host, _, port_s = hostport.rpartition(":")
            host = host.strip("[]")
            port = int(port_s)
        else:
            sp = urlsplit(parts[1])
            host = sp.hostname or ""
            port = sp.port or 80
        if not host or not (0 < port < 65536):
            raise OSError(f"bad target {parts[1][:80]}")
        _STATS["last_host"] = f"{host}:{port}"

        ips = await _resolve_v4(host, port)
        ur = uw = None
        last: Exception | None = None
        for ip in ips[:4]:
            try:
                ur, uw = await _open_socks(ip, port, socks_host, socks_port, timeout=10.0)
                break
            except Exception as e:  # noqa: BLE001
                last = e
        if ur is None or uw is None:
            raise last or OSError("socks connect failed")

        if method == "CONNECT":
            cw.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await cw.drain()
        else:
            # Plain HTTP proxy request: doi absolute-form -> origin-form roi chuyen tiep
            path = sp.path or "/" if sp else "/"
            if sp and sp.query:
                path += "?" + sp.query
            lines = head.split(b"\r\n")
            hdrs = [ln for ln in lines[1:] if ln and not ln.lower().startswith(b"proxy-connection:")]
            req = f"{parts[0]} {path} {parts[2]}\r\n".encode("latin1") + b"\r\n".join(hdrs) + b"\r\n\r\n"
            uw.write(req)
            await uw.drain()

        _STATS["ok"] += 1
        await asyncio.gather(_pipe(cr, uw), _pipe(ur, cw))
    except Exception as e:  # noqa: BLE001
        _STATS["fail"] += 1
        _STATS["last_error"] = f"{type(e).__name__}: {str(e)[:140]}"
        try:
            cw.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await cw.drain()
            cw.close()
        except Exception:  # noqa: BLE001
            pass


async def _serve(host: str, port: int, socks_host: str, socks_port: int) -> None:
    async def cb(cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
        await _handle(cr, cw, socks_host, socks_port)

    srv = await asyncio.start_server(cb, host, port, backlog=64)
    _STATS["port"] = port
    _STATS["socks"] = f"{socks_host}:{socks_port}"
    _STATS["up"] = True
    _STATS["last_error"] = ""
    async with srv:
        await srv.serve_forever()


def start(port: int, socks_port: int, host: str = "127.0.0.1") -> bool:
    """Chay HTTP proxy nen; tra True neu server da len (hoac dang len)."""
    global _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive() and _STATS.get("up"):
            return True
        _STATS["up"] = False

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(_serve(host, port, host, socks_port))
            except Exception as e:  # noqa: BLE001
                _STATS["up"] = False
                _STATS["last_error"] = f"server: {type(e).__name__}: {str(e)[:120]}"
            finally:
                try:
                    loop.close()
                except Exception:  # noqa: BLE001
                    pass

        _THREAD = threading.Thread(target=_runner, name="lp-http", daemon=True)
        _THREAD.start()
    # Cho server bind (toi da ~3s)
    import time as _t

    for _ in range(30):
        if _STATS.get("up"):
            return True
        _t.sleep(0.1)
    return bool(_STATS.get("up"))


def stats() -> dict:
    return dict(_STATS)
