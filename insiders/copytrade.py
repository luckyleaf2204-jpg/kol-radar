"""Paper copy trading of chosen wallets (owner, 2026-11-29: "@cupsey", a trader he follows). PAPER ONLY.

Entry: the stream sees a followed wallet BUY a coin on the pump.fun curve for >= COPY_MIN_SOL (dust and token moves are
ignored), once per coin and wallet:
  CP   our real path: a $ buy F_LATENCY_S after the stream saw it (the stream itself is ~1.5 s behind the chain)
  CP0  the benchmark: filled at the curve right after the wallet's own buy, no delay (what copying could at best give)
Exit: the wallet's own selling, wherever it sells (curve, PumpSwap, any DEX): a side thread reads the wallet's balance of
each copied token (getTokenAccountsByOwner, mint filter) every POLL_S; when it holds a smaller share of its peak
balance, the paper position sells the same share. Closed when the wallet is (nearly) out, after 72 h, or when the coin
stops trading. The difference CP0 - CP is what the delay costs.

Off the curve (2026-11-29: most of cupsey's buys are on PumpSwap after the graduation, which the pump.fun stream never
sees): every SCAN_S the wallet's whole token list is read (2 calls) and compared with the last read. A balance that grew
is a buy, one that shrank a sell, on any venue. Tokens pushed into the wallet by spammers are skipped: a buy needs a
Jupiter price, a pool with >= COPY_MIN_LIQ_USD and a value >= COPY_MIN_USD. The buys / sells are kept in nc_copy_ev
(the page) and a buy opens CP at the Jupiter price when it is seen (<= ~SCAN_S late), followed by that price."""
from __future__ import annotations

import os
import threading
import time

COPY_MIN_SOL = 0.1
COPY_MAX_MC_USD = 1_000_000.0         # owner 2026-11-29: a buy at an MC over $1M is not copied
POLL_S = 10.0
FIRST_POLL_S = 5.0                    # the chain view of a public RPC can lag the buy by a few seconds
OUT_LEFT = 0.02                       # the wallet keeps <= 2 % of its peak: it is out
SCAN_S = 10.0                         # the wallet's whole token list (every venue)
COPY_MIN_USD = 50.0                   # an off-curve buy smaller than this is noise / spam
COPY_MIN_LIQ_USD = 1_000.0            # a token without a real pool is spam pushed into the wallet (3K missed a real
                                      # cupsey buy: INSIDOOR, $2K pool, 2026-11-29)
