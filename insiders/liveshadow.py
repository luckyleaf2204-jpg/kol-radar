"""SHADOW of the real bot (owner's choice "A", 2026-12-03): no wallet, no key, no transaction. When the paper bot
really enters a plan in LIVEBOT_PLANS (default XB30) it asks Jupiter at once what that SOL would buy; when the paper
position closes it asks what those tokens would sell for. Both quotes are real routes at the real moment (curve or
pool after graduation, price impact of our own size included), so shadow ratio vs paper ratio = how far the paper
result is from what a real order would get. Not measured: failed / late transactions, MEV, the priority fee actually
paid (a fixed TX_COST_SOL per leg is charged instead). Table nc_shadow (side table, created here, not a migration).
LIVEBOT_SHADOW=1 turns it on; site.start_shadow starts it only when the real bot is off."""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import urllib.request

WSOL = "So11111111111111111111111111111111111111112"
JUP = os.environ.get("LIVEBOT_JUP") or "https://lite-api.jup.ag/swap/v1"
SLIPPAGE_BPS = 1500
TX_COST_SOL = 0.000305          # base fee + the real bot's priority fee cap (0.0003 SOL), per leg

SCHEMA = """CREATE TABLE IF NOT EXISTS nc_shadow (pos_id INTEGER PRIMARY KEY, mint TEXT, symbol TEXT, cfg TEXT,
  buy_t REAL, buy_lamports INTEGER, tokens INTEGER, buy_impact REAL, buy_route TEXT, buy_err TEXT,
  sell_t REAL, sell_lamports INTEGER, sell_impact REAL, sell_route TEXT, sell_err TEXT)"""


def plans() -> set[str]:
    return {x.strip() for x in (os.environ.get("LIVEBOT_PLANS") or "XB30").split(",") if x.strip()}


def _http(url: str, timeout: int = 10):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "research-client"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def _route(q: dict) -> str:
    return ",".join(dict.fromkeys(((r.get("swapInfo") or {}).get("label") or "?") for r in q.get("routePlan") or []))[:80]


class Shadow:
    def __init__(self, store, jup=_http, now=time.time, plan_set: set[str] | None = None):
        self.s, self.jup, self.now = store, jup, now
        self.plans = plan_set if plan_set is not None else plans()
        self.q: queue.Queue = queue.Queue()
        self.stat = {"buys": 0, "sells": 0, "orders": 0, "errors": 0, "last_error": None}
        self.s.x(SCHEMA)

    # the real bot's switches, so the page and /healthz treat the shadow as "real bot off"
    kp, dry = None, True

    def on(self) -> bool:
        return False

    def killed(self) -> bool:
        return False

    def set_on(self, on: bool) -> bool:
        return False

    def status(self) -> dict:
        return {"enabled": False, "shadow": {**self.stat, "plans": sorted(self.plans)},
                "note": "bot tiền thật TẮT · đang chạy bot bóng: chỉ hỏi giá Jupiter lúc " + ",".join(sorted(self.plans)) + " mua / bán, không ví, không giao dịch"}

    def paper_event(self, kind: str, p: dict, share: float = 1.0) -> None:
        if p.get("cfg") in self.plans and kind in ("open", "close"):
            self.q.put((kind, dict(p)))

    def _quote(self, a: str, b: str, amount: int) -> dict:
        q = self.jup(f"{JUP}/quote?inputMint={a}&outputMint={b}&amount={amount}&slippageBps={SLIPPAGE_BPS}")
        if not q or q.get("error") or not q.get("outAmount"):
            raise RuntimeError(f"không có tuyến: {(q or {}).get('error')}")
        return q

    def handle(self, kind: str, p: dict) -> None:
        t = self.now()
        if kind == "open":
            lam = int((p.get("size_sol") or 0) * 1e9)
            if lam <= 0:
                return
            try:
                q = self._quote(WSOL, p["mint"], lam)
                self.s.x("INSERT OR REPLACE INTO nc_shadow (pos_id, mint, symbol, cfg, buy_t, buy_lamports, tokens, buy_impact, buy_route) "
                         "VALUES (?,?,?,?,?,?,?,?,?)", (p["id"], p["mint"], p.get("symbol"), p["cfg"], t, lam, int(q["outAmount"]),
                                                        float(q.get("priceImpactPct") or 0), _route(q)))
                self.stat["buys"] += 1
            except Exception as e:
                self._err(f"{type(e).__name__}: {str(e)[:100]}")
                self.s.x("INSERT OR REPLACE INTO nc_shadow (pos_id, mint, symbol, cfg, buy_t, buy_lamports, buy_err) VALUES (?,?,?,?,?,?,?)",
                         (p["id"], p["mint"], p.get("symbol"), p["cfg"], t, lam, self.stat["last_error"]))
            return
        r = self.s.q("SELECT tokens FROM nc_shadow WHERE pos_id=?", (p["id"],))
        if not r or not r[0]["tokens"]:
            return
        try:
            q = self._quote(p["mint"], WSOL, int(r[0]["tokens"]))
            self.s.x("UPDATE nc_shadow SET sell_t=?, sell_lamports=?, sell_impact=?, sell_route=? WHERE pos_id=?",
                     (t, int(q["outAmount"]), float(q.get("priceImpactPct") or 0), _route(q), p["id"]))
            self.stat["sells"] += 1
        except Exception as e:
            self._err(f"{type(e).__name__}: {str(e)[:100]}")
            self.s.x("UPDATE nc_shadow SET sell_t=?, sell_err=? WHERE pos_id=?", (t, self.stat["last_error"], p["id"]))

    def _err(self, why: str) -> None:
        self.stat["errors"] += 1
        self.stat["last_error"] = why

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                kind, p = self.q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.handle(kind, p)
            except Exception as e:                              # never stops the paper bot
                self._err(f"{type(e).__name__}: {str(e)[:100]}")


def ratio(row: dict) -> float | None:
    """What the wallet would get back per SOL in, the two legs' fixed cost included."""
    if not row.get("buy_lamports") or not row.get("sell_lamports"):
        return None
    return (row["sell_lamports"] / 1e9 - 2 * TX_COST_SOL) / (row["buy_lamports"] / 1e9)
