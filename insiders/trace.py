"""Wallet trace (READ-ONLY public chain data; nothing is signed or sent): start from ANY wallet and follow SOL and token
transfers both ways (who funded it, where its money / tokens went) over a bounded number of hops.

Reuses what the tracker already has, no parallel store:
  Store / edges      every flow found is an edge of the existing `edges` table (kind 'trace'; the UNIQUE (sig, src,
                     dst, asset) key makes a flow already found by the funding step the same row);
  wallet_info        the hub test (exchange / router / bot: >= 100 tx at >= 1 a minute) shared with the tracker: a hub
                     is shown but never expanded (it would pull in thousands of unrelated wallets);
  WalletHistory.ingest  the same decoder (watch.analyse) writes the traced wallets' buys / sells / sends / receives
                     into `wallet_trades` (the transaction history shown with the trace);
  rpc_usage / Budget metered calls (worker "trace") with a per-minute bucket, a per-job cap and a daily cap.
New tables (migration v8): trace_job (one trace) and trace_node (one wallet of a trace: hop, how it was reached, state: todo -> done / leaf (last layer: found, not
read) / skipped (exchange, service) / error (3 failed tries)).

Cross-reference (no network): every wallet of a trace is matched with the Early Smart Money data (entity / class /
rank, CREATOR / CREATOR_GROUP / COORDINATED flags, coins it created), the New Coins creators (DEV), the DEPTH / STANK /
INSIDERS cohorts (`wallets`) and the known exchange labels; the shortest money path from the root to each matched
wallet is listed with its transaction signatures.

Wording: a wallet reached by a transfer is a RELATED wallet with on-chain evidence, never a claim of common owner."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import defaultdict, deque

from insiders.scan import KNOWN_LABELS, on_curve
from insiders.track import WSOL, STABLES, Budget, _env_f, is_service, merge_edges

TRACE_VERSION = "trace-v1"
WORKER = "trace"
CALLS_PER_MIN = _env_f("INSIDER_TRACE_CALLS_PER_MIN", 60)
DAY_CAP = int(_env_f("INSIDER_TRACE_DAY_CAP", 20_000))
JOB_CAP = int(_env_f("INSIDER_TRACE_JOB_CAP", 1_500))        # calls one trace may spend
MAX_HOPS = 3
MAX_SIGS = 100
MAX_NODES = int(_env_f("INSIDER_TRACE_MAX_NODES", 150))
HUB_SIGS = 100                                               # the hub test reads this many signatures (one call)
HUB_TX_PER_MIN = 1.0
DIRECTIONS = ("both", "in", "out")
LAMPORTS = 1e9


def enabled_by_env() -> bool:
    return (os.environ.get("INSIDER_TRACE") or "0") == "1"


# ---------------------------------------------------------------------------------------------------- decoding
def _instructions(tx: dict) -> list[dict]:
    msg = (tx.get("transaction") or {}).get("message") or {}
    ins = list(msg.get("instructions") or [])
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        ins += inner.get("instructions") or []
    return ins


def flows(tx: dict, wallet: str) -> list[dict]:
    """Plain transfers INTO and OUT OF `wallet` in one transaction:
      SOL    system transfer / createAccount / transferWithSeed instructions (top level and inner) with the wallet as
             source or destination (amount in SOL, exact lamports);
      token  balance deltas per owner and mint (pre / post token balances): the wallet's tokens going to, or coming
             from, another WALLET (an on-curve owner). Pools, curves and vaults are program accounts (off curve), so a
             swap is never taken for a transfer. WSOL and USDC / USDT are not tokens here.
      SOL    also a token account closed to another wallet (closeAccount): owner -> destination, the account's lamports.
      FEE    the fee payer of a transaction in which another wallet also signs or has its token balance changed (a trade
             made for it): payer -> that wallet, amount = the fee in SOL (a relation, not value moved).
    A failed transaction moves nothing. Each row: src, dst, asset ('SOL', 'FEE' or the mint), amount, dir ('in' | 'out')."""
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return []
    out: list[dict] = []
    for i in _instructions(tx):
        p = i.get("parsed")
        if not (isinstance(p, dict) and p.get("type") in ("transfer", "createAccount", "createAccountWithSeed", "transferWithSeed")):
            continue
        if i.get("program") not in (None, "system"):
            continue                                         # spl-token "transfer" has no lamports: handled below
        info = p.get("info") or {}
        src, dst = info.get("source"), info.get("destination") or info.get("newAccount")
        lam = int(info.get("lamports") or 0)
        if not (src and dst and lam) or src == dst:
            continue
        if src == wallet:
            out.append({"src": wallet, "dst": dst, "asset": "SOL", "amount": lam / LAMPORTS, "dir": "out"})
        elif dst == wallet:
            out.append({"src": src, "dst": wallet, "asset": "SOL", "amount": lam / LAMPORTS, "dir": "in"})
    # fee paid for someone else (Early Smart Money 'paid_by'): the fee payer (first account) signs a transaction in which
    # ANOTHER wallet signs too or has its token balance changed (a buy / sell made for it). Asset 'FEE', amount = the
    # fee in SOL: an on-chain relation, not value moved. Pools / vaults (off curve), exchanges and fee wallets never count.
    ks = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    keys = [k.get("pubkey") if isinstance(k, dict) else k for k in ks]
    signers = {k.get("pubkey") for k in ks if isinstance(k, dict) and k.get("signer")}
    fee = int(meta.get("fee") or 0) / LAMPORTS
    moved: dict[str, int] = defaultdict(int)
    for rows, sign in ((meta.get("preTokenBalances"), -1), (meta.get("postTokenBalances"), 1)):
        for b in rows or []:
            if b.get("owner") and b.get("mint") not in (WSOL, None, *STABLES):
                moved[(b["owner"], b["mint"])] += sign * int((b.get("uiTokenAmount") or {}).get("amount") or 0)
    touched = {o for (o, _), d in moved.items() if d} | signers
    fee_rel: list[dict] = []
    if keys:
        payer = keys[0]
        ok = lambda o: on_curve(o) and KNOWN_LABELS.get(o, (None, None))[1] not in ("exchange", "fee")  # noqa: E731
        if payer == wallet:
            fee_rel = [{"src": wallet, "dst": o, "asset": "FEE", "amount": fee, "dir": "out"} for o in sorted(touched) if o != wallet and ok(o)]
        elif wallet in touched and ok(payer):
            fee_rel = [{"src": payer, "dst": wallet, "asset": "FEE", "amount": fee, "dir": "in"}]
    # closeAccount: the closed token account's lamports go to `destination`; the money is the account owner's
    # (its rent deposit, or unwrapped WSOL), so the flow is owner -> destination, amount = the account's balance
    # before the transaction (exact lamports from preBalances)
    pre_bal = dict(zip(keys, meta.get("preBalances") or []))
    created: dict[str, tuple[str, int]] = {}                 # account made in this transaction -> (funder, lamports)
    for i in _instructions(tx):
        p = i.get("parsed")
        if isinstance(p, dict) and p.get("type") in ("createAccount", "createAccountWithSeed") and i.get("program") in (None, "system"):
            info = p.get("info") or {}
            if info.get("newAccount") and info.get("source"):
                created[info["newAccount"]] = (info["source"], int(info.get("lamports") or 0))
    for i in _instructions(tx):
        p = i.get("parsed")
        if not (isinstance(p, dict) and p.get("type") == "closeAccount" and i.get("program") in ("spl-token", "spl-token-2022")):
            continue
        info = p.get("info") or {}
        acct, dst, own = info.get("account"), info.get("destination"), info.get("owner") or info.get("multisigOwner")
        lam = int(pre_bal.get(acct) or 0)
        if not lam and acct in created:                     # a temporary account (e.g. WSOL) opened and closed here:
            own, lam = created[acct]                         # the money is the funder's, passed through it
        if not (acct and dst and own and lam) or own == dst:
            continue
        if dst == wallet:
            out.append({"src": own, "dst": wallet, "asset": "SOL", "amount": lam / LAMPORTS, "dir": "in", "via": "closeAccount"})
        elif own == wallet:
            out.append({"src": wallet, "dst": dst, "asset": "SOL", "amount": lam / LAMPORTS, "dir": "out", "via": "closeAccount"})
    by: dict[tuple[str, str], int] = defaultdict(int)
    dec: dict[str, int] = {}
    for rows, sign in ((meta.get("preTokenBalances"), -1), (meta.get("postTokenBalances"), 1)):
        for b in rows or []:
            m, o = b.get("mint"), b.get("owner")
            if not o or not m or m == WSOL or m in STABLES:
                continue
            amt = b.get("uiTokenAmount") or {}
            dec[m] = int(amt.get("decimals") or 0)
            by[(o, m)] += sign * int(amt.get("amount") or 0)
    mints = {m for (_, m) in by}
    for m in mints:
        mine = by.get((wallet, m), 0)
        if not mine:
            continue
        others = [(o, d) for (o, mm), d in by.items() if mm == m and o != wallet and d and (d < 0) == (mine > 0)]
        if any(not on_curve(o) for o, _ in others):
            continue                                         # a pool / vault on the other side: a swap, not a transfer
        left = abs(mine)
        for o, d in sorted(others, key=lambda x: -abs(x[1])):
            amt = min(left, abs(d))
            if amt <= 0:
                break
            left -= amt
            a = amt / 10 ** dec.get(m, 0)
            if mine > 0:
                out.append({"src": o, "dst": wallet, "asset": m, "amount": a, "dir": "in"})
            else:
                out.append({"src": wallet, "dst": o, "asset": m, "amount": a, "dir": "out"})
    linked = {(f["src"], f["dst"]) for f in out}
    out += [f for f in fee_rel if (f["src"], f["dst"]) not in linked and (f["dst"], f["src"]) not in linked]
    return out


# ---------------------------------------------------------------------------------------------------- worker
class Capped(Exception):
    pass


class Tracer:
    """Trace jobs on the shared Store. `rpc(method, params)` is the read-only client (watch.Rpc)."""

    def __init__(self, store, rpc, now=time.time, budget: Budget | None = None, day_cap: int | None = None):
        from insiders.wallets import WalletHistory
        self.s, self.rpc, self.now = store, rpc, now
        self.budget = budget or Budget(CALLS_PER_MIN)
        self.day_cap = DAY_CAP if day_cap is None else day_cap
        self.hist = WalletHistory(store, rpc=None, now=now, enabled=False)   # its decoder only (ingest)
        self.stat = {"steps": 0, "calls": 0, "errors": 0, "last_error": None, "safe_stop": None}
        self.lock = threading.Lock()

    # ------------------------------------------------------------ jobs
    def start(self, root: str, hops: int = 2, direction: str = "both", min_sol: float = 0.1, sigs: int = 40,
              max_nodes: int = MAX_NODES, call_cap: int = JOB_CAP) -> dict:
        from insiders.track import valid_mint
        if not valid_mint(root):
            raise ValueError("wallet")
        if direction not in DIRECTIONS:
            raise ValueError("direction")
        hops = max(1, min(MAX_HOPS, int(hops)))
        sigs = max(5, min(MAX_SIGS, int(sigs)))
        min_sol = max(0.0, float(min_sol))
        t = self.now()
        with self.s.lock:
            cur = self.s.db.execute(
                "INSERT INTO trace_job (root, hops, direction, min_sol, sigs, max_nodes, call_cap, status, created, updated, version) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (root, hops, direction, min_sol, sigs, int(max_nodes), int(call_cap), "running", t, t,
                                                   TRACE_VERSION))
            jid = cur.lastrowid
            self.s.db.execute("INSERT INTO trace_node (job, wallet, hop, state, updated) VALUES (?,?,0,'todo',?)", (jid, root, t))
            self.s.db.commit()
        return self.job_row(jid)

    def job_row(self, jid: int) -> dict | None:
        r = self.s.q("SELECT * FROM trace_job WHERE id=?", (jid,))
        return r[0] if r else None

    def jobs(self, limit: int = 30) -> list[dict]:
        return self.s.q("SELECT j.*, (SELECT COUNT(*) FROM trace_node n WHERE n.job=j.id) nodes, "
                        "(SELECT COUNT(*) FROM trace_node n WHERE n.job=j.id AND n.state='todo') todo "
                        "FROM trace_job j ORDER BY id DESC LIMIT ?", (limit,))

    def cancel(self, jid: int) -> bool:
        return self.s.x("UPDATE trace_job SET status='stopped', note='dừng bởi người dùng', updated=? WHERE id=? AND status='running'",
                        (self.now(), jid)) > 0

    # ------------------------------------------------------------ calls
    def _call(self, job: dict, method: str, params: list):
        day = time.strftime("%Y-%m-%d", time.gmtime(self.now()))
        used = self.s.q("SELECT COALESCE(SUM(calls),0) n FROM rpc_usage WHERE worker=? AND day=?", (WORKER, day))[0]["n"]
        if used >= self.day_cap:
            self.stat["safe_stop"] = f"đạt trần ngày {self.day_cap} lượt"
            raise Capped(self.stat["safe_stop"])
        if (job["calls"] or 0) >= job["call_cap"]:
            raise Capped(f"đạt trần {job['call_cap']} lượt của lần truy vết")
        while not self.budget.take():                         # wait for the bucket: a wallet is never left half read
            time.sleep(0.2)
        self.stat["calls"] += 1
        job["calls"] = (job["calls"] or 0) + 1
        self.s.x("UPDATE trace_job SET calls=calls+1, updated=? WHERE id=?", (self.now(), job["id"]))
        try:
            res = self.rpc(method, params)
        except Exception:
            self.s.usage(WORKER, method, None, err=True)
            raise
        self.s.usage(WORKER, method, res)
        return res

    def _hub(self, job: dict, wallet: str, sigs: list[dict]) -> bool:
        """The shared wallet_info hub flag; computed from the signature page already read when unknown."""
        if KNOWN_LABELS.get(wallet, (None, None))[1] in ("exchange", "fee"):
            return True
        r = self.s.q("SELECT busy FROM wallet_info WHERE wallet=?", (wallet,))
        if r and r[0]["busy"] is not None:
            return bool(r[0]["busy"])
        ts = [x.get("blockTime") for x in sigs if x.get("blockTime")]
        busy = len(ts) >= HUB_SIGS and (max(ts) - min(ts)) / 60 <= len(ts) / HUB_TX_PER_MIN
        self.s.x("INSERT OR REPLACE INTO wallet_info (wallet, busy, checked, note) VALUES (?,?,?,?)",
                 (wallet, int(busy), self.now(), "trace"))
        return busy

    # ------------------------------------------------------------ one step = one wallet of one trace
    def step(self) -> int:
        """Expands the next wallet (lowest hop first) of the oldest running trace. Returns flows recorded."""
        with self.lock:
            job = (self.s.q("SELECT * FROM trace_job WHERE status='running' ORDER BY id LIMIT 1") or [None])[0]
            if not job:
                return 0
            node = (self.s.q("SELECT * FROM trace_node WHERE job=? AND state='todo' ORDER BY hop, rowid LIMIT 1", (job["id"],)) or [None])[0]
            if not node:
                self.s.x("UPDATE trace_job SET status='done', updated=? WHERE id=?", (self.now(), job["id"]))
                return 0
            self.stat["steps"] += 1
            try:
                return self._expand(job, node)
            except Capped as e:
                self.s.x("UPDATE trace_job SET status='capped', note=?, updated=? WHERE id=?", (str(e), self.now(), job["id"]))
                return 0
            except Exception as e:                           # an RPC outage: the wallet stays 'todo', retried next step
                from insiders.vip import redact
                self.stat["errors"] += 1
                self.stat["last_error"] = redact(f"{type(e).__name__}: {str(e)[:120]}")
                tries = (node["tries"] or 0) + 1
                self.s.x("UPDATE trace_node SET reason=?, tries=?, state=?, updated=? WHERE job=? AND wallet=?",
                         (self.stat["last_error"] + (f" (sau {tries} lượt)" if tries >= 3 else ""), tries,
                          "error" if tries >= 3 else "todo", self.now(), job["id"], node["wallet"]))
                return 0

    def _set_node(self, job: dict, w: str, **kw) -> None:
        kw["updated"] = self.now()
        cols = ", ".join(f"{k}=?" for k in kw)
        self.s.x(f"UPDATE trace_node SET {cols} WHERE job=? AND wallet=?", (*kw.values(), job["id"], w))

    def _expand(self, job: dict, node: dict) -> int:
        w, hop = node["wallet"], node["hop"]
        if is_service(w) and hop > 0:
            self._set_node(job, w, state="skipped", reason="sàn / dịch vụ (nhãn đã biết): không mở rộng")
            return 0
        page = self._call(job, "getSignaturesForAddress", [w, {"limit": max(HUB_SIGS, job["sigs"])}]) or []
        hub = self._hub(job, w, page)
        ok = [x for x in page if x.get("err") is None][: job["sigs"]]
        n_flows, n_tx = 0, 0
        for x in ok:
            tx = self._call(job, "getTransaction", [x["signature"], {"encoding": "jsonParsed", "commitment": "confirmed",
                                                                     "maxSupportedTransactionVersion": 1}])
            if not tx:
                continue
            n_tx += 1
            self.hist.ingest(w, tx)                          # the wallet's trades (wallet_trades), same decoder as Gate B
            for f in flows(tx, w):
                if f["asset"] == "SOL" and f["amount"] < job["min_sol"]:
                    continue
                self.s.add_edge(f["src"], f["dst"], f["asset"], f["amount"], tx.get("blockTime"), x["signature"], "trace")
                n_flows += 1
                if hub and hop > 0:
                    continue                                 # a hub's counterparties are not followed
                other = f["dst"] if f["dir"] == "out" else f["src"]
                if job["direction"] != "both" and f["dir"] != job["direction"]:
                    continue
                if hop + 1 > job["hops"] or not on_curve(other):
                    continue
                cnt = self.s.q("SELECT COUNT(*) n FROM trace_node WHERE job=?", (job["id"],))[0]["n"]
                if cnt >= job["max_nodes"]:
                    continue
                self.s.x("INSERT OR IGNORE INTO trace_node (job, wallet, hop, via, via_sig, state, updated) VALUES (?,?,?,?,?,?,?)",
                         (job["id"], other, hop + 1, w, x["signature"],
                          "skipped" if is_service(other) else ("todo" if hop + 1 < job["hops"] else "leaf"), self.now()))
        ts = [x.get("blockTime") for x in ok if x.get("blockTime")]
        reason = None
        if hub:
            reason = "hub (≥ 100 giao dịch, ≥ 1 giao dịch/phút): hiển thị, không mở rộng" + (" (ví gốc vẫn đọc)" if hop == 0 else "")
        elif len(page) >= max(HUB_SIGS, job["sigs"]) and len(ok) >= job["sigs"]:
            reason = f"đọc {job['sigs']} giao dịch gần nhất (cũ hơn chưa đọc)"
        self._set_node(job, w, state="done", reason=reason, sigs_read=len(ok), tx_read=n_tx, flows=n_flows,
                       oldest_ts=min(ts) if ts else None, newest_ts=max(ts) if ts else None)
        return n_flows

    def run_forever(self, stop: threading.Event, every_s: float = 0.5) -> None:
        while not stop.is_set():
            try:
                busy = self.step()
            except Exception as e:                           # never kill the thread
                self.stat["last_error"] = f"{type(e).__name__}"
                busy = 0
            stop.wait(every_s if busy or self.s.q("SELECT 1 FROM trace_job WHERE status='running' LIMIT 1") else 5.0)

    # ------------------------------------------------------------ reading (no network)
    def annotate(self, wallets: list[str]) -> dict[str, dict]:
        """What the system already knows about each wallet: ESM entity / class / rank / flags / coins created, New Coins
        creator (DEV), cohort (DEPTH / STANK / INSIDERS), exchange / fee label, hub flag."""
        out = {w: {"tags": []} for w in wallets}
        if not wallets:
            return out
        marks = ",".join("?" * len(wallets))
        for r in self.s.q(f"SELECT wallet, entity, class FROM esm_wallet_entity WHERE wallet IN ({marks})", wallets):
            out[r["wallet"]].update(entity=r["entity"], esm_class=r["class"])
        for r in self.s.q(f"SELECT wallet, score FROM esm_rank WHERE wallet IN ({marks})", wallets):
            out[r["wallet"]]["esm_score"] = r["score"]
        for r in self.s.q(f"SELECT wallet, flag, ref FROM esm_flag WHERE wallet IN ({marks})", wallets):
            o = out[r["wallet"]]
            o.setdefault("flags", []).append(r["flag"] + (":" + r["ref"] if r["ref"] else ""))
            if r["flag"] in ("CREATOR", "CREATOR_GROUP"):
                o["tags"].append(r["flag"])
        for r in self.s.q(f"SELECT creator, symbol, mint FROM esm_coin WHERE creator IN ({marks})", wallets):
            o = out[r["creator"]]
            o.setdefault("creator_of", []).append(r["symbol"] or r["mint"][:6])
            o["tags"].append("CREATOR")
        for r in self.s.q(f"SELECT creator, COUNT(*) n, GROUP_CONCAT(symbol, ',') syms FROM nc_coin WHERE creator IN ({marks}) GROUP BY creator", wallets):
            o = out[r["creator"]]
            o["dev_coins"] = r["n"]
            o["dev_symbols"] = [s for s in (r["syms"] or "").split(",") if s][:8]
            o["tags"].append("DEV")
        for r in self.s.q(f"SELECT wallet, cohort, label FROM wallets WHERE wallet IN ({marks})", wallets):
            out[r["wallet"]].update(cohort=r["cohort"], cohort_label=r["label"])
            out[r["wallet"]]["tags"].append(r["cohort"])
        for r in self.s.q(f"SELECT wallet, busy FROM wallet_info WHERE wallet IN ({marks})", wallets):
            if r["busy"]:
                out[r["wallet"]]["hub"] = True
                out[r["wallet"]]["tags"].append("HUB")
        for w in wallets:
            lab = KNOWN_LABELS.get(w)
            if lab:
                out[w].update(label=lab[0], label_kind=lab[1])
                out[w]["tags"].append(lab[1].upper())
            if out[w].get("entity"):
                out[w]["tags"].append(out[w]["entity"])
            out[w]["tags"] = sorted(set(out[w]["tags"]))
        return out

    def view(self, jid: int, focus: str | None = None, history_limit: int = 300) -> dict | None:
        job = self.job_row(jid)
        if not job:
            return None
        nodes = self.s.q("SELECT * FROM trace_node WHERE job=? ORDER BY hop, wallet", (jid,))
        members = {n["wallet"] for n in nodes}
        marks = ",".join("?" * len(members))
        raw = self.s.q(f"SELECT * FROM edges WHERE hidden=0 AND src IN ({marks}) AND dst IN ({marks})", (*members, *members))
        # flows of the expanded wallets to wallets that were not added (min SOL, node cap, hub) stay visible as leaves
        done = [n["wallet"] for n in nodes if n["state"] == "done"]
        if done:
            dm = ",".join("?" * len(done))
            raw += [e for e in self.s.q(f"SELECT * FROM edges WHERE hidden=0 AND kind='trace' AND (src IN ({dm}) OR dst IN ({dm}))",
                                        (*done, *done)) if not (e["src"] in members and e["dst"] in members)]
        raw = [e for e in raw if e["asset"] != "SOL" or (e["amount"] or 0) >= job["min_sol"]]
        merged = list(merge_edges(raw).values())
        allw = sorted(members | {m["src"] for m in merged} | {m["dst"] for m in merged})
        ann = self.annotate(allw)
        hop = {n["wallet"]: n["hop"] for n in nodes}
        edges = [{"src": m["src"], "dst": m["dst"], "asset": m["asset"], "amount": round(m["amount"], 6), "n": m["n"],
                  "first": m["first"], "last": m["ts"], "sigs": m["sigs"], "kind": m.get("kind")} for m in merged]
        flows_ = sorted(({"sig": e["sig"], "ts": e["ts"], "src": e["src"], "dst": e["dst"], "asset": e["asset"],
                          "amount": e["amount"], "kind": e["kind"]} for e in raw), key=lambda e: -(e["ts"] or 0))
        who = focus if focus in members else job["root"]
        hist = self.s.q("SELECT * FROM wallet_trades WHERE wallet=? ORDER BY ts DESC LIMIT ?", (who, history_limit))
        return {"job": job, "nodes": [{**n, **ann.get(n["wallet"], {})} for n in nodes],
                "leaves": [{"wallet": w, **ann.get(w, {})} for w in allw if w not in members],
                "edges": edges, "flows": flows_[:1000], "flows_total": len(flows_),
                "matches": self.matches(job["root"], merged, ann, hop), "history": {"wallet": who, "trades": hist},
                "rpc_calls": job["calls"]}

    def matches(self, root: str, merged: list[dict], ann: dict, hop: dict) -> list[dict]:
        """Every wallet of the trace the system already knows (DEV / creator, cohort, ESM entity, exchange) with the
        shortest money path from the root (edges followed either way, each step carrying its signatures)."""
        adj: dict[str, list[tuple[str, dict, str]]] = defaultdict(list)
        for m in merged:
            adj[m["src"]].append((m["dst"], m, "out"))
            adj[m["dst"]].append((m["src"], m, "in"))
        prev: dict[str, tuple[str, dict, str] | None] = {root: None}
        dq = deque([root])
        while dq:
            a = dq.popleft()
            for b, m, d in adj.get(a, []):
                if b not in prev:
                    prev[b] = (a, m, d)
                    dq.append(b)
        out = []
        for w, a in ann.items():
            if w == root or not a.get("tags") or w not in prev:
                continue
            path, cur = [], w
            while prev.get(cur):
                p, m, d = prev[cur]
                path.append({"from": m["src"], "to": m["dst"], "asset": m["asset"], "amount": round(m["amount"], 6),
                             "n": m["n"], "sigs": m["sigs"], "dir": d, "kind": m.get("kind")})
                cur = p
            path.reverse()
            out.append({"wallet": w, "hop": hop.get(w, len(path)), "tags": a["tags"], "entity": a.get("entity"),
                        "cohort": a.get("cohort"), "creator_of": a.get("creator_of"), "dev_coins": a.get("dev_coins"),
                        "label": a.get("label"), "path": path})
        return sorted(out, key=lambda x: (len(x["path"]), x["wallet"]))

    def seeds(self) -> dict:
        """The research lists: every identifier with its status, the wallet's signature coverage and its trace job."""
        rows = self.s.q("SELECT * FROM trace_seed ORDER BY list DESC, priority, kind, coin, ref")
        cov = {r["wallet"]: r for r in self.s.q("SELECT wallet, pages, sigs, coverage, oldest_ts, newest_ts FROM wallet_queue")}
        jobs = {}
        for r in self.s.q("SELECT id, root, status, version FROM trace_job ORDER BY id"):
            jobs[r["root"]] = r
        out = []
        for r in rows:
            w = r["resolved"] or r["ref"]
            c = cov.get(w) if r["kind"] == "wallet" else None
            out.append({**r, "coverage": c, "job": jobs.get(w), "read_tx": self.s.q(
                "SELECT COUNT(*) n FROM wallet_trades WHERE wallet=?", (w,))[0]["n"] if r["kind"] == "wallet" else None})
        return {"seeds": out, "lists": sorted({r["list"] for r in rows}, reverse=True)}

    def tx_evidence(self, sig: str) -> dict | None:
        r = self.s.q("SELECT * FROM trace_tx WHERE sig=?", (sig,))
        if not r:
            return None
        e = dict(r[0])
        for k in ("signers", "account_keys", "sol_changes", "system_transfers", "token_transfers"):
            e[k] = json.loads(e[k] or "[]")
        e["edges"] = self.s.q("SELECT src, dst, asset, amount, kind FROM edges WHERE sig=?", (sig,))
        e["trades"] = self.s.q("SELECT wallet, mint, kind, tokens, sol FROM wallet_trades WHERE sig=?", (sig,))
        return e

    def status(self) -> dict:
        day = time.strftime("%Y-%m-%d", time.gmtime(self.now()))
        used = self.s.q("SELECT COALESCE(SUM(calls),0) n FROM rpc_usage WHERE worker=? AND day=?", (WORKER, day))[0]["n"]
        return {**self.stat, "version": TRACE_VERSION, "calls_today": used, "day_cap": self.day_cap, "job_cap": JOB_CAP,
                "running": self.s.q("SELECT COUNT(*) n FROM trace_job WHERE status='running'")[0]["n"]}


