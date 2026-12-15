"""Deployer watch (research only, read-only): every 2 minutes look at the wallets behind the channel's coins and
raise an alert when one of them
  * creates a coin                              (CREATE)
  * buys / receives a coin that is < 24 h old   (BUY_NEW / RECEIVE_NEW) and is not one of the channel's old coins
  * sends >= 0.5 SOL to a brand-new wallet      (FUND_NEW_WALLET) -> that wallet is watched for 72 h too
A coin touched by >= 2 watched wallets within 24 h is a STRONG alert (the group is loading it before a call).

Polling uses the public Solana RPC (getSignaturesForAddress + getTransaction: no Helius credits). The coin age
lookup uses the public RPC too (the oldest of its first 1000 signatures). State (last seen signature per wallet,
alerts, temporary wallets) is kept in a JSON file; the first poll of a wallet only records where it is."""
from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

from insiders.scan import KNOWN_LABELS, on_curve

PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
WSOL = "So11111111111111111111111111111111111111112"
STABLES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}
STABLE_NAMES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT"}
EVERY_S = int(os.environ.get("INSIDER_WATCH_EVERY_S") or 120)   # a poll starts every 2 minutes
NEW_COIN_S = 24 * 3600
FUND_MIN_LAMPORTS = 500_000_000
CREATE_COST_SOL = 0.03           # rent of the new mint / curve accounts + fees inside a pump.fun create
CHILD_TTL_S = 72 * 3600
MAX_NEW_TX = 25                  # per wallet per poll (a busy wallet is summarised, not replayed)
MAX_ALERTS = 600
MIN_SOL = float(os.environ.get("INSIDER_MIN_SOL") or 4)   # alerts only for buys / receipts / fundings >= this
BOARD_MIN_SOL = float(os.environ.get("INSIDER_BOARD_MIN_SOL") or 1)   # a wallet shows on the board from this buy total
FLIP_S = int(os.environ.get("INSIDER_FLIP_S") or 300)          # half sold within this after the buy = a flip
HOLD_CONFIRM_S = int(os.environ.get("INSIDER_HOLD_S") or 600)  # STRONG confirmed when still held this long
FLIPS_TO_MUTE = 2
COIN_KEEP_S = 48 * 3600          # a coin that never qualified is forgotten after 48 h of silence
MAX_COINS = 120
B_SLICES = 15                    # tier B is checked 1/15 per poll: every wallet about every 30 minutes
BOT_NEW_COINS = 4
# owner 2026-11-30: Telegram only when a followed wallet CREATES a coin (no SOL moves, buys, sells, fundings);
# WATCH_NOTIFY_KINDS=all restores every kind. A creator whose past coins were mostly rugs (dev sold, at most
# RUG_MAX_BUYERS buyers) is dropped from the followed list (vip state "rug_devs") and its creates are not sent.
NOTIFY_KINDS = {k.strip().upper() for k in (os.environ.get("WATCH_NOTIFY_KINDS") or "CREATE").split(",") if k.strip()}
# ...plus >= 2 group wallets buying the same coin when the coin is at most NEW_GROUP_MAX_AGE_S old (the group's own new
# coin even when its maker wallet came through a swap service and is not followed)
NOTIFY_NEW_KINDS = {k.strip().upper() for k in (os.environ.get("WATCH_NOTIFY_NEW") or "GROUPBUY,VIPSTRONG").split(",") if k.strip()}
NEW_GROUP_MAX_AGE_S = float(os.environ.get("WATCH_NEW_GROUP_MAX_AGE_S") or 3600)
# owner 2026-12-02: priority groups (the DEEP / STANK / MACCA caller chain of @RonnieRiches): any buy / receive / create
# by their wallets (or wallets they fund) is sent at once, from GROUP_MIN_SOL and whatever the coin's age
NOTIFY_GROUPS = {g.strip().upper() for g in (os.environ.get("WATCH_NOTIFY_GROUPS") or "DEEP,DEVNET").split(",") if g.strip()}
GROUP_MIN_SOL = float(os.environ.get("WATCH_GROUP_MIN_SOL") or 1.0)
GROUP_TITLE = {"DEEP": "NHÓM DEEP (Ronnie: STANK → MACCA → DEEP)", "DEVNET": "MẠNG DEV (SQI / SCINU / QBTC / COGE / Vibed)"}
NOTIFY_MAX_AGE_S = float(os.environ.get("WATCH_NOTIFY_MAX_AGE_S") or 1800)   # a trade found late by a backfill: page only
GROUP_KINDS = {"BUY", "RECEIVE", "CREATE", "GROUPBUY", "VIPSTRONG"}
RUG_MAX_BUYERS = int(os.environ.get("RUG_MAX_BUYERS") or 15)
RUG_MIN_COINS = int(os.environ.get("RUG_MIN_COINS") or 2)
RUG_SHARE = float(os.environ.get("RUG_SHARE") or 0.6)
BOT_COINS_24H = int(os.environ.get("INSIDER_BOT_COINS_24H") or 8)   # a listed wallet trading this many coins a day: a bot                # a wallet touching >= 4 different new coins in 24 h is a sniper bot: muted


class Rpc:
    def __init__(self, url: str = PUBLIC_RPC, gap_s: float = 0.25, sleep=time.sleep):
        self.url, self.gap_s, self.sleep, self.calls, self.errors = url, gap_s, sleep, 0, 0
        self.throttled = 0                                   # 429 / 5xx answers (shown on /healthz)
        self.base_gap, self._ok = gap_s, 0                   # a 429 widens gap_s (a smaller plan), success narrows it back
        self._last = 0.0
        self._lock = threading.Lock()

    RETRY_CODES = (-32005, -32429, 429)                      # node busy / rate limited: worth another try
    max_wait_s = 30.0
    MAX_GAP_S = 1.0
    RECOVER_EVERY = 200                                      # successful calls before the gap narrows a step

    def _pace(self) -> None:
        with self._lock:                                     # every try starts >= gap_s after the previous one
            wait = self.gap_s - (time.time() - self._last)
            if wait > 0:
                self.sleep(wait)
            self._last = time.time()

    def _open(self, req):
        return urllib.request.urlopen(req, timeout=40).read()

    def __call__(self, method: str, params: list):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        why = "?"
        for k in range(4):
            self._pace()
            try:
                req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
                res = json.loads(self._open(req))
            except urllib.error.HTTPError as e:
                why = f"HTTP {e.code}"
                if e.code in (429, 502, 503, 504):
                    self.throttled += 1
                    if e.code == 429:
                        self.gap_s, self._ok = min(max(self.gap_s * 2, 0.1), self.MAX_GAP_S), 0
                    try:
                        wait = float((e.headers or {}).get("Retry-After") or 0)
                    except (TypeError, ValueError):
                        wait = 0
                    self.sleep(min(max(wait, 2 * 2 ** k), self.max_wait_s) + random.random())
                    continue
                self.errors += 1
                raise RuntimeError(why) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as e:
                why = type(e).__name__                       # network / broken JSON: retry with backoff
                self.sleep(2 * 2 ** k + random.random())
                continue
            self.calls += 1
            self._ok += 1
            if self.gap_s > self.base_gap and self._ok >= self.RECOVER_EVERY:
                self.gap_s, self._ok = max(self.base_gap, self.gap_s * 0.8), 0
            err = res.get("error")
            if err:
                code = err.get("code") if isinstance(err, dict) else None
                if code in self.RETRY_CODES:
                    why = f"rpc {code}"
                    self.sleep(2 * 2 ** k + random.random())
                    continue
                self.errors += 1
                raise RuntimeError(str(err)[:120])            # a final answer (bad params, not found...): no retry
            return res.get("result")
        self.errors += 1
        raise RuntimeError(f"retries exhausted: {why}")


