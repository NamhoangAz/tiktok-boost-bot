#!/usr/bin/env python3
# language: Python, file: scripts/fetch_warp.py, target: Render build (Linux amd64)
"""Tai wgcf + wireproxy vao ./bin luc build Render (WARP egress cho Chrome).

Chay: python scripts/fetch_warp.py
- Khong phai Linux x86_64 -> bo qua (local Windows khong dung WARP).
- File da co -> bo qua (build cache).
- Loi mang -> in canh bao, exit 0 (service van chay duong truc tiep).
"""
from __future__ import annotations

import io
import os
import platform
import stat
import sys
import tarfile
import time
import urllib.request

WGCF_TAG = "v2.3.1"
WGCF_URL = f"https://github.com/ViRb3/wgcf/releases/download/{WGCF_TAG}/wgcf_{WGCF_TAG.lstrip('v')}_linux_amd64"
WIREPROXY_TAG = "v1.1.3"
WIREPROXY_URL = (
    f"https://github.com/pufferffish/wireproxy/releases/download/{WIREPROXY_TAG}/wireproxy_linux_amd64.tar.gz"
)
USQUE_TAG = "v5.0.0"
USQUE_URL = f"https://github.com/Diniboy1123/usque/releases/download/{USQUE_TAG}/usque_5.0.0_linux_amd64.zip"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_DIR = os.path.join(ROOT, "bin")


def _get(url: str, attempts: int = 3) -> bytes:
    last: Exception | None = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"tai that bai {url}: {last}")


def _install(data: bytes, dest: str) -> None:
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o755)
    os.replace(tmp, dest)


def main() -> int:
    mach = platform.machine().lower()
    if not sys.platform.startswith("linux") or mach not in ("x86_64", "amd64"):
        print(f"[fetch_warp] bo qua: {sys.platform}/{mach} (chi Linux x86_64)")
        return 0
    os.makedirs(BIN_DIR, exist_ok=True)
    wgcf_path = os.path.join(BIN_DIR, "wgcf")
    wpx_path = os.path.join(BIN_DIR, "wireproxy")

    if not (os.path.exists(wgcf_path) and os.path.getsize(wgcf_path) > 1_000_000):
        data = _get(WGCF_URL)
        if len(data) < 1_000_000:
            raise RuntimeError(f"wgcf download qua nho: {len(data)} bytes")
        _install(data, wgcf_path)
        print(f"[fetch_warp] wgcf {WGCF_TAG} -> {wgcf_path} ({len(data)} bytes)")

    if not (os.path.exists(wpx_path) and os.path.getsize(wpx_path) > 1_000_000):
        blob = _get(WIREPROXY_URL)
        member = None
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            for m in tf.getmembers():
                if m.isfile() and os.path.basename(m.name) == "wireproxy":
                    member = m
                    break
            if member is None:
                raise RuntimeError("khong thay binary wireproxy trong tar.gz")
            fobj = tf.extractfile(member)
            if fobj is None:
                raise RuntimeError("extract wireproxy that bai")
            data = fobj.read()
        if len(data) < 1_000_000:
            raise RuntimeError(f"wireproxy qua nho: {len(data)} bytes")
        _install(data, wpx_path)
        print(f"[fetch_warp] wireproxy {WIREPROXY_TAG} -> {wpx_path} ({len(data)} bytes)")

    usq_path = os.path.join(BIN_DIR, "usque")
    if not (os.path.exists(usq_path) and os.path.getsize(usq_path) > 1_000_000):
        import zipfile

        blob = _get(USQUE_URL)
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            name = next((n for n in zf.namelist() if os.path.basename(n) == "usque"), "")
            if not name:
                raise RuntimeError("khong thay binary usque trong zip")
            data = zf.read(name)
        if len(data) < 1_000_000:
            raise RuntimeError(f"usque qua nho: {len(data)} bytes")
        _install(data, usq_path)
        print(f"[fetch_warp] usque {USQUE_TAG} -> {usq_path} ({len(data)} bytes)")

    for p in (wgcf_path, wpx_path, usq_path):
        st = os.stat(p)
        os.chmod(p, st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        print(f"[fetch_warp] ok {os.path.basename(p)} {st.st_size} bytes")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        # Khong lam fail build Render: thieu WARP thi Chrome chay truc tiep.
        print(f"[fetch_warp] CANH BAO: {type(e).__name__}: {e}")
        sys.exit(0)
