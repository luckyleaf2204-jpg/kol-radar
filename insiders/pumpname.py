"""pump.fun name of ANY wallet, for the Telegram alerts (owner 2026-12-15: every new wallet that buys comes with its name).

The JSON API refuses programs (403 "Client not allowed") and is left alone. The public profile page is open to programs
(pump.fun/robots.txt: "Allow: /", only /api/ and a few tools are off) and its <title> is "<name> | Pump", the address
itself when the wallet has no name. One page per wallet, kept KEEP_S on disk, asked only when an alert is written, at
most one a second; a refusal (401 / 403 / 429) stops the lookups for REFUSED_S. get(): {"username": ...}, {} = looked up, no name, None =
could not be looked up (never shown as "no name")."""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

PAGE = "https://pump.fun/profile/"
SAVED = Path(__file__).with_name("pump_names.json")             # read by hand in a browser (2026-12-15): the fallback
KEEP_S, NO_NAME_S, FAIL_S, REFUSED_S = 7 * 86400.0, 86400.0, 600.0, 3600.0
GAP_S, TIMEOUT_S, MAX_BYTES, CACHE_MAX = 1.0, 8.0, 3_000_000, 5000
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S)
_ADDR = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")


def read_title(addr: str, opener=urllib.request.urlopen) -> str | None:
    """The page's title; reading stops as soon as it has come."""
    q = urllib.request.Request(PAGE + addr, headers={"User-Agent": "wallet-name-lookup/1.0"})
    buf, end = "", time.monotonic() + TIMEOUT_S
    with opener(q, timeout=TIMEOUT_S) as r:
        while len(buf) < MAX_BYTES and time.monotonic() < end:
            part = r.read(65536)
            if not part:
                break
            at = max(0, len(buf) - 400)
            buf += part.decode("utf-8", "replace")
            m = _TITLE.search(buf, at) or (_TITLE.search(buf) if "</title>" in buf[at:] else None)
            if m:
                return html.unescape(m.group(1)).strip()
    return None


class Names:
    def __init__(self, cache: Path | None = None, saved: Path = SAVED, title=read_title, now=time.time, sleep=time.sleep):
        self.path, self.title, self.now, self.sleep = cache, title, now, sleep
        self.lock, self.last, self.off = threading.Lock(), 0.0, 0.0
        self.saved, self.mem = self._load(saved), (self._load(cache) if cache else {})   # addr -> [name, until]
        self.stat = {"ok": 0, "no_name": 0, "error": 0, "last_error": None}

    @staticmethod
    def _load(p) -> dict:
        try:
            d = json.loads(Path(p).read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _known(self, addr: str):
        return {"username": self.saved[addr]} if self.saved.get(addr) else None

    def get(self, addr: str) -> dict | None:
        if not _ADDR.fullmatch(addr or ""):
            return None
        with self.lock:                                        # one page at a time
            hit = self.mem.get(addr)
            if hit and self.now() < hit[1]:
                return self._known(addr) if hit[0] is None else ({"username": hit[0]} if hit[0] else {})
            if self.now() < self.off:
                return self._known(addr)
            self.sleep(max(0.0, GAP_S - (self.now() - self.last)))
            self.last = self.now()
            try:
                t = self.title(addr)
                if not t or not t.endswith("| Pump"):
                    raise ValueError("no title")
                name = t[:-len("| Pump")].strip()
                name = "" if name == addr else name
                until = self.now() + (KEEP_S if name else NO_NAME_S)
                self.stat["ok" if name else "no_name"] += 1
            except Exception as e:
                code = getattr(e, "code", None)
                self.stat.update(error=self.stat["error"] + 1, last_error=f"{type(e).__name__} {code or ''}".strip())
                if code in (401, 403, 429):                    # refused: leave the site alone for a while
                    self.off = self.now() + REFUSED_S
                name, until = None, self.now() + FAIL_S
            self.mem[addr] = [name, until]
            self._save()
            return self._known(addr) if name is None else ({"username": name} if name else {})

    def _save(self) -> None:
        if len(self.mem) > CACHE_MAX:
            for k in sorted(self.mem, key=lambda k: self.mem[k][1])[:CACHE_MAX // 5]:
                del self.mem[k]
        if self.path:
            try:
                tmp = Path(str(self.path) + ".tmp")
                tmp.write_text(json.dumps(self.mem, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError:                                    # the names stay in memory
                pass

    def link(self, addr: str) -> str:
        return link(addr, self.get)


def link(addr: str, names) -> str:
    """Telegram HTML: the name in bold, linked to the profile; else what is known about it."""
    try:
        u = names(addr)
    except Exception:
        u = None
    href = PAGE + addr
    if u is None:
        return f'<a href="{href}">chưa tra được tên (bấm xem)</a>'
    if not u.get("username"):
        return f'<a href="{href}">chưa đặt tên trên pump</a>'
    return f'<a href="{href}"><b>{html.escape(str(u["username"]))}</b></a>'


_shared: Names | None = None
_mk = threading.Lock()


def shared() -> Names:
    global _shared
    with _mk:
        if _shared is None:
            d = os.environ.get("INSIDERS_STATE_DIR")
            _shared = Names(Path(d) / "pump_names_cache.json" if d else None)
        return _shared


class Sender:
    """Messages written and sent on one side thread: a slow name lookup never holds the New Coins engine."""
    def __init__(self, send):
        import queue
        self.send, self.q = send, queue.Queue(maxsize=500)
        self.stat = {"sent": 0, "dropped": 0, "error": None}
        threading.Thread(target=self._run, daemon=True, name="tele-names").start()

    def __call__(self, make) -> None:
        try:
            self.q.put_nowait(make)
        except Exception:
            self.stat["dropped"] += 1

    def _run(self) -> None:
        while True:
            make = self.q.get()
            try:
                self.send(make())
                self.stat["sent"] += 1
            except Exception as e:
                self.stat["error"] = type(e).__name__
            finally:
                self.q.task_done()
