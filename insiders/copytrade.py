"""Paper copy trading of chosen wallets (owner, 2026-11-29: "@cupsey", a trader he follows). PAPER ONLY.

Entry: the stream sees a followed wallet BUY a coin on the pump.fun curve for >= COPY_MIN_SOL (dust and token moves are
ignored), once per coin and wallet:
  CP   our real path: a $ buy F_LATENCY_S after the stream saw it (the stream itself is ~1.5 s behind the chain)
  CP0  the benchmark: filled at the curve right after the wallet's own buy, no delay (what copying could at best give)
Exit: the wallet's own selling, wherever it sells (curve, PumpSwap, any DEX): a side thread reads the wallet's balance of
each copied token (getTokenAccountsByOwner, mint filter) every POLL_S; when it holds a smaller share of its peak
balance, the paper position sells the same share. Closed when the wallet is (nearly) out, after 72 h, or when the coin
stops trading. The difference CP0 - CP is what the delay costs."""
from __future__ import annotations

import os
import threading
import time

COPY_MIN_SOL = 0.1
COPY_MAX_MC_USD = 1_000_000.0         # owner 2026-11-29: a buy at an MC over $1M is not copied
POLL_S = 10.0
FIRST_POLL_S = 5.0                    # the chain view of a public RPC can lag the buy by a few seconds
OUT_LEFT = 0.02                       # the wallet keeps <= 2 % of its peak: it is out
DEFAULT_WALLETS = {"6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP": "cupsey"}   # given by the owner 2026-11-29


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


class CopyWatch:
    """Reads the copied wallets' balances of the tokens the paper positions hold; sets p["his_left"] (share of the
    wallet's peak balance it still holds). Never trades."""

    LIST_S = 7200.0                     # the coins a copied wallet bought in the last 2 h are read too (for the page)
    LIST_POLL_S = 30.0

    def __init__(self, bot, rpc, now=time.time, store=None, wallets_map=None):
        self.bot, self.rpc, self.now, self.store, self.wallets_map = bot, rpc, now, store, wallets_map or {}
        self.held: dict[tuple[str, str], dict] = {}            # (wallet, mint) -> {"peak", "left", "t"} for the page
        self.stat = {"polls": 0, "errors": 0, "error": None, "watching": 0}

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

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.poll_once()
            except Exception as e:
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
            stop.wait(2)


def note(label: str, wallet: str, sol: float, sec: float) -> str:
    """The position's note; it carries the full wallet so a restart knows which wallet to follow (wallet_of)."""
    return f"chép {label}: ví gốc mua {sol:.2f} SOL ở giây {sec:.0f} của coin · ví {wallet}"


def wallet_of(note_text: str | None) -> str | None:
    import re
    m = re.search(r"· ví ([1-9A-HJ-NP-Za-km-z]{32,44})$", note_text or "")
    return m.group(1) if m else None


def for_list(store, coins: list[dict], wallets_map: dict[str, str], bot=None, since: float | None = None, watch=None) -> None:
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
            left[k] = h["left"]
    for ps in list((bot.pos if bot is not None else {}).values()):
        for p in list(ps):
            if p.get("copy_wallet") and p.get("his_left") is not None:
                left[(p["copy_wallet"], p["mint"])] = p["his_left"]
    for w, label in wallets_map.items():
        acc: dict[str, dict] = {}
        for r in q("SELECT mint, buy, sol, price, t FROM nc_trade WHERE wallet=? AND t>=? ORDER BY t", (w, t0)):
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
    return sorted(out, key=lambda m: -out[m])
