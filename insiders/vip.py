"""Real-time watch of the special wallets (research only, read-only): the 45 wallets that HELD the channel's coins
>= 10 minutes and the personal wallets they moved SOL / tokens to.

One WebSocket to the public Solana RPC with a logsSubscribe (mentions = the wallet) per wallet: a transaction is
pushed within seconds, fetched with getTransaction and analysed. Every trade or transfer >= MIN_SOL (buy, sell,
tokens sent / received valued at a Jupiter quote, SOL sent or received) is an alert of level 'vip', pushed at once
(Telegram when configured). A wallet one of them sends >= MIN_SOL to (a person, not an exchange) joins the list
for 7 days and is subscribed live: the group switching to a new wallet stays in view."""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections import deque

from insiders.pairs import tiers as pair_tiers, win_counts
from insiders.scan import KNOWN_LABELS, on_curve
from insiders import watch as W
from insiders.watch import MIN_SOL, STABLES, WSOL, Rpc, analyse

import re as _re

_HELIUS = os.environ.get("HELIUS_API_KEY") or ""
# with a Helius key (set on the server only, never sent to the page) the stream and the RPC go through Helius:
# many more live subscriptions and a far higher request rate than the public endpoint
RPC_URL = f"https://mainnet.helius-rpc.com/?api-key={_HELIUS}" if _HELIUS else None
WS_URL = os.environ.get("INSIDER_WS") or (f"wss://mainnet.helius-rpc.com/?api-key={_HELIUS}" if _HELIUS
                                          else "wss://api.mainnet-beta.solana.com")
PROVIDER = "helius" if _HELIUS else "public"


def redact(text: str) -> str:
    """Never let a key reach a status line, the page or a log."""
    return _re.sub(r"api-key=[^&\s'\"]+", "api-key=REDACTED", str(text))


def _rpc(gap_s: float):
    return Rpc(url=RPC_URL, gap_s=gap_s) if RPC_URL else Rpc(gap_s=gap_s)
# A group's wallets lie still for weeks between two launches, and waking up is the signal: links confirmed in the
# history never expire (only a bot leaves), wallets adopted live stay CHILD_TTL_S after they last moved.
CHILD_TTL_S = int(float(os.environ.get("INSIDER_CHILD_TTL_DAYS") or 30) * 86400)
STRONG_WINDOW_S = int(os.environ.get("INSIDER_STRONG_WINDOW_S") or 86400)   # >= 2 families inside this (blockTime)
STRONG_REPEAT_S = 86400          # a coin can be STRONG again a day later
WORKERS = 3
QUEUE_MAX = 2000
SILENT_S = 120                   # no message at all for this long: the socket is dead, reconnect
SWEEP_S = 600                    # expired children are unsubscribed this often
SUB_GAP_S = float(os.environ.get("INSIDER_SUB_GAP_S") or (0.02 if _HELIUS else 0.3))   # public RPC refuses bursts (1013)
SUB_BATCH = 25                   # subscriptions sent between two reads: replies (and pongs) are read while subscribing
LIMITED_BACKOFF_S = 45.0
ADOPT_MIN_SOL = float(os.environ.get("INSIDER_ADOPT_MIN_SOL") or 0.5)   # a new wallet funded with this joins
MAX_WALLETS = int(os.environ.get("INSIDER_MAX_WALLETS") or (1000 if _HELIUS else 300))
# Parents / children are only followed while they hold CHILD_MIN_SOL (balances re-read every BAL_EVERY_S): the others
# stay known (up to MAX_CHILDREN) and come back on their own once funded again. The base list is always followed.
CHILD_MIN_SOL = float(os.environ.get("INSIDER_CHILD_MIN_SOL") or 1)
# Balance is not the only gate: a parent / child under CHILD_MIN_SOL is still followed when its evidence rank
# (track.rank_children: funding link, early buys, buys next to group wallets, freshness) reaches RANK_FOLLOW_MIN,
# at most LOW_BAL_SLOTS such wallets (the Helius cost stays bounded).
RANK_FOLLOW_MIN = float(os.environ.get("INSIDER_RANK_FOLLOW_MIN") or 0.45)
LOW_BAL_SLOTS = int(os.environ.get("INSIDER_LOW_BAL_SLOTS") or 150)
# Tokens moved between a listed wallet and another wallet are kept only when worth this much (DexScreener / Jupiter
# price): spam airdrops and dust have no market or almost no value.
TOKEN_FLOW_MIN_USD = float(os.environ.get("INSIDER_TOKEN_FLOW_MIN_USD") or 50)
PRICE_TTL_S = 120
# Groups watched for the "whole group buys" and "buy then move away" patterns (a project that lasts, not a quick rug)
COHORT_GROUPS = [g.strip().upper() for g in (os.environ.get("INSIDER_COHORT_GROUPS") or "STANK").split(",") if g.strip()]
COHORT_MIN = int(os.environ.get("INSIDER_COHORT_MIN") or 3)          # wallets of one group on one coin
COHORT_WINDOW_S = int(os.environ.get("INSIDER_COHORT_WINDOW_S") or 600)
BUYSEND_WINDOW_S = 1800                                              # tokens moved this soon after the buy
BUYSEND_MIN_USD = float(os.environ.get("INSIDER_BUYSEND_MIN_USD") or 200)
BAL_EVERY_S = int(os.environ.get("INSIDER_BAL_EVERY_S") or 300)
MAX_CHILDREN = int(os.environ.get("INSIDER_MAX_CHILDREN") or 5000)
WS_MAX = int(os.environ.get("INSIDER_WS_MAX") or (1000 if _HELIUS else 90))   # live on the socket; the rest polled
POLL_GAP_S = float(os.environ.get("INSIDER_POLL_GAP_S") or (0.05 if _HELIUS else 0.3))  # between two RPC calls
POLL_WORKERS = 3                                                 # transactions found by the poller are read in parallel
QUIET_S = 6 * 3600                                               # a wallet silent this long is polled every QUIET_EVERY rounds
QUIET_EVERY = 4
# "Quét liên tục" (switched from the page): every followed wallet, live on the socket or not, is polled back to back as
# well (a second net for pushes the socket misses), faster, and quiet wallets too. Turns itself off after TURBO_MAX_S.
TURBO_MAX_S = float(os.environ.get("INSIDER_TURBO_MAX_S") or 3 * 3600)
TURBO_GAP_S = 0.025 if _HELIUS else 0.3
PRIO_MAX, PRIO_BACK_S = 45, 1800.0                               # priority groups: own poller (prio_forever)
PRIO_RPC = os.environ.get("INSIDER_PRIO_RPC") or "https://solana-rpc.publicnode.com"
PRIO_GAP_S = float(os.environ.get("INSIDER_PRIO_GAP_S") or (0.05 if _HELIUS else 0.2))
PRIO_EVERY_S = float(os.environ.get("INSIDER_PRIO_EVERY_S") or 15)
POLL_LIMIT = 20                                                  # signatures read per wallet per round
# B2 backfill: after a start, a socket reconnect or a resume (and every CATCHUP_EVERY_S) every wallet on the socket is
# read back to its checkpoint (poll_last), 1000 signatures a page; past the page cap the rest is an explicit gap
# (wallet, before, until) filled later page by page. Nothing is dropped without a record.
CATCHUP_PAGES = int(os.environ.get("INSIDER_CATCHUP_PAGES") or 3)
# one getSignaturesForAddress per socket wallet per round (1000 wallets hourly = 24 000 calls / day); 0 = only after
# a start / reconnect / resume
CATCHUP_EVERY_S = float(os.environ.get("INSIDER_CATCHUP_EVERY_S") or 3600)
GAP_PAGES_PER_ROUND = int(os.environ.get("INSIDER_GAP_PAGES") or 2)
RETRY_MAX = 2000                                                 # transactions not served yet, tried again later
RETRY_TRIES = 5
WS_HANDLED_MAX = 500                                             # per wallet, handled live since its checkpoint
PAGE = 1000
FLOW_MIN_SOL = float(os.environ.get("INSIDER_FLOW_MIN_SOL") or 0.5)          # a SOL move worth recording
ADOPT_IN_MIN_SOL = float(os.environ.get("INSIDER_ADOPT_IN_MIN_SOL") or 1.0)  # a wallet paying a listed one joins too
MAX_FLOWS = 2000
SOL_USD_EVERY_S = 60
BOT_TX_48H = int(os.environ.get("INSIDER_BOT_TX_48H") or 100)   # a wallet with this many transactions in 48 h is a bot
MAX_REMOVED = 600


