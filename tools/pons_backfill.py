"""Pons launchpad (Robinhood Chain, chain id 4663) history -> a separate research SQLite file. Read only: public RPC
eth_getLogs, nothing is sent on chain, the KOL-Radar database is not touched.

Events (Pons V2, factory 0x7eD598...): TokenLaunched / PoolGraduated on the factory, CurveBuy / CurveSell on each
token's own bonding-curve contract (the `curve` of TokenLaunched). Block times are interpolated from sampled blocks.
usage: python -I tools/pons_backfill.py OUT_DB DAYS        (resumable: continues from the last block stored)"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import urllib.request

RPC = "https://rpc.mainnet.chain.robinhood.com"
FACTORY = "0x7ed598bcef8bd9edd8c97a195c6d13f40801ec7e"
T_LAUNCH = "0x8d4aad4953d0ca700d468f3753aa14432d1b35b43ec6409f051fb6aa43a89607"
T_GRAD = "0x0a44ef75df69c534f43cd6c1aa3ef8983065fe5fe79ef9e79f6494e6f258c259"
T_BUY = "0xec36bf571f136799e8dc0b0b8bea4b04d8bd3d43de838aab0d5fc21d4cbfc455"
T_SELL = "0x8113d738abdcb6b38357e9d53a54a7157861a09031b453651f0fe7fe151f59df"
STEP = 20000

SCHEMA = """
CREATE TABLE IF NOT EXISTS launch (token TEXT PRIMARY KEY, curve TEXT, deployer TEXT, pair TEXT, threshold REAL,
    block INTEGER, t REAL, tx TEXT);
CREATE TABLE IF NOT EXISTS grad (token TEXT PRIMARY KEY, block INTEGER, t REAL, token_amt REAL, quote_amt REAL);
CREATE TABLE IF NOT EXISTS trade (curve TEXT, block INTEGER, idx INTEGER, t REAL, buy INTEGER, wallet TEXT,
    quote REAL, tokens REAL, fee REAL, tax REAL, tx TEXT, PRIMARY KEY (block, idx));
CREATE INDEX IF NOT EXISTS trade_curve ON trade (curve, block, idx);
CREATE TABLE IF NOT EXISTS blk (block INTEGER PRIMARY KEY, t INTEGER);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


def call(method, params, tries=6):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for i in range(tries):
        try:
            req = urllib.request.Request(RPC, body, {"Content-Type": "application/json", "User-Agent": "research-client"})
            d = json.load(urllib.request.urlopen(req, timeout=60))
            if "error" in d:
                raise RuntimeError(d["error"])
            return d["result"]
        except Exception:                                    # rate limit / timeout: back off
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def words(data: str) -> list[int]:
    h = data[2:]
    return [int(h[i:i + 64], 16) for i in range(0, len(h), 64)]


def addr(topic: str) -> str:
    return "0x" + topic[-40:]


class Clock:
    """Block -> unix time, linear between blocks sampled every ~STEP blocks."""

    def __init__(self, db):
        self.db = db
        self.pts = sorted(db.execute("SELECT block, t FROM blk").fetchall())

    def sample(self, b: int) -> None:
        t = int(call("eth_getBlockByNumber", [hex(b), False])["timestamp"], 16)
        self.db.execute("INSERT OR REPLACE INTO blk VALUES (?,?)", (b, t))
        self.pts = sorted(set(self.pts) | {(b, t)})

    def t(self, b: int) -> float:
        import bisect
        i = bisect.bisect_left(self.pts, (b, -1))
        if i < len(self.pts) and self.pts[i][0] == b:
            return float(self.pts[i][1])
        lo, hi = self.pts[max(0, i - 1)], self.pts[min(len(self.pts) - 1, i)]
        if hi[0] == lo[0]:
            return float(lo[1])
        return lo[1] + (b - lo[0]) * (hi[1] - lo[1]) / (hi[0] - lo[0])


def main(out: str, days: str = "14") -> None:
    db = sqlite3.connect(out)
    db.executescript(SCHEMA)
    head = int(call("eth_blockNumber", []), 16)
    b1 = call("eth_getBlockByNumber", [hex(head), False])
    b0 = call("eth_getBlockByNumber", [hex(head - 100000), False])
    bps = 100000 / (int(b1["timestamp"], 16) - int(b0["timestamp"], 16))
    start = int((db.execute("SELECT v FROM meta WHERE k='next'").fetchone() or [head - int(float(days) * 86400 * bps)])[0])
    clock = Clock(db)
    print(f"head {head} · {bps:.2f} blocks/s · from {start} ({(head - start) / bps / 86400:.1f} days)", flush=True)
    s = start
    while s <= head:
        e = min(head, s + STEP - 1)
        clock.sample(s)
        clock.sample(e)
        for lg in call("eth_getLogs", [{"fromBlock": hex(s), "toBlock": hex(e), "address": FACTORY, "topics": [[T_LAUNCH, T_GRAD]]}]):
            b, w = int(lg["blockNumber"], 16), words(lg["data"])
            if lg["topics"][0] == T_LAUNCH:
                db.execute("INSERT OR IGNORE INTO launch VALUES (?,?,?,?,?,?,?,?)",
                           (addr(lg["topics"][1]), addr(lg["topics"][2]), addr(lg["topics"][3]), "0x" + hex(w[0])[2:].zfill(40),
                            w[2] / 1e18, b, clock.t(b), lg["transactionHash"]))
            else:
                db.execute("INSERT OR IGNORE INTO grad VALUES (?,?,?,?,?)", (addr(lg["topics"][1]), b, clock.t(b), w[1] / 1e18, w[2] / 1e18))
        for lg in call("eth_getLogs", [{"fromBlock": hex(s), "toBlock": hex(e), "topics": [[T_BUY, T_SELL]]}]):
            b, w, buy = int(lg["blockNumber"], 16), words(lg["data"]), lg["topics"][0] == T_BUY
            quote, tokens = (w[0], w[1]) if buy else (w[1], w[0])
            db.execute("INSERT OR IGNORE INTO trade VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (lg["address"].lower(), b, int(lg["logIndex"], 16), clock.t(b), int(buy), addr(lg["topics"][1]),
                        quote / 1e18, tokens / 1e18, w[2] / 1e18, w[3] / 1e18, lg["transactionHash"]))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('next', ?)", (str(e + 1),))
        db.commit()
        s = e + 1
        if (s - start) // STEP % 25 == 0:
            n = db.execute("SELECT (SELECT COUNT(*) FROM launch), (SELECT COUNT(*) FROM grad), (SELECT COUNT(*) FROM trade)").fetchone()
            print(f"  block {s} ({100 * (s - start) / max(1, head - start):.0f}%) launches {n[0]} grads {n[1]} trades {n[2]}", flush=True)
    n = db.execute("SELECT (SELECT COUNT(*) FROM launch), (SELECT COUNT(*) FROM grad), (SELECT COUNT(*) FROM trade)").fetchone()
    print(f"done: launches {n[0]} grads {n[1]} trades {n[2]}")


if __name__ == "__main__":
    main(*sys.argv[1:])