def main(argv=None) -> int:
    """CLI (development): python -m insiders.trace <db> <wallet> [hops] [direction] [min_sol] [sigs]
    runs one trace to the end on the public RPC (or INSIDER_TRACE_RPC) and prints the JSON view."""
    import sys
    from insiders.track import Store
    from insiders.watch import Rpc
    a = list(sys.argv[1:] if argv is None else argv)
    if len(a) < 2:
        print(main.__doc__)
        return 2
    st = Store(a[0])
    url = os.environ.get("INSIDER_TRACE_RPC")
    tr = Tracer(st, Rpc(url=url, gap_s=0.35) if url else Rpc(gap_s=0.35))
    job = tr.start(a[1], int(a[2]) if len(a) > 2 else 2, a[3] if len(a) > 3 else "both",
                   float(a[4]) if len(a) > 4 else 0.1, int(a[5]) if len(a) > 5 else 40)
    while tr.job_row(job["id"])["status"] == "running":
        if not tr.step():
            time.sleep(0.2)
    print(json.dumps(tr.view(job["id"]), ensure_ascii=False, default=str))
    return 0



# ---------------------------------------------------------------------------------------------------- seed lists
TXP = {"encoding": "jsonParsed", "commitment": "confirmed", "maxSupportedTransactionVersion": 1}
_ABBR = re.compile(r"^([1-9A-HJ-NP-Za-km-z]+)…([1-9A-HJ-NP-Za-km-z]*)$")