def vip_list(result: dict, focus: list[str] | None = None) -> dict[str, str]:
    """The followed wallets. focus: only these groups (e.g. ["DEPTH"]); "INSIDERS" = the channel's holders and their
    successors; None or "ALL" = everything."""
    v = result.get("vip") or {}
    out = {}
    if focus and "ALL" not in focus:
        for x in v.get("external", []):
            if (x.get("group") or "").upper() in focus:
                out.setdefault(x["wallet"], f"{x.get('group')} · {x.get('role')}" + (f" · {x['note']}" if x.get("note") else ""))
        if "INSIDERS" not in focus:
            return out
        v = {**v, "external": []}
    for h in v.get("holders", []):
        src = " · last-20 scan" if h.get("source") == "last20" else ""
        held = f"held {h['max_hold_min']:g} min" if h.get("max_hold_min") else "held >= 10 min"
        out[h["wallet"]] = (f"{held} · {h.get('profit_sol', 0):+.0f} SOL on {', '.join(h.get('coins', [])[:3])}{src}"
                            + (f" · {h['note']}" if h.get("note") else ""))
    for x in v.get("external", []):                       # other projects' wallets, given by hand
        out.setdefault(x["wallet"], f"{x.get('group')} · {x.get('role')}" + (f" · {x['note']}" if x.get("note") else ""))
    for s in v.get("successors", []):
        if s.get("kind") == "person" and KNOWN_LABELS.get(s["wallet"], (None, None))[1] not in ("exchange", "fee", "deposit"):
            out.setdefault(s["wallet"], f"received {s.get('sol', 0):.0f} SOL / {s.get('token_tx', 0)} token tx from "
                                        f"{', '.join(f[:6] for f in s.get('from', [])[:3])}")
    return out


def sol_in(tx: dict, wallet: str) -> tuple[float, str | None]:
    """SOL the wallet received in this transaction from a normal wallet (amount, largest sender)."""
    msg = (tx.get("transaction") or {}).get("message") or {}
    ins = list(msg.get("instructions") or [])
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        ins += inner.get("instructions") or []
    got, best = 0, (0, None)
    for i in ins:
        p = i.get("parsed")
        if isinstance(p, dict) and p.get("type") in ("transfer", "createAccount"):
            info = p.get("info") or {}
            if (info.get("destination") or info.get("newAccount")) == wallet and info.get("source") != wallet:
                lam = int(info.get("lamports", 0))
                got += lam
                if lam > best[0]:
                    best = (lam, info.get("source"))
    return got / 1e9, best[1]


def token_counterparty(tx: dict, wallet: str, mint: str, dt: int) -> str | None:
    """The other owner whose balance of `mint` moved the opposite way in this transaction (a token transfer)."""
    meta = tx.get("meta") or {}
    bal: dict[str, int] = {}
    for rows, sign in ((meta.get("preTokenBalances"), -1), (meta.get("postTokenBalances"), 1)):
        for b in rows or []:
            if b.get("mint") == mint and b.get("owner") and b["owner"] != wallet:
                bal[b["owner"]] = bal.get(b["owner"], 0) + sign * int((b.get("uiTokenAmount") or {}).get("amount") or 0)
    best = max(((o, -d if dt > 0 else d) for o, d in bal.items()), key=lambda x: x[1], default=(None, 0))
    return best[0] if best[1] > 0 and on_curve(best[0]) else None