def wallet_styles(result: dict) -> dict[str, dict]:
    """From the priced trades on the channel's coins: how fast each wallet sold half of what it bought.
    'flip' = every position half-sold within FLIP_S (sniper-like); 'hold' = some position held >= HOLD_CONFIRM_S."""
    halves: dict[str, list] = defaultdict(list)
    for x in (result.get("pnl") or {}).get("rows", []):
        tr = sorted(x.get("trades") or [])
        inn = out = 0
        b0 = None
        for ts, side, _sol, tk in tr:
            if side in ("buy", "in"):
                inn += tk
                b0 = ts if b0 is None else b0
            elif b0 is not None and side in ("sell", "out"):
                out += tk
                if inn and out >= inn / 2:
                    halves[x["wallet"]].append(ts - b0)
                    break
    out_ = {}
    for w, hs in halves.items():
        style = "hold" if max(hs) >= HOLD_CONFIRM_S else ("flip" if max(hs) < FLIP_S else "mixed")
        out_[w] = {"style": style, "median_half_s": sorted(hs)[len(hs) // 2], "positions": len(hs)}
    return out_


def watch_tiers(result: dict) -> tuple[dict[str, str], dict[str, str]]:
    """(tier A every poll, tier B in rotation). A: cluster funders, wallets linked to the extra coins, the extra coins'
    deployers + non-bot early wallets, wallets that sold for deployers, profitable wallets. B: the old coins'
    deployers and non-bot early wallets."""
    a = watch_list(result)
    tick = result.get("tickers", {})
    ex = result.get("extra") or {}
    for c in ex.get("coins", []):
        if c.get("deployer"):
            a.setdefault(c["deployer"], f"deployer {c['ticker']} (new list)")
        for b in c.get("buyers", [])[:40]:
            if not b.get("bot"):
                a.setdefault(b["wallet"], f"early #{b['rank']} {c['ticker']} (new list)")
    for l in ex.get("links", []):
        if l.get("kind") not in ("exchange", "fee", "deposit"):
            a.setdefault(l["address"], f"linked to {', '.join(l['new_coins'][:3])}")
    from insiders.vip import vip_list
    for w, why in vip_list(result).items():
        a.setdefault(w, "special: " + why)
    bots = {w["wallet"] for w in result.get("repeat_wallets", []) if w.get("bot_like")}
    b: dict[str, str] = {}
    for t in result.get("tokens", []):
        if t.get("status") != "ok":
            continue
        for x in sorted(t.get("buyers") or [], key=lambda x: (not x.get("pre_call"), x.get("rank", 0)))[:15]:
            if x["wallet"] not in bots and x["wallet"] not in a:
                b.setdefault(x["wallet"], f"early #{x['rank']} {tick.get(t['mint']) or t['mint'][:6]}")
    ok = lambda w: KNOWN_LABELS.get(w, (None, None))[1] not in ("exchange", "fee") and on_curve(w)  # noqa: E731
    return {w: v for w, v in a.items() if ok(w)}, {w: v for w, v in b.items() if ok(w) and w not in a}


def watch_list(result: dict, top_profit: int = 40) -> dict[str, str]:
    """address -> why it is watched (deployers, wallets that sold for a deployer, the cluster funders)."""
    tick = result.get("tickers", {})
    out: dict[str, str] = {}
    for t in result.get("tokens", []):
        if t.get("status") == "ok" and t.get("deployer"):
            out.setdefault(t["deployer"], f"deployer {tick.get(t['mint']) or t['mint'][:6]}")
    for g in (result.get("pnl") or {}).get("deployer_groups", []):
        for m in g.get("members", []):
            if m.get("level") and (m.get("net_sol") or 0) > 1:
                out.setdefault(m["wallet"], f"sold for deployer of {tick.get(g['mint']) or g['mint'][:6]}")
    for e in (result.get("deep") or {}).get("top", [])[:10]:
        if not e.get("hub") and e.get("kind") not in ("exchange", "fee", "deposit"):
            out.setdefault(e["address"], f"cluster funder ({e['n_tokens']} coins)")
    for w in (result.get("pnl") or {}).get("wallets", [])[:top_profit]:
        if w["net_sol"] > 10:
            out.setdefault(w["wallet"], f"profit +{w['net_sol']:.0f} SOL on the channel's coins")
    return {a: why for a, why in out.items() if KNOWN_LABELS.get(a, (None, None))[1] not in ("exchange", "fee")}


def _keys(tx):
    ks = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    return [k.get("pubkey") if isinstance(k, dict) else k for k in ks]


def _trade_sol(tx: dict, wallet: str, mint: str, dt: int) -> float | None:
    """SOL of this wallet's trade priced on the curve / pool side (bot programs send sale proceeds to their own
    vaults, so the wallet's balance can show nothing), shared by the wallets' token amounts; None if no pool."""
    from insiders.pnl import _all_tok, _pool_sol
    deltas = {o: d for o, d in _all_tok(tx, mint).items() if o != wallet and d}
    pools = {o: _pool_sol(tx, o) for o in deltas if not on_curve(o)}
    pools = {o: v for o, v in pools.items() if v and (v > 0) == (dt > 0)}
    if not pools:
        return None
    pv = sum(pools.values())                         # a router may split one swap over several pools: all of them
    same = abs(dt) + sum(abs(d) for q, d in deltas.items() if on_curve(q) and (d > 0) == (dt > 0))
    return abs(pv) * abs(dt) / max(1, same) / 1e9


def analyse(tx: dict, wallet: str, with_quote: bool = False) -> list[dict]:
    """Events of `wallet` in one transaction: CREATE / BUY / RECEIVE (tokens in), SELL / SEND (tokens out), FUND.
    with_quote: tag a SEND / RECEIVE that was really a swap against USDC / USDT (quote, quote_amt). Off by default so
    the alert payloads of watch / vip stay exactly as before; parse_mint_events (tracker, research) turns it on."""
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return []
    keys, ts, ev = _keys(tx), tx.get("blockTime"), []
    sig = ((tx.get("transaction") or {}).get("signatures") or [None])[0]
    logs = " ".join(meta.get("logMessages") or [])
    pre = defaultdict(int)
    post = defaultdict(int)
    for rows, d in ((meta.get("preTokenBalances"), pre), (meta.get("postTokenBalances"), post)):
        for b in rows or []:
            if b.get("owner") == wallet:
                d[b["mint"]] += int(b["uiTokenAmount"]["amount"])
    native = 0
    if wallet in keys:
        i = keys.index(wallet)
        native = int(meta["postBalances"][i]) - int(meta["preBalances"][i])
    msg = (tx.get("transaction") or {}).get("message") or {}
    ins = list(msg.get("instructions") or [])
    for inner in meta.get("innerInstructions") or []:
        ins += inner.get("instructions") or []
    minted = {((i.get("parsed") or {}).get("info") or {}).get("mint") for i in ins          # any launchpad: the mint
              if isinstance(i.get("parsed"), dict) and i["parsed"].get("type") in ("initializeMint", "initializeMint2")}
    minted.discard(None)
    pump_create = PUMP in keys and "Instruction: Create" in logs
    created = bool(keys) and keys[0] == wallet and (pump_create or bool(minted))
    moved = [m for m in set(pre) | set(post) if m not in (WSOL, *STABLES) and post[m] != pre[m]]
    # a swap against a stablecoin (e.g. a GMGN route paying out USDC) moves no SOL to the wallet: the event keeps its
    # kind (SEND / RECEIVE, no SOL price) but says what was received / paid, so it is not mistaken for a transfer
    stable_mv = {m: post[m] - pre[m] for m in STABLES if post[m] != pre[m]}
    for mint in set(pre) | set(post):
        dt = post[mint] - pre[mint]
        if mint in (WSOL, *STABLES) or not dt:
            continue
        pool = _trade_sol(tx, wallet, mint, dt)
        if dt > 0:
            sol = pool if pool is not None else (-native / 1e9 if native < -10_000_000 else 0.0)
            spent = -native / 1e9
            if created and pre[mint] == 0 and spent > 0.05:
                sol = max(sol, spent - CREATE_COST_SOL)      # the dev buy in the create: the curve had no balance before
            elif pool is not None and len(moved) == 1 and pool <= spent <= pool * 1.1 + 0.02:
                sol = spent                                  # one coin swapped: what the wallet really paid, fees included
            made = created and pre[mint] == 0 and (pump_create or mint in minted)
            kind = "CREATE" if made else ("BUY" if sol > 0 else "RECEIVE")
        else:
            sol = pool if pool is not None else (native / 1e9 if native > 10_000_000 else 0.0)
            got = native / 1e9
            if pool is not None and len(moved) == 1 and pool * 0.9 - 0.02 <= got <= pool:
                sol = got                                    # what the wallet really received, fees taken
            kind = "SELL" if sol > 0 else "SEND"
        e = {"ts": ts, "sig": sig, "wallet": wallet, "kind": kind, "mint": mint, "sol": round(sol, 3), "tokens": abs(dt)}
        if with_quote and kind in ("SEND", "RECEIVE") and len(moved) == 1 and stable_mv:
            q_mint, q_amt = max(stable_mv.items(), key=lambda kv: abs(kv[1]))
            if (kind == "SEND" and q_amt > 0) or (kind == "RECEIVE" and q_amt < 0):
                e["quote"] = STABLE_NAMES.get(q_mint, q_mint)
                e["quote_amt"] = round(abs(q_amt) / 1e6, 6)  # USDC / USDT: 6 decimals
        ev.append(e)
    if created and not any(e["kind"] == "CREATE" for e in ev):
        mints = sorted(minted) or [b["mint"] for b in meta.get("postTokenBalances") or [] if b.get("mint") not in (WSOL, *STABLES)]
        if mints:
            ev.append({"ts": ts, "sig": sig, "wallet": wallet, "kind": "CREATE", "mint": mints[0], "sol": 0,
                       "tokens": 0})
    for i in ins:
        p = i.get("parsed")
        if isinstance(p, dict) and p.get("type") in ("transfer", "createAccount"):
            info = p.get("info") or {}
            dst = info.get("destination") or info.get("newAccount")
            if info.get("source") == wallet and dst and on_curve(dst) and int(info.get("lamports", 0)) >= FUND_MIN_LAMPORTS:
                ev.append({"ts": ts, "sig": sig, "wallet": wallet, "kind": "FUND", "to": dst,
                           "sol": round(int(info["lamports"]) / 1e9, 3)})
    return ev


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
    return json.loads(urllib.request.urlopen(req, timeout=20).read())


def coin_meta(mint: str, get=_get_json) -> dict:
    """Name, symbol, market cap, chart link (DexScreener) and creation time (the EARLIEST of Jupiter's coin creation
    and DexScreener's pair creation: after a migration the main pair is younger than the coin). {} if unknown."""
    out: dict = {}
    try:
        ds = get(f"https://api.dexscreener.com/tokens/v1/solana/{mint}") or []
        if ds:
            p = max(ds, key=lambda x: (x.get("liquidity") or {}).get("usd") or 0)
            bt = p.get("baseToken") or {}
            made = [int(x["pairCreatedAt"] / 1000) for x in ds if x.get("pairCreatedAt")]
            out = {"name": bt.get("name"), "symbol": bt.get("symbol"), "mcap": p.get("marketCap") or p.get("fdv"),
                   "created_ts": min(made) if made else None, "dex": p.get("dexId"), "chart": p.get("url"),
                   "price_usd": float(p["priceUsd"]) if p.get("priceUsd") else None, "src": "dexscreener"}
    except Exception:
        pass
    try:
        jp = get(f"https://lite-api.jup.ag/tokens/v2/search?query={mint}") or []
        j = next((x for x in jp if x.get("id") == mint), None)
        if j:
            from datetime import datetime
            c = j.get("createdAt") or (j.get("firstPool") or {}).get("createdAt")
            ts = int(datetime.fromisoformat(c.replace("Z", "+00:00")).timestamp()) if c else None
            if not out:
                out = {"name": j.get("name"), "symbol": j.get("symbol"), "mcap": j.get("mcap"), "created_ts": ts,
                       "dex": j.get("launchpad"), "chart": None, "price_usd": j.get("usdPrice"), "src": "jupiter"}
            elif ts and (out.get("created_ts") is None or ts < out["created_ts"]):
                out["created_ts"] = ts
    except Exception:
        pass
    return out


class Watcher:
    def __init__(self, result: dict, state_path: Path, rpc=None, now=time.time, old_mints: set | None = None,
                 notify=None, notify_levels: tuple = ("hold", "vip", "vipstrong"), paper_quote=None, meta=None):
        self.base, self.tier_b = watch_tiers(result)
        self.styles = wallet_styles(result)
        self.old = old_mints if old_mints is not None else (
            {t["mint"] for t in result.get("tokens", [])} | {c["mint"] for c in (result.get("extra") or {}).get("coins", [])})
        self.tickers = result.get("tickers", {})
        self.result = result
        self.path, self.rpc, self.now = Path(state_path), rpc or Rpc(), now
        self.notify, self.notify_levels = notify, set(notify_levels)
        self.meta = meta
        self.lock = threading.Lock()
        self.state = {"last_sig": {}, "children": {}, "alerts": [], "mint_age": {}, "polls": 0, "last_poll": None,
                      "last_error": None, "muted": {}}
        try:
            self.state.update(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        from insiders.paper import PaperBook
        self.paper = PaperBook(self.state, quote=paper_quote, now=now, levels=("hold", "vipstrong")) if paper_quote else None

    def wallets(self) -> dict[str, str]:
        now = self.now()
        kids = {a: f"new wallet funded by {v['parent'][:6]}… ({v['why']})" for a, v in self.state["children"].items()
                if now - v["since"] < CHILD_TTL_S}
        return {**self.base, **kids}

    def _mint_age(self, mint: str):
        """Seconds since the coin's first transaction, or None when it has >= 1000 (old / busy)."""
        if mint in self.state["mint_age"]:
            created = self.state["mint_age"][mint]
            return None if created is None else self.now() - created
        sigs = self.rpc("getSignaturesForAddress", [mint, {"limit": 1000}]) or []
        created = sigs[-1].get("blockTime") if sigs and len(sigs) < 1000 else None
        self.state["mint_age"][mint] = created
        return None if created is None else self.now() - created

    def _meta(self, mint: str) -> dict:
        """Coin name / symbol / creation from DexScreener or Jupiter; the creation time is cached, the market cap
        is refreshed at every alert."""
        if not self.meta:
            return {}
        cache = self.state.setdefault("meta", {})
        m = self.meta(mint) or {}
        if m:
            cache[mint] = {k: m.get(k) for k in ("name", "symbol", "created_ts")}
        return {**cache.get(mint, {}), **m}

    def _fresh(self, addr: str) -> bool:
        return len(self.rpc("getSignaturesForAddress", [addr, {"limit": 5}]) or []) <= 2

    def poll_once(self, progress=lambda m: None) -> list[dict]:
        new_alerts = []
        watched = self.wallets()
        keys_b = sorted(self.tier_b)
        k = self.state["polls"] % B_SLICES
        watched.update({w: self.tier_b[w] for w in keys_b[k::B_SLICES] if w not in self.state.get("muted", {})})

        def one(item):
            w, why = item
            found = []
            try:
                last = self.state["last_sig"].get(w)
                kid = self.state["children"].get(w)
                if not last and kid and kid.get("sig"):
                    last = kid["sig"]                        # a funded new wallet: read everything since its funding
                opts = {"limit": MAX_NEW_TX}
                if last:
                    opts["until"] = last
                sigs = self.rpc("getSignaturesForAddress", [w, opts]) or []
                if sigs:
                    self.state["last_sig"][w] = sigs[0]["signature"]
                if not last:
                    return found                             # first look: remember the position only
                for s in reversed(sigs):
                    if s.get("err"):
                        continue
                    tx = self.rpc("getTransaction", [s["signature"], {"encoding": "jsonParsed", "commitment": "confirmed",
                                                                      "maxSupportedTransactionVersion": 1}])
                    if not tx:
                        continue
                    for ev in analyse(tx, w):
                        with self.lock:
                            self._ledger(ev, why)
                            a = None if ev["kind"] in ("SELL", "SEND") else self._alert(ev, why)
                            if a and a.get("mint") and a["kind"] != "FUND":
                                self._qualify(a)
                        if a:
                            found.append(a)
            except RuntimeError as e:
                self.state["last_error"] = f"{w[:6]}: {e}"
            return found

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as ex:
            for found in ex.map(one, list(watched.items())):
                new_alerts += found
        self._strong(new_alerts)
        with self.lock:
            new_alerts += self._confirm_holds()
        with self.lock:
            self.state["alerts"] = (new_alerts[::-1] + self.state["alerts"])[:MAX_ALERTS]
            self.state["polls"] += 1
            self.state["last_poll"] = self.now()
            self.state["watched"] = len(watched)
            self.state["rpc_calls"] = getattr(self.rpc, "calls", None)
        if self.paper:                                      # $500 paper position per STRONG coin, then valuation
            try:
                for a in new_alerts:
                    p = self.paper.open(a)
                    if p:
                        a["paper"] = p["status"]
                self.paper.update()
            except Exception as e:                           # quotes failing never stop the watch
                self.state["last_error"] = f"paper: {type(e).__name__}"
        self.save()
        self._send(new_alerts)
        progress(f"[insider-watch] poll {self.state['polls']}: {len(watched)} wallets, {len(new_alerts)} alerts")
        return new_alerts

    def _alert(self, ev: dict, why: str) -> dict | None:
        ev = {**ev, "why": why}
        if ev["kind"] == "FUND":
            if ev["to"] in self.base or ev["to"] in self.state["children"] or not self._fresh(ev["to"]):
                return None
            self.state["children"][ev["to"]] = {"parent": ev["wallet"], "since": self.now(), "why": why[:40],
                                                "sig": ev.get("sig")}
            # watched from 0.5 SOL (a one-use wallet), shown only from MIN_SOL
            return {**ev, "level": "watch", "note": "now watched for 72 h"} if ev["sol"] >= MIN_SOL else None
        mint = ev["mint"]
        if ev["wallet"] in self.state.setdefault("muted", {}):
            return None
        if mint in self.old:
            return None if ev["kind"] != "CREATE" else {**ev, "level": "info", "ticker": self.tickers.get(mint)}
        if ev["kind"] == "BUY" and ev["sol"] < MIN_SOL:
            return None                                       # small buys dilute the list (still in the coin ledger)
        if ev["kind"] == "RECEIVE":
            v = self._value_sol(mint, ev.get("tokens") or 0)
            if v is None or v < MIN_SOL:
                return None
            ev = {**ev, "sol": round(v, 3), "valued": True}   # tokens received, valued at a Jupiter quote
        info = self._meta(mint)
        ev = {**ev, **{k: info.get(k) for k in ("name", "symbol", "mcap", "chart", "dex")}}
        age = self._mint_age(mint)
        if age is None and info.get("created_ts"):        # a busy new coin has >= 1000 signatures in minutes
            age = max(0.0, self.now() - info["created_ts"])
        if ev["kind"] != "CREATE" and (age is None or age > NEW_COIN_S):
            return None                                       # an old / established coin: not a launch
        if ev["kind"] != "CREATE" and self._is_bot(ev["wallet"], mint):
            return None
        st = self.styles.get(ev["wallet"], {})
        return {**ev, "age_h": None if age is None else round(age / 3600, 2), "style": st.get("style"),
                "level": "high" if ev["kind"] == "CREATE" else "medium"}

    def _value_sol(self, mint: str, tokens: int) -> float | None:
        """SOL value of `tokens` at a Jupiter quote (None when no quote function / no route)."""
        q = getattr(self, "paper", None) and self.paper.quote
        if not q or not tokens:
            return None
        out = q(mint, WSOL, int(tokens))
        return None if out is None else out / 1e9

    def _ledger(self, ev: dict, why: str) -> None:
        """Per coin and watched wallet: SOL in / out, token in / out, counts (every size, every new coin)."""
        mint = ev.get("mint")
        # the channel's old coins are skipped only by the broad watch (it hunts NEW coins); the special-wallet mode
        # records every coin, so a coin box always lists every listed wallet that trades it
        if not mint or ev["kind"] == "FUND" or (mint in self.old and getattr(self, "mode", "broad") == "broad"):
            return
        coins = self.state.setdefault("coins", {})
        c = coins.setdefault(mint, {"first_ts": ev["ts"], "last_ts": ev["ts"], "qualified": False, "wallets": {}})
        c["last_ts"] = max(c["last_ts"] or 0, ev["ts"] or 0)
        w = c["wallets"].setdefault(ev["wallet"], {"why": why, "buy_sol": 0.0, "sell_sol": 0.0, "n_buy": 0,
                                                    "n_sell": 0, "n_in": 0, "n_out": 0, "tok_in": 0, "tok_out": 0,
                                                    "first_ts": ev["ts"], "last_ts": ev["ts"]})
        w["last_ts"] = ev["ts"]
        tr = w.setdefault("trades", [])                      # every trade, for the early-signal board
        if not any(x[4] == ev.get("sig") and x[1] == ev["kind"] for x in tr[-5:]):
            tr.append([ev["ts"], ev["kind"], ev.get("sol") or 0, ev.get("tokens") or 0, ev.get("sig")])
            del tr[:-60]
        if ev["kind"] in ("BUY", "CREATE"):
            w["buy_sol"] = round(w["buy_sol"] + ev["sol"], 4)
            w["n_buy"] += 1
            w["tok_in"] += ev.get("tokens") or 0
        elif ev["kind"] == "RECEIVE":
            w["n_in"] += 1
            w["tok_in"] += ev.get("tokens") or 0
        elif ev["kind"] == "SELL":
            w["sell_sol"] = round(w["sell_sol"] + ev["sol"], 4)
            w["n_sell"] += 1
            w["tok_out"] += ev.get("tokens") or 0
        elif ev["kind"] == "SEND":
            w["n_out"] += 1
            w["tok_out"] += ev.get("tokens") or 0
        if w.get("half_s") is None and w["tok_in"] and w["tok_out"] >= w["tok_in"] / 2:
            w["half_s"] = (ev["ts"] or 0) - (w["first_ts"] or 0)      # how long it held before half was gone
            if w["half_s"] < FLIP_S:
                w["flip"] = True
                fl = self.state.setdefault("flips", {})
                fl[ev["wallet"]] = fl.get(ev["wallet"], 0) + 1
                if fl[ev["wallet"]] >= FLIPS_TO_MUTE:
                    self.state.setdefault("muted", {})[ev["wallet"]] = self.now()
        now = self.now()
        for m in [m for m, x in coins.items() if not x["qualified"] and now - (x["last_ts"] or 0) > COIN_KEEP_S]:
            del coins[m]

    def _qualify(self, a: dict) -> None:
        """A coin with a shown alert (>= MIN_SOL buy / receipt, or a creation) gets its own tab."""
        c = self.state.setdefault("coins", {}).get(a["mint"])
        if c is None:
            return
        c["qualified"] = True
        for k in ("symbol", "name", "chart", "mcap", "age_h"):
            if a.get(k) is not None:
                c[k] = a[k]
        if a.get("level") == "strong":
            c["strong"] = True
        q = [m for m, x in self.state["coins"].items() if x["qualified"]]
        if len(q) > MAX_COINS:
            for m in sorted(q, key=lambda m: self.state["coins"][m]["last_ts"] or 0)[:len(q) - MAX_COINS]:
                del self.state["coins"][m]

    def _confirm_holds(self) -> list[dict]:
        """A coin where >= 2 group wallets (not flippers, not muted) bought >= MIN_SOL and still hold >= half
        HOLD_CONFIRM_S after their first buy: one 'hold' alert (MẠNH · ĐANG GIỮ) per coin."""
        now, out = self.now(), []
        muted = self.state.get("muted", {})
        for m, c in self.state.get("coins", {}).items():
            if not c.get("qualified") or c.get("hold_alerted"):
                continue
            holders = [w for w, x in c["wallets"].items()
                       if x["buy_sol"] >= MIN_SOL and w not in muted and not x.get("flip")
                       and self.styles.get(w, {}).get("style") != "flip"
                       and now - (x["first_ts"] or now) >= HOLD_CONFIRM_S and x["tok_out"] < x["tok_in"] / 2]
            if len(holders) >= 2:
                c["hold_alerted"] = True
                lead = max(holders, key=lambda w: c["wallets"][w]["buy_sol"])
                out.append({"ts": now, "sig": None, "wallet": lead, "kind": "HOLD", "mint": m, "level": "hold",
                            "n_wallets": len(holders), "why": c["wallets"][lead].get("why"),
                            "sol": round(sum(c["wallets"][w]["buy_sol"] for w in holders), 3),
                            "holders": holders[:10], **{k: c.get(k) for k in ("symbol", "name", "chart", "mcap", "age_h")}})
        return out

    def _coin_entry(self, m: str, c: dict, min_buy_sol: float) -> dict | None:
        """One coin for the page: every trade of every wallet that bought >= min_buy_sol of it, supply / creation for
        MC and age, what each wallet still holds now, and how many independent wallet families are in."""
        pf = getattr(self, "portfolio", None)
        raw = (pf.raw if pf is not None else {}) or {}
        supply = self.state.get("supply", {})
        strong = (self.state.get("vip") or {}).get("strong_done", {})
        ws = [(w, x) for w, x in c["wallets"].items() if x.get("trades") and x.get("buy_sol", 0) >= min_buy_sol]
        if not ws:
            return None
        wallets = []
        vip = getattr(self, "vip", None)
        for w, x in ws:
            held = None
            if w in raw:
                held = next((a for mm, a in raw[w][1] if mm == m), 0.0)
            wallets.append({"wallet": w, "why": x.get("why"), "trades": x["trades"], "buy_sol": x["buy_sol"],
                            "sell_sol": x["sell_sol"], "tok_in": x["tok_in"], "tok_out": x["tok_out"],
                            "held_ui": held, "family": vip.family(w) if vip else w,
                            "tier": vip.tier(w) if vip else None, "role": vip.role(w) if vip else None})
        ts_of = lambda r: r["trades"][0][0] if isinstance(r["trades"][0][0], (int, float)) else None
        wallets.sort(key=lambda r: (ts_of(r) is None, ts_of(r) or 0))   # a null blockTime must not crash the sort
        info = self.state.get("meta", {}).get(m, {})
        px = (pf.prices.usd.get(m) if pf is not None and getattr(pf, "prices", None) else None)
        sup = (supply.get(m) or {}).get("ui")
        return {"mint": m, "symbol": c.get("symbol") or info.get("symbol"), "name": c.get("name") or info.get("name"),
                "chart": c.get("chart"), "created_ts": info.get("created_ts"), "supply": supply.get(m),
                "strong": m in strong or c.get("strong"), "last_ts": c.get("last_ts"),
                "first_ts": min((t for t in (ts_of(r) for r in wallets) if t is not None), default=None), "wallets": wallets,
                "n_families": len({r["family"] for r in wallets}),
                "buy_sol": round(sum(r["buy_sol"] for r in wallets), 3),
                "sell_sol": round(sum(r["sell_sol"] for r in wallets), 3),
                "mcap_est": round(px * sup) if px and sup else None}

    def board_view(self, limit: int = 80) -> list[dict]:
        """Coins the special wallets traded (two-wallet coins first, newest activity first); only wallets whose buys
        of the coin reach BOARD_MIN_SOL (dust / micro snipes out)."""
        out = [e for m, c in list(self.state.get("coins", {}).items()) if (e := self._coin_entry(m, c, BOARD_MIN_SOL))]
        bots = set(self.bots())
        for e in out:                                        # coins only snipers touched go to the end, folded
            e["bot_only"] = all(w["wallet"] in bots for w in e["wallets"])
        out.sort(key=lambda c: (c["bot_only"], not c["strong"], -c["n_families"], -(c["last_ts"] or 0)))
        return out[:limit]

    def coin_view(self, mint: str) -> dict | None:
        """Every listed wallet that traded this coin, whatever the size (for a STRONG alert's breakdown)."""
        c = self.state.get("coins", {}).get(mint)
        e = self._coin_entry(mint, c, 0.0) if c else None
        pump = getattr(self, "pump", None)                   # pump.fun facts: dev, description, profile names
        if e and pump is not None:
            info = pump.coin(mint)
            e["pump"] = info
            dev = (info or {}).get("creator")
            vip = getattr(self, "vip", None)
            e["dev"] = {"wallet": dev, "user": pump.user(dev), "listed": bool(vip and dev in vip.wallets())} if dev else None
            ds = getattr(self, "devstats", None)
            if e["dev"] and ds is not None:
                e["dev"]["stats"] = ds.stats(dev)              # balance, coins made, rugs, first hour (background)
            for w in e["wallets"]:
                w["pump_user"] = pump.user(w["wallet"])
        return e

    def wallet_view(self, addr: str) -> dict | None:
        """One listed wallet: role / tier / relations, its trades on every coin the watch recorded, holdings now,
        and its priced history on the channel's coins (research PnL). None when the wallet is not followed."""
        vip = getattr(self, "vip", None)
        known = vip.wallets() if vip else {}
        hist = [x for x in (self.result.get("pnl") or {}).get("rows", []) if x.get("wallet") == addr]
        if addr not in known and not hist:
            return None
        meta = self.state.get("meta", {})
        coins = []
        with self.lock:
            for m, c in self.state.get("coins", {}).items():
                x = c["wallets"].get(addr)
                if x:
                    info = meta.get(m, {})
                    coins.append({"mint": m, "symbol": c.get("symbol") or info.get("symbol"), "buy_sol": x.get("buy_sol"),
                                  "sell_sol": x.get("sell_sol"), "tok_in": x.get("tok_in"), "tok_out": x.get("tok_out"),
                                  "first_ts": x.get("first_ts"), "last_ts": x.get("last_ts"), "half_s": x.get("half_s"),
                                  "trades": list(x.get("trades") or [])})
        coins.sort(key=lambda r: -(r["last_ts"] or 0))
        kids = {a: v for a, v in (self.state.get("vip") or {}).get("children", {}).items() if v.get("parent") == addr}
        pf = getattr(self, "portfolio", None)
        row = next((r for r in ((pf.view or {}).get("wallets") or []) if r["wallet"] == addr), None) if pf else None
        names = self.tickers
        return {"wallet": addr, "why": known.get(addr), **(vip.info(addr) if vip else {}),
                "last_seen": ((self.state.get("vip") or {}).get("last_seen") or {}).get(addr),
                "children": [{"wallet": a, "sol": v.get("sol"), "since": v.get("since")} for a, v in kids.items()],
                "successors": [s["wallet"] for s in (self.result.get("vip") or {}).get("successors", [])
                               if addr in (s.get("from") or []) and s.get("kind") == "person"],
                "holding": row, "coins": coins[:80],
                "history": [{"mint": x["mint"], "ticker": names.get(x["mint"]), "status": x.get("status"),
                             "net_sol": x.get("net_sol"), "spent_sol": x.get("spent_sol"), "received_sol": x.get("received_sol"),
                             "first_ts": x.get("first_ts"), "last_ts": x.get("last_ts"), "trades": (x.get("trades") or [])[:40]}
                            for x in hist]}

    def sources(self) -> dict:
        """Where each piece of data comes from and whether it is fresh (for the page header)."""
        vip, pf, sh = getattr(self, "vip", None), getattr(self, "portfolio", None), getattr(self, "shadow", None)
        out = {"stream": {"ok": bool(vip and vip.stat.get("connected")), "last": vip.stat.get("last_msg") if vip else None,
                          "error": vip.stat.get("error") if vip else None}}
        if vip is not None:                                  # the poller covers every wallet not on the socket
            ps = vip.pstat
            out["poll"] = {"ok": bool(ps.get("last")), "last": ps.get("last"), "error": None, "round_s": ps.get("round_s"),
                           "wallets": ps.get("wallets")}
        if pf is not None:
            out["balances"] = {"ok": bool(pf.updated), "last": pf.updated, "error": pf.error, "progress": pf.progress}
        if sh is not None:
            out["prices"] = {"ok": not sh.stat.get("error"), "last": sh.stat.get("last"), "error": sh.stat.get("error")}
        return out

    def config(self) -> dict:
        """The thresholds in force (read-only on the page; changed only through the server's environment)."""
        vip = getattr(self, "vip", None)
        from insiders import pairs as _p
        from insiders import vip as _v
        return {"min_sol": MIN_SOL, "board_min_sol": BOARD_MIN_SOL, "flip_s": FLIP_S, "hold_s": HOLD_CONFIRM_S,
                "win_hold_s": _p.HOLD_S, "win_min_sol": _p.WIN_MIN_SOL, "win_min_mult": _p.WIN_MIN_MULT,
                **({"max_wallets": _v.MAX_WALLETS, "ws_max": _v.WS_MAX, "adopt_in_min_sol": _v.ADOPT_IN_MIN_SOL,
                    "flow_min_sol": _v.FLOW_MIN_SOL, "adopt_min_sol": _v.ADOPT_MIN_SOL, "child_min_sol": _v.CHILD_MIN_SOL, "token_flow_min_usd": _v.TOKEN_FLOW_MIN_USD, "child_days": _v.CHILD_TTL_S / 86400,
                    "strong_window_s": _v.STRONG_WINDOW_S} if vip else {})}

    def bots(self) -> list[str]:
        """Listed wallets that traded >= BOT_COINS_24H different coins in the last 24 h (snipers: noise, shown folded)."""
        cut, n = self.now() - 86400, defaultdict(int)
        for c in self.state.get("coins", {}).values():
            for w, x in c["wallets"].items():
                if (x.get("last_ts") or 0) >= cut:
                    n[w] += 1
        return sorted(w for w, k in n.items() if k >= BOT_COINS_24H)

    def board_min_sol(self) -> float:
        return BOARD_MIN_SOL

    def coins_view(self, limit: int = 40) -> list[dict]:
        out = []
        paper = (self.state.get("paper") or {}).get("positions", {})
        for m, c in sorted(self.state.get("coins", {}).items(), key=lambda x: -(x[1]["last_ts"] or 0)):
            if not c["qualified"]:
                continue
            ws = sorted(({"wallet": w, **v} for w, v in c["wallets"].items()), key=lambda x: -x["buy_sol"])
            out.append({"mint": m, **{k: c.get(k) for k in ("symbol", "name", "chart", "mcap", "age_h", "strong",
                                                             "hold_alerted", "first_ts", "last_ts")},
                        "n_wallets": len(ws), "buy_sol": round(sum(x["buy_sol"] for x in ws), 3),
                        "sell_sol": round(sum(x["sell_sol"] for x in ws), 3), "wallets": ws,
                        "paper": paper.get(m, {}).get("status")})
            if len(out) >= limit:
                break
        return out

    def _is_bot(self, wallet: str, mint: str) -> bool:
        """A wallet buying >= BOT_NEW_COINS different new coins within 24 h snipes everything: mute it."""
        now = self.now()
        seen = self.state.setdefault("new_by_wallet", {}).setdefault(wallet, {})
        seen[mint] = now
        for m in [m for m, t in seen.items() if now - t > NEW_COIN_S]:
            del seen[m]
        if len(seen) >= BOT_NEW_COINS:
            self.state["muted"][wallet] = now
            return True
        return False

    def _strong(self, new_alerts: list[dict]) -> None:
        """>= 2 watched wallets on the same new coin within 24 h -> STRONG."""
        now = self.now()
        muted = self.state.get("muted", {})
        recent = [a for a in new_alerts + self.state["alerts"] if a.get("mint") and now - (a.get("ts") or now) < NEW_COIN_S
                  and a["wallet"] not in muted]
        by_mint = defaultdict(set)
        for a in recent:
            if a["kind"] in ("CREATE", "BUY", "RECEIVE") and a.get("style") != "flip":
                by_mint[a["mint"]].add(a["wallet"])
        for a in new_alerts:
            n = len(by_mint.get(a.get("mint"), ()))
            if n >= 2:
                a["level"], a["n_wallets"] = "strong", n

    def _send(self, alerts: list[dict]) -> None:
        """Push the new alerts of the chosen levels and kinds (strongest first, at most 15 per poll + a count). A CREATE
        by a rug maker (rug_dev hook) drops that wallet from the list instead."""
        rug, todo = getattr(self, "rug_dev", None), []
        for a in alerts:
            if a.get("ts") and self.now() - a["ts"] > NOTIFY_MAX_AGE_S:
                self.state["notify_stale"] = self.state.get("notify_stale", 0) + 1
                continue
            if a.get("kind") == "CREATE" and rug is not None and a.get("wallet") and not is_priority(a):
                try:
                    why = rug(a["wallet"], a.get("mint"))
                except Exception:
                    why = None
                if why:
                    self.drop_rug_dev(a["wallet"], why)
                    continue
            if is_priority(a):
                todo.append(a)
                continue
            if a.get("level") not in self.notify_levels:
                continue
            if "ALL" in NOTIFY_KINDS or a.get("kind") in NOTIFY_KINDS or                     (a.get("kind") in NOTIFY_NEW_KINDS and self._young(a, NEW_GROUP_MAX_AGE_S)):
                todo.append(a)
        if not self.notify:
            return
        order = {"vipstrong": -1, "vip": 0, "hold": 1, "strong": 2, "high": 3, "medium": 4, "watch": 5, "info": 6}
        todo.sort(key=lambda a: order.get(a.get("level"), 9))
        sent = 0
        pump = getattr(self, "pump", None)                    # pump.fun profiles (cached 24 h): who each wallet is
        names = pump_names(pump) if pump is not None else None
        for a in todo[:15]:
            text = alert_text(a, self.tickers, names)
            if is_priority(a):
                text = f"🐋 <b>{GROUP_TITLE.get(a['grp'][6:].upper(), 'NHÓM ' + a['grp'][6:])}</b>\n" + text
            sent += bool(self.notify(text))
        if len(todo) > 15:
            self.notify(f"… và {len(todo) - 15} cảnh báo khác trên dashboard")
        with self.lock:
            self.state["notified"] = self.state.get("notified", 0) + sent

    def _young(self, a: dict, max_age_s: float) -> bool:
        """The alert's coin was created at most max_age_s ago (unknown age: no)."""
        if a.get("age_h") is not None:
            return a["age_h"] * 3600 <= max_age_s
        if not a.get("mint"):
            return False
        try:
            ts = ((self.state.get("meta") or {}).get(a["mint"]) or {}).get("created_ts") or self._meta(a["mint"]).get("created_ts")
        except Exception:
            ts = None
        return bool(ts) and self.now() - ts <= max_age_s

    def drop_rug_dev(self, wallet: str, why: str) -> None:
        with self.lock:
            v = self.state.setdefault("vip", {})
            v.setdefault("rug_devs", {})[wallet] = {"why": why, "ts": self.now()}
            self.state["rug_dropped"] = self.state.get("rug_dropped", 0) + 1

    def save(self) -> None:
        """Serialised under the lock; a dict changed by another thread mid-dump is simply dumped again."""
        for _ in range(3):
            try:
                with self.lock:
                    data = json.dumps(self.state)
                break
            except RuntimeError:
                time.sleep(0.05)
        else:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(data, encoding="utf-8")
            tmp.replace(self.path)                           # never a half-written state file
        except OSError:
            pass

    def status(self) -> dict:
        with self.lock:
            return {"polls": self.state["polls"], "last_poll": self.state["last_poll"],
                    "watched": self.state.get("watched", len(self.base)), "every_s": EVERY_S,
                    "tier_a": len(self.base), "tier_b": len(self.tier_b), "muted": len(self.state.get("muted", {})),
                    "telegram": bool(self.notify), "notify_levels": sorted(self.notify_levels),
                    "notified": self.state.get("notified", 0), "min_sol": MIN_SOL, "coins": self.coins_view(),
                    "vip": self.vip.status() if getattr(self, "vip", None) else None,
                    "mode": getattr(self, "mode", "broad"),
                    "board": self.board_view() if getattr(self, "vip", None) else None, "board_min_sol": BOARD_MIN_SOL,
                    "portfolio_ts": getattr(getattr(self, "portfolio", None), "updated", None),
                    "portfolio": self.portfolio.status() if getattr(self, "portfolio", None) else None,
                    "paper": {"summary": self.paper.summary(), "rows": self.paper.rows(60)} if self.paper else None,
                    "shadow": self.shadow.view() if getattr(self, "shadow", None) else None,
                    "sources": self.sources(), "config": self.config(), "now": self.now(),
                    "flows": self.state.get("flows", [])[:400], "bots": self.bots(),
                    "children": len(self.state["children"]), "last_error": self.state["last_error"],
                    "rpc_calls": self.state.get("rpc_calls"), "last_poll_s": self.state.get("last_poll_s"),
                    "alerts": self.state["alerts"][:200]}

    def run_forever(self, stop: threading.Event, progress=print, every_s: int = EVERY_S) -> None:
        """A poll STARTS every `every_s`; a poll longer than that is followed at once by the next."""
        while not stop.is_set():
            t0 = time.time()
            try:
                self.poll_once(progress)
            except Exception as e:                            # never let the watcher die
                self.state["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            self.state["last_poll_s"] = round(time.time() - t0)
            stop.wait(max(0.0, every_s - (time.time() - t0)))


LEVEL_VI = {"vipstrong": "🚨⚡ ≥ 2 VÍ ĐẶC BIỆT CÙNG VÀO", "vip": "⚡ VÍ ĐẶC BIỆT", "hold": "🚨🚨 MẠNH · ĐANG GIỮ", "strong": "🚨 MẠNH", "high": "🔴 TẠO COIN", "medium": "🟠 Coin mới", "watch": "🔵 Nạp ví mới", "info": "ℹ️"}
KIND_VI = {"GROUPBUY": "cả nhóm cùng mua một coin (≥ 3 ví cùng nhóm trong 10 phút)", "BUYSEND": "mua coin rồi chuyển token sang ví khác",
           "VIPSTRONG": "≥ 2 ví đặc biệt cùng mua / nhận coin này (≥ 4 SOL mỗi ví)", "SELL": "bán coin", "SEND": "chuyển token đi", "SOL_IN": "nhận SOL", "HOLD": "≥ 2 ví nhóm mua ≥ 4 SOL và vẫn giữ sau 10 phút", "CREATE": "tạo coin mới", "BUY": "mua coin mới", "RECEIVE": "nhận coin mới", "FUND": "nạp SOL cho ví mới"}


# pump.fun refuses programs since 12-2026 (HTTP 403 "Client not allowed"): names of the followed wallets read by hand in
# a browser (2026-12-15); "" = the profile exists without a name
NAMES_FILE = Path(__file__).with_name("pump_names.json")


def pump_names(pump=None, path: Path = NAMES_FILE):
    """address -> {"username", ...}, {} (looked up: no name), or None (could not be looked up: never said 'no name')."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}

    def get(addr: str):
        if addr in saved:
            return {"username": saved[addr]} if saved[addr] else {}
        if pump is None:
            return None
        miss = pump.stat.get("missing", 0)
        u = pump.user(addr)
        return u or ({} if pump.stat.get("missing", 0) > miss else None)
    return get


def pump_link(addr: str, names) -> str:
    from html import escape
    try:
        u = names(addr)
    except Exception:
        u = None
    link = f"https://pump.fun/profile/{addr}"
    if u is None:
        return f'<a href="{link}">chưa tra được tên (bấm xem)</a>'
    if not u.get("username"):
        return f'<a href="{link}">chưa đặt tên trên pump</a>'
    fol = u.get("followers")
    fol = f" · {fol:,} người theo dõi".replace(",", ".") if isinstance(fol, int) and fol > 0 else ""
    return f'<a href="{link}"><b>{escape(str(u["username"]))}</b></a>{fol}'


def alert_text(a: dict, tickers: dict | None = None, names=None) -> str:
    """One alert as a Telegram HTML message (addresses in <code>, links to DexScreener / pump.fun / Solscan).
    names: address -> pump.fun profile ({'username', 'followers'} or None); each wallet line then says who it is."""
    from html import escape
    tickers = tickers or {}

    def who(addr: str) -> str:
        """The wallet's pump.fun name first (bold, linked to its profile), then its address; '' names = not looked up."""
        code = f"<code>{addr}</code>"
        if names is None:
            return code
        return pump_link(addr, names) + "\n" + code

    head = LEVEL_VI.get(a.get("level"), a.get("level", ""))
    if a.get("n_wallets"):
        head += f" ×{a['n_wallets']} ví" + ("" if a.get("level") == "hold" else " cùng vào")
    lines = [f"<b>{head}</b>: ví theo dõi {KIND_VI.get(a['kind'], a['kind'])}"]
    if a.get("mint"):
        m = a["mint"]
        age = f" · {a['age_h']} giờ tuổi" if a.get("age_h") is not None else ""
        name = a.get("symbol") or tickers.get(m)
        title = f"<b>${escape(name)}</b> ({escape(a.get('name') or '')}) " if name else ""
        mc = f" · MC ${a['mcap']:,.0f}" if isinstance(a.get("mcap"), (int, float)) else ""
        lines.append(f"Coin: {title}<code>{m}</code>{age}{mc}")
        lines.append(f'<a href="{a.get("chart") or "https://dexscreener.com/solana/" + m}">DexScreener</a> · '
                     f'<a href="https://pump.fun/coin/{m}">pump.fun</a> · '
                     f'<a href="https://solscan.io/token/{m}">Solscan</a>')
    if a.get("to"):
        lines.append(f"Chuyển tới: {who(a['to'])}")
    if a.get("from"):
        lines.append(f"Từ: {who(a['from'])}")
    if a.get("sol"):
        lines.append(f"SOL: {a['sol']}")
    lines.append(f"👤 Ví: {who(a['wallet'])} ({escape(a.get('why') or '')})")
    lines.append(f'<a href="https://solscan.io/tx/{a.get("sig")}">giao dịch</a>')
    if a.get("paper") == "open":
        lines.append("📄 Paper: đã vào lệnh giả $500 (theo dõi 24 giờ trên dashboard)")
    elif a.get("paper") == "no_route":
        lines.append("📄 Paper: Jupiter chưa có route mua coin này")
    return "\n".join(lines)


def is_priority(a: dict) -> bool:
    """A buy / receive / create of a priority group's wallet (a['grp'] = 'group:NAME', set by the VIP stream)."""
    g = str(a.get("grp") or "")
    return g.startswith("group:") and g[6:].upper() in NOTIFY_GROUPS and a.get("kind") in GROUP_KINDS


def rug_dev_check(db_path):
    """wallet, mint -> a reason when the wallet's past coins (as creator or signer, newest 20, this one excluded) were
    mostly rugs: the dev sold and at most RUG_MAX_BUYERS wallets ever bought. Read-only, its own connection."""
    import sqlite3

    def check(wallet: str, mint: str | None):
        db = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=10)
        try:
            rows = db.execute("SELECT buyers, dev_sold FROM nc_coin WHERE mint != ? AND (creator = ? OR mint IN "
                              "(SELECT mint FROM nc_signer WHERE signer = ?)) ORDER BY t_create DESC LIMIT 20",
                              (mint or "", wallet, wallet)).fetchall()
        finally:
            db.close()
        rugs = sum(1 for b, ds in rows if ds and (b or 0) <= RUG_MAX_BUYERS)
        if len(rows) >= RUG_MIN_COINS and rugs >= RUG_MIN_COINS and rugs / len(rows) >= RUG_SHARE:
            return f"{rugs}/{len(rows)} coin trước: tạo xong rút, ≤ {RUG_MAX_BUYERS} người mua"
        return None
    return check


def telegram_sender(token: str, chat_id: str):
    """Plain urllib sender (the watcher runs in a thread). The token is never logged."""
    def send(text: str) -> bool:
        body = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                           "disable_web_page_preview": True}).encode()
        try:
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                                         headers={"Content-Type": "application/json"})
            return bool(json.loads(urllib.request.urlopen(req, timeout=20).read()).get("ok"))
        except Exception:                                    # never echo the URL (it holds the token)
            return False
    return send
