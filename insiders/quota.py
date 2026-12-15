"""Helius quota guard (2026-12-15): the monthly credits ran out on 12-13 and the wallet watch was blind for two days
(HTTP 429 "max usage reached", socket never connected, no Telegram). At start the key is probed once: used up -> the
key is dropped for this process, so every part falls back to the public RPC / websocket, with gentler rates. While
running, a watcher restarts the process (the wrapper starts it again in 10 s) when the quota runs out."""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

EVERY_S = 600.0
# public endpoint: no history backfill tonight-style storms, slower polls, no tracing worker (it would eat the limit)
PUBLIC_ENV = {"INSIDER_GAP_PAGES": "0", "INSIDER_CATCHUP_PAGES": "1", "INSIDER_POLL_GAP_S": "1.0", "INSIDER_ESM": "0",
              "INSIDER_WS_MAX": "35", "INSIDER_SUB_GAP_S": "1.5"}      # the public socket refuses more (1013)


def _probe(key: str) -> tuple[int, str]:
    q = urllib.request.Request(f"https://mainnet.helius-rpc.com/?api-key={key}", method="POST",
                               data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "getSlot", "params": []}).encode(),
                               headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(q, timeout=20) as r:
            return r.status, r.read(300).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(300).decode("utf-8", "replace")


def exhausted(key: str | None, probe=_probe, tries: int = 1, sleep=time.sleep) -> bool:
    """True only for the clear answer "quota used up": a short rate limit or a network error is not that (the probe is
    asked again after a network error, up to `tries` times)."""
    for k in range(tries if key else 0):
        try:
            code, body = probe(key)
            return code == 429 and "max usage" in body.lower()
        except Exception:
            if k + 1 < tries:
                sleep(3)
    return False


def guard(env=os.environ, probe=_probe, sleep=time.sleep) -> bool:
    """Call before insiders.* is imported (the modules read the key at import). Returns True when the key was dropped."""
    if not exhausted(env.get("HELIUS_API_KEY"), probe, tries=6, sleep=sleep):
        return False
    env.pop("HELIUS_API_KEY", None)
    env["HELIUS_EXHAUSTED"] = "1"
    for k, v in PUBLIC_ENV.items():
        env.setdefault(k, v)
    return True


def watch(env=os.environ, probe=_probe, every_s: float = EVERY_S, stop: threading.Event | None = None, leave=os._exit) -> None:
    key, stop, n = env.get("HELIUS_API_KEY"), stop or threading.Event(), 0
    k = 0
    while key and not stop.wait(min(every_s, 60.0) if k < 3 or n else every_s):     # soon after the start, then every_s
        k += 1
        n = n + 1 if exhausted(key, probe) else 0
        if n >= 2:
            print("[insiders] Helius hết quota: chạy lại với RPC công khai", flush=True)
            leave(3)
            return
