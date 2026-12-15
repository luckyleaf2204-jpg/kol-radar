"""Insiders site server (KOL Radar host): stdlib HTTP, read-only research page. PAPER ONLY: nothing is signed or sent.

  GET  /healthz                 public: liveness, commit, storage durability (no data)
  GET  / , /app.js, /styles.css the page (static)
  GET  /api/insiders            X-Access-Code: last scan result + watch status
  GET  /api/insiders/watch      X-Access-Code: watch status only (the page polls it every 30 s)
  POST /api/insiders/run        X-Access-Code: rescan (needs HELIUS_API_KEY on the server; the key never leaves it)

The watch (public RPC, every 2 min) and its $500 paper book keep their state in INSIDERS_STATE_DIR (default: the
directory of KOL_DB, i.e. the persistent disk /var/data on Render)."""
from __future__ import annotations

import gzip
import hmac
import json
import os
import re
import socket
import subprocess
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from insiders.service import InsiderService

PAGE = Path(__file__).with_name("page")
STATIC = {"/": ("live/index.html", "text/html; charset=utf-8"), "/index.html": ("live/index.html", "text/html; charset=utf-8"),
          "/live/live.js": ("live/live.js", "application/javascript; charset=utf-8"),
          "/live/live.css": ("live/live.css", "text/css; charset=utf-8"),
          "/live/sw.js": ("live/sw.js", "application/javascript; charset=utf-8"),   # phone notifications only
          # the earlier Insiders dashboard (watch, VIP, paper): secondary menu
          "/dashboard/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "application/javascript; charset=utf-8"),
          "/styles.css": ("styles.css", "text/css; charset=utf-8"),
          # the earlier research page (generated from the SOL Memecoin Hunter UI by tools/build_insiders_page.py)
          "/legacy/": ("legacy/index.html", "text/html; charset=utf-8"),
          "/legacy/index.html": ("legacy/index.html", "text/html; charset=utf-8"),
          "/legacy/app.js": ("legacy/app.js", "application/javascript; charset=utf-8"),
          "/legacy/styles.css": ("legacy/styles.css", "text/css; charset=utf-8"),
          # Early Smart Money (120-minute window): read-only, data from the v5 esm_* tables
          "/early/": ("early/index.html", "text/html; charset=utf-8"),
          "/early/index.html": ("early/index.html", "text/html; charset=utf-8"),
          "/early/early.js": ("early/early.js", "application/javascript; charset=utf-8"),
          "/early/early.css": ("early/early.css", "text/css; charset=utf-8")}


def asset_version() -> str:
    """Cache-busting tag for the pages' own assets: changes whenever any of them changes (the New Coins / Early pages too;
    it used to hash only the old dashboard's app.js / styles.css, so a browser kept an old live.js)."""
    import hashlib
    h = hashlib.sha1()
    for n in ("app.js", "styles.css", "live/live.js", "live/live.css", "live/index.html", "early/early.js", "early/early.css"):
        try:
            h.update((PAGE / n).read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:10]


def state_dir() -> tuple[Path, bool]:
    """Where the watch / paper state lives and whether it survives a restart (a mounted disk)."""
    d = os.environ.get("INSIDERS_STATE_DIR") or (str(Path(os.environ["KOL_DB"]).parent) if os.environ.get("KOL_DB")
                                                  else str(Path(__file__).resolve().parents[1] / "data"))
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p, str(p).startswith("/var/data")