BASE_MAX_AGE_S = 3600.0               # a saved token list younger than this is the baseline after a restart
TOKEN_PROGRAMS = ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
SKIP_MINTS = {"So11111111111111111111111111111111111111112", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
              "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}   # WSOL / USDC / USDT: the money side of a swap
DEFAULT_WALLETS = {"6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP": "cupsey",   # given by the owner 2026-11-29
                   # owner 2026-11-30: early buyers (first 60 min) of many pump.fun winners (ATH >= $5M, 90 days;
                   # research/seven_coins/winners_overlap.py, D:\kol_radar_data\xgroup\winners). Copied on paper + a
                   # Telegram note for big buys (WIN_LABEL, WIN_ALERT_MIN_SOL). SQHK / 3vKC / 4RMb buy 100-190 coins
                   # per 12 h with 16-18 % graduating; omego (12 winners) and 64hP (7) were quiet lately.
                   "SQHK48QT8SY1vYN44iXji7wQ6CJek8AjfX6mBp47TZq": "VÍ THẮNG SQHK",
                   "3vKC1m1CgNL3AU27NTYZ93zfpPeFV9JSAV9k9oMuD4HW": "VÍ THẮNG 3vKC",
                   "4RMb8vyjiFXZ6WGrggNkVt721Ybd1FLKsTA35Hic2tvb": "VÍ THẮNG 4RMb",
                   "omegoMAe1AMY5MFKQQr3JwXVy8F4eCvmBAfcpo8XAfq": "VÍ THẮNG omego",
                   "64hP97Bwr5PubotcTeGgfhkFrGiLVVxT2kVo9M9b4AEz": "VÍ THẮNG 64hP"}
WIN_LABEL = "VÍ THẮNG"                # copied wallets whose buys also go to Telegram (site.py)
WIN_ALERT_MIN_SOL = float(os.environ.get("WIN_ALERT_MIN_SOL") or 2.0)   # owner 2026-12-03: each wallet's buy >= 2 SOL to count
WIN_ALERT_MAX_MC = float(os.environ.get("WIN_ALERT_MAX_MC") or 50_000)  # owner 2026-11-30: buys at a higher MC lose more often; no Telegram


def wallets() -> dict[str, str]:
    """wallet -> label: COPY_WALLETS env ("addr:label,addr:label") or the default list."""
    raw = os.environ.get("COPY_WALLETS")
    if not raw:
        return dict(DEFAULT_WALLETS)
    out = {}
    for part in raw.split(","):
        a, _, label = part.strip().partition(":")
        if a:
            out[a] = label or a[:6]
    return out


def token_balance(rpc, wallet: str, mint: str) -> float:
    """The wallet's raw token amount of this mint over all its token accounts (0 when it has none)."""
    res = rpc("getTokenAccountsByOwner", [wallet, {"mint": mint}, {"encoding": "jsonParsed"}]) or {}
    tot = 0
    for a in res.get("value") or []:
        info = ((a.get("account") or {}).get("data") or {}).get("parsed", {}).get("info") or {}
        tot += int((info.get("tokenAmount") or {}).get("amount") or 0)
    return float(tot)


def balances(rpc, wallet: str) -> dict[str, float]:
    """mint -> the wallet's token amount (UI units) over all its token accounts, both token programs."""
    out: dict[str, float] = {}
    for prog in TOKEN_PROGRAMS:
        res = rpc("getTokenAccountsByOwner", [wallet, {"programId": prog}, {"encoding": "jsonParsed"}]) or {}
        for a in res.get("value") or []:
            info = ((a.get("account") or {}).get("data") or {}).get("parsed", {}).get("info") or {}
            ta = info.get("tokenAmount") or {}
            m = info.get("mint")
            if m:
                out[m] = out.get(m, 0.0) + float(ta.get("uiAmountString") or ta.get("uiAmount") or 0)
    return out


def token_info(mints: list[str]) -> dict[str, dict]:
    """Jupiter (free, no key): symbol, name, USD price, market cap, pool liquidity of each mint."""
    out = {}
    for i in range(0, len(mints), 20):
        from insiders.ncbot import jup_get                   # paced with the other Jupiter users (429)
        for x in jup_get("https://lite-api.jup.ag/tokens/v2/search?query=" + ",".join(mints[i:i + 20])) or []:
            if isinstance(x, dict) and x.get("id"):
                out[x["id"]] = x
    return out


class CopyWatch:
    """Reads the copied wallets' balances of the tokens the paper positions hold; sets p["his_left"] (share of the
    wallet's peak balance it still holds). Never trades."""

    LIST_S = 7200.0                     # the coins a copied wallet bought in the last 2 h are read too (for the page)
    LIST_POLL_S = 30.0

    def __init__(self, bot, rpc, now=time.time, store=None, wallets_map=None, base_path=None):
        self.bot, self.rpc, self.now, self.store, self.wallets_map = bot, rpc, now, store, wallets_map or {}
        self.base_path = base_path                              # the last token lists on disk: buys during a restart are kept
        self.held: dict[tuple[str, str], dict] = {}            # (wallet, mint) -> {"peak", "left", "t"} for the page
        self.stat = {"polls": 0, "errors": 0, "error": None, "watching": 0,
                     "scans": 0, "dex_buys": 0, "dex_sells": 0, "spam_skipped": 0, "scan_error": None}
        self.base: dict[str, dict[str, float]] = {}            # wallet -> its last token list (UI amounts)
        self.info = token_info
        self.on_buy = None                                      # (wallet, label, mint, info, ui, usd, t) -> opens CP
        self._scan_t = 0.0
        self.spam: set[str] = set()                             # tokens pushed into the wallet: no price / no pool
        self.bought: set[tuple[str, str]] = set()               # (wallet, mint) seen buying: its sells are kept too
        self._saved_t = 0.0
        self._load_base()
        if store is not None:
            try:
                for r in store.q("SELECT DISTINCT wallet, mint FROM nc_copy_ev WHERE buy=1 AND t>=?", (time.time() - 3 * 86400,)):
                    self.bought.add((r["wallet"], r["mint"]))
            except Exception:
                pass

    def targets(self) -> dict[tuple[str, str], list[dict]]:
        out: dict[tuple[str, str], list[dict]] = {}
        for mint, ps in list(self.bot.pos.items()):
            for p in list(ps):
                if p.get("copy_wallet") and p["status"] in ("pending", "open"):
                    out.setdefault((p["copy_wallet"], mint), []).append(p)
        if self.store is not None and self.wallets_map:         # the page's coins: no position needed
            since = self.now() - self.LIST_S
            for m in traded_mints(self.store, self.wallets_map, since):
                for w in self.wallets_map:
                    out.setdefault((w, m), [])
        return out

    def poll_once(self) -> int:
        tg = self.targets()
        self.stat["watching"] = len(tg)
        now, n = self.now(), 0
        for (w, mint), ps in tg.items():
            if w in self.base:                                   # the token-list scan reads this wallet: every coin, every venue
                continue
            h = self.held.get((w, mint)) or {}
            if ps:
                if now - min(p.get("copy_t") or now for p in ps) < FIRST_POLL_S:
                    continue
                if now - min(p.get("his_polled") or 0 for p in ps) < POLL_S:
                    continue
            elif now - (h.get("t") or 0) < self.LIST_POLL_S:
                continue
            try:
                bal = token_balance(self.rpc, w, mint)
                self.stat["polls"] += 1
                n += 1
            except Exception as e:                               # tried again next round, shown on /healthz
                self.stat["errors"] += 1
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
                continue
            for p in ps:
                peak = max(p.get("his_peak") or 0.0, bal)
                p["his_peak"], p["his_polled"] = peak, now
                p["his_left"] = (bal / peak) if peak > 0 else 0.0
            pk = max(h.get("peak") or 0.0, bal)                 # for the page: never seen holding -> unknown (None)
            self.held[(w, mint)] = {"peak": pk, "left": (bal / pk) if pk > 0 else (0.0 if h else None), "t": now, "bal": bal}
        if len(self.held) > 2000:
            for k in sorted(self.held, key=lambda k: self.held[k]["t"])[:500]:
                del self.held[k]
        return n

    def _load_base(self) -> None:
        if not self.base_path:
            return
        try:
            import json
            d = json.load(open(self.base_path, encoding="utf-8"))
            if time.time() - float(d.get("t") or 0) < BASE_MAX_AGE_S:
                self.base = {w: {m: float(v) for m, v in b.items()} for w, b in (d.get("base") or {}).items() if w in self.wallets_map}
                self.stat["base_loaded"] = len(self.base)
        except Exception:
            pass

    def _save_base(self, now: float, force: bool = False) -> None:
        if not self.base_path or (now - self._saved_t < 30 and not force):
            return
        self._saved_t = now
        try:
            import json
            tmp = f"{self.base_path}.tmp"
            json.dump({"t": time.time(), "base": self.base}, open(tmp, "w", encoding="utf-8"))
            os.replace(tmp, self.base_path)
        except Exception as e:
            self.stat["scan_error"] = f"save: {type(e).__name__}: {str(e)[:60]}"

    def scan_once(self) -> int:
        """Every venue: the wallets' token lists against the last read. Returns the number of buys / sells kept."""
        n = 0
        for w, label in list(self.wallets_map.items()):
            try:
                bal = balances(self.rpc, w)
            except Exception as e:
                self.stat["scan_error"] = f"{type(e).__name__}: {str(e)[:80]}"
                continue
            self.stat["scans"] += 1
            now = self.now()
            old = self.base.get(w)
            self.base[w] = dict(bal)
            if old is not None:                                  # the first read is the baseline
                n += self._changes(w, label, old, bal, now)
            self._follow(w, bal, now)
        self._save_base(self.now(), force=n > 0)               # a kept buy / sell is saved at once (no repeat on restart)
        return n

    def _changes(self, w: str, label: str, old: dict, bal: dict, now: float) -> int:
        n = 0
        ch = {}
        for m in set(bal) | set(old):
            a, b = old.get(m, 0.0), bal.get(m, 0.0)
            if m not in SKIP_MINTS and not (b > a and m in self.spam) and abs(b - a) > 1e-6 * max(a, b, 1e-9):
                ch[m] = b - a
        if not ch:
            return 0
        try:
            info = self.info(sorted(ch))
        except Exception as e:                               # read again next round from the old list
            self.base[w] = old
            self.stat["scan_error"] = f"info: {type(e).__name__}: {str(e)[:70]}"
            return 0
        for m, d in ch.items():
            i = info.get(m) or {}
            px = i.get("usdPrice")
            usd = abs(d) * px if px else None
            buy = d > 0
            if buy and (not px or (i.get("liquidity") or 0) < COPY_MIN_LIQ_USD):
                self.stat["spam_skipped"] += 1
                if not px:
                    self.spam.add(m)                         # no price: pushed into the wallet, not asked again
                continue
            if buy and (not usd or usd < COPY_MIN_USD):          # a small buy: kept unread, so split buys add up
                if m in old:
                    self.base[w][m] = old[m]
                else:
                    self.base[w].pop(m, None)
                continue
            if not buy and (w, m) not in self.bought and not (usd and usd >= COPY_MIN_USD):
                continue
            if buy:
                self.bought.add((w, m))
            self._keep(w, m, buy, abs(d), usd, px, i, now)
            self.stat["dex_buys" if buy else "dex_sells"] += 1
            n += 1
            if buy and self.on_buy is not None:
                try:
                    self.on_buy(w, label, m, i, abs(d), usd, now)
                except Exception as e:
                    self.stat["scan_error"] = f"open: {type(e).__name__}: {str(e)[:70]}"
        return n

    def _follow(self, w: str, bal: dict[str, float], now: float) -> None:
        """The paper positions copying w and the page: the share of the peak balance still held (any venue)."""
        for mint, ps in list(self.bot.pos.items()):
            for p in list(ps):
                if p.get("copy_wallet") == w and p["status"] in ("pending", "open"):
                    b = bal.get(mint, 0.0)                       # UI units
                    peak = max(p.get("his_peak_ui") or 0.0, b)
                    p["his_peak_ui"], p["his_polled"] = peak, now
                    if peak > 0:                                 # never seen holding (the RPC lags the buy): unknown
                        p["his_left"] = b / peak
        keys = {k for k in self.targets() if k[0] == w} | {k for k in self.held if k[0] == w}
        self.stat["watching"] = len(keys)
        for k in keys:
            h = self.held.get(k) or {}
            b = bal.get(k[1], 0.0)
            pk = max(h.get("peak_ui") or 0.0, b)
            self.held[k] = {"peak_ui": pk, "ui": b, "bal": b, "t": now,
                            "left": (b / pk) if pk > 0 else (0.0 if h else None)}

    def _keep(self, w, m, buy, ui, usd, px, i, now) -> None:
        if self.store is None:
            return
        row = (w, m, 1 if buy else 0, ui, usd, px, i.get("mcap") or i.get("fdv"), i.get("liquidity"), i.get("symbol"), i.get("name"), now)
        with self.store.lock:
            self.store.db.execute("INSERT INTO nc_copy_ev (wallet, mint, buy, ui, usd, price_usd, mc_usd, liq_usd, symbol, name, t) "
                                  "VALUES (?,?,?,?,?,?,?,?,?,?,?)", row)
            self.store.db.commit()

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.poll_once()
            except Exception as e:
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
            if self.now() - self._scan_t >= SCAN_S:
                self._scan_t = self.now()
                try:
                    self.scan_once()
                except Exception as e:
                    self.stat["scan_error"] = f"{type(e).__name__}: {str(e)[:80]}"
            stop.wait(2)


def note(label: str, wallet: str, sol: float, sec: float) -> str:
    """The position's note; it carries the full wallet so a restart knows which wallet to follow (wallet_of)."""
    return f"chép {label}: ví gốc mua {sol:.2f} SOL ở giây {sec:.0f} của coin · ví {wallet}"


def wallet_of(note_text: str | None) -> str | None:
    import re
    m = re.search(r"· ví ([1-9A-HJ-NP-Za-km-z]{32,44})$", note_text or "")
    return m.group(1) if m else None


def for_list(store, coins: list[dict], wallets_map: dict[str, str], bot=None, since: float | None = None, watch=None,
             sol_usd: float | None = None) -> None:
    """Adds c["copy"] to the coins a copied wallet traded (owner: show it in "Đáng chú ý"): its real buys (>= COPY_MIN_SOL)
    and sells on the curve, the MC at its first buy, and the share of its peak balance it still holds (read by CopyWatch
    for the coins a paper position follows). One indexed query per copied wallet (nc_trade (wallet, t))."""
    if not wallets_map or not coins:
        return
    q = getattr(store, "qr", None) or store.q
    t0 = since if since is not None else min(c.get("t_create") or 0 for c in coins)
    by = {c["mint"]: c for c in coins}
    left = {}
    for k, h in list((watch.held if watch is not None else {}).items()):
        if h.get("left") is not None:
            left[k] = h["left"]                              # the token-list scan (every venue) or the per-coin read
    for ps in list((bot.pos if bot is not None else {}).values()):
        for p in list(ps):
            if p.get("copy_wallet") and p.get("his_left") is not None:
                left[(p["copy_wallet"], p["mint"])] = p["his_left"]
    for w, label in wallets_map.items():
        acc: dict[str, dict] = {}
        curve: dict[tuple[str, int], list[float]] = {}
        for r in q("SELECT mint, buy, sol, price, t FROM nc_trade WHERE wallet=? AND t>=? ORDER BY t", (w, t0)):
            curve.setdefault((r["mint"], 1 if r["buy"] else 0), []).append(r["t"])
            if r["mint"] not in by:
                continue
            a = acc.setdefault(r["mint"], {"label": label, "wallet": w, "buys": 0, "buy_sol": 0.0, "sells": 0, "sell_sol": 0.0,
                                           "first_t": None, "first_mc_sol": None, "last_t": None})
            if r["buy"]:
                if (r["sol"] or 0) < COPY_MIN_SOL:
                    continue                                     # dust / token moves
                a["buys"] += 1
                a["buy_sol"] += r["sol"]
                if a["first_t"] is None:
                    a["first_t"], a["first_mc_sol"] = r["t"], (r["price"] * 1e9 if r["price"] else None)
            else:
                a["sells"] += 1
                a["sell_sol"] += r["sol"] or 0
            a["last_t"] = r["t"]
        try:
            evs = q("SELECT mint, buy, usd, mc_usd, t FROM nc_copy_ev WHERE wallet=? AND t>=? ORDER BY t", (w, t0))
        except Exception:
            evs = []
        for r in evs:
            if r["mint"] not in by or any(abs(x - r["t"]) <= 30 for x in curve.get((r["mint"], r["buy"]), [])):
                continue                                         # not listed / the curve trade already shows it
            a = acc.setdefault(r["mint"], {"label": label, "wallet": w, "buys": 0, "buy_sol": 0.0, "sells": 0, "sell_sol": 0.0,
                                           "first_t": None, "first_mc_sol": None, "last_t": None})
            sol = (r["usd"] or 0) / sol_usd if sol_usd else 0.0
            if r["buy"]:
                a["buys"] += 1
                a["buy_sol"] += sol
                if a["first_t"] is None or r["t"] < a["first_t"]:
                    a["first_t"] = r["t"]
                    a["first_mc_sol"] = (r["mc_usd"] / sol_usd) if r["mc_usd"] and sol_usd else None
                    a["dex"] = True                              # bought on a DEX (PumpSwap...), not on the curve
            else:
                a["sells"] += 1
                a["sell_sol"] += sol
            a["last_t"] = max(a["last_t"] or 0, r["t"])
        for m, a in acc.items():
            if not a["buys"] and not a["sells"]:
                continue
            a["left"] = left.get((w, m))
            if a["left"] is None and watch is not None and (w, m) in watch.held and watch.held[(w, m)].get("bal") == 0:
                a["left"] = 0.0                                  # read 0 and never seen holding: it is out (sold fast)
            a["buy_sol"], a["sell_sol"] = round(a["buy_sol"], 4), round(a["sell_sol"], 4)
            by[m].setdefault("copy", []).append(a)


def traded_mints(store, wallets_map: dict[str, str], since: float) -> list[str]:
    """The coins the copied wallets bought for real (>= COPY_MIN_SOL) since `since`, newest first."""
    q = getattr(store, "qr", None) or store.q
    out: dict[str, float] = {}
    for w in wallets_map:
        for r in q("SELECT mint, MAX(t) AS t FROM nc_trade WHERE wallet=? AND t>=? AND buy=1 AND sol>=? GROUP BY mint", (w, since, COPY_MIN_SOL)):
            out[r["mint"]] = max(out.get(r["mint"], 0), r["t"])
        try:
            for r in q("SELECT mint, MAX(t) AS t FROM nc_copy_ev WHERE wallet=? AND t>=? GROUP BY mint", (w, since)):
                out[r["mint"]] = max(out.get(r["mint"], 0), r["t"])
        except Exception:
            pass
    return sorted(out, key=lambda m: -out[m])


def stub_rows(store, mints: list[str], sol_usd: float | None) -> list[dict]:
    """A coin the stream never saw (made before it ran, another launchpad): a row for the list from nc_copy_ev."""
    q = getattr(store, "qr", None) or store.q
    out = []
    for m in mints[:50]:
        r = q("SELECT symbol, name, mc_usd, liq_usd, MIN(t) AS t0 FROM nc_copy_ev WHERE mint=? "
              "GROUP BY mint", (m,))
        if not r:
            continue
        r = r[0]
        out.append({"mint": m, "name": r["name"] or "?", "symbol": r["symbol"] or m[:4], "creator": None, "platform": "dex",
                    "t_create": r["t0"], "seen_at": r["t0"], "price": None,
                    "mc_sol": (r["mc_usd"] / sol_usd) if r["mc_usd"] and sol_usd else None,
                    "liq_sol": (r["liq_usd"] / sol_usd) if r["liq_usd"] and sol_usd else None, "buyers": 0, "smart": 0,
                    "buy_sol": 0, "sell_sol": 0, "trades": 0, "dev_sol": 0, "dev_sold": 0, "first_buy_t": None,
                    "first_buy_seen": None, "signals": [], "closed": 0, "stub": True})
    return out