def is_full_key(ref: str) -> bool:
    from insiders.track import valid_mint
    return bool(ref) and valid_mint(ref)


def load_seeds(store, path, now=time.time) -> dict:
    """A user's research list (insiders/trace_seed/*.json) into trace_seed: full addresses are SEED, abbreviated ones
    INCOMPLETE (kept, never sent to the RPC). Idempotent: an existing row keeps its status / resolution."""
    d = json.loads(open(path, encoding="utf-8").read())
    name, t, n = os.path.basename(str(path)), now(), 0

    def put(ref, kind, coin, role, status, priority=None, note=None):
        nonlocal n
        n += store.x("INSERT OR IGNORE INTO trace_seed (ref, kind, coin, role, list, status, priority, note, added, updated) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)", (ref, kind, coin or "", role or "", name, status, priority, note, t, t))
    for c in d.get("coins", []):
        if c.get("mint"):
            put(c["mint"], "mint", c["symbol"], "mint", c.get("status") or "USER_GIVEN", "P1", c.get("note"))
        else:
            put(f"{c['symbol']}:?", "mint", c["symbol"], "mint", "UNVERIFIED", None, c.get("note"))
    for w in d.get("wallets", []):
        full = is_full_key(w["ref"])
        put(w["ref"], "wallet", w.get("coin"), w.get("role"), "SEED" if full else "INCOMPLETE", w.get("priority"), w.get("note"))
    for s in d.get("signatures", []):
        full = len(s["ref"]) >= 80 and "…" not in s["ref"]
        put(s["ref"], "signature", s.get("coin"), "evidence", "SEED" if full else "INCOMPLETE", None,
            f"{s.get('date') or ''} · {s.get('claim') or ''}".strip(" ·"))
    for m in d.get("candidate_mints", []):
        put(m["mint"], "candidate_mint", m["symbol"], "candidate", "CANDIDATE", "P4", m.get("creator") and f"creator nêu: {m['creator']}")
    for c in d.get("confirmations", []):            # an abbreviation the user confirmed (full address + evidence kept)
        if is_full_key(c.get("full") or ""):
            store.x("UPDATE trace_seed SET status='CONFIRMED', resolved=?, resolved_sig=?, note=?, updated=? WHERE ref=? AND kind='wallet'",
                    (c["full"], c.get("evidence"), f"{c.get('by') or 'người dùng'} xác nhận {c.get('date') or ''}: {c.get('why') or ''}".strip(),
                     t, c["ref"]))
    for r in d.get("next_roots", []):
        put(r["wallet"], "wallet", "*", "truy tiếp", "SEED", "P5", r.get("why"))
    return {"list": name, "inserted": n, "rows": store.q("SELECT COUNT(*) n FROM trace_seed WHERE list=?", (name,))[0]["n"]}