def git_commit() -> str | None:
    c = os.environ.get("RENDER_GIT_COMMIT")
    if c:
        return c
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5,
                              cwd=Path(__file__).resolve().parents[1]).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def make_handler(svc: InsiderService, access_code: str | None, health: dict, callers=None, esm=None, nc=None, pons=None):
    class H(BaseHTTPRequestHandler):
        server_version = "insiders"
        protocol_version = "HTTP/1.1"                       # keep-alive: every response sets Content-Length

        def log_message(self, fmt, *args):                  # quiet access log (no headers, no codes)
            pass

        def finish(self):
            """Graceful close: half-close then drain what the client still sends. Closing a socket with unread input
            makes Windows send an RST that can wipe a response already written (seen locally: CSS / JSON cut off)."""
            super().finish()
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.5)
                while self.connection.recv(65536):
                    pass
            except OSError:
                pass

        def _send(self, code: int, ctype: str, body: bytes):
            gz = len(body) > 2048 and "gzip" in (self.headers.get("accept-encoding") or "") and \
                ctype.split(";")[0] in ("application/json", "application/javascript", "text/css", "text/html")
            if gz:                                            # large tables (Early Smart Money: ~0.7 MB) go out ~10x smaller
                body = gzip.compress(body, 5)
            self.send_response(code)
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, "application/json", json.dumps(obj, ensure_ascii=False).encode())

        def _authed(self) -> bool:
            if access_code and not hmac.compare_digest(self.headers.get("x-access-code", ""), access_code):
                self._json(401, {"error": "code"})
                return False
            return True

        def _fail(self, e: Exception) -> None:
            """An exception here used to close the socket with no status line (Render reports that as 502)."""
            try:
                from insiders.vip import redact
                msg = redact(str(e)[:240])
            except Exception:
                msg = type(e).__name__
            path = (self.path or "").split("?", 1)[0]
            frames = " | ".join(f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno} {f.name}"
                                for f in traceback.extract_tb(e.__traceback__, limit=8))
            print(f"[insiders] {self.command} {path} {type(e).__name__}: {msg} [{frames}]", flush=True)
            try:
                self._json(500, {"error": "internal"})
            except Exception:
                pass

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            try:
                self._do_GET()
            except Exception as e:
                self._fail(e)

        def _do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/healthz":                           # counts only: no address, no alert content
                h = dict(health)
                h["proc"] = {**proc_mem(), "started": round(_START), "uptime_s": round(time.time() - _START),
                             "previous_run": getattr(esm, "previous_run", None) if esm is not None else None}
                if (health.get("storage") or {}).get("state_dir"):    # disk numbers now, not at start (G0 watch)
                    h["storage"] = {**health["storage"], **disk(Path(health["storage"]["state_dir"]))}
                w = getattr(svc, "watcher", None)
                if w is not None:
                    h["watch_polls"] = w.state.get("polls", 0)
                    v = getattr(w, "vip", None)
                    if v is not None:
                        h["vip"] = {"connected": v.stat.get("connected"), "subscribed": v.stat.get("subscribed"),
                                    "pushed": v.stat.get("pushed", 0), "handled": v.stat.get("handled", 0),
                                    "missed": v.stat.get("missed", 0), "error": v.stat.get("error"),
                                    "rpc_throttled": getattr(v.rpc, "throttled", None),
                                    "rpc_gap_s": getattr(v.rpc, "gap_s", None),
                                    "children": len(v.state.get("children") or {}),
                                    "prio": getattr(v, "prio_stat", None),
                                    "names": __import__("insiders.pumpname", fromlist=["shared"]).shared().stat,
                                    "parked_under_min_sol": sum(1 for k in (v.state.get("children") or {}).values() if k.get("bal") is not None and k["bal"] < getattr(__import__("insiders.vip", fromlist=["CHILD_MIN_SOL"]), "CHILD_MIN_SOL", 0)),
                                    "focus": getattr(v, "focus", None) or ["ALL"], "base": len(getattr(v, "base", {}) or {}),
                                    "children_seed": sum(1 for x in (v.state.get("children") or {}).values() if x.get("seed")),
                                    "removed_by_day": removed_counts(v.state.get("removed") or {}),
                                    "turbo": v.turbo() if hasattr(v, "turbo") else None,
                                    "paused": v.paused() if hasattr(v, "paused") else None,
                                    "wallets": len(v.wallets()), "poll": dict(getattr(v, "pstat", {}) or {}),
                                    "flows": len(w.state.get("flows", [])),
                                    "provider": __import__("insiders.vip", fromlist=["PROVIDER"]).PROVIDER}
                    pf = getattr(w, "portfolio", None)
                    if pf is not None:
                        h["portfolio"] = {"updated": pf.updated, "seconds": pf.seconds,
                                          "wallets": len((pf.view or {}).get("wallets", [])), "progress": pf.progress,
                                          "error": pf.error, "rpc_calls": getattr(pf.rpc, "calls", None),
                                          "rpc_throttled": getattr(pf.rpc, "throttled", None)}
                    h["mode"] = getattr(w, "mode", None)
                    ds = getattr(w, "devstats", None)
                    if ds is not None:
                        h["devstats"] = {**ds.stat, "queue": len(ds.todo), "devs": len(ds.devs), "coins": len(ds.coins)}
                    pu = getattr(w, "pump", None)
                    if pu is not None:
                        h["pump"] = dict(pu.stat)                 # pump.fun lookups: counts only
                    sh = getattr(w, "shadow", None)
                    if sh is not None:                        # counts only (no coins, no wallets)
                        sg = sh.s.get("signals", [])
                        h["shadow"] = {"signals": len(sg), "live": sum(x["status"] == "live" for x in sg),
                                       "waiting": sum(x["status"] == "wait_price" for x in sg),
                                       "paper_open": sum(1 for x in sg if (x.get("paper") or {}).get("status") == "open"),
                                       "paper_closed": sum(1 for x in sg if (x.get("paper") or {}).get("status") == "closed"),
                                       "exits": dict(__import__("collections").Counter((x.get("paper") or {}).get("exit")
                                                     for x in sg if (x.get("paper") or {}).get("exit"))),
                                       "kinds": dict(__import__("collections").Counter(x["kind"] + "/" + x["tier"] for x in sg)),
                                       "ticks": sh.stat.get("ticks"), "error": sh.stat.get("error")}
                tr = getattr(svc, "tracker", None)
                if tr is not None:                            # coin watchlist: counts only
                    st = tr.status()
                    h["track"] = {k: st.get(k) for k in ("mints", "by_status", "queue", "funding_todo", "events", "edges",
                                                         "signals", "calls", "paused", "shadow_on", "schema", "last_error",
                                                         "gaps_open", "rpc_today")}
                wh = getattr(svc, "wallet_history", None)
                if wh is not None:                            # B3: on / off and the calls spent today, counts only
                    h["wallet_history"] = {"enabled": wh.enabled, "calls_today": wh._used(
                        time.strftime("%Y-%m-%d", time.gmtime())), "safe_stop": wh.stat.get("safe_stop")}
                if getattr(svc, "last_backup", None) is not None or getattr(svc, "backup_error", None):
                    h["backup"] = {"last": getattr(svc.last_backup, "name", None), "error": svc.backup_error}
                if nc is not None:                            # New Coins LIVE: counts only
                    m = nc[0].metrics()
                    h["newcoins"] = {"connected": nc[1].stat["connected"], "msgs": nc[1].stat["msgs"], "reconnects": nc[1].stat["reconnects"],
                                     **{k: m.get(k) for k in ("creates", "trades_tracked", "active_coins", "queue", "dropped", "signals",
                                                              "discovery_latency_s", "signal_latency_s", "smart_watchlist", "smart_v2",
                                                              "wal_checkpoint", "retention", "retention_error")},
                                     "devwatch": dict(nc[0].dw.stat), "gradwatch": dict(nc[0].grad.stat),
                                     "jupiter": dict(__import__("insiders.ncbot", fromlist=["JUP_STAT"]).JUP_STAT)}
                if nc is not None and getattr(nc[0], "live", None):      # the real-money bot: switches and counts only
                    lb = nc[0].live
                    h["livebot"] = {"key": bool(lb.kp), "on": lb.on(), "dry": lb.dry, "killed": lb.killed(), "orders": lb.stat["orders"],
                                    "errors": lb.stat["errors"]}
                if nc is not None and getattr(nc[0], "balances", None):  # watched wallets' balances: counts only
                    h["balances"] = nc[0].balances.stat
                if esm is not None and getattr(esm, "seed_info", None):   # research seed: version + import counts only
                    h["esm_seed"] = {**esm.seed_info, "coin_requests": esm.q(
                        "SELECT COUNT(*) AS n FROM esm_pending_mint WHERE status IN ('REQUESTED', 'RUNNING')")[0]["n"]}
                    wk = getattr(esm, "worker", None)                # tracing worker: on / off, calls today, queue states
                    h["esm_worker"] = {"on": wk is not None, **({"calls_today": wk.calls_today(), **wk.stat,
                                       "rpc": {**wk.router.stat, "helius_today": wk.router.helius_today(),
                                               "helius_max_day": __import__("insiders.esm_worker", fromlist=["x"]).HELIUS_MAX_DAY}
                                       if getattr(wk, "router", None) else None,
                                       "queue": {r["state"]: r["n"] for r in esm.q("SELECT state, COUNT(*) AS n FROM esm_queue GROUP BY state")}}
                                       if wk is not None else {})}
                if callers is not None:                       # Smart Caller Hunter: counts only
                    h["callers"] = callers.health()
                return self._json(200, h)
            if path == "/debug/stacks" and self.client_address[0] in ("127.0.0.1", "::1"):   # local only, no lock taken
                import sys as _sys
                import threading as _th
                import traceback as _tb
                names = {t.ident: t.name for t in _th.enumerate()}
                out = []
                for tid, fr in _sys._current_frames().items():
                    out.append(f"--- {names.get(tid, tid)}" + chr(10) + "".join(_tb.format_stack(fr)[-8:]))
                return self._send(200, "text/plain; charset=utf-8", chr(10).join(out).encode())
            if path in ("/pons", "/pons/"):                       # Pons paper bot page (data via /api/pons)
                from insiders.ponsbot import PAGE as PONS_PAGE
                return self._send(200, "text/html; charset=utf-8", PONS_PAGE.encode())
            if path == "/callers":
                self.send_response(301)
                self.send_header("Location", "/callers/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            if callers is not None and path.startswith("/callers/"):
                from callers.web import PAGE as CPAGE, STATIC as CSTATIC
                if path in CSTATIC:
                    name, ctype = CSTATIC[path]
                    return self._send(200, ctype, (CPAGE / name).read_bytes())
                return self._send(404, "text/plain", b"")
            if path == "/dashboard":
                self.send_response(301)
                self.send_header("Location", "/dashboard/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            if path == "/early":
                self.send_response(301)
                self.send_header("Location", "/early/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            if path == "/legacy":
                self.send_response(301)
                self.send_header("Location", "/legacy/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            if path in STATIC:
                name, ctype = STATIC[path]
                body = (PAGE / name).read_bytes()
                if name.endswith("index.html"):
                    body = body.replace(b"__V__", asset_version().encode())
                return self._send(200, ctype, body)
            if path.startswith("/api/") and not self._authed():
                return None
            if callers is not None and path.startswith("/api/callers/"):
                from urllib.parse import urlsplit
                res = callers.get(path, urlsplit(self.path).query)
                return self._json(*res) if res else self._json(404, {"error": "route"})
            if path == "/api/pons":
                return self._json(200, pons.summary()) if pons is not None else self._json(404, {"error": "pons off"})
            if path.startswith("/api/nc/"):
                return self._json(*nc_get(nc, esm, path, self.path))
            if path.startswith("/api/insiders/esm/"):
                from urllib.parse import urlsplit
                return self._json(*esm_get(esm, path, self.path, svc))
            if path == "/api/insiders":
                return self._json(200, svc.status())
            if path == "/api/insiders/chart":
                from urllib.parse import parse_qs, urlsplit
                mint = (parse_qs(urlsplit(self.path).query).get("mint") or [""])[0]
                if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", mint):
                    return self._json(400, {"error": "mint"})
                return self._json(200, svc.chart(mint))
            if path == "/api/insiders/coin":
                from urllib.parse import parse_qs, urlsplit
                mint = (parse_qs(urlsplit(self.path).query).get("mint") or [""])[0]
                if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", mint):
                    return self._json(400, {"error": "mint"})
                w = getattr(svc, "watcher", None)
                d = w.coin_view(mint) if w else None
                return self._json(200, d) if d else self._json(404, {"error": "coin"})
            if path == "/api/insiders/wallet":
                from urllib.parse import parse_qs, urlsplit
                addr = (parse_qs(urlsplit(self.path).query).get("addr") or [""])[0]
                if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", addr):
                    return self._json(400, {"error": "addr"})
                w = getattr(svc, "watcher", None)
                d = w.wallet_view(addr) if w else None
                return self._json(200, d) if d else self._json(404, {"error": "wallet"})
            if path.startswith("/api/insiders/track/"):    # coin watchlist, events, graph, ranking, paper metrics
                res = track_get(svc, path, self.path)
                return self._json(*res)
            if path == "/api/insiders/watch":
                w = getattr(svc, "watcher", None)
                return self._json(200, {"watch": w.status() if w else None,
                                        "tickers": (svc.result or {}).get("tickers", {})})
            return self._json(404, {"error": "route"})

        def do_POST(self):
            try:
                self._do_POST()
            except Exception as e:
                self._fail(e)

        def _do_POST(self):
            path = self.path.split("?", 1)[0]
            n = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(min(n, 262144)) if n else b""
            if n > 262144:
                self.close_connection = True                   # unread rest of the body: never parse it as a request
            if not path.startswith("/api/") or not self._authed():
                return None if path.startswith("/api/") else self._json(404, {"error": "route"})
            if callers is not None and path.startswith("/api/callers/"):
                from urllib.parse import urlsplit
                res = callers.post(path, urlsplit(self.path).query, body)
                return self._json(*res) if res else self._json(404, {"error": "route"})
            if path == "/api/nc/livebot":                     # the real-money bot's switch {on: true|false} (access code)
                lb = getattr(nc[0], "live", None) if nc else None
                if lb is None:
                    return self._json(409, {"error": "off", "message": "bot tiền thật chưa bật (LIVEBOT=1)"})
                try:
                    on = bool(json.loads(body or b"{}").get("on"))
                except ValueError:
                    return self._json(400, {"error": "json"})
                if not on:
                    lb.s.put("livebot_stop_day", None)
                return self._json(200, {"on": lb.set_on(on), "dry": lb.dry})
            if path == "/api/nc/request":                     # "Thêm coin": queued for the research pipeline
                return self._json(*nc_request(esm, body))
            if path == "/api/nc/watch":                       # "Thêm ví": a wallet watched from now on
                return self._json(*nc_watch(esm, body, nc))
            if path == "/api/nc/import":                      # "Nhập dữ liệu ví": an export of another instance
                if n > 262144:                                 # a large file: read the rest of it (64 MB at most)
                    body += self.rfile.read(min(n, 64 * 1024 * 1024) - len(body))
                    self.close_connection = n > 64 * 1024 * 1024
                return self._json(*import_watch(esm, body, nc))
            if path == "/api/insiders/pause":                 # "Tạm dừng" / "Bật lại quét" (?on=1 pause | ?on=0 resume)
                from urllib.parse import parse_qs, urlsplit
                v = getattr(getattr(svc, "watcher", None), "vip", None)
                if v is None or not hasattr(v, "set_paused"):
                    return self._json(503, {"error": "no_stream"})
                on = (parse_qs(urlsplit(self.path).query).get("on") or ["0"])[0] == "1"
                return self._json(200, {"paused": v.set_paused(on)})
            if path == "/api/insiders/turbo":                 # "Quét liên tục" on / off (?on=1 | ?on=0)
                from urllib.parse import parse_qs, urlsplit
                v = getattr(getattr(svc, "watcher", None), "vip", None)
                if v is None:
                    return self._json(503, {"error": "no_stream"})
                on = (parse_qs(urlsplit(self.path).query).get("on") or ["0"])[0] == "1"
                until = v.set_turbo(on)
                return self._json(200, {"turbo": v.turbo(), "turbo_until": until})
            if path.startswith("/api/insiders/track/"):
                res = track_post(svc, path, self.path, body)
                return self._json(*res)
            if path == "/api/insiders/run":
                if not svc.key:
                    return self._json(503, {"error": "helius_key_missing"})
                return self._json(200, {"started": svc.start(), "running": svc.running})
            return self._json(404, {"error": "route"})
    return H


_ADDR = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")


def _qs(raw: str) -> dict:
    from urllib.parse import parse_qs, urlsplit
    return {k: v[0] for k, v in parse_qs(urlsplit(raw).query).items()}


def esm_get(store, path: str, raw: str, svc=None) -> tuple[int, object]:
    """GET /api/insiders/esm/{summary|wallets|wallet|entities|entity|coins|coin}: Early Smart Money, read only."""
    from insiders import esm_view as V
    if store is None:
        return 503, {"error": "esm_off"}
    q = _qs(raw)
    for k in ("mint", "wallet"):
        if q.get(k) and not _ADDR.fullmatch(q[k]):
            return 400, {"error": k}
    if q.get("id") and not re.fullmatch(r"E\d{1,5}", q["id"]):
        return 400, {"error": "id"}
    name = path.rsplit("/", 1)[-1]
    if name == "summary":
        return 200, V.summary(store)
    if name == "radar":
        t = getattr(svc, "tracker", None)
        on = t is not None and not t.paused()
        note = None if on else ("tracker tắt (chạy với --no-watch hoặc INSIDER_TRACK=0)" if t is None else "tracker đang tạm dừng")
        try:
            ms = max(1, min(6, int(q.get("min_score") or 4)))
        except ValueError:
            return 400, {"error": "min_score"}
        return 200, V.radar(store, on, note, ms)
    if name == "wallets":
        return 200, {"wallets": V.wallet_table(store)}
    if name == "entities":
        return 200, {"entities": V.entity_table(store)}
    if name == "coins":
        return 200, V.coins(store)
    if name == "wallet" and q.get("wallet"):
        d = V.wallet_detail(store, q["wallet"])
        return (200, d) if d else (404, {"error": "wallet"})
    if name == "entity" and q.get("id"):
        d = V.entity_detail(store, q["id"])
        return (200, d) if d else (404, {"error": "entity"})
    if name == "coin" and q.get("mint"):
        d = V.coin_detail(store, q["mint"])
        return (200, d) if d else (404, {"error": "coin"})
    return 404, {"error": "route"}


def newcoin_text(a: dict, names) -> str:
    """SMART_MONEY / HIGH_ALERT / DEV_WATCH as a Telegram message: every wallet with its pump.fun name."""
    from html import escape
    from insiders.pumpname import link
    ws = a.get("wallets") or ([a["wallet"]] if a.get("wallet") else [])
    why = a.get("why")
    why = " · ".join(str(x) for x in why) if isinstance(why, (list, tuple)) else str(why or "")
    sol = f" · mua {a['sol']:.2f} SOL" if isinstance(a.get("sol"), (int, float)) and len(ws) == 1 else ""
    return (f"<b>{a['kind']}</b> {escape(str(a.get('symbol') or ''))} phút {a['minute']:.1f} https://pump.fun/coin/{a['mint']}"
            + "".join(f"\n👤 {link(w, names)}{sol}\n<code>{w}</code>" for w in ws[:10]) + (f"\n{escape(why)}" if why else ""))


def win_alert(send, prefix: str, min_sol: float = 0.0, max_mc: float | None = None, min_wallets: int = 2,
              window_s: float = 1800.0, now=time.time, names=None):
    """Owner 2026-12-03: Telegram only when >= min_wallets DIFFERENT copied wallets (the winner wallets and cupsey)
    bought the same coin within window_s; one line per coin, sent at the buy that completes the group. Owner same day
    (later): only buys >= min_sol count (WIN_ALERT_MIN_SOL, 2 SOL; a DEX buy by its USD value). Owner 2026-11-30 still
    holds: the MC at that buy must be <= max_mc (USD); an unknown MC is not sent. `prefix` is kept for the call site."""
    seen: dict[str, dict] = {}                                 # mint -> wallet -> (t, label, text)
    sent: set[str] = set()

    def note(label, wallet, mint, symbol, text, sol=None, mc=None):
        if (sol or 0) < min_sol:
            return                                             # a small buy does not count
        t = now()
        for m in [m for m, d in seen.items() if all(t - v[0] > window_s for v in d.values())]:
            del seen[m]                                        # forget coins with no buy in the window
        d = seen.setdefault(mint, {})
        d.setdefault(wallet, (t, label, text))
        group = {w: v for w, v in d.items() if t - v[0] <= window_s}
        if mint in sent or len(group) < min_wallets:
            return
        if max_mc is not None and (not mc or mc > max_mc):
            return
        sent.add(mint)
        from insiders.pumpname import link
        who = (lambda w: link(w, names) + " ") if names else (lambda w: "")
        lines = "\n".join(f"• {who(w)}<b>{v[1]}</b>: {v[2]}" for w, v in sorted(group.items(), key=lambda x: x[1][0]))
        send(f"🟢 <b>{len(group)} ví theo dõi cùng mua</b> {symbol or mint[:6]} · https://pump.fun/coin/{mint}\n{lines}\n"
             f"Các ví này mua sớm nhiều coin từng lên ≥ $5M. Chỉ là cảnh báo, không phải lời khuyên mua.")
    return note


def _dev_alert_rule() -> dict:
    from insiders import devinfo as D
    return {"followers": D.ALERT_FOLLOWERS, "usd": D.ALERT_USD, "ath": D.ALERT_ATH_USD, "mode": D.ALERT_MODE,
            "streak_n": D.ALERT_STREAK_N, "streak_usd": D.ALERT_STREAK_USD, "max_coins": D.ALERT_MAX_COINS}


def nc_get(nc, store, path: str, raw: str) -> tuple[int, object]:
    """GET /api/nc/{status|coins|coin}: New Coins LIVE (read only). `nc` = (engine, stream) when the stream runs."""
    from insiders import newcoins as N
    q = _qs(raw)
    name = path.rsplit("/", 1)[-1]
    eng, stream = nc if nc else (None, None)
    st = eng.s if eng else store
    if name == "status":
        return 200, {"running": eng is not None, "stream": dict(stream.stat) if stream else None,
                     "metrics": eng.metrics() if eng else None,
                     "dev_alerts": list((getattr(getattr(eng, "devinfo", None), "alerts", None) or [])[:20]),
                     "dev_alert_rule": _dev_alert_rule(),
                     "note": None if eng else "luồng coin mới tắt (chạy main.py không --no-watch, hoặc đặt INSIDER_NEWCOINS=1)"}
    if st is None:
        return 503, {"error": "nc_off"}
    if name == "coins":
        try:
            age = max(60, min(7 * 86400, int(q.get("age") or 7200)))
            limit = max(1, min(1000, int(q.get("limit") or 400)))
        except ValueError:
            return 400, {"error": "number"}
        rows = N.coins(st, age, limit, eng.book if eng else None)
        if eng is not None and getattr(eng, "copy_wallets", None):
            try:                                                # c["copy"]: the copied traders' buys / sells (paper copy)
                from insiders.copytrade import for_list as copy_list
                from insiders.copytrade import traded_mints
                have = {r["mint"] for r in rows}                 # their coins are always listed, even past the newest `limit`
                more = [m for m in traded_mints(st, eng.copy_wallets, time.time() - age) if m not in have]
                if more:
                    rows += N.coins(st, age, limit, eng.book, mints=more)
                    from insiders.copytrade import stub_rows        # coins the stream never saw (older / other launchpad)
                    have = {r["mint"] for r in rows}
                    rows += stub_rows(st, [m for m in more if m not in have], eng.sol_usd)
                copy_list(st, rows, eng.copy_wallets, eng.bot, since=time.time() - age, watch=getattr(eng, "copywatch", None),
                          sol_usd=eng.sol_usd)
            except Exception as e:
                print(f"[nc] copy list: {type(e).__name__}: {e}", flush=True)
        if eng is not None and getattr(eng, "dw", None) is not None:
            try:                                                # c["grp"]: the traced group made / bought this coin at launch
                from insiders.devwatch import group_list, group_mints
                have = {r["mint"] for r in rows}
                more = [m for m in group_mints(st, time.time() - age) if m not in have]
                if more:
                    rows += N.coins(st, age, limit, eng.book, mints=more)
                group_list(st, rows)
            except Exception as e:
                print(f"[nc] group list: {type(e).__name__}: {e}", flush=True)
        di = getattr(eng, "devinfo", None) if eng else None
        if di is not None:
            try:
                di.for_list(rows)                               # c["dev"]: coins, ATH, wins, followers, SOL
            except Exception as e:                              # the list never fails because of the dev facts
                di.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
        return 200, {"coins": rows, "now": time.time(), "sol_usd": eng.sol_usd if eng else None}
    if name == "report":
        from insiders.nc_report import report
        return 200, report(st)
    if name == "wallets":                                       # the ONE watchlist file + what each wallet bought live (24 h)
        from insiders.esm import load_wallet_db
        db = load_wallet_db() or {"wallets": {}}
        ids = list(db["wallets"])                              # by wallet: the (wallet, t) index, not a scan of nc_trade
        live = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            live.update({r["wallet"]: r for r in st.q(f"SELECT wallet, COUNT(DISTINCT mint) AS coins, MAX(t) AS last_t FROM nc_trade "
                                                      f"WHERE wallet IN ({','.join('?' * len(part))}) AND t >= ? AND smart=1 AND buy=1 "
                                                      "GROUP BY wallet", (*part, time.time() - 86400))})
        ws = [{"wallet": w, "sources": e.get("sources") or [], "cohort": e.get("cohort"), "label": e.get("cohort_label"),
               "early_coins": e.get("early_coins") or [], "max_buy_sol": e.get("max_buy_sol"), "independence": e.get("independence"),
               "added": e.get("added"), "coins_24h": (live.get(w) or {}).get("coins", 0), "last_buy": (live.get(w) or {}).get("last_t")}
              for w, e in db["wallets"].items()]
        auto = {w: e for w, e in N.auto_wallets(st).items() if w not in db["wallets"]}   # traced by the server worker
        if auto:
            q2 = ",".join("?" * len(auto))
            live.update({r["wallet"]: r for r in st.q(f"SELECT wallet, COUNT(DISTINCT mint) AS coins, MAX(t) AS last_t FROM nc_trade "
                                                      f"WHERE wallet IN ({q2}) AND t >= ? AND smart=1 AND buy=1 GROUP BY wallet",
                                                      (*auto, time.time() - 86400))})
        ws += [{"wallet": w, "sources": e["sources"], "cohort": None, "label": "tự truy vết trên server", "early_coins": e["early_coins"],
                "max_buy_sol": e["max_buy_sol"], "independence": e["independence"], "added": None,
                "coins_24h": (live.get(w) or {}).get("coins", 0), "last_buy": (live.get(w) or {}).get("last_t")} for w, e in auto.items()]
        manual = [r for r in st.q("SELECT wallet, evidence, added FROM esm_flag WHERE flag='WATCH' AND ref='manual'") if r["wallet"] not in db["wallets"]]
        ws += [{"wallet": r["wallet"], "sources": ["manual"], "cohort": None, "label": (json.loads(r["evidence"] or "{}") or {}).get("label") or "thêm tay",
                "early_coins": [], "max_buy_sol": None, "independence": (eng.book.independence(r["wallet"]) if eng else "INSUFFICIENT_DATA"),
                "added": time.strftime("%Y-%m-%d", time.gmtime(r["added"] or 0)), "coins_24h": 0, "last_buy": None} for r in manual]
        by = dict(db.get("by_source") or {})
        if auto:
            by["auto"] = len(auto)
        if manual:
            by["manual"] = len(manual)
        try:
            days = max(1, min(90, int(q.get("days") or 7)))
        except ValueError:
            days = 7
        act: dict[str, dict] = {}
        ids_all = [x["wallet"] for x in ws]
        for i in range(0, len(ids_all), 500):                    # watched trades are kept (smart=1): buys >= 1 SOL, every sell
            part = ids_all[i:i + 500]
            for r in st.q(f"SELECT wallet, SUM(CASE WHEN buy=1 THEN sol ELSE 0 END) AS bought, SUM(CASE WHEN buy=0 THEN sol ELSE 0 END) AS sold, "
                          f"COUNT(DISTINCT mint) AS coins, MAX(t) AS last_t FROM nc_trade WHERE wallet IN ({','.join('?' * len(part))}) "
                          f"AND smart=1 AND t >= ? GROUP BY wallet", (*part, time.time() - days * 86400)):
                act[r["wallet"]] = r
            for r in st.q(f"SELECT wallet, MAX(t) AS last_t FROM nc_trade WHERE wallet IN ({','.join('?' * len(part))}) GROUP BY wallet", part):
                act.setdefault(r["wallet"], {})["last_any"] = r["last_t"]
        links: dict[str, int] = {}
        for r in st.q("SELECT a, b FROM esm_link WHERE strength='STRONG'"):
            links[r["a"]] = links.get(r["a"], 0) + 1
            links[r["b"]] = links.get(r["b"], 0) + 1
        bal = getattr(eng, "balances", None) if eng else None
        from insiders.scan import on_curve
        for x in ws:
            a = act.get(x["wallet"]) or {}
            x.update(bought=round(a.get("bought") or 0, 3), sold=round(a.get("sold") or 0, 3), coins_period=a.get("coins") or 0,
                     last_trade=a.get("last_any") or a.get("last_t"), links=links.get(x["wallet"], 0), program=not on_curve(x["wallet"]),
                     balance=bal.get(x["wallet"]) if bal else {"status": "off", "sol": None, "usd": None, "t": None})
        return 200, {"count": len(ws), "watching": len(eng.book.smart) if eng else None, "by_source": by, "days": days,
                     "balances": dict(bal.stat) if bal else None, "sol_usd": eng.sol_usd if eng else None,
                     "coins": db.get("coins") or {}, "rules": db.get("rules"), "updated": db.get("updated"),
                     "min_live_sol": N.SMART_MIN_LIVE_SOL, "active_24h": sum(1 for x in ws if x["coins_24h"]), "wallets": ws}
    if name == "wallet":
        w = q.get("w") or ""
        if not _ADDR.fullmatch(w):
            return 400, {"error": "wallet"}
        from insiders.esm import load_wallet_db
        from insiders.scan import KNOWN_LABELS, on_curve
        book = eng.book if eng else None
        entry = ((load_wallet_db() or {}).get("wallets") or {}).get(w) or (book.smart.get(w) if book else None) or {}
        bal = getattr(eng, "balances", None) if eng else None
        trades = st.q("SELECT t.mint, t.sig, t.buy, t.sol, t.tokens, t.price, t.t, t.smart, c.symbol, c.t_create FROM nc_trade t "
                      "LEFT JOIN nc_coin c ON c.mint=t.mint WHERE t.wallet=? ORDER BY t.t DESC LIMIT 300", (w,))
        research = st.q("SELECT c.symbol, w.mint, w.bucket, w.first_buy_min, w.first_buy_sig, w.sol_in, w.sol_out, w.rise_x, w.roles, w.points "
                        "FROM esm_window_wallet w JOIN esm_coin c ON c.mint=w.mint WHERE w.wallet=? ORDER BY c.t_create", (w,))
        lk = []
        for r in st.q("SELECT * FROM esm_link WHERE a=? OR b=? ORDER BY strength DESC LIMIT 80", (w, w)):
            other = r["b"] if r["a"] == w else r["a"]
            lk.append({"other": other, "signal": r["signal"], "strength": r["strength"], "coin": r["coin"], "sig": r["sig"],
                       "evidence": json.loads(r["evidence"] or "null"), "watched": bool(book and other in book.smart)})
        fund = st.q("SELECT src, dst, asset, amount, ts, sig FROM edges WHERE kind IN ('research_sol', 'research_token') AND (dst=? OR src=?) "
                    "ORDER BY amount DESC LIMIT 60", (w, w))
        for e in fund:
            other = e["src"] if e["dst"] == w else e["dst"]
            e.update(dir="in" if e["dst"] == w else "out", other=other, label=(KNOWN_LABELS.get(other) or (None,))[0], program=not on_curve(other),
                     watched=bool(book and other in book.smart))
        flags = [{"flag": f["flag"], "ref": f["ref"], "evidence": json.loads(f["evidence"] or "null")}
                 for f in st.q("SELECT flag, ref, evidence FROM esm_flag WHERE wallet=?", (w,))]
        return 200, {"wallet": w, "entry": entry, "independence": book.independence(w) if book else "INSUFFICIENT_DATA",
                     "program": not on_curve(w), "watched": bool(book and w in book.smart),
                     "balance": bal.get(w) if bal else {"status": "off"}, "tokens": bal.tokens(w) if bal and q.get("tokens") == "1" else None,
                     "trades": trades, "research": [{**r, "roles": json.loads(r["roles"] or "[]")} for r in research],
                     "links": lk, "funding": fund, "flags": flags, "sol_usd": eng.sol_usd if eng else None}
    if name == "livebot":                                       # the real-money bot: status (never the key)
        lb = getattr(eng, "live", None) if eng else None
        return 200, (lb.status() if lb else {"enabled": False, "note": "bot tiền thật chưa bật (cần LIVEBOT=1 trong kol_radar.env)"})
    if name == "bot":                                           # the PAPER bot's results (nothing is signed or sent)
        from insiders import ncbot
        try:
            hours = max(1, min(24 * 30, int(q.get("hours") or 24)))
        except ValueError:
            hours = 24
        return 200, ncbot.report(st, time.time() - hours * 3600, eng)
    if name == "export":                                        # "Tải dữ liệu ví về": everything about the watched wallets
        return 200, export_watch(st)
    if name == "requests":                                      # coins the user asked to research (table esm_pending_mint)
        rows = st.q("SELECT symbol, status, candidates, note, updated FROM esm_pending_mint "
                    "WHERE status IN ('REQUESTED', 'RUNNING', 'DONE', 'REJECTED') ORDER BY updated DESC")
        for r in rows:
            try:
                r["mint"] = (json.loads(r.pop("candidates") or "[]") or [{}])[0].get("mint")
            except (ValueError, AttributeError):
                r["mint"] = None
            qq = st.q("SELECT state, calls, pages, t_create FROM esm_queue WHERE mint=?", (r["mint"],)) if r["mint"] else []
            r["progress"] = qq[0] if qq else None
        return 200, {"requests": rows}
    if name == "coin":
        if not q.get("mint") or not _ADDR.fullmatch(q["mint"]):
            return 400, {"error": "mint"}
        d = N.coin_detail(st, q["mint"], eng.book if eng else None)
        if d:
            d["sol_usd"] = eng.sol_usd if eng else None
            pi = _pumpinfo()                                    # pump.fun public API (cached): links, description, dev profile
            d["project"] = N.metadata(d.get("uri"))                # the creator's own metadata at launch (X, TG, web, tool)
            d["dev_profile"] = pi.user(d["creator"]) if d.get("creator") else None
            di = getattr(eng, "devinfo", None) if eng else None
            if di is not None and d.get("creator"):
                try:
                    bal = getattr(eng, "balances", None) if q.get("assets") == "1" else None   # tokens: open panel only
                    d["dev"] = di.for_coin(d["creator"], d["mint"], bal)
                    d["dev_signer"] = di.signer_for_coin(d["mint"], bal)   # another wallet signed the create: apart
                except Exception as e:
                    d["dev"] = {"error": type(e).__name__}
        return (200, d) if d else (404, {"error": "coin"})
    return 404, {"error": "route"}


_SYM = __import__("re").compile(r"[A-Za-z0-9$._-]{1,16}")
MAX_REQUESTS = 50


def nc_request(store, body: bytes) -> tuple[int, object]:
    """POST /api/nc/request {mint, symbol}: a coin to research, kept in the existing table esm_pending_mint with
    status REQUESTED (the research pipeline is run on it, then its big wallets join insiders/wallet_db.json). Only
    stored: no network call here. A mint already researched or already asked for is not added twice."""
    from insiders.esm import load_wallet_db
    from insiders.track import valid_mint
    if store is None:
        return 503, {"error": "esm_off"}
    try:
        d = json.loads(body or b"{}")
        mint, sym = str(d.get("mint") or "").strip(), str(d.get("symbol") or "").strip().upper()
    except (ValueError, AttributeError):
        return 400, {"error": "json"}
    if not valid_mint(mint):
        return 400, {"error": "mint", "message": "địa chỉ mint không hợp lệ"}
    if not _SYM.fullmatch(sym):
        return 400, {"error": "symbol", "message": "tên coin: 1–16 ký tự chữ / số"}
    coins = (load_wallet_db() or {}).get("coins") or {}
    coins.update({r["symbol"]: r["mint"] for r in store.q("SELECT symbol, mint FROM esm_coin")})
    if mint in coins.values():
        return 409, {"error": "done", "message": "coin này đã được truy vết, ví đã có trong danh sách"}
    rows = store.q("SELECT symbol, status, candidates FROM esm_pending_mint WHERE status IN ('REQUESTED', 'RUNNING')")
    if any(mint in (r["candidates"] or "") for r in rows):
        return 409, {"error": "queued", "message": "coin này đã ở trong hàng chờ"}
    if len(rows) >= MAX_REQUESTS:
        return 429, {"error": "full", "message": f"hàng chờ đã đủ {MAX_REQUESTS} coin"}
    if sym in coins or store.q("SELECT 1 FROM esm_pending_mint WHERE symbol=?", (sym,)):
        return 409, {"error": "symbol_taken", "message": "tên này đã dùng cho coin khác, đặt tên khác"}
    store.x("INSERT INTO esm_pending_mint VALUES (?,?,?,?,?)",
            (sym, "REQUESTED", json.dumps([{"mint": mint}]), "thêm trên trang New Coins", time.time()))
    return 200, {"symbol": sym, "mint": mint, "status": "REQUESTED"}


SYNC_TABLES = ("nc_coin", "nc_trade", "esm_coin", "esm_window_wallet", "esm_queue", "esm_flag", "esm_link", "esm_pending_mint", "edges")


def export_watch(st) -> dict:
    """The watched wallets' data of this instance, to move it to another one (Render -> PC): trades of watched wallets
    (nc_trade smart=1) and their coins, the coins the worker traced (esm_coin source='worker' + their window wallets and
    queue rows), the wallets added by hand / independence / funding flags, worker links, coin requests, traced edges."""
    worker = [r["mint"] for r in st.q("SELECT mint FROM esm_coin WHERE source='worker'")]
    qm = ",".join("?" * len(worker)) or "''"
    trades = st.q("SELECT * FROM nc_trade WHERE smart=1")
    mints = sorted({t["mint"] for t in trades})
    coins = []
    for i in range(0, len(mints), 500):
        coins += st.q(f"SELECT * FROM nc_coin WHERE mint IN ({','.join('?' * len(mints[i:i + 500]))})", mints[i:i + 500])
    return {"kind": "kol-radar-watch-export", "version": 1, "exported_at": time.time(), "tables": {
        "nc_coin": coins, "nc_trade": trades,
        "esm_coin": st.q(f"SELECT * FROM esm_coin WHERE mint IN ({qm})", worker),
        "esm_window_wallet": st.q(f"SELECT * FROM esm_window_wallet WHERE mint IN ({qm})", worker),
        "esm_queue": st.q("SELECT * FROM esm_queue WHERE state IN ('DONE', 'INSUFFICIENT_DATA')"),
        "esm_flag": st.q("SELECT * FROM esm_flag WHERE flag IN ('WATCH', 'INDEPENDENCE', 'FUNDING_READ')"),
        "esm_link": st.q("SELECT * FROM esm_link WHERE evidence LIKE '%worker%'"),
        "esm_pending_mint": st.q("SELECT * FROM esm_pending_mint WHERE status IN ('REQUESTED', 'RUNNING', 'DONE', 'REJECTED')"),
        "edges": [{k: v for k, v in e.items() if k != "id"} for e in st.q("SELECT * FROM edges WHERE kind LIKE 'research_%'")]}}


def import_watch(st, body: bytes, nc=None) -> tuple[int, object]:
    """POST /api/nc/import: an export of another instance, ADDED here (INSERT OR IGNORE: a row this instance already has is
    kept as it is, so the research levels and the live data here are never overwritten). A request that was still running
    there is queued again here (its partial work is not moved)."""
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        return 400, {"error": "json", "message": "file không phải JSON"}
    if not isinstance(d, dict) or d.get("kind") != "kol-radar-watch-export":
        return 400, {"error": "kind", "message": "không phải file dữ liệu ví của KOL-Radar"}
    out = {}
    with st.lock:
        db = st.db
        for t in SYNC_TABLES:
            rows = (d.get("tables") or {}).get(t) or []
            cols = {r[1] for r in db.execute(f"PRAGMA table_info({t})")}
            n = 0
            for r in rows:
                if not isinstance(r, dict):
                    continue
                if t == "esm_flag" and r.get("flag") == "INDEPENDENCE" and db.execute(
                        "SELECT 1 FROM esm_flag WHERE wallet=? AND flag='INDEPENDENCE'", (r.get("wallet"),)).fetchone():
                    continue                                    # one level per wallet: the one here is kept
                if t == "esm_pending_mint" and r.get("status") == "RUNNING":
                    r = {**r, "status": "REQUESTED", "note": "chuyển từ web: truy vết lại trên máy này"}
                ks = [k for k in r if k in cols and k != "id"]
                if not ks:
                    continue
                n += db.execute(f"INSERT OR IGNORE INTO {t} ({','.join(ks)}) VALUES ({','.join('?' * len(ks))})", [r[k] for k in ks]).rowcount
            out[t] = n
        db.commit()
    if nc:
        nc[0].book.loaded = 0                                   # the watchlist picks the new wallets up at once
    return 200, {"added": out}


def nc_watch(store, body: bytes, nc=None) -> tuple[int, object]:
    """POST /api/nc/watch {wallet, label}: a wallet added by hand (esm_flag WATCH / manual). Read on the next watchlist
    refresh (10 min at most; the book is refreshed at once here when the stream runs)."""
    from insiders.track import valid_mint
    if store is None:
        return 503, {"error": "esm_off"}
    try:
        d = json.loads(body or b"{}")
        w, label = str(d.get("wallet") or "").strip(), str(d.get("label") or "").strip()[:60]
    except (ValueError, AttributeError):
        return 400, {"error": "json"}
    if not valid_mint(w):
        return 400, {"error": "wallet", "message": "địa chỉ ví không hợp lệ"}
    if store.q("SELECT 1 FROM esm_flag WHERE wallet=? AND flag='WATCH' AND ref='manual'", (w,)):
        return 409, {"error": "exists", "message": "ví này đã được thêm"}
    store.x("INSERT INTO esm_flag VALUES (?,?,?,?,?)", (w, "WATCH", "manual", json.dumps({"label": label}, ensure_ascii=False), time.time()))
    if nc:
        nc[0].book.loaded = 0                                   # picked up on the next engine round
    return 200, {"wallet": w, "label": label}


_PI = None


def _pumpinfo():
    global _PI
    if _PI is None:
        from insiders.pumpinfo import PumpInfo
        _PI = PumpInfo()
    return _PI


def open_newcoins(sdir: Path, on: bool):
    """The New Coins stream (public websocket by default, no RPC calls) + engine threads. Off unless asked."""
    flag = os.environ.get("INSIDER_NEWCOINS")
    if flag == "0" or not (on or flag == "1"):
        return None
    import threading
    from insiders import newcoins as N
    from insiders.track import Store
    alert = None
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tok and chat and os.environ.get("NEWCOINS_TELEGRAM") == "1":    # opt-in: SMART_MONEY / HIGH_ALERT only
        from insiders.watch import telegram_sender
        send = telegram_sender(tok, chat)

        from insiders import pumpname
        later = pumpname.Sender(send)

        def alert(a):
            later(lambda: newcoin_text(a, pumpname.shared().get))
    eng = N.Engine(Store(sdir / "insiders_track.db"), alert=alert)
    stream = N.Stream(eng)
    stop = threading.Event()
    threading.Thread(target=eng.run_forever, args=(stop,), daemon=True, name="nc-engine").start()
    threading.Thread(target=eng.bot.run_prices, args=(stop,), daemon=True, name="paper-prices").start()   # paper only
    eng.bot.xcheck.x = _dd_xclient(sdir)                       # plan DD: X account age (only with the owner's X token + budget)
    threading.Thread(target=eng.bot.xcheck.run, args=(stop,), daemon=True, name="paper-xcheck").start()
    from insiders.watch import Rpc
    key = os.environ.get("HELIUS_API_KEY")                     # plans X / S: funders of the top buyers (key stays here)
    eng.bot.fund.rpc = Rpc(url=f"https://mainnet.helius-rpc.com/?api-key={key}", gap_s=0.05) if key else Rpc(gap_s=0.3)
    threading.Thread(target=eng.bot.fund.run, args=(stop,), daemon=True, name="paper-fundcheck").start()
    eng.dw.rpc = Rpc(url=f"https://mainnet.helius-rpc.com/?api-key={key}", gap_s=0.1) if key else Rpc(gap_s=0.5)
    threading.Thread(target=eng.dw.run, args=(stop,), daemon=True, name="devwatch").start()      # dev watch: funders
    threading.Thread(target=eng.dw.run_scan, args=(stop,), daemon=True, name="devwatch-kids").start()   # their children
    threading.Thread(target=eng.grad.run, args=(stop,), daemon=True, name="gradwatch").start()   # prices after graduation
    start_shadow(sdir, eng, stop)
    eng.live = start_livebot(sdir, eng, stop)
    threading.Thread(target=stream.run_forever, args=(stop,), daemon=True, name="nc-stream").start()
    print(f"[insiders] New Coins LIVE: stream {stream.stat['provider']} websocket", flush=True)
    return eng, stream


def open_esm(sdir: Path, backup_ok: bool = True):
    """The Early Smart Money store (same SQLite file as the tracker; migration v5 = new tables only, backup first).
    The research results (local research folder, else the committed esm_seed) are imported when the tables are empty
    OR when the seed's content changed (SHA-256 of its files, kept in settings 'esm_seed_version'): the import is
    idempotent (INSERT OR REPLACE into the existing esm_* / edges tables; no table is dropped, no row of another
    table is touched). The start-up backup (InsiderService.start_watch) runs before this. No network."""
    from insiders import esm as E
    from insiders.track import Store
    if (os.environ.get("INSIDER_ESM_PAGE") or "1") == "0":
        return None
    st = Store(sdir / "insiders_track.db")
    src = Path(os.environ.get("ESM_RESEARCH_DIR") or Path(__file__).resolve().parents[1] / "research" / "seven_coins")
    if not (src / "early_smart_money.json").exists():
        src = Path(__file__).with_name("esm_seed")           # the committed results of the 5 verified coins (server)
    st.seed_info = {"version": None, "imported": None, "error": None}
    if (src / "early_smart_money.json").exists():
        ver = seed_version(src)
        st.seed_info["version"] = ver[:12]
        have = st.q("SELECT COUNT(*) AS n FROM esm_coin")[0]["n"]
        if have and st.get("esm_seed_version") != ver and not (backup_ok() if callable(backup_ok) else backup_ok):
            st.seed_info["error"] = "chưa nạp seed mới: lần khởi động này không có bản sao lưu (dữ liệu cũ giữ nguyên)"
            print(f"[insiders] Early Smart Money: {st.seed_info['error']}", flush=True)
        elif not have or st.get("esm_seed_version") != ver:
            try:
                n = E.import_research(st, src)
                st.put("esm_seed_version", ver)
                st.seed_info["imported"] = n
                print(f"[insiders] Early Smart Money: đã nạp dữ liệu nghiên cứu {ver[:12]} {n}", flush=True)
            except Exception as e:                           # the import is one transaction: a failure changes nothing
                st.seed_info["error"] = f"{type(e).__name__}: {str(e)[:120]}"
                print(f"[insiders] Early Smart Money: nạp lỗi {st.seed_info['error']}", flush=True)
    return st


def _dd_xclient(sdir: Path):
    """The read-only X client of the callers page (same token, same monthly budget ledger in callers.db), or None."""
    try:
        from callers.store import Store as CStore
        from callers.xapi import XClient
        x = XClient(CStore(sdir / "callers.db"))
        return x if x.enabled else None
    except Exception as e:                                      # DD then checks the link only
        print(f"[insiders] DD X check: link only ({type(e).__name__})", flush=True)
        return None


def start_shadow(sdir: Path, eng, stop) -> None:
    """The shadow of the real bot (insiders.shadow): Jupiter quotes only, no key, no transaction. LIVEBOT_SHADOW=1, and
    only while the real bot is off (LIVEBOT != 1)."""
    import threading
    if os.environ.get("LIVEBOT_SHADOW") != "1" or os.environ.get("LIVEBOT") == "1":
        return
    from insiders import liveshadow as SH
    from insiders.track import Store
    sh = SH.Shadow(Store(sdir / "insiders_track.db"))
    eng.bot.live = sh
    threading.Thread(target=sh.run_forever, args=(stop,), daemon=True, name="shadow").start()
    print(f"[insiders] bot bóng (chỉ báo giá Jupiter, không ví): {','.join(sorted(sh.plans))}", flush=True)


def start_livebot(sdir: Path, eng, stop):
    """The REAL-MONEY bot (insiders.livebot: the ONLY module that may sign), only when LIVEBOT=1. Its key file:
    LIVEBOT_KEYFILE (default <state dir>/bot_wallet.key), read by livebot, never logged or sent. Still needs the page
    switch, and stays DRY-RUN until LIVEBOT_DRY=0."""
    import threading
    if os.environ.get("LIVEBOT") != "1":
        return None
    from insiders import livebot as L
    from insiders.track import Store
    from insiders.watch import Rpc
    path = Path(os.environ.get("LIVEBOT_KEYFILE") or sdir / "bot_wallet.key")
    kp = None
    try:
        kp = L.load_key(path) if path.is_file() else None
    except Exception as e:                                      # a bad key file: shown on the page, never its content
        print(f"[insiders] live bot: không đọc được file khóa ({type(e).__name__})", flush=True)
    key = os.environ.get("HELIUS_API_KEY")
    rpc = Rpc(url=f"https://mainnet.helius-rpc.com/?api-key={key}", gap_s=0.05) if key else Rpc(gap_s=0.3)
    bot = L.LiveBot(Store(sdir / "insiders_track.db"), lambda: eng.sol_usd, rpc, kp)
    eng.bot.live = bot
    threading.Thread(target=bot.run_forever, args=(stop,), daemon=True, name="livebot").start()
    print(f"[insiders] live bot: khóa {'có' if kp else 'CHƯA CÓ'} · {'DRY-RUN' if bot.dry else 'TIỀN THẬT'} · công tắc {'bật' if bot.on() else 'tắt'}",
          flush=True)
    return bot


def start_esm_worker(sdir: Path):
    """The tracing worker (insiders.esm_worker) in its own thread: Helius (the server's key) up to ESM_HELIUS_MAX_DAY
    calls a day, then the public RPC; every call metered in rpc_usage. INSIDER_ESM=0 turns it off, ESM_HELIUS=0 keeps
    it on the public RPC only. Its own Store connection on the same database."""
    import threading
    from insiders import esm_worker as EW
    from insiders.track import Store
    from insiders.watch import Rpc
    if not EW.enabled():
        return None
    st = Store(sdir / "insiders_track.db")
    key = os.environ.get("HELIUS_API_KEY")                     # the key stays on the server: it is only in this URL
    helius = Rpc(url=f"https://mainnet.helius-rpc.com/?api-key={key}", gap_s=float(os.environ.get("ESM_HELIUS_GAP_S") or 0.05)) \
        if key and os.environ.get("ESM_HELIUS") != "0" else None
    router = EW.Router(st, helius, Rpc(gap_s=float(os.environ.get("ESM_RPC_GAP_S") or 0.4)))
    w = EW.EsmWorker(st, router, budget_per_step=500)
    w.router = router
    w.stat = {"rounds": 0, "error": None, "last": None}

    def loop():
        while True:
            try:
                out = w.step()
                w.stat.update(rounds=w.stat["rounds"] + 1, last=time.time(), error=None)
                busy = any(v not in ("DONE", "INSUFFICIENT_DATA", "WAIT") for k, v in out.items() if not k.startswith("_"))
            except Exception as e:                              # never stops: shown on /healthz, retried
                w.stat["error"], busy = f"{type(e).__name__}: {str(e)[:120]}", False
            time.sleep(3 if busy else 30)
    threading.Thread(target=loop, daemon=True, name="esm-worker").start()
    print(f"[insiders] tracing worker: on, {'Helius first, then' if helius else 'only the'} public RPC", flush=True)
    return w


_START = time.time()


def proc_mem() -> dict:
    """Memory of this process in MB (Linux /proc; peak from getrusage), numbers only."""
    out = {}
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                out["rss_mb" if line.startswith("VmRSS") else "peak_mb"] = round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    try:
        import resource
        out.setdefault("peak_mb", round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1))
    except (ImportError, OSError):
        pass
    try:
        lim = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        if lim.isdigit():
            out["limit_mb"] = round(int(lim) / 1048576)
        cur = Path("/sys/fs/cgroup/memory.current").read_text().strip()
        if cur.isdigit():
            out["cgroup_mb"] = round(int(cur) / 1048576, 1)
    except OSError:
        pass
    return out


def start_heartbeat(store) -> None:
    """Every minute: time + memory into settings 'proc_heartbeat' (the last 120 minutes). After a crash the next start
    shows the previous run's last minutes on /healthz (previous_run): how far memory climbed before it died."""
    import threading
    prev = store.get("proc_heartbeat") or []
    store.previous_run = {"last_beat": prev[-1] if prev else None, "beats": len(prev),
                          "rss_max_mb": max((b.get("rss_mb") or 0 for b in prev), default=None),
                          "rss_last10_mb": [b.get("rss_mb") for b in prev[-10:]]}
    store.put("proc_heartbeat", [])

    def beat():
        buf = []
        while True:
            m = proc_mem()
            buf = (buf + [{"t": round(time.time()), **m}])[-120:]
            try:
                store.put("proc_heartbeat", buf)
            except Exception:                                   # never stops the service
                pass
            time.sleep(60)
    threading.Thread(target=beat, daemon=True, name="heartbeat").start()


def disk(sdir: Path) -> dict:
    """Disk of the state directory in GB, and the size of the database + its backups (numbers only, for /healthz)."""
    import shutil
    try:
        u = shutil.disk_usage(sdir)
        db = sum(f.stat().st_size for f in Path(sdir).glob("insiders_track.db*") if f.is_file())
        from insiders.backup import root_dir
        bk = sum(f.stat().st_size for f in root_dir(sdir).rglob("*") if f.is_file()) if root_dir(sdir).is_dir() else 0
        return {"disk_total_gb": round(u.total / 1e9, 2), "disk_free_gb": round(u.free / 1e9, 2),
                "db_gb": round(db / 1e9, 3), "backups_gb": round(bk / 1e9, 3)}
    except OSError:
        return {}


def seed_version(folder: Path) -> str:
    """SHA-256 over the names and bytes of the research files that import_research reads."""
    import hashlib
    h = hashlib.sha256()
    for f in sorted(Path(folder).glob("*.json")):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def track_get(svc, path: str, raw: str) -> tuple[int, object]:
    """GET /api/insiders/track/{status|coins|coin|events|graph|wallets|paper}; every input validated here."""
    t = getattr(svc, "tracker", None)
    if t is None:
        return 503, {"error": "tracker_off"}
    q = _qs(raw)
    for k in ("mint", "wallet"):
        if q.get(k) and not _ADDR.fullmatch(q[k]):
            return 400, {"error": k}
    name = path.rsplit("/", 1)[-1]
    if name == "status":
        return 200, t.status()
    if name == "coins":
        return 200, {"coins": t.coins(), "pending": t.pending()}
    if name == "coin":
        if not q.get("mint"):
            return 400, {"error": "mint"}
        d = t.coin_detail(q["mint"])
        return (200, d) if d else (404, {"error": "coin"})
    if name == "events":
        kind = q.get("kind")
        if kind and not re.fullmatch(r"[A-Z_]{2,12}", kind):
            return 400, {"error": "kind"}
        try:
            since = float(q["since"]) if q.get("since") else None
            limit = max(1, min(1000, int(q.get("limit") or 300)))
        except ValueError:
            return 400, {"error": "number"}
        return 200, {"events": t.events(q.get("mint"), kind, q.get("wallet"), since, limit)}
    if name == "graph":
        return 200, t.graph(mint=q.get("mint"), wallet=q.get("wallet"))
    if name == "radar":
        win = {"5m": 300, "1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800}.get(q.get("win") or "24h")
        if win is None:
            return 400, {"error": "win"}
        return 200, t.radar(window_s=win)
    if name in ("history", "cohorts"):                       # B3/B4: wallet history / PnL (read-only)
        wh = getattr(svc, "wallet_history", None)
        if wh is None:
            return 503, {"error": "wallet_history_off"}
        if name == "cohorts":
            return 200, wh.status()
        if not q.get("wallet"):
            return 400, {"error": "wallet"}
        sm = wh.summary(q["wallet"])
        if sm is None:
            return 404, {"error": "wallet"}
        return 200, {**sm, "pnl": t.s.q("SELECT * FROM wallet_pnl WHERE wallet=? ORDER BY last_ts DESC LIMIT 500",
                                         (q["wallet"],))}
    if name == "wallets":
        w = getattr(svc, "watcher", None)
        vip = getattr(w, "vip", None) if w else None
        rank = t.rank_cache or (t.rank_children(vip) if vip is not None else {})
        top = sorted(rank.items(), key=lambda kv: -kv[1]["score"])[:300]
        bots = t.bot_labels([a for a, _ in top[:150]])
        followed = set(vip.wallets()) if vip is not None else set()
        return 200, {"wallets": [{"wallet": a, **r, "bot": bots.get(a), "followed": a in followed,
                                  "group": vip.group(a) if vip is not None else None} for a, r in top],
                     "rank_version": __import__("insiders.track", fromlist=["RANK_VERSION"]).RANK_VERSION,
                     "weights": __import__("insiders.track", fromlist=["RANK_W"]).RANK_W}
    if name == "paper":
        return 200, t.metrics()
    return 404, {"error": "route"}


def track_post(svc, path: str, raw: str, body: bytes) -> tuple[int, object]:
    """POST /api/insiders/track/{coins|coin|paper|edge}: add / bulk add, pause / resume / remove / retry, measurement
    on / off, hide / show a wrong edge. Read-only towards the chain: nothing here signs or sends anything."""
    t = getattr(svc, "tracker", None)
    if t is None:
        return 503, {"error": "tracker_off"}
    q = _qs(raw)
    name = path.rsplit("/", 1)[-1]
    if name == "coins":
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return 400, {"error": "json"}
        if not isinstance(data, dict):
            return 400, {"error": "json"}
        from insiders.track import BULK_MAX, parse_bulk
        items = data.get("items")
        if items is None:
            from insiders.track import valid_mint
            items = parse_bulk(str(data.get("text") or ""))
            good = [x for x in items if valid_mint(x["mint"])]
            for x in items:
                x.update({k: data[k] for k in ("history", "live", "tags") if k in data})
                if len(good) == 1 and x is good[0]:          # name / note typed in the form: the one valid address
                    x["name"] = x.get("name") or data.get("name") or ""
                    x["note"] = x.get("note") or data.get("note") or ""
        if not isinstance(items, list) or not items:
            return 400, {"error": "empty"}
        if len(items) > BULK_MAX:
            return 413, {"error": "too_many", "max": BULK_MAX}
        items = [x for x in items if isinstance(x, dict)]
        return 200, {"results": t.add(items)}
    if name == "coin":
        mint, op = q.get("mint") or "", q.get("op") or ""
        if not _ADDR.fullmatch(mint) or op not in ("pause", "resume", "remove", "retry"):
            return 400, {"error": "args"}
        m = t.action(mint, op)
        return (200, {"coin": m}) if m else (404, {"error": "coin"})
    if name == "paper":
        return 200, {"on": t.set_shadow(q.get("on") == "1")}
    if name == "edge":
        try:
            eid = int(q.get("id") or "")
        except ValueError:
            return 400, {"error": "id"}
        return (200, {"ok": True}) if t.hide_edge(eid, q.get("hidden") == "1") else (404, {"error": "edge"})
    return 404, {"error": "route"}


def removed_counts(removed: dict) -> dict:
    """Why followed wallets left, per UTC day: counts only, no address."""
    out: dict = {}
    for x in removed.values():
        day = time.strftime("%Y-%m-%d", time.gmtime(x.get("ts") or 0))
        why = str(x.get("reason") or "?").split(" (")[0]
        out.setdefault(day, {})
        out[day][why] = out[day].get(why, 0) + 1
    return dict(sorted(out.items()))


def _callers_app(svc, sdir: Path, start: bool):
    """Smart Caller Hunter (callers/): its own callers.db next to the watch state; smart money = the Insiders group
    wallets already traded the coin (from the watch state, when the watch runs)."""
    from callers.web import CallersApp

    def smart_money(mint: str):
        w = getattr(svc, "watcher", None)
        if w is None:
            return None
        coin = ((w.state.get("coins") or {}).get(mint) or {})
        return bool(coin.get("wallets"))
    notify = None
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tok and chat and (os.environ.get("CALLERS_TELEGRAM") or "0") == "1":   # opt-in: HIGH_PRIORITY only
        from insiders.watch import telegram_sender
        notify = telegram_sender(tok, chat)
    return CallersApp(sdir, start=start, smart_money=smart_money, notify=notify)


def serve(host: str = "127.0.0.1", port: int = 8780, watch: bool = True, svc: InsiderService | None = None,
          callers_app=None):
    svc = svc or InsiderService()
    sdir, durable = state_dir()
    from insiders.dbwatch import startup_checkpoint
    startup_checkpoint(sdir / "insiders_track.db")            # a big WAL left by a crash / the guard: fold it first
    started = svc.start_watch(sdir / "insider_watch.json") if watch and (os.environ.get("INSIDER_WATCH") or "1") != "0" \
        else False
    health = {"ok": True, "app": "insiders", "paper": True, "commit": git_commit(),
              "storage": {"state_dir": str(sdir), "durable": durable, **disk(sdir)}, "watch": bool(started),
              "result": bool(svc.result)}
    code = os.environ.get("APP_ACCESS_CODE") or None
    if host not in ("127.0.0.1", "localhost") and not code:
        print("[insiders] WARNING: public host without APP_ACCESS_CODE: anyone with the URL can read the page", flush=True)
    ctok, cchat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    from insiders import callwatch
    if started and ctok and cchat and callwatch.CHANNELS:         # owner 2026-12-15: the caller's public channel
        import threading
        from insiders.watch import coin_meta, telegram_sender
        cw = callwatch.CallWatch(telegram_sender(ctok, cchat), sdir / "callwatch.json", meta=coin_meta)
        threading.Thread(target=cw.run, args=(threading.Event(),), daemon=True, name="callwatch").start()
        health["callwatch"] = cw.stat
    callers = None
    if callers_app is not False and (os.environ.get("CALLERS") or "1") != "0":
        callers = callers_app or _callers_app(svc, sdir, start=watch)
    # updating existing research data needs this start's backup (taken in start_watch); a first import does not
    esm = open_esm(sdir, backup_ok=(lambda: svc.wait_backup()) if started and hasattr(svc, "wait_backup") else
                   (getattr(svc, "last_backup", None) is not None or not started))   # a seed update waits for the copy
    health["esm"] = esm is not None
    nc = open_newcoins(sdir, on=bool(started))
    health["newcoins"] = nc is not None
    if esm is not None:
        esm.worker = start_esm_worker(sdir) if started or os.environ.get("INSIDER_ESM") == "1" else None
        start_heartbeat(esm)
    if getattr(svc, "watcher", None) is not None and (sdir / "insiders_track.db").exists():   # owner 2026-11-30
        from insiders.watch import rug_dev_check
        svc.watcher.rug_dev = rug_dev_check(sdir / "insiders_track.db")
    if nc is not None and (os.environ.get("WATCH_BALANCES") or "1") != "0":   # SOL of every watched wallet, 4 calls / 10 min
        import threading
        from insiders.portfolio import Balances
        from insiders.track import Store
        from insiders.watch import Rpc
        eng = nc[0]
        eng.balances = Balances(Store(sdir / "insiders_track.db"), lambda: list(eng.book.smart), Rpc(gap_s=0.3),
                                sol_usd=lambda: eng.sol_usd)
        threading.Thread(target=eng.balances.run_forever, args=(threading.Event(),), daemon=True, name="balances").start()
    if nc is not None and (os.environ.get("NC_DEVINFO") or "1") != "0":   # the dev of each new coin (insiders.devinfo)
        import threading
        from insiders.devinfo import DevInfo
        from insiders.watch import Rpc
        eng = nc[0]
        eng.devinfo = DevInfo(eng.s, sol_usd=lambda: eng.sol_usd, pumpinfo=_pumpinfo(), rpc=Rpc(gap_s=0.5))
        eng.devinfo.on_hit = eng.dev_hit                        # plans DB / DF (paper): a rich or followed dev wallet
        health["devinfo"] = eng.devinfo.stat                    # coverage of the DB / DF checks (born, checked, missed)
        tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        if tok and chat and (os.environ.get("DEV_ALERT") or "1") != "0":   # "dev mạnh" alert (owner 2026-11-30)
            from insiders.watch import telegram_sender
            eng.devinfo.alert = telegram_sender(tok, chat)
        health["dev_alert"] = {"telegram": eng.devinfo.alert is not None, "recent": eng.devinfo.alerts}
    if nc is not None and (os.environ.get("COPY_WATCH") or "1") != "0":   # copy trading: the copied wallets' selling
        import threading
        from insiders.copytrade import CopyWatch
        from insiders.watch import Rpc
        eng = nc[0]
        eng.copywatch = CopyWatch(eng.bot, Rpc(gap_s=0.5), store=eng.s, wallets_map=eng.copy_wallets,
                                  base_path=str(state_dir()[0] / "copy_base.json"))
        eng.copywatch.on_buy = eng.copy_hit                     # a buy on any venue (token-list scan) -> paper CP
        tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        if tok and chat and (os.environ.get("WIN_ALERT") or "1") != "0":    # owner 2026-11-30: winner wallets -> Telegram
            from insiders import pumpname
            from insiders.copytrade import WIN_ALERT_MAX_MC, WIN_ALERT_MIN_SOL, WIN_LABEL
            from insiders.watch import telegram_sender
            eng.bot.on_copy = win_alert(telegram_sender(tok, chat), WIN_LABEL, WIN_ALERT_MIN_SOL, WIN_ALERT_MAX_MC,
                                         names=pumpname.shared().get)
        health["win_alert"] = eng.bot.on_copy is not None
        health["copy"] = eng.copywatch.stat
        threading.Thread(target=eng.copywatch.run_forever, args=(threading.Event(),), daemon=True, name="copywatch").start()
        threading.Thread(target=eng.devinfo.run_forever, args=(threading.Event(),), daemon=True, name="devinfo").start()
    if started and (sdir / "insiders_track.db").exists():      # the WAL guard: dumps stacks / restarts before a full disk
        from insiders import dbwatch
        health["walguard"] = (lambda g: g.stat if g else None)(dbwatch.start(sdir / "insiders_track.db"))
    pons = None
    if started:                                               # Pons paper bot (Robinhood Chain): its own file, paper only
        from insiders import ponsbot
        pons = ponsbot.start(sdir)
        health["pons"] = pons.stat if pons else None
    httpd = ThreadingHTTPServer((host, port), make_handler(svc, code, health, callers, esm, nc, pons))
    print(f"[insiders] http://{host}:{port} · state {sdir} (durable {durable}) · watch {bool(started)}", flush=True)
    return httpd


def run_forever(**kw):
    httpd = serve(**kw)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()

