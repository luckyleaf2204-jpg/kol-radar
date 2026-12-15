"""Ronnie's public Telegram channel (owner 2026-12-15, "thông báo cho tôi ngay"): every new post is forwarded to the
owner's bot within seconds, with the coin address found in it and its market cap. Reads the public web preview
t.me/s/<channel> (no account); the first read only records where the channel is. CALL_CHANNELS="" turns it off."""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

CHANNELS = [c.strip() for c in os.environ.get("CALL_CHANNELS", "RonniesTrades").split(",") if c.strip()]
EVERY_S = float(os.environ.get("CALL_EVERY_S") or 12)
OLD = {"DpyVL7crxmDAgKuCZ6heGVkPzGAWyx7fkRDRrASadeep": "DEEP (kèo cũ)", "5wsjHxT5nW5jQuVupXUNnYszF3WoWCfGGk9LMcsCJzY8": "STANK (kèo cũ)",
       "C5eGEXJZYvXEbKdyvPtasksjGNV4xvMowpKM92bVv47f": "MACCA (kèo cũ)"}
_ADDR = re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])")


def fetch(channel: str) -> str:
    q = urllib.request.Request(f"https://t.me/s/{channel}", headers={"User-Agent": "channel-preview-reader/1.0"})
    with urllib.request.urlopen(q, timeout=12) as r:
        return r.read(3_000_000).decode("utf-8", "replace")


def is_mint(s: str) -> bool:
    n = 0
    for ch in s:
        n = n * 58 + "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz".index(ch)
    return len(s) - len(s.lstrip("1")) + (n.bit_length() + 7) // 8 == 32


def posts(page: str) -> list[dict]:
    """[{"id", "text", "mints"}] oldest first. Addresses are looked for in the text and in the links."""
    out = []
    for part in re.split(r'(?=<div class="tgme_widget_message_wrap)', page)[1:]:
        m = re.search(r'data-post="[^"/]+/(\d+)"', part)
        if not m:
            continue
        t = re.search(r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', part, re.S)
        raw = t.group(1) if t else ""
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", raw))).strip()
        links = " ".join(html.unescape(x) for x in re.findall(r'href="([^"]+)"', part))
        out.append({"id": int(m.group(1)), "text": text, "mints": [a for a in dict.fromkeys(_ADDR.findall(text + " " + links)) if is_mint(a)]})
    return sorted(out, key=lambda p: p["id"])


def message(channel: str, p: dict, meta=None) -> str:
    new = [m for m in p["mints"] if m not in OLD]
    lines = [f"{'🚨🚨 RONNIE THẢ CA' if new else '📣 Ronnie vừa đăng'} · <a href=\"https://t.me/{channel}/{p['id']}\">t.me/{channel}</a>"]
    for m in p["mints"][:3]:
        d = {}
        try:
            d = (meta(m) if meta else {}) or {}
        except Exception:                                      # the address goes out with or without its price
            pass
        mc = f" · MC ${d['mcap']:,.0f}" if isinstance(d.get("mcap"), (int, float)) else ""
        lines.append(f"Coin: <b>{html.escape(str(OLD.get(m) or d.get('symbol') or '?'))}</b>{mc}\n<code>{m}</code>\n"
                     f"https://dexscreener.com/solana/{m}")
    lines.append(html.escape(p["text"][:700]) or "(ảnh / video, bấm link để xem)")
    return "\n".join(lines)


class CallWatch:
    def __init__(self, send, state: Path, channels=None, get=fetch, meta=None, now=time.time):
        self.send, self.path, self.channels, self.get, self.meta, self.now = send, Path(state), channels or CHANNELS, get, meta, now
        try:
            self.last = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.last = {}
        self.stat = {"polls": 0, "posts": 0, "calls": 0, "errors": 0, "error": None, "last": None}

    def poll(self) -> int:
        n = 0
        for c in self.channels:
            try:
                ps = posts(self.get(c))
                if not ps:
                    raise ValueError("no posts in the page")
            except Exception as e:
                self.stat.update(errors=self.stat["errors"] + 1, error=f"{type(e).__name__}: {str(e)[:60]}")
                continue
            prev = self.last.get(c)
            for p in ps if prev is not None else []:
                if p["id"] <= prev:
                    continue
                if not self.send(message(c, p, self.meta)):
                    break                                      # not delivered: this post again at the next poll
                n += 1
                self.last[c] = p["id"]
                self._save()
                self.stat["calls"] += any(m not in OLD for m in p["mints"])
            if prev is None:
                self.last[c] = ps[-1]["id"]
                self._save()
            self.stat.update(polls=self.stat["polls"] + 1, posts=self.stat["posts"] + n, error=None, last=self.now())
        return n

    def _save(self) -> None:
        try:
            self.path.write_text(json.dumps(self.last), encoding="utf-8")
        except OSError:
            pass

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.poll()
            except Exception as e:                             # the loop never dies
                self.stat["error"] = type(e).__name__
            stop.wait(EVERY_S)