def evidence(tx: dict, source: str) -> dict:
    """One trace_tx row: everything the research list asks to keep for a conclusion, from the raw transaction."""
    meta = tx.get("meta") or {}
    msg = (tx.get("transaction") or {}).get("message") or {}
    ks = msg.get("accountKeys") or []
    keys = [k.get("pubkey") if isinstance(k, dict) else k for k in ks]     # jsonParsed: lookup-table keys included
    signers = [k.get("pubkey") for k in ks if isinstance(k, dict) and k.get("signer")]
    pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
    sol = [{"account": keys[i], "pre": pre[i], "post": post[i], "delta_sol": (post[i] - pre[i]) / LAMPORTS}
           for i in range(min(len(keys), len(pre), len(post))) if post[i] != pre[i]]
    sysx, tokx = [], []
    top = msg.get("instructions") or []
    groups = [(str(i), [x]) for i, x in enumerate(top)] + \
             [(f"{g.get('index')}.{j}", [x]) for g in meta.get("innerInstructions") or [] for j, x in enumerate(g.get("instructions") or [])]
    owner = {}
    for b in (meta.get("postTokenBalances") or []) + (meta.get("preTokenBalances") or []):
        if b.get("accountIndex") is not None and b["accountIndex"] < len(keys):
            owner[keys[b["accountIndex"]]] = (b.get("owner"), b.get("mint"), (b.get("uiTokenAmount") or {}).get("decimals"))
    for idx, (x,) in groups:
        p = x.get("parsed")
        if not isinstance(p, dict):
            continue
        info = p.get("info") or {}
        if x.get("program") == "system" and p.get("type") in ("transfer", "createAccount", "createAccountWithSeed", "transferWithSeed") and info.get("lamports"):
            sysx.append({"ix": idx, "source": info.get("source"), "destination": info.get("destination") or info.get("newAccount"),
                         "lamports": int(info["lamports"]), "sol": int(info["lamports"]) / LAMPORTS})
        elif x.get("program") in ("spl-token", "spl-token-2022") and p.get("type") == "closeAccount":
            lam = int(dict(zip(keys, pre)).get(info.get("account")) or 0)
            if not lam:                                      # opened in this transaction: what it was funded with
                lam = next((int((y.get("parsed") or {}).get("info", {}).get("lamports") or 0) for _, (y,) in groups
                            if isinstance(y.get("parsed"), dict) and y["parsed"].get("type") in ("createAccount", "createAccountWithSeed")
                            and y["parsed"].get("info", {}).get("newAccount") == info.get("account")), 0)
            if lam:
                sysx.append({"ix": idx, "type": "closeAccount", "account": info.get("account"), "source": info.get("owner"),
                             "destination": info.get("destination"), "lamports": lam, "sol": lam / LAMPORTS})
        elif x.get("program") in ("spl-token", "spl-token-2022") and p.get("type") in ("transfer", "transferChecked"):
            src, dst = info.get("source"), info.get("destination")
            so, do = owner.get(src, (None, None, None)), owner.get(dst, (None, None, None))
            amt = info.get("amount") or (info.get("tokenAmount") or {}).get("amount")
            dec = (info.get("tokenAmount") or {}).get("decimals", so[2] if so[2] is not None else do[2])
            tokx.append({"ix": idx, "mint": info.get("mint") or so[1] or do[1], "source": src, "destination": dst,
                         "source_owner": so[0] or info.get("authority"), "destination_owner": do[0], "raw": str(amt),
                         "decimals": dec, "ui": (int(amt) / 10 ** dec) if amt is not None and dec is not None else None})
    logs = " ".join(meta.get("logMessages") or [])
    kind = "other"
    if "Instruction: Create" in logs or any(isinstance(x.get("parsed"), dict) and x["parsed"].get("type") in ("initializeMint", "initializeMint2")
                                            for _, (x,) in groups):
        kind = "create"
    elif "Instruction: Buy" in logs:
        kind = "buy"
    elif "Instruction: Sell" in logs:
        kind = "sell"
    elif tokx or sysx:
        kind = "transfer"
    elif any(isinstance(x.get("parsed"), dict) and x["parsed"].get("type") == "closeAccount" for _, (x,) in groups):
        kind = "close"
    sig = ((tx.get("transaction") or {}).get("signatures") or [None])[0]
    return {"sig": sig, "slot": tx.get("slot"), "block_time": tx.get("blockTime"), "fee_payer": keys[0] if keys else None,
            "signers": signers, "account_keys": keys, "sol_changes": sol, "system_transfers": sysx, "token_transfers": tokx,
            "tx_type": kind, "err": None if meta.get("err") is None else json.dumps(meta["err"]), "source": source,
            "verification": "RAW_RPC_VERIFIED"}