class VipStream:
    def __init__(self, watcher, result: dict, url: str = WS_URL, rpc=None, connect=None, now=time.time, focus=None):
        self.w, self.url, self.now = watcher, url, now
        self.rpc = rpc or _rpc(0.05 if _HELIUS else 0.2)
        self.connect = connect
        self.state = watcher.state.setdefault("vip", {"children": {}, "events": 0})
        self.prio_stat = {"rounds": 0, "wallets": 0, "new": 0, "errors": 0, "overflow": 0, "last": None, "error": None}
        self.focus = [g.strip().upper() for g in (focus or "").split(",") if g.strip()] if isinstance(focus, str) else focus
        self.base = vip_list(result, self.focus)
        self.seen = deque(maxlen=5000)
        self.catchup_due: str | None = "start"                 # B2: read back to the checkpoints at the next round
        self.catchup_ts = 0.0
        self._blk = threading.RLock()                          # gaps / retry list / seen, shared by the threads
        self.bstat = {"catchups": 0, "last_reason": None, "last_at": None, "backfilled": 0, "positions": 0,
                      "errors": 0, "gaps_opened": 0, "gaps_closed": 0, "retried": 0}
        self.stat = {"connected": False, "subscribed": 0, "last_msg": None, "reconnects": 0, "error": None,
                     "pushed": 0, "handled": 0, "missed": 0}
        self.retry_sleep = True
        self.queue: asyncio.Queue | None = None
        self.ws = None
        self.subs: dict[int, str] = {}
        self.result = result
        try:                                                  # main / watch tier of each wallet (signal quality)
            self.tiers = pair_tiers(result, now(), set(KNOWN_LABELS))
            self.wins = dict(win_counts(result, now(), set(KNOWN_LABELS)))
        except Exception:
            self.tiers, self.wins = {}, {}
        v = result.get("vip") or {}
        self.external = {x["wallet"]: x for x in v.get("external", [])}
        self.ws_refused: set[str] = set()
        self.bal_ts, self.ws_dirty = 0.0, False
        self.px: dict[str, tuple] = {}                         # mint -> (time, name / symbol / price facts)
        self.rank: dict[str, dict] = {}                        # evidence rank of parents / children (track.py)
        self.track = None                                      # track.Tracker: events / edges / signals store
        self.sol_usd, self.sol_usd_ts = None, 0.0
        self.pstat = {"rounds": 0, "wallets": 0, "round_s": None, "new": 0, "errors": 0, "last": None}
        self.holders = {h["wallet"] for h in v.get("holders", [])}
        removed = self.state.setdefault("removed", {})
        for a, r in list(removed.items()):                    # dropped only for going quiet (the old 7-day rule): back
            if str(r.get("reason") or "").startswith("hết hạn") and a not in self.base and a not in self.state["children"]:
                del removed[a]
                if r.get("parent"):
                    self.state["children"][a] = {"parent": r["parent"], "since": now(), "sol": None, "dir": "out"}
        if not self.state.get("cascade_restored3"):           # one-off: wallets lost to the cascade fixed in prune_children
            self.state["cascade_restored3"] = True
            to_seed = sum(1 for x in v.get("linked", []) if x.get("parent") in self.base and x["wallet"] not in self.state["children"])
            room = MAX_WALLETS - len(self.base) - len(self.state["children"]) - to_seed
            lost = sorted((a for a, r in removed.items() if r.get("parent") and a not in self.base
                           and a not in self.state["children"]
                           and r.get("reason") in ("ngoài nhóm đang tập trung", "ví nguồn là bot")),
                          key=lambda a: -(removed[a].get("ts") or 0))
            for a in lost[:max(0, room)]:
                r = removed.pop(a)
                self.state["children"][a] = {"parent": r["parent"], "since": now(), "sol": None, "dir": "out"}
        for x in v.get("linked", []):                         # parents / children found in the history (one-off scan)
            a = x["wallet"]
            if x.get("parent") not in self.base:
                continue                                      # linked to a wallet outside the focus
            if a in self.state["children"] and not self.state["children"][a].get("seed"):
                self.state["children"][a].update(parent=x["parent"], sol=x.get("sol"), dir=x.get("dir", "out"), seed=True)
            if a not in self.base and a not in self.state["children"] and a not in removed:
                self.state["children"][a] = {"parent": x["parent"], "since": now(), "sol": x.get("sol"),
                                             "dir": x.get("dir", "out"), "seed": True}
        if self.focus:
            self.prune_children()                             # linked wallets of groups out of the focus leave now
        self.succ_from = {s["wallet"]: s.get("from", []) for s in v.get("successors", [])}
        self._break_parent_cycles()

    def wallets(self) -> dict[str, str]:
        """The base list always first and always whole; live children holding CHILD_MIN_SOL (or not read yet) fill the
        rest up to MAX_WALLETS, history links first, then the richest."""
        rank = self.rank or {}
        score = lambda a: (rank.get(a) or {}).get("score") or 0.0       # noqa: E731
        alive = [(a, v) for a, v in self.state["children"].items() if self._alive(a, v)]
        rich = [(a, v) for a, v in alive if self._rich(v)]
        low = sorted(((a, v) for a, v in alive if not self._rich(v) and score(a) >= RANK_FOLLOW_MIN),
                     key=lambda x: -score(x[0]))[:LOW_BAL_SLOTS]
        kids = sorted(rich + low, key=lambda x: (not x[1].get("seed"), -score(x[0]), -(x[1].get("bal") or 0), -x[1]["since"]))
        kids = kids[:max(0, MAX_WALLETS - len(self.base))]
        rug = self.state.get("rug_devs") or {}                  # owner 2026-11-30: create-and-rug makers are dropped
        return {a: w for a, w in {**self.base, **{a: self._why_kid(v) for a, v in kids}}.items() if a not in rug}

    @staticmethod
    def _rich(v: dict) -> bool:
        return bool(v.get("store")) or v.get("bal") is None or v["bal"] >= CHILD_MIN_SOL   # a token store holds tokens

    def refresh_balances(self, rpc=None, force: bool = False) -> int:
        """Re-read the SOL balance of every known parent / child (100 per call); returns how many changed side."""
        if not force and self.now() - self.bal_ts < BAL_EVERY_S:
            return 0
        rpc = rpc or self.rpc
        kids = self.state["children"]
        addrs = list(kids)
        moved = 0
        for i in range(0, len(addrs), 100):
            part = addrs[i:i + 100]
            try:
                res = rpc("getMultipleAccounts", [part, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}
            except RuntimeError:
                continue
            for a, acc in zip(part, res.get("value") or []):
                v = kids.get(a)
                if v is None:
                    continue
                was = self._rich(v)
                v["bal"] = round(((acc or {}).get("lamports") or 0) / 1e9, 3)
                moved += was != self._rich(v)
        self.bal_ts = self.now()
        if moved:
            self.ws_dirty = True
        return moved

    def ws_diff(self, live: set, pending: set) -> tuple[list, list]:
        """(to subscribe, to unsubscribe) to bring the socket in line with ws_set()."""
        want = set(self.ws_set())
        return [a for a in self.ws_set() if a not in live and a not in pending], [a for a in live if a not in want]

    def _alive(self, a: str, v: dict) -> bool:
        """A history link stays for good; a wallet adopted live stays CHILD_TTL_S after it was added or last moved."""
        if v.get("seed"):
            return True
        seen = (self.state.get("last_seen") or {}).get(a) or 0
        return self.now() - max(v.get("since") or 0, seen) < CHILD_TTL_S

    @staticmethod
    def _why_kid(v: dict) -> str:
        p = (v.get("parent") or "")[:6]
        if v.get("store"):
            return f"ví cất token (nhận từ {p}… ngay sau khi mua)"
        if v.get("bal") is not None and v["bal"] < CHILD_MIN_SOL:
            return f"theo bằng chứng (số dư {v['bal']:g} SOL) · " + ("ví cha" if v.get("dir") == "in" else "ví con") + f" của {p}…"
        if v.get("dir") == "in":
            return f"ví cha của {p}…" + (f" (gửi {v.get('sol')} SOL cho ví đó)" if v.get("sol") else "")
        return f"ví con của {p}…" + (f" (nhận {v.get('sol')} SOL từ ví đó)" if v.get("sol") else "")

    def family(self, wallet: str) -> str:
        """One vote per person: a child counts as its root parent, a successor as the holder that funded it, and every
        wallet of one external project (DEPTH, VALENTINO ...) as that project."""
        seen = set()
        kids = self.state.get("children", {})
        while wallet in kids and wallet not in seen:
            seen.add(wallet)
            wallet = (kids.get(wallet) or {}).get("parent")
        if wallet in self.external:
            return "group:" + (self.external[wallet].get("group") or "?")
        for s in (self.result.get("vip") or {}).get("successors", []):
            if s["wallet"] == wallet and s.get("from"):
                return sorted(s["from"])[0]
        return wallet

    def ws_set(self) -> list[str]:
        """Wallets on the socket: the most recently active first (base list, then linked wallets), at most WS_MAX;
        every other followed wallet is polled."""
        seen = self.state.get("last_seen", {})
        ws = self.wallets()
        try:
            bots = set(self.w.bots())                      # snipers trade all day: they must not take every live slot
        except Exception:
            bots = set()
        base = sorted((a for a in ws if a in self.base), key=lambda a: (a in bots, -(seen.get(a) or 0)))
        kids = sorted((a for a in ws if a not in self.base), key=lambda a: a in bots)
        prio = set(self.prio_set())                        # the owner's priority groups never lose their live slot
        return [a for a in sorted(base + kids, key=lambda a: a not in prio) if a not in self.ws_refused][:WS_MAX]

    def prio_set(self) -> list[str]:
        """Followed wallets of the priority groups (watch.NOTIFY_GROUPS): listed ones, then the newest they funded."""
        ws, kids = self.wallets(), self.state.get("children", {})
        mine = [a for a in ws if (g := self.family(a)).startswith("group:") and g[6:].upper() in W.NOTIFY_GROUPS]
        return sorted(mine, key=lambda a: (a not in self.base, -((kids.get(a) or {}).get("since") or 0)))[:PRIO_MAX]

    def prio_round(self, rpc, last: dict) -> int:
        """One pass over prio_set(), apart from the general poller and its backlog: what is new since the last pass (a
        wallet seen for the first time: its last PRIO_BACK_S) goes to handle(), which drops what the socket already had."""
        n = 0
        for a in self.prio_set():
            try:
                sigs = rpc("getSignaturesForAddress", [a, {"limit": POLL_LIMIT}]) or []
            except Exception as e:
                self.prio_stat.update(errors=self.prio_stat["errors"] + 1, error=redact(type(e).__name__ + ": " + str(e)[:60]))
                continue
            prev, fresh = last.get(a), []
            for x in sigs:
                if x["signature"] == prev or (prev is None and self.now() - (x.get("blockTime") or 0) > PRIO_BACK_S):
                    break
                if x.get("err") is None:
                    fresh.append(x["signature"])
            if prev is not None and len(fresh) >= POLL_LIMIT:
                self.prio_stat["overflow"] += 1                # more than one page since the last pass
            new = [s for s in reversed(fresh) if s not in self.seen]
            self._run_items([(a, s, self.now(), "prio", rpc) for s in new])
            n += len(new)
            if sigs:
                last[a] = sigs[0]["signature"]
        self.prio_stat.update(rounds=self.prio_stat["rounds"] + 1, new=self.prio_stat["new"] + n, last=self.now(),
                              wallets=len(self.prio_set()))
        return n

    def prio_forever(self, stop: threading.Event) -> None:
        # no Helius: an endpoint of its own (28 wallets in 10 s; 210 s on the main public one, shared with everything else)
        rpc, last = (_rpc(PRIO_GAP_S) if RPC_URL else Rpc(url=PRIO_RPC, gap_s=PRIO_GAP_S)), {}
        while not stop.is_set():
            t0 = time.monotonic()
            try:
                if not self.paused():
                    self.prio_round(rpc, last)
                    self.prio_stat["round_s"] = round(time.monotonic() - t0, 1)
            except Exception as e:                             # the loop never dies
                self.prio_stat["error"] = redact(f"{type(e).__name__}: {str(e)[:60]}")
            stop.wait(max(1.0, PRIO_EVERY_S - (time.monotonic() - t0)))

    def group(self, wallet: str) -> str:
        """Display group. Parent links are walked, not recursed: a pruned wallet that is later funded by its own
        child points back at it, and the recursive form blew the stack on every /api/insiders status (Render 502)."""
        seen, prefix = set(), ""
        while wallet not in seen:
            seen.add(wallet)
            if wallet in self.external:
                return prefix + (self.external[wallet].get("group") or "KHÁC")
            if wallet in self.base:
                return prefix + "INSIDERS"
            parent = (self.state.get("children", {}).get(wallet) or {}).get("parent")
            if not parent or parent == wallet:
                return prefix + "KHÁC"
            prefix += "LIÊN KẾT "
            wallet = parent
        return "KHÁC"

    def role(self, wallet: str) -> str:
        if wallet in self.external:
            return "external"
        if wallet in self.holders:
            return "holder"
        if wallet in self.succ_from:
            return "successor"
        return "child" if wallet in self.state.get("children", {}) else "other"

    def info(self, wallet: str) -> dict:
        """Display facts of one listed wallet: role, tier, winning coins, family root and direct parent."""
        kid = self.state.get("children", {}).get(wallet) or {}
        ext = self.external.get(wallet) or {}
        return {"role": self.role(wallet), "group": self.group(wallet), "role_note": ext.get("role"), "dir": kid.get("dir"),
                "tier": self.tier(wallet), "wins": self.wins.get(wallet, 0),
                "family": self.family(wallet), "parent": kid.get("parent") or (sorted(self.succ_from.get(wallet) or [None])[0]),
                "funded_sol": kid.get("sol"), "since": kid.get("since"), "bal": kid.get("bal"),
                "rank": {k: (self.rank.get(wallet) or {}).get(k) for k in ("score", "why", "certainty")} if self.rank.get(wallet) else None}

    def tier(self, wallet: str) -> str:
        """The wallet's own tier, else its family's (a child / successor inherits from where its money came)."""
        return self.tiers.get(wallet) or self.tiers.get(self.family(wallet)) or "none"

    def _remove(self, a: str, reason: str, parent: str | None = None) -> None:
        rm = self.state.setdefault("removed", {})
        rm[a] = {"reason": reason, "ts": self.now(), "parent": parent}
        if len(rm) > MAX_REMOVED:
            for k in sorted(rm, key=lambda k: rm[k]["ts"])[:len(rm) - MAX_REMOVED]:
                del rm[k]

    def _break_parent_cycles(self) -> None:
        """Drop the parent edge that closes a loop (a wallet re-adopted under its own descendant)."""
        kids = self.state.get("children") or {}
        for start in list(kids):
            seen = []
            w = start
            while w in kids and w not in seen:
                seen.append(w)
                nxt = (kids.get(w) or {}).get("parent")
                if nxt in seen:
                    kids[w]["parent"] = None
                    break
                w = nxt

    def _link_would_cycle(self, parent: str, child: str) -> bool:
        """True when `child` already sits on `parent`'s ancestor chain (the new link would loop)."""
        seen = set()
        w = parent
        kids = self.state.get("children") or {}
        while w and w not in seen:
            if w == child:
                return True
            seen.add(w)
            w = (kids.get(w) or {}).get("parent") if w in kids else None
        return False

    def prune_children(self) -> list[str]:
        """Drop linked wallets that went quiet for 7 days, that turned out to be bots, or whose source is a bot;
        returns them (to unsubscribe). Bots are remembered and never added again."""
        try:
            bots = set(self.w.bots())
        except Exception:
            bots = set()
        gone = []
        kids = self.state["children"]
        others = set(vip_list(self.result)) - set(self.base)  # the wallets of the groups out of focus

        def root(a):                                          # follow the parents up to a base wallet (or not)
            seen = set()
            while a in kids and a not in seen:
                seen.add(a)
                a = kids[a].get("parent")
            return a
        for a, v in list(self.state["children"].items()):
            if self.focus and "ALL" not in self.focus and root(a) in others:
                self._remove(a, "ngoài nhóm đang tập trung", v.get("parent"))
            elif a in bots:
                self._remove(a, "bot (giao dịch rất nhiều coin mỗi ngày)", v.get("parent"))
            elif v.get("parent") in bots and v.get("parent") not in self.base:
                self._remove(a, "ví nguồn là bot", v.get("parent"))
            elif not self._alive(a, v):
                self._remove(a, f"hết hạn ({CHILD_TTL_S // 86400} ngày không hoạt động)", v.get("parent"))
            else:
                continue
            del self.state["children"][a]
            gone.append(a)
        self._reparent({a: (self.state["removed"][a] or {}).get("parent") for a in gone})
        return gone

    def _reparent(self, left: dict) -> None:
        """Children of wallets that left hang on the nearest parent still there: the chain to the group stays whole."""
        for v in self.state["children"].values():
            seen = set()
            while v.get("parent") in left and v["parent"] not in seen:
                seen.add(v["parent"])
                v["parent"] = left[v["parent"]]

    def looks_like_bot(self, a: str) -> bool:
        """Quick check before following a wallet: BOT_TX_48H transactions inside 48 h is a bot / a service."""
        try:
            sigs = self.rpc("getSignaturesForAddress", [a, {"limit": BOT_TX_48H}]) or []
        except Exception:
            return False                                       # cannot tell: follow it, the prune catches a bot later
        return len(sigs) >= BOT_TX_48H and (sigs[-1].get("blockTime") or 0) > self.now() - 48 * 3600

    # ---------------------------------------------------------------- analysis of one pushed transaction
    def handle(self, wallet: str, sig: str, observed: float | None = None, source: str = "poll", rpc=None) -> list[dict]:
        with self._blk:                                       # socket worker and backfill can race on one signature
            if sig in self.seen:
                return []
            self.seen.append(sig)
        observed = observed or self.now()
        tx = None
        for k in range(4):                    # just after confirmation the node may not serve it yet / be busy
            try:
                tx = (rpc or self.rpc)("getTransaction", [sig, {"encoding": "jsonParsed", "commitment": "confirmed",
                                                       "maxSupportedTransactionVersion": 1}])
            except RuntimeError:
                tx = None
            if tx:
                break
            time.sleep(1.5 * (k + 1)) if self.retry_sleep else None
        self.stat["handled" if tx else "missed"] = self.stat.get("handled" if tx else "missed", 0) + 1
        if not tx:
            self._retry_later(wallet, sig, source)
            return []
        if source == "ws":                                    # handled live: the next catch-up does not read it again
            with self._blk:
                h = self.state.setdefault("ws_handled", {}).setdefault(wallet, [])
                h.append(sig)
                del h[:-WS_HANDLED_MAX]
        why = self.wallets().get(wallet, "special wallet")
        self.state.setdefault("last_seen", {})[wallet] = tx.get("blockTime")
        out = []
        evs = analyse(tx, wallet)
        self._track(tx, wallet, evs, observed, source)
        for ev in evs:
            with self.w.lock:
                self.w._ledger(ev, why)
            if ev.get("mint") and ev["kind"] != "FUND":
                self._coin_facts(ev["mint"])
            if ev["kind"] in ("BUY", "CREATE") and ev.get("mint"):
                g = self._group_buy(ev, why)
                if g:
                    out.append(g)
            elif ev["kind"] == "SEND" and ev.get("mint"):
                g = self._buy_send(tx, ev, why)
                if g:
                    out.append(g)
            if ev["kind"] == "FUND" and (ev.get("sol") or 0) >= ADOPT_MIN_SOL:
                self._adopt(ev["to"], wallet, ev["sol"])          # followed from 0.5 SOL, alerted from MIN_SOL
            sol = ev.get("sol") or 0
            if ev["kind"] in ("RECEIVE", "SEND") and ev.get("mint") and not sol:
                v = self.w._value_sol(ev["mint"], ev.get("tokens") or 0)
                sol = round(v, 3) if v else 0
            grp = self.family(wallet)
            prio = grp.startswith("group:") and grp[6:].upper() in W.NOTIFY_GROUPS
            if sol < (W.GROUP_MIN_SOL if prio else MIN_SOL) and ev["kind"] != "CREATE" \
                    and not (W.is_key({**ev, "wallet": wallet}) and ev["kind"] in ("SELL", "SEND")):
                # a listed wallet creating a coin, a key wallet leaving one: always
                continue
            a = {**ev, "sol": sol, "why": why, "level": "vip"}
            if ev.get("mint"):
                info = self.w._meta(ev["mint"])
                a.update({k: info.get(k) for k in ("name", "symbol", "mcap", "chart")})
                if info.get("created_ts"):
                    a["age_h"] = round(max(0.0, self.now() - info["created_ts"]) / 3600, 2)
            out.append(a)
            if ev["kind"] in ("BUY", "RECEIVE", "CREATE") and ev.get("mint"):
                with self.w.lock:
                    self.w._qualify(a)                       # the coin gets its tab
                strong = self._together(ev["mint"], wallet, a, tx.get("blockTime"))
                sh = getattr(self.w, "shadow", None)
                if sh is not None and ev["mint"] not in STABLES and ev["mint"] != WSOL:
                    sh.signal("single", ev["mint"], wallet, tx.get("blockTime"), sol, self.tier(wallet), self.family(wallet))
                    if strong:
                        best = min((self.tier(x) for x in strong.get("holders", [])), key=["main", "watch", "none"].index)
                        sh.signal("strong", ev["mint"], wallet, tx.get("blockTime"), sol, best, self.family(wallet))
                if strong:
                    out.append(strong)
        got, frm = sol_in(tx, wallet)
        moved = any(e["kind"] in ("SELL", "SEND", "FUND") for e in evs)   # the SOL is a sale's proceeds: said already
        self._flows(tx, wallet, evs, got, frm, moved)
        if got >= MIN_SOL and not moved and frm not in self.wallets():
            out.append({"ts": tx.get("blockTime"), "sig": sig, "wallet": wallet, "kind": "SOL_IN", "from": frm,
                        "sol": round(got, 3), "why": why, "level": "vip"})
        if got >= ADOPT_IN_MIN_SOL and not moved and frm and frm not in self.wallets():
            self._adopt(frm, wallet, round(got, 3), direction="in")         # whoever pays a listed wallet is followed too
        if out:
            for x in out:
                if x.get("wallet"):
                    x.setdefault("grp", self.family(x["wallet"]))
            self._track_signals(out)
            with self.w.lock:
                self.w.state["alerts"] = (out[::-1] + self.w.state["alerts"])[:600]
                self.state["events"] = self.state.get("events", 0) + len(out)
            self.w.save()
            self.w._send(out)
        return out

    def _track(self, tx: dict, wallet: str, evs: list, observed: float, source: str) -> None:
        """Normalised events + funding / transfer edges into the tracking store (never blocks the alert path)."""
        t = self.track
        if t is None:
            return
        try:
            from insiders.track import PARSER_VERSION, sol_and_token_in
            keys = [k.get("pubkey") if isinstance(k, dict) else k for k in
                    ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []]
            for ev in evs:
                if ev["kind"] == "FUND":
                    t.s.add_edge(wallet, ev["to"], "SOL", ev.get("sol") or 0, ev.get("ts"), ev.get("sig"), "fund")
                    continue
                t.s.add_event({**ev, "slot": tx.get("slot"), "source": source, "observed_at": observed,
                               "parsed_at": self.now(), "signer": bool(keys) and keys[0] == wallet,
                               "confidence": "high" if ev["kind"] in ("BUY", "SELL", "CREATE") else "medium",
                               "parser": PARSER_VERSION})
            for src, asset, amt in sol_and_token_in(tx, wallet):
                if on_curve(src) and (asset != "SOL" or amt >= FLOW_MIN_SOL):
                    t.s.add_edge(src, wallet, asset, amt, tx.get("blockTime"),
                                 ((tx.get("transaction") or {}).get("signatures") or [None])[0], "fund" if asset == "SOL" else "token")
        except Exception as e:                                # the store is a record: never stop the stream
            self.stat["error"] = redact(f"track: {type(e).__name__}")

    def _track_signals(self, out: list[dict]) -> None:
        t = self.track
        if t is None:
            return
        for a in out:
            if a.get("kind") in ("GROUPBUY", "BUYSEND", "VIPSTRONG", "CREATE", "BUY") and a.get("mint"):
                try:
                    ws = a.get("holders") or [a.get("wallet")]
                    t.record_signal(a["kind"], a["mint"], [w for w in ws if w], a.get("ts"),
                                    {"sig": a.get("sig"), "sol": a.get("sol"), "group": a.get("group") or self.group(a.get("wallet") or ""),
                                     "n_wallets": a.get("n_wallets"), "to": a.get("to"), "usd": a.get("usd")},
                                    dedup=f"{a['kind']}|{a['mint']}|{a.get('sig')}")
                except Exception as e:
                    self.stat["error"] = redact(f"track: {type(e).__name__}")

    def _cohort(self, wallet: str) -> str | None:
        fam = self.family(wallet)
        return fam[6:] if fam.startswith("group:") and fam[6:].upper() in COHORT_GROUPS else None

    def _group_buy(self, ev: dict, why: str) -> dict | None:
        """>= COHORT_MIN wallets of one watched group bought / created the same coin within COHORT_WINDOW_S: once a day."""
        grp = self._cohort(ev["wallet"])
        if not grp:
            return None
        ts, mint = ev.get("ts") or self.now(), ev["mint"]
        with self.w.lock:
            c = (self.w.state.get("coins") or {}).get(mint) or {}
            members, spent = [], 0.0
            for w, x in (c.get("wallets") or {}).items():
                hits = [t for t in x.get("trades") or [] if t[1] in ("BUY", "CREATE") and abs((t[0] or 0) - ts) <= COHORT_WINDOW_S]
                if hits and self._cohort(w) == grp:
                    members.append(w)
                    spent += sum(t[2] or 0 for t in hits)
            done = self.state.setdefault("cohort_done", {})
            for k in [k for k, t in done.items() if ts - t >= STRONG_REPEAT_S]:
                del done[k]
            key = f"{mint}|{grp}"
            if len(members) < COHORT_MIN or key in done:
                return None
            done[key] = ts
            c["strong"] = True                                 # the coin box is marked on the board
        info = self._coin_px(mint)
        a = {**ev, "kind": "GROUPBUY", "level": "vipstrong", "group": grp, "n_wallets": len(members),
             "holders": sorted(members)[:10], "sol": round(spent, 3), "why": why,
             **{k: info.get(k) for k in ("name", "symbol", "mcap", "chart")}}
        with self.w.lock:
            self.w._qualify(a)
        return a

    def _buy_send(self, tx: dict, ev: dict, why: str) -> dict | None:
        """A group wallet moved away the tokens of a coin it bought within BUYSEND_WINDOW_S, worth >= BUYSEND_MIN_USD:
        alert, and the recipient is followed as the group's token store (whatever its SOL balance)."""
        wallet, mint, ts = ev["wallet"], ev["mint"], ev.get("ts") or self.now()
        if not self._cohort(wallet):
            return None
        with self.w.lock:
            x = (((self.w.state.get("coins") or {}).get(mint) or {}).get("wallets") or {}).get(wallet) or {}
            bought = any(t[1] in ("BUY", "CREATE") and 0 <= ts - (t[0] or 0) <= BUYSEND_WINDOW_S for t in x.get("trades") or [])
        if not bought:
            return None
        to = token_counterparty(tx, wallet, mint, -(ev.get("tokens") or 0))
        r = {"mint": mint, "tokens": ev.get("tokens") or 0}
        self._token_value(r)
        if not to or (r.get("usd") or 0) < BUYSEND_MIN_USD:
            return None
        if to not in self.wallets() and to not in self.state["children"]:
            self._adopt(to, wallet, None)
        kid = self.state["children"].get(to)
        if kid is not None:
            kid["store"] = mint
            self.ws_dirty = True
        return {**ev, "kind": "BUYSEND", "level": "vip", "to": to, "usd": r["usd"], "ui": r.get("ui"),
                "symbol": r.get("symbol"), "name": r.get("name"), "why": why,
                "sol": round(r["usd"] / self.sol_usd, 3) if self.sol_usd else 0}

    def _coin_px(self, mint: str) -> dict:
        hit = self.px.get(mint)
        if hit and self.now() - hit[0] < PRICE_TTL_S:
            return hit[1]
        try:
            info = self.w._meta(mint) or {}
        except Exception:
            info = {}
        self.px[mint] = (self.now(), info)
        if len(self.px) > 2000:
            for k in sorted(self.px, key=lambda k: self.px[k][0])[:500]:
                del self.px[k]
        return info

    def _token_value(self, r: dict) -> bool:
        """Name, symbol and USD value of a token transfer row; False when it is worth < TOKEN_FLOW_MIN_USD or has no
        price at all (spam / dust)."""
        info = self._coin_px(r["mint"])
        dec = ((self.w.state.get("supply") or {}).get(r["mint"]) or {}).get("decimals")
        px = info.get("price_usd")
        if dec is None or not px:
            return False
        ui = (r.get("tokens") or 0) / 10 ** dec
        r.update(ui=ui, usd=round(ui * float(px), 2), symbol=info.get("symbol"), name=info.get("name"))
        return r["usd"] >= TOKEN_FLOW_MIN_USD

    def _flows(self, tx: dict, wallet: str, evs: list, got: float, frm: str | None, moved: bool) -> None:
        """Money and tokens between a listed wallet and other wallets (who paid it, whom it paid), for the trace."""
        ts, sig = tx.get("blockTime"), ((tx.get("transaction") or {}).get("signatures") or [None])[0]
        rows = []
        for ev in evs:
            if ev["kind"] == "FUND" and (ev.get("sol") or 0) >= FLOW_MIN_SOL:
                rows.append({"dir": "out", "other": ev.get("to"), "sol": ev.get("sol"), "mint": None, "tokens": None})
            elif ev["kind"] in ("SEND", "RECEIVE") and ev.get("mint"):
                dt = ev.get("tokens") or 0
                other = token_counterparty(tx, wallet, ev["mint"], dt if ev["kind"] == "RECEIVE" else -dt)
                if other:                                     # tokens via a pool / route are trades, not transfers
                    rows.append({"dir": "in" if ev["kind"] == "RECEIVE" else "out", "other": other, "sol": None,
                                 "mint": ev["mint"], "tokens": dt})
        if got >= FLOW_MIN_SOL and not moved and frm and on_curve(frm):
            rows.append({"dir": "in", "other": frm, "sol": round(got, 3), "mint": None, "tokens": None})
        rows = [r for r in rows if not r.get("mint") or self._token_value(r)]
        if not rows:
            return
        listed = self.wallets()
        for r in rows:
            r.update(ts=ts, sig=sig, wallet=wallet, listed_other=bool(r["other"] and r["other"] in listed),
                     label=KNOWN_LABELS.get(r["other"] or "", (None, None))[0])
        with self.w.lock:
            fl = self.w.state.setdefault("flows", [])
            known = {(f["sig"], f["wallet"], f["dir"], f.get("mint")) for f in fl[:200]}
            new = [r for r in rows if (r["sig"], r["wallet"], r["dir"], r.get("mint")) not in known]
            self.w.state["flows"] = (new[::-1] + fl)[:MAX_FLOWS]

    def _together(self, mint: str, wallet: str, a: dict, ts: float | None = None) -> dict | None:
        """>= 2 different special-wallet FAMILIES bought / received the same coin (>= MIN_SOL each) within
        STRONG_WINDOW_S of chain time (blockTime): a 'vipstrong' alert (Telegram + the paper trade). A parent and its
        children, or a holder and its successors, are one vote. The same coin can be STRONG again after a day."""
        ts = ts or self.now()
        by = self.state.setdefault("by_mint", {})
        seen = by.setdefault(mint, {})
        seen[wallet] = max(ts, seen.get(wallet, 0))
        for m in list(by):
            by[m] = {w: t for w, t in by[m].items() if ts - t < STRONG_WINDOW_S}
            if not by[m]:
                del by[m]
        done = self.state.setdefault("strong_done", {})
        for m in [m for m, t in done.items() if ts - t >= STRONG_REPEAT_S]:
            del done[m]
        fams = {self.family(w) for w in by.get(mint, {})}
        if len(fams) < 2 or mint in done:
            return None
        done[mint] = ts
        s = {**a, "kind": "VIPSTRONG", "level": "vipstrong", "n_wallets": len(by[mint]), "n_families": len(fams),
             "holders": sorted(by[mint])[:10], "why": "≥ 2 special wallet families on this coin"}
        paper = getattr(self.w, "paper", None)
        if paper:
            p = paper.open(s)
            if p:
                s["paper"] = p["status"]
        return s

    def _coin_facts(self, mint: str) -> None:
        """Supply / decimals (for the market cap) and name / creation (for the age) of a coin, once."""
        sup = self.w.state.setdefault("supply", {})
        if mint not in sup:
            try:
                v = (self.rpc("getTokenSupply", [mint]) or {}).get("value") or {}
                sup[mint] = {"ui": float(v.get("uiAmountString") or 0), "decimals": int(v.get("decimals") or 0)}
            except Exception:                                 # facts are a nicety: never block the alert
                pass
        if mint not in self.w.state.get("meta", {}):
            self.w._meta(mint)

    def _adopt(self, to: str, parent: str, sol: float, direction: str = "out") -> None:
        kind = KNOWN_LABELS.get(to, (None, None))[1]
        if kind in ("exchange", "fee", "deposit") or not on_curve(to) or to in self.base:
            return
        try:
            if parent in self.w.bots():                       # a sniper's fresh wallets are not insiders: not followed
                return
        except Exception:
            pass
        if (self.state.get("removed") or {}).get(to, {}).get("reason", "").startswith("bot"):
            return                                            # found to be a bot before: never again
        if to not in self.state["children"] and self.looks_like_bot(to):
            self._remove(to, "bot (≥ %d giao dịch trong 48 giờ)" % BOT_TX_48H, parent)
            return
        if to not in self.state["children"]:
            if self._link_would_cycle(parent, to):
                return                                            # its own child still points up at it: don't close the loop
            self.prune_children()
            kids = self.state["children"]
            if len(kids) >= MAX_CHILDREN:                              # full: the longest-quiet live adoption makes room
                seen_at = self.state.get("last_seen") or {}
                live = [a for a in kids if not kids[a].get("seed")]
                if not live:
                    return                                             # only history links left: they all stay
                oldest = min(live, key=lambda a: max(kids[a]["since"], seen_at.get(a) or 0))
                self._remove(oldest, "hết chỗ", kids[oldest].get("parent"))
                self._reparent({oldest: kids[oldest].get("parent")})
                del kids[oldest]
                if self.ws is not None and self.queue is not None:
                    self.queue.put_nowait(("unsubscribe", oldest))
            self.state["children"][to] = {"parent": parent, "since": self.now(), "sol": sol, "dir": direction}
            if self.ws is not None and self.queue is not None and len(self.subs) < WS_MAX:
                self.queue.put_nowait(("subscribe", to))                  # else the poller picks it up

    # ---------------------------------------------------------------- websocket loop
    async def _subscribe(self, ws, addr: str, req_id: int) -> None:
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": "logsSubscribe",
                                  "params": [{"mentions": [addr]}, {"commitment": "confirmed"}]}))

    async def run(self, stop: threading.Event) -> None:
        import websockets
        connect = self.connect or (lambda: websockets.connect(self.url, max_size=2 ** 22, ping_interval=20,
                                                               ping_timeout=30, max_queue=4096))
        backoff = 1.0
        work: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)      # (wallet, signature) for the workers
        queued: set[str] = set()

        async def worker():
            while True:
                addr, sig, seen_at = await work.get()
                try:
                    await asyncio.to_thread(self.handle, addr, sig, seen_at, "ws")
                except Exception as e:                               # one bad transaction never stops the stream
                    self.stat["error"] = f"handle: {type(e).__name__}"
                    self._retry_later(addr, sig, "ws")               # and is tried again, never silently lost
                finally:
                    queued.discard(sig)
                    work.task_done()

        workers = [asyncio.create_task(worker()) for _ in range(WORKERS)]
        while not stop.is_set():
            if self.paused():                                 # "Tạm dừng": socket closed, no Helius traffic
                self.stat["connected"], self.ws, self.subs = False, None, {}
                self.stat["subscribed"] = 0
                await asyncio.sleep(2)
                continue
            pending: dict[int, str] = {}
            try:
                async with connect() as ws:
                    self.ws, self.queue, self.subs = ws, asyncio.Queue(), {}
                    for addr in self.ws_set():                                # sent in batches by the loop below,
                        self.queue.put_nowait(("subscribe", addr))            # reading replies in between
                    self.stat.update(connected=True, error=None)
                    backoff, nxt = 1.0, 1
                    heard, swept = time.monotonic(), time.monotonic()
                    while not stop.is_set() and not self.paused():   # leaving closes the socket
                        sent = 0
                        while not self.queue.empty() and sent < SUB_BATCH:
                            sent += 1
                            op, addr = self.queue.get_nowait()
                            if op == "unsubscribe":
                                sid = next((s for s, a in self.subs.items() if a == addr), None)
                                if sid is not None:
                                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": nxt, "method": "logsUnsubscribe",
                                                              "params": [sid]}))
                                    self.subs.pop(sid, None)
                                    self.stat["subscribed"] = len(self.subs)
                            else:
                                pending[nxt] = addr
                                await self._subscribe(ws, addr, nxt)
                                await asyncio.sleep(SUB_GAP_S)
                            nxt += 1
                        if self.ws_dirty or time.monotonic() - swept > SWEEP_S:   # expired / emptied wallets leave the
                            swept, self.ws_dirty = time.monotonic(), False        # socket, funded ones join it
                            for addr in self.prune_children():
                                self.queue.put_nowait(("unsubscribe", addr))
                            add, drop = self.ws_diff(set(self.subs.values()), set(pending.values()))
                            for addr in drop:
                                self.queue.put_nowait(("unsubscribe", addr))
                            for addr in add[:max(0, WS_MAX - len(self.subs))]:
                                self.queue.put_nowait(("subscribe", addr))
                        try:
                            raw = await asyncio.wait_for(ws.recv(), 0.2 if not self.queue.empty() else 5)
                        except asyncio.TimeoutError:
                            if time.monotonic() - heard > SILENT_S:
                                raise ConnectionError(f"silent for {SILENT_S} s") from None
                            continue
                        heard = time.monotonic()
                        self.stat["last_msg"] = self.now()
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            self.stat["bad_json"] = self.stat.get("bad_json", 0) + 1
                            continue
                        if not isinstance(msg, dict):
                            continue
                        if "error" in msg:                                   # a refused subscribe: poll that wallet
                            addr = pending.pop(msg.get("id"), None)
                            self.stat["sub_errors"] = self.stat.get("sub_errors", 0) + 1
                            if addr:
                                self.ws_refused.add(addr)
                            continue
                        if msg.get("id") in pending:                         # subscription confirmed
                            addr = pending.pop(msg["id"])
                            if msg.get("result") is not None:
                                self.subs[msg["result"]] = addr
                            self.stat["subscribed"] = len(self.subs)
                            continue
                        prm = msg.get("params") or {}
                        val = ((prm.get("result") or {}).get("value") or {})
                        addr = self.subs.get(prm.get("subscription"))
                        sig = val.get("signature")
                        if addr and sig and val.get("err") is None and sig not in queued and sig not in self.seen:
                            self.stat["pushed"] += 1
                            try:
                                work.put_nowait((addr, sig, self.now()))     # never wait on a slow fetch here
                                queued.add(sig)
                            except asyncio.QueueFull:
                                self.stat["missed"] += 1
            except Exception as e:                                   # dropped: reconnect and resubscribe
                self.stat.update(connected=False, error=redact(f"{type(e).__name__}: {str(e)[:80]}"))
                self.stat["reconnects"] += 1
                self.catchup_due = self.catchup_due or "reconnect"   # what came while the socket was down
                self.ws = None
                if "1013" in str(e) or "Rate limit" in str(e):              # refused for too many attempts: cool down
                    backoff = max(backoff, LIMITED_BACKOFF_S)
                await asyncio.sleep(backoff)
                backoff = min(120.0, backoff * 2)
        for t in workers:
            t.cancel()
        self.stat["connected"] = False

    def poll_once(self, rpc=None) -> int:
        """One round over the followed wallets that are not live on the socket: new signatures since the last round
        are analysed like pushed ones (a wallet's first round only records where it is). Returns new transactions."""
        rpc = rpc or self.rpc
        live = set(self.subs.values())
        last = self.state.setdefault("poll_last", {})
        seen_at = self.state.get("last_seen", {})
        n = self.pstat["rounds"]
        if self.turbo():
            todo = list(self.wallets())
        else:
            todo = [a for a in self.wallets() if a not in live
                    and (n % QUIET_EVERY == 0 or self.now() - (seen_at.get(a) or 0) < QUIET_S or a not in last)]
        t0, new = time.monotonic(), 0
        found: list[tuple[str, str]] = []
        moved: dict[str, str] = {}                                 # checkpoints, applied once the round is handled
        handled_live = self.state.setdefault("ws_handled", {})
        for a in todo:
            try:
                sigs = rpc("getSignaturesForAddress", [a, {"limit": POLL_LIMIT}]) or []
            except RuntimeError:
                self.pstat["errors"] += 1
                continue
            if not sigs:
                continue
            prev = last.get(a)
            if prev is None:
                last[a] = sigs[0]["signature"]
                continue                                           # first look: remember the position only
            moved[a] = sigs[0]["signature"]
            fresh = []
            hit = False
            for x in sigs:
                if x["signature"] == prev:
                    hit = True
                    break
                if x.get("err") is None:
                    fresh.append(x["signature"])
            if not hit and len(sigs) >= POLL_LIMIT:                # more than one round's worth: page back to prev
                more, complete = self._since(rpc, a, prev, before=sigs[-1]["signature"])
                fresh += [x["signature"] for x in more if x.get("err") is None]
                if not complete:
                    self._open_gap(a, (more[-1] if more else sigs[-1])["signature"], prev, "poll: quá trần trang")
            done = set(handled_live.get(a) or [])
            found += [(a, sig, self.now(), "poll") for sig in reversed(fresh)
                      if sig not in self.seen and sig not in done]   # oldest first
        new = len(found)
        self._run_items(found)
        last.update(moved)
        for a in moved:
            handled_live.pop(a, None)
        self.pstat.update(rounds=self.pstat["rounds"] + 1, wallets=len(todo), new=self.pstat["new"] + new,
                          round_s=round(time.monotonic() - t0, 1), last=self.now())
        return new

    # ------------------------------------------------------------ B2 backfill
    def _since(self, rpc, a: str, until: str | None, before: str | None = None, pages: int | None = None):
        """Signatures of `a` newer than `until` (and older than `before`), newest first, PAGE a call, at most `pages`
        calls. Returns (signatures, complete); an RPC failure after its retries ends the read as incomplete."""
        got: list[dict] = []
        for _ in range(max(1, CATCHUP_PAGES if pages is None else pages)):
            opts = {"limit": PAGE}
            if until:
                opts["until"] = until
            if before:
                opts["before"] = before
            try:
                sigs = rpc("getSignaturesForAddress", [a, opts]) or []
                if not isinstance(sigs, list) or any(not isinstance(x, dict) or not x.get("signature") for x in sigs):
                    raise ValueError("unexpected getSignaturesForAddress answer")
            except Exception:                                  # RPC down / timeout / 429 after Rpc's retries / junk
                self.bstat["errors"] += 1
                return got, False
            got += sigs
            if len(sigs) < PAGE:
                return got, True
            before = sigs[-1]["signature"]
        return got, False

    def gaps(self, open_only: bool = False) -> list[dict]:
        g = self.state.setdefault("gaps", [])
        return [x for x in g if not x.get("closed")] if open_only else g

    def _open_gap(self, wallet: str, before: str, until: str | None, reason: str) -> dict:
        """Signatures older than `before` and newer than `until` (the old checkpoint) were not read yet; with
        until=None the gap is the one transaction `before`."""
        with self._blk:
            g = self.state.setdefault("gaps", [])
            self.state["gap_seq"] = max(self.state.get("gap_seq") or 0, max((y.get("id") or 0) for y in g) if g else 0) + 1
            x = {"id": self.state["gap_seq"], "wallet": wallet, "before": before, "until": until, "reason": reason,
                 "opened": self.now(), "filled": 0, "closed": None}
            g.append(x)
            closed = [y for y in g if y.get("closed")]
            if len(closed) > 200:                              # open gaps always stay; old closed ones go
                drop = {id(y) for y in closed[:len(closed) - 200]}
                g[:] = [y for y in g if id(y) not in drop]
            self.bstat["gaps_opened"] += 1
            return x

    def _retry_later(self, wallet: str, sig: str, source: str) -> None:
        """getTransaction gave nothing after its tries: kept to try again (never silently lost)."""
        with self._blk:
            r = self.state.setdefault("retry", [])
            old = next((x for x in r if x["sig"] == sig), None)
            tries = 1
            if old is not None:
                r.remove(old)
                tries = old["tries"] + 1
            if tries > RETRY_TRIES:                            # given up: an explicit gap of one transaction
                self._open_gap(wallet, sig, None, f"getTransaction không trả sau {RETRY_TRIES} lượt")
            elif len(r) >= RETRY_MAX:
                self._open_gap(wallet, sig, None, "hàng thử lại đầy")
            else:
                r.append({"wallet": wallet, "sig": sig, "source": source, "tries": tries, "first": self.now()})
            try:
                self.seen.remove(sig)                           # the next try is not taken for a duplicate
            except ValueError:
                pass

    def _run_items(self, items: list[tuple]) -> int:
        def one(item):
            try:
                self.handle(*item)
            except Exception as e:                             # a crash in the analysis: tried again, then a gap
                self.stat["error"] = redact(f"{item[3]}: {type(e).__name__}")
                self._retry_later(item[0], item[1], item[3])
        if items:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=POLL_WORKERS) as ex:
                list(ex.map(one, items))
        return len(items)

    def catch_up(self, rpc=None, reason: str = "periodic", wallets=None) -> int:
        """Read every socket wallet back to its checkpoint; returns the transactions handed to handle(). A wallet
        with no checkpoint yet only gets one (its newest signature): nothing before it was ever in scope."""
        rpc = rpc or self.rpc
        last = self.state.setdefault("poll_last", {})
        handled_live = self.state.setdefault("ws_handled", {})
        todo = list(wallets) if wallets is not None else list(self.ws_set())
        items: list[tuple] = []
        moved: list[tuple] = []
        for a in todo:
            cp = last.get(a)
            if cp is None:
                try:
                    sigs = rpc("getSignaturesForAddress", [a, {"limit": 1}]) or []
                    sigs[0]["signature"] if sigs else None
                except Exception:
                    self.bstat["errors"] += 1
                    continue
                if sigs:
                    last[a] = sigs[0]["signature"]
                    self.bstat["positions"] += 1
                continue
            got, complete = self._since(rpc, a, cp)
            if not got:
                continue                                       # nothing new (or a failure: the checkpoint stays)
            done = set(handled_live.get(a) or [])
            items += [(a, x["signature"], self.now(), "backfill") for x in reversed(got)
                      if x.get("err") is None and x["signature"] not in done and x["signature"] not in self.seen]
            moved.append((a, got[0]["signature"], None if complete else (got[-1]["signature"], cp)))
        n = self._run_items(items)                             # handled first: a save in between keeps the old
        for a, newest, gap in moved:                           # checkpoint, so a crash re-reads instead of losing
            if gap:
                self._open_gap(a, gap[0], gap[1], f"quét bù ({reason}): quá {CATCHUP_PAGES} trang")
            last[a] = newest
            handled_live.pop(a, None)
        self.bstat.update(catchups=self.bstat["catchups"] + 1, last_reason=reason, last_at=self.now(),
                          backfilled=self.bstat["backfilled"] + n)
        self.catchup_ts = self.now()
        return n

    def fill_gaps(self, rpc=None, pages: int | None = None) -> int:
        """A few pages of the open gaps (oldest first), then the transactions waiting for another try."""
        rpc = rpc or self.rpc
        items: list[tuple] = []
        moves: list[tuple] = []
        budget = GAP_PAGES_PER_ROUND if pages is None else pages
        for g in self.gaps(open_only=True):
            if g.get("until") is None:                         # one transaction: tried again below, kept open
                continue
            if budget <= 0:
                break
            budget -= 1
            got, complete = self._since(rpc, g["wallet"], g["until"], before=g["before"], pages=1)
            items += [(g["wallet"], x["signature"], self.now(), "backfill") for x in reversed(got)
                      if x.get("err") is None and x["signature"] not in self.seen]
            if got or complete:
                moves.append((g, got, complete))
        with self._blk:
            again = list(self.state.setdefault("retry", [])[:20])
        items += [(r["wallet"], r["sig"], self.now(), r.get("source") or "backfill") for r in again]
        self.bstat["retried"] += len(again)
        n = self._run_items(items)
        for g, got, complete in moves:                         # the cursor moves once its page is handled
            g["filled"] += len(got)
            if complete:
                g["closed"] = self.now()
                self.bstat["gaps_closed"] += 1
            else:
                g["before"] = got[-1]["signature"]
        with self._blk:                                        # a failed try replaced its entry (tries + 1):
            retry = self.state.setdefault("retry", [])         # the ones still the same object were handled
            retry[:] = [r for r in retry if not any(r is x for x in again)]
        return n

    def backfill_round(self, rpc=None) -> int:
        """Called by the poll loop: a catch-up when one is due, then some gap pages."""
        n = 0
        if self.catchup_due or self.now() - self.catchup_ts > CATCHUP_EVERY_S:
            reason, self.catchup_due = self.catchup_due or "periodic", None
            n += self.catch_up(rpc, reason)
        n += self.fill_gaps(rpc)
        return n

    def refresh_sol_usd(self, get=None) -> float | None:
        """SOL price in USD (Jupiter), for every amount and market cap the page shows in dollars; kept on failure."""
        now = self.now()
        if self.sol_usd and now - self.sol_usd_ts < SOL_USD_EVERY_S:
            return self.sol_usd
        try:
            if get is None:
                import urllib.request
                req = urllib.request.Request("https://lite-api.jup.ag/price/v3?ids=" + WSOL,
                                             headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
                d = json.loads(urllib.request.urlopen(req, timeout=10).read())
            else:
                d = get()
            p = float(((d or {}).get(WSOL) or {}).get("usdPrice") or 0)
            if p > 0:
                self.sol_usd, self.sol_usd_ts = round(p, 4), now
        except Exception:                                      # keep the last price
            pass
        return self.sol_usd

    def paused(self) -> bool:
        return bool(self.state.get("paused_at"))

    def set_paused(self, on: bool) -> bool:
        """Pause (socket closed, polling / dev stats stopped: no Helius calls) or resume; kept across restarts."""
        was = self.paused()
        self.state["paused_at"] = self.now() if on else 0
        if on:
            self.state["turbo_until"] = 0
        elif was:
            self.catchup_due = "resume"                        # what came during the pause
        try:
            self.w.save()
        except Exception:
            pass
        return self.paused()

    def turbo(self) -> bool:
        return self.now() < (self.state.get("turbo_until") or 0)

    def set_turbo(self, on: bool) -> float:
        """Switch continuous scanning on (for TURBO_MAX_S at most) or off; kept in the saved state across restarts."""
        self.state["turbo_until"] = self.now() + TURBO_MAX_S if on else 0
        return self.state["turbo_until"]

    def poll_forever(self, stop: threading.Event) -> None:
        rpc, fast = _rpc(POLL_GAP_S), _rpc(TURBO_GAP_S)
        while not stop.is_set() and self.paused():
            stop.wait(2)
        self.refresh_sol_usd()
        try:
            self.refresh_balances(rpc, force=True)
        except Exception as e:
            self.stat["error"] = redact(f"balances: {type(e).__name__}")
        t0 = time.monotonic()                                  # first round once the socket holds its wallets
        while not stop.is_set() and not self.subs and time.monotonic() - t0 < 120:
            stop.wait(2)
        while not stop.is_set():
            if self.paused():
                stop.wait(2)
                continue
            try:
                self.refresh_sol_usd()
                self.refresh_balances(rpc)
                self.poll_once(fast if self.turbo() else rpc)
                self.backfill_round(rpc)
                self.w.save()
            except Exception as e:                                 # the loop never dies
                self.stat["error"] = redact(f"poll: {type(e).__name__}: {str(e)[:60]}")
            stop.wait(0.2 if self.turbo() else 2)

    def status(self) -> dict:
        ws = self.wallets()
        return {**self.stat, "wallets": len(ws), "base": len(self.base), "last_seen": self.state.get("last_seen", {}),
                "kids": {a: v.get("parent") for a, v in self.state["children"].items()},
                "children": len(self.state["children"]), "events": self.state.get("events", 0), "min_sol": MIN_SOL,
                "list": [{"wallet": a, "why": why, **self.info(a)} for a, why in list(ws.items())[:MAX_WALLETS]],
                "removed": sorted(({"wallet": a, **v} for a, v in (self.state.get("removed") or {}).items()),
                                  key=lambda x: -(x.get("ts") or 0))[:150],
                "sol_usd": self.sol_usd, "focus": self.focus or ["ALL"], "poll": self.pstat, "prio": self.prio_stat, "turbo_until": self.state.get("turbo_until") or 0,
                "turbo": self.turbo(), "turbo_max_s": TURBO_MAX_S, "paused": self.paused(), "paused_at": self.state.get("paused_at") or 0, "child_min_sol": CHILD_MIN_SOL,
                "parked": sum(1 for a, v in self.state["children"].items() if self._alive(a, v) and not self._rich(v)), "ws_max": WS_MAX, "refused": len(self.ws_refused), "provider": PROVIDER,
                "max_wallets": MAX_WALLETS, "adopt_min_sol": ADOPT_MIN_SOL, "strong_window_s": STRONG_WINDOW_S,
                "backfill": {**self.bstat, "gaps_open": len(self.gaps(open_only=True)),
                             "retry_waiting": len(self.state.get("retry") or []), "due": self.catchup_due}}

    def start(self, stop: threading.Event) -> threading.Thread:
        th = threading.Thread(target=lambda: asyncio.run(self.run(stop)), daemon=True)
        th.start()
        threading.Thread(target=self.poll_forever, args=(stop,), daemon=True).start()
        threading.Thread(target=self.prio_forever, args=(stop,), daemon=True, name="vip-prio").start()
        return th