def save_evidence(store, ev: dict, now=time.time) -> None:
    store.x("INSERT OR REPLACE INTO trace_tx (sig, slot, block_time, fee_payer, signers, account_keys, sol_changes, system_transfers, "
            "token_transfers, tx_type, err, source, verification, read_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ev["sig"], ev["slot"], ev["block_time"], ev["fee_payer"], json.dumps(ev["signers"]), json.dumps(ev["account_keys"]),
             json.dumps(ev["sol_changes"]), json.dumps(ev["system_transfers"]), json.dumps(ev["token_transfers"]), ev["tx_type"],
             ev["err"], ev["source"], ev["verification"], now()))


def research_addresses(root) -> dict[str, str]:
    """Full addresses named in the research files shipped with the app (result.json, esm_seed/*.json): a second
    pool for resolving abbreviations, marked as such (not a raw RPC read of this run)."""
    import glob
    out: dict[str, str] = {}
    for f in [os.path.join(root, "result.json")] + sorted(glob.glob(os.path.join(root, "esm_seed", "*.json"))):
        try:
            txt = open(f, encoding="utf-8").read()
        except OSError:
            continue
        for a in re.findall(r"[1-9A-HJ-NP-Za-km-z]{32,44}", txt):
            out.setdefault(a, os.path.basename(f))
    return out


def resolve_abbreviations(store, research: dict[str, str] | None = None) -> list[dict]:
    """INCOMPLETE identifiers 'PRE…SUF' matched against every address / signature actually read on chain (trace_tx
    account keys, signatures, edges). Resolved only when exactly ONE candidate matches; otherwise left INCOMPLETE with
    the candidates in the note (never guessed)."""
    addrs: set[str] = set()
    for r in store.q("SELECT account_keys FROM trace_tx"):
        addrs.update(json.loads(r["account_keys"] or "[]"))
    for r in store.q("SELECT src, dst FROM edges"):
        addrs.update((r["src"], r["dst"]))
    sigs = [r["sig"] for r in store.q("SELECT sig FROM trace_tx")]
    out = []
    for r in store.q("SELECT * FROM trace_seed WHERE status='INCOMPLETE'"):
        m = _ABBR.match(r["ref"].strip())
        if not m:
            continue
        pre, suf = m.groups()
        pool = sigs if r["kind"] == "signature" else addrs
        cand = sorted(a for a in pool if a.startswith(pre) and a.endswith(suf))
        via = "on-chain"
        if not cand and research and r["kind"] != "signature":
            cand = sorted(a for a in research if a.startswith(pre) and a.endswith(suf))
            via = "research"
        if len(cand) == 1 and via == "research":
            lab = KNOWN_LABELS.get(cand[0])
            store.x("UPDATE trace_seed SET status='RESOLVED', resolved=?, note=?, updated=? WHERE ref=? AND kind=? AND coin=? AND role=?",
                    (cand[0], f"khớp duy nhất trong dữ liệu nghiên cứu sẵn có ({research[cand[0]]}), chưa đọc giao dịch gốc trong lần này"
                     + (f"; nhãn: {lab[0]} ({lab[1]})" if lab else ""), time.time(), r["ref"], r["kind"], r["coin"], r["role"]))
            out.append({"ref": r["ref"], "resolved": cand[0], "evidence_sig": None, "via": "research", "label": lab})
            continue
        if len(cand) == 1:
            ev = None
            if r["kind"] != "signature":
                e = store.q("SELECT sig FROM edges WHERE src=? OR dst=? ORDER BY ts LIMIT 1", (cand[0], cand[0])) or \
                    store.q("SELECT sig FROM trace_tx WHERE account_keys LIKE ? LIMIT 1", (f'%"{cand[0]}"%',))
                ev = e[0]["sig"] if e else None
            store.x("UPDATE trace_seed SET status='RESOLVED', resolved=?, resolved_sig=?, updated=? WHERE ref=? AND kind=? AND coin=? AND role=?",
                    (cand[0], ev or (cand[0] if r["kind"] == "signature" else None), time.time(), r["ref"], r["kind"], r["coin"], r["role"]))
            out.append({"ref": r["ref"], "resolved": cand[0], "evidence_sig": ev, "via": "on-chain"})
        elif len(cand) > 1:
            store.x("UPDATE trace_seed SET note=?, updated=? WHERE ref=? AND kind=? AND coin=? AND role=?",
                    (f"{len(cand)} ứng viên khớp, không tự chọn: " + ", ".join(cand[:5]), time.time(), r["ref"], r["kind"], r["coin"], r["role"]))
    return out


class SeedRun:
    """Targeted on-chain reading for a research list, on `scan.Chain` (Helius with a SQLite cache of immutable
    answers: a page / transaction already read is never paid twice). Only getSignaturesForAddress, getTransaction and
    getAccountInfo are used (1 credit each); every real call is metered in rpc_usage (worker 'trace').
    Each root wallet becomes one trace job (so the page shows it); signatures go to the Gate B tables (wallet_sigs /
    wallet_queue: pages, last cursor, time span, complete or not), each transaction read to trace_tx (evidence),
    its flows to edges (kind 'trace') and the wallet's trades to wallet_trades."""

    VERSION = "seed-run-v1"

    def __init__(self, store, chain, log=print, now=time.time):
        from insiders.wallets import WalletHistory
        self.s, self.c, self.log, self.now = store, chain, log, now
        self.hist = WalletHistory(store, rpc=None, now=now, enabled=False)
        self.calls = 0
        self.job_start: dict[int, int] = {}                   # calls counter when a job was (re)opened

    def rpc(self, method: str, params: list, cache: bool = True):
        before = self.c.calls
        res = self.c.rpc(method, params, cache=cache).get("result")
        if self.c.calls > before:
            self.calls += 1
            self.s.usage(WORKER, method, res)
        return res

    # ------------------------------------------------------------ signatures (Gate B tables)
    def page_all(self, wallet: str, max_pages: int = 50, label: str = "seed") -> dict:
        """Every signature of `wallet`, newest first, 1000 a page until the end or max_pages. Resumes from the stored
        cursor; a finished wallet is not paged again."""
        self.s.x("INSERT OR IGNORE INTO wallets (wallet, cohort, source, label, priority, added) VALUES (?,?,?,?,?,?)",
                 (wallet, "SEED", "trace_seed", label, 9, self.now()))
        q = (self.s.q("SELECT * FROM wallet_queue WHERE wallet=?", (wallet,)) or [None])[0]
        if q and q["coverage"] == "full":
            return q
        if not q:
            self.s.x("INSERT INTO wallet_queue (wallet, priority, state, updated) VALUES (?,?,?,?)", (wallet, 9, "seed", self.now()))
            q = self.s.q("SELECT * FROM wallet_queue WHERE wallet=?", (wallet,))[0]
        pages, before, total = q["pages"] or 0, q["before_sig"], q["sigs"] or 0
        newest = q["newest_sig"]
        while pages < max_pages:
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            pg = self.rpc("getSignaturesForAddress", [wallet, opts], cache=bool(before)) or []
            pages += 1
            total += len(pg)
            for x in pg:
                self.s.x("INSERT OR IGNORE INTO wallet_sigs (wallet, sig, block_time, err) VALUES (?,?,?,?)",
                         (wallet, x["signature"], x.get("blockTime"), 0 if x.get("err") is None else 1))
            upd = {"pages": pages, "sigs": total, "updated": self.now(), "state": "seed"}
            if pg:
                before = pg[-1]["signature"]
                upd.update(before_sig=before, oldest_ts=pg[-1].get("blockTime"))
                if not newest:
                    newest = pg[0]["signature"]
                    upd.update(newest_sig=newest, newest_ts=pg[0].get("blockTime"))
            if len(pg) < 1000:
                upd["coverage"] = "full"
            else:
                upd["coverage"] = f"partial ({pages} trang x 1000)"
            cols = ", ".join(f"{k}=?" for k in upd)
            self.s.x(f"UPDATE wallet_queue SET {cols} WHERE wallet=?", (*upd.values(), wallet))
            if len(pg) < 1000:
                break
        q = self.s.q("SELECT * FROM wallet_queue WHERE wallet=?", (wallet,))[0]
        if q["coverage"] != "full":
            self.s.open_gap("wallet", wallet, q["before_sig"], None, f"seed: dừng ở trần {max_pages} trang", note="cũ hơn chưa đọc")
        return q

    def sigs_of(self, address: str, max_pages: int = 20) -> list[dict]:
        """Signatures of any account (a token account): not stored as a wallet, returned oldest first."""
        out, before = [], None
        for _ in range(max_pages):
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            pg = self.rpc("getSignaturesForAddress", [address, opts], cache=bool(before)) or []
            out += pg
            if len(pg) < 1000:
                break
            before = pg[-1]["signature"]
        return list(reversed(out))

    # ------------------------------------------------------------ jobs and reading
    def job(self, root: str, note: str) -> dict:
        t = self.now()
        old = self.s.q("SELECT * FROM trace_job WHERE root=? AND version=? ORDER BY id DESC LIMIT 1", (root, self.VERSION))
        if old:
            self.job_start.setdefault(old[0]["id"], self.calls)
            return old[0]
        with self.s.lock:
            cur = self.s.db.execute(
                "INSERT INTO trace_job (root, hops, direction, min_sol, sigs, max_nodes, call_cap, status, note, created, updated, version) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (root, 1, "both", 0.0, 0, 10_000, 0, "seed", note, t, t, self.VERSION))
            jid = cur.lastrowid
            self.s.db.execute("INSERT INTO trace_node (job, wallet, hop, state, updated) VALUES (?,?,0,'reading',?)", (jid, root, t))
            self.s.db.commit()
        self.job_start[jid] = self.calls
        return self.s.q("SELECT * FROM trace_job WHERE id=?", (jid,))[0]

    def tx(self, sig: str) -> dict | None:
        tx = self.rpc("getTransaction", [sig, TXP])
        if tx:
            save_evidence(self.s, evidence(tx, "helius"), self.now)
        return tx

    def read(self, job: dict, wallet: str, sigs: list[str]) -> int:
        n_flows = n_tx = 0
        for sig in sigs:
            done = self.s.q("SELECT parsed FROM wallet_sigs WHERE wallet=? AND sig=?", (wallet, sig))
            tx = self.tx(sig)
            if not tx:
                self.s.open_gap("seed-tx", wallet, sig, None, "getTransaction không trả kết quả")
                continue
            n_tx += 1
            self.hist.ingest(wallet, tx)
            if done:
                self.s.x("UPDATE wallet_sigs SET parsed=1 WHERE wallet=? AND sig=?", (wallet, sig))
            for f in flows(tx, wallet):
                self.s.add_edge(f["src"], f["dst"], f["asset"], f["amount"], tx.get("blockTime"), sig, "trace")
                n_flows += 1
                other = f["dst"] if f["dir"] == "out" else f["src"]
                if on_curve(other):
                    self.s.x("INSERT OR IGNORE INTO trace_node (job, wallet, hop, via, via_sig, state, updated) VALUES (?,?,?,?,?,?,?)",
                             (job["id"], other, 1, wallet, sig, "skipped" if is_service(other) else "leaf", self.now()))
        self.s.x("UPDATE trace_node SET tx_read=tx_read+?, flows=flows+?, sigs_read=sigs_read+?, updated=? WHERE job=? AND wallet=?",
                 (n_tx, n_flows, len(sigs), self.now(), job["id"], wallet))
        return n_tx

    def close(self, job: dict, wallet: str, reason: str) -> None:
        q = (self.s.q("SELECT * FROM wallet_queue WHERE wallet=?", (wallet,)) or [{}])[0]
        self.s.x("UPDATE trace_node SET state='done', reason=?, oldest_ts=?, newest_ts=?, updated=? WHERE job=? AND wallet=?",
                 (reason, q.get("oldest_ts"), q.get("newest_ts"), self.now(), job["id"], wallet))
        spent = self.calls - self.job_start.get(job["id"], self.calls)  # real (uncached) calls of this run of the job
        self.s.x("UPDATE trace_job SET status='done', calls=COALESCE(calls,0)+?, updated=? WHERE id=?", (spent, self.now(), job["id"]))

    def stored_sigs(self, wallet: str) -> list[dict]:
        return self.s.q("SELECT sig, block_time FROM wallet_sigs WHERE wallet=? AND err=0 ORDER BY block_time, sig", (wallet,))

    def verify_create(self, mint: str, creator: str | None) -> dict:
        """The coin's create transaction among the transactions read (type create, the mint signs, fee payer =
        listed creator): the mint's seed row becomes VERIFIED, with the signature as evidence."""
        rows = self.s.q("SELECT sig, fee_payer, signers, slot, block_time FROM trace_tx WHERE tx_type='create' AND signers LIKE ?",
                        (f'%"{mint}"%',))
        if not rows:
            return {"mint": mint, "verified": False}
        r = rows[0]
        ok = creator is None or (r["fee_payer"] == creator and creator in json.loads(r["signers"]))
        self.s.x("UPDATE trace_seed SET status=?, resolved_sig=?, note=?, updated=? WHERE ref=? AND kind='mint'",
                 ("VERIFIED" if ok else "MISMATCH", r["sig"], f"giao dịch tạo slot {r['slot']}, ví trả phí {r['fee_payer']}"
                  + ("" if ok else f" (KHÁC deployer trong danh sách {creator})"), self.now(), mint))
        return {"mint": mint, "verified": ok, "sig": r["sig"], "fee_payer": r["fee_payer"], "slot": r["slot"]}

    def mint_info(self, mint: str) -> dict:
        v = (self.rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}], cache=False) or {}).get("value") or {}
        info = ((v.get("data") or {}).get("parsed") or {}).get("info") or {} if isinstance(v.get("data"), dict) else {}
        return {"exists": bool(v), "program": v.get("owner"), "mint_authority": info.get("mintAuthority"),
                "freeze_authority": info.get("freezeAuthority"), "supply": info.get("supply"), "decimals": info.get("decimals"),
                "is_mint": bool(info) and "supply" in info}

    # ------------------------------------------------------------ the plan of a list
    def full(self, wallet: str, note: str, max_sigs: int = 3000) -> dict:
        """A small wallet: every signature and every transaction."""
        job = self.job(wallet, note)
        q = self.page_all(wallet, max_pages=max(1, max_sigs // 1000 + 1))
        if (q["sigs"] or 0) > max_sigs:
            self.close(job, wallet, f"{q['sigs']} chữ ký: quá {max_sigs}, chỉ đọc có mục tiêu")
            return {"wallet": wallet, "sigs": q["sigs"], "read": 0, "coverage": q["coverage"]}
        todo = [r["sig"] for r in self.stored_sigs(wallet)]
        n = self.read(job, wallet, todo)
        self.close(job, wallet, f"đọc đủ {n}/{len(todo)} giao dịch (coverage {q['coverage']})")
        return {"wallet": wallet, "sigs": q["sigs"], "read": n, "coverage": q["coverage"], "oldest_ts": q["oldest_ts"], "newest_ts": q["newest_ts"]}

    def targeted(self, wallet: str, note: str, mints: list[str], extra_sigs: list[str] = (), window: int = 30,
                 max_pages: int = 300, oldest: int = 25) -> dict:
        """A busy wallet: all signatures paged (counts, span), then only: its token account history of each mint
        (every buy / sell / transfer of that coin), `window` transactions before its first and after its last
        transaction of those coins (funding before the buy, where the SOL went after the sell), its `oldest` first
        transactions when the history is complete (initial funding), and extra_sigs."""
        from insiders.pnl import ata
        job = self.job(wallet, note)
        q = self.page_all(wallet, max_pages=max_pages)
        per_mint, coin_sigs, groups = {}, [], []
        for m in mints:
            mi = self.mint_info(m)
            acct = ata(wallet, m, mi["program"] or "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
            ss = [x for x in self.sigs_of(acct) if x.get("err") is None]
            per_mint[m] = {"token_account": acct, "program": mi["program"], "sigs": len(ss),
                           "first_ts": ss[0].get("blockTime") if ss else None, "last_ts": ss[-1].get("blockTime") if ss else None}
            coin_sigs += [x["signature"] for x in ss]
            groups.append([x["signature"] for x in ss])
        groups += [[x] for x in extra_sigs]
        allsig = self.stored_sigs(wallet)
        order = {r["sig"]: i for i, r in enumerate(allsig)}
        win = []
        for g in groups:                                 # per coin: before its first and after its last transaction
            idx = [order[x] for x in g if x in order]
            if idx:
                lo, hi = min(idx), max(idx)
                win += [r["sig"] for r in allsig[max(0, lo - window):lo]] + [r["sig"] for r in allsig[hi + 1:hi + 1 + window]]
        if q["coverage"] == "full":                     # the wallet's first transactions: where its first SOL came from
            win += [r["sig"] for r in allsig[:oldest]]
        win = list(dict.fromkeys(win))
        todo = list(dict.fromkeys(list(extra_sigs) + coin_sigs + win))
        n = self.read(job, wallet, todo)
        self.close(job, wallet, f"có mục tiêu: {len(coin_sigs)} giao dịch token, {len(win)} giao dịch quanh mốc, "
                                f"{len(extra_sigs)} chữ ký chỉ định; tổng chữ ký ví {q['sigs']} (coverage {q['coverage']})")
        return {"wallet": wallet, "sigs": q["sigs"], "coverage": q["coverage"], "oldest_ts": q["oldest_ts"], "newest_ts": q["newest_ts"],
                "per_mint": per_mint, "read": n, "window": len(win)}

    def _read_wallet(self, wallet: str, note: str, link_sig: str | None, full_max: int, pages: int, window: int, oldest: int) -> dict:
        q = self.page_all(wallet, max_pages=pages)
        if q["coverage"] == "full" and (q["sigs"] or 0) <= full_max:
            return {**self.full(wallet, note, full_max), "mode": "full"}
        if q["coverage"] != "full" and (q["sigs"] or 0) >= 1000 and q["newest_ts"] and q["oldest_ts"] and \
                (q["newest_ts"] - q["oldest_ts"]) < 86400 * pages:
            self.s.x("INSERT OR REPLACE INTO wallet_info (wallet, busy, checked, note) VALUES (?,?,?,?)",
                     (wallet, 1, self.now(), "seed: >= 1000 giao dịch/ngày"))
        r = self.targeted(wallet, note, [], [link_sig] if link_sig else [], window=window, max_pages=pages, oldest=oldest)
        return {**r, "mode": "targeted"}

    def next_hop(self, wallet: str, note: str, link_sig: str | None = None, children: int = 8, min_sol: float = 1.0) -> dict:
        """Two more layers from a wallet found by the first pass: the wallet itself (whole history when small,
        otherwise around the transaction that linked it), then its `children` largest SOL counterparties (person
        wallets, not hubs / exchanges / program accounts, >= min_sol), each read the same way at a smaller size."""
        known = {r["root"] for r in self.s.q("SELECT root FROM trace_job")}
        if not link_sig:
            e = self.s.q("SELECT sig FROM edges WHERE kind='trace' AND (src=? OR dst=?) ORDER BY amount DESC LIMIT 1", (wallet, wallet))
            link_sig = e[0]["sig"] if e else None
        top = self._read_wallet(wallet, note, link_sig, full_max=3000, pages=10, window=25, oldest=15)
        busy = {r["wallet"] for r in self.s.q("SELECT wallet FROM wallet_info WHERE busy=1")}
        cand: dict[str, dict] = {}
        for e in self.s.q("SELECT src, dst, amount, sig FROM edges WHERE kind='trace' AND asset='SOL' AND amount>=? AND (src=? OR dst=?) "
                          "ORDER BY amount DESC", (min_sol, wallet, wallet)):
            o = e["dst"] if e["src"] == wallet else e["src"]
            if o in known or o in busy or o in cand or not on_curve(o) or is_service(o):
                continue
            cand[o] = {"wallet": o, "amount": e["amount"], "sig": e["sig"], "dir": "out" if e["src"] == wallet else "in"}
        kids = []
        for c in list(cand.values())[:children]:
            r = self._read_wallet(c["wallet"], f"tầng 2 từ {wallet[:6]}… ({c['dir']} {c['amount']:.3f} SOL)", c["sig"],
                                  full_max=500, pages=3, window=15, oldest=10)
            kids.append({**c, "sigs": r.get("sigs"), "coverage": r.get("coverage"), "mode": r.get("mode"), "read": r.get("read")})
        return {"wallet": wallet, "link_sig": link_sig, "sigs": top.get("sigs"), "coverage": top.get("coverage"), "mode": top.get("mode"),
                "read": top.get("read"), "candidates": len(cand), "children": kids}

    def early(self, mint: str, n: int = 200, max_pages: int = 150) -> dict:
        """The first `n` transactions of a coin (all its signatures paged back to the create): evidence rows, so the
        early buyers' full addresses are on record (abbreviated identifiers resolve against them), and the trades of
        every listed wallet among them."""
        done = self.s.get(f"seed_early:{mint}")
        if done and done.get("read", 0) >= n:                  # already read: a coin's first transactions never change
            return {**done, "cached": True}
        sigs, before, pages = [], None, 0
        while pages < max_pages:
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            pg = self.rpc("getSignaturesForAddress", [mint, opts], cache=bool(before)) or []
            pages += 1
            sigs += pg
            if len(pg) < 1000:
                break
            before = pg[-1]["signature"]
        complete = pages < max_pages or len(sigs) % 1000 != 0
        first = [x for x in reversed(sigs) if x.get("err") is None][:n]
        seeds = {r["ref"] for r in self.s.q("SELECT ref FROM trace_seed WHERE kind='wallet' AND status IN ('SEED','RESOLVED')")} | \
                {r["resolved"] for r in self.s.q("SELECT resolved FROM trace_seed WHERE resolved IS NOT NULL")}
        buyers = set()
        for x in first:
            tx = self.tx(x["signature"])
            if not tx:
                continue
            ev = evidence(tx, "helius")
            for t in ev["token_transfers"]:
                if t["destination_owner"]:
                    buyers.add(t["destination_owner"])
            for w in seeds & set(ev["account_keys"]):
                self.hist.ingest(w, tx)
        out = {"mint": mint, "signatures": len(sigs), "pages": pages, "reached_create": complete,
               "read": len(first), "first_ts": first[0].get("blockTime") if first else None,
               "last_ts": first[-1].get("blockTime") if first else None, "token_receivers": len(buyers)}
        if complete:                                           # only a run that reached the create is final
            self.s.put(f"seed_early:{mint}", out)
        return out


if __name__ == "__main__":
    raise SystemExit(main())
