"""REAL-MONEY bot: follows the paper bot's plan E with real swaps. OFF unless the owner turns it on.

It decides nothing by itself: when the paper bot opens a plan-E position it buys LIVE_USD of that coin; when the paper
position sells 50 % (x2), 25 % (x5) or closes (stop / trailing / dead / 72 h), it sells the same share of the tokens it
really holds. Swaps are built by Jupiter (lite-api, free; routes the pump.fun curve and the pools after graduation),
signed HERE with the bot wallet's key (a local file, never logged, never sent anywhere) and sent through the server's
Helius key (public RPC when there is none).

Three locks, all needed for a real order: LIVEBOT=1 · the key file exists (LIVEBOT_KEYFILE) · the page switch is on.
And DRY-RUN by default: the transaction is built, signed and SIMULATED on chain (simulateTransaction), never sent,
until LIVEBOT_DRY=0. Limits (bankroll 500 USD, the owner's choice 2026-11-27): LIVE_USD per buy (10 for the first
50 real trades), MAX_OPEN positions, MAX_TRADES_DAY buys a day, DAILY_LOSS_USD realised loss a day -> stops until the
next UTC day, RESERVE_SOL always left for fees, a kill switch on the page. Orders: table live_order."""
from __future__ import annotations

import base64
import json
import os
import queue
import threading
import time
import urllib.request
from pathlib import Path

WSOL = "So11111111111111111111111111111111111111112"
JUP = os.environ.get("LIVEBOT_JUP") or "https://lite-api.jup.ag/swap/v1"
LIVE_USD = float(os.environ.get("LIVEBOT_USD") or 10)
MAX_OPEN = int(os.environ.get("LIVEBOT_MAX_OPEN") or 5)
MAX_TRADES_DAY = int(os.environ.get("LIVEBOT_MAX_TRADES_DAY") or 20)
DAILY_LOSS_USD = float(os.environ.get("LIVEBOT_DAILY_LOSS_USD") or 75)
RESERVE_SOL = float(os.environ.get("LIVEBOT_RESERVE_SOL") or 0.05)
SLIPPAGE_BPS = int(os.environ.get("LIVEBOT_SLIPPAGE_BPS") or 1500)          # 15 %: new coins move fast
PRIORITY_MAX_LAMPORTS = int(os.environ.get("LIVEBOT_PRIORITY_MAX_LAMPORTS") or 300_000)   # 0.0003 SOL at most
CONFIRM_S = 45
SELL_TRIES = ((SLIPPAGE_BPS, 1), (2500, 2), (4000, 4))        # a sell that fails is sent again: wider slippage, higher fee


def _http(url: str, body: dict | None = None, timeout: int = 20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "Accept": "application/json",
                                                         "User-Agent": "Mozilla/5.0"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def load_key(path: str | Path):
    """The bot wallet: a Solana CLI JSON array of 64 bytes, or the base58 private key exported by Phantom."""
    from solders.keypair import Keypair
    raw = Path(path).read_text(encoding="utf-8").strip()
    return Keypair.from_bytes(bytes(json.loads(raw))) if raw.startswith("[") else Keypair.from_base58_string(raw)


class LiveBot:
    def __init__(self, store, sol_usd, rpc, keypair=None, jup=_http, now=time.time, dry: bool | None = None):
        self.s, self.sol_usd, self.rpc, self.kp, self.jup, self.now = store, sol_usd, rpc, keypair, jup, now
        self.dry = (os.environ.get("LIVEBOT_DRY") or "1") != "0" if dry is None else dry
        self.q: queue.Queue = queue.Queue()
        self.stat = {"orders": 0, "errors": 0, "last_error": None, "skipped": 0, "last_skip": None}

    # -- switches
    @property
    def pubkey(self) -> str | None:
        return str(self.kp.pubkey()) if self.kp else None

    def on(self) -> bool:
        return bool(self.kp) and bool(self.s.get("livebot_on", False)) and not self.killed()

    def killed(self) -> bool:
        """Stopped for today: the daily loss limit, or the page's emergency stop."""
        return self.s.get("livebot_stop_day") == time.strftime("%Y-%m-%d", time.gmtime(self.now()))

    def on_for_sells(self) -> bool:
        """Sells of positions already bought go on after a stop: an open position is never abandoned."""
        return bool(self.kp) and bool(self.s.get("livebot_on", False))

    def set_on(self, on: bool) -> bool:
        self.s.put("livebot_on", bool(on))
        if on:
            self.s.put("livebot_stop_day", None)
        return self.on()

    # -- what the paper bot calls (in the stream thread: only queues, never waits)
    def paper_event(self, kind: str, p: dict, share: float = 1.0) -> None:
        if p.get("cfg") != "E" or not (self.on() if kind == "open" else self.on_for_sells()):
            return
        self.q.put((kind, dict(p), share))

    # -- limits
    def _day(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self.now()))

    def open_positions(self) -> int:
        return self.s.q("SELECT COUNT(DISTINCT pos_id) AS n FROM live_order WHERE status='ok' AND pos_id IN "
                        "(SELECT pos_id FROM live_order GROUP BY pos_id HAVING SUM(CASE WHEN kind='buy' THEN 1 ELSE 0 END) > 0 "
                        "AND MAX(CASE WHEN kind='sell_all' AND status='ok' THEN 1 ELSE 0 END) = 0)")[0]["n"]

    def today(self) -> dict:
        d0 = time.mktime(time.strptime(self._day(), "%Y-%m-%d")) - time.timezone
        rows = self.s.q("SELECT kind, sol FROM live_order WHERE status='ok' AND dry=0 AND t >= ?", (d0,))
        spent = sum(r["sol"] or 0 for r in rows if r["kind"] == "buy")
        back = sum(r["sol"] or 0 for r in rows if r["kind"] != "buy")
        return {"buys": sum(1 for r in rows if r["kind"] == "buy"), "spent_sol": spent, "back_sol": back}

    def _skip(self, why: str) -> None:
        self.stat["skipped"] += 1
        self.stat["last_skip"] = why

    def _balance_sol(self) -> float:
        return (self.rpc("getBalance", [self.pubkey]) or {}).get("value", 0) / 1e9

    def _held(self, pos_id: int) -> int:
        r = self.s.q("SELECT COALESCE(SUM(CASE WHEN kind='buy' THEN tokens ELSE -tokens END), 0) AS n FROM live_order "
                     "WHERE pos_id=? AND status='ok'", (pos_id,))
        return int(r[0]["n"] or 0)

    # -- one order
    def _swap(self, in_mint: str, out_mint: str, amount: int, slippage: int = SLIPPAGE_BPS, fee_x: int = 1) -> tuple[str, dict]:
        qte = self.jup(f"{JUP}/quote?inputMint={in_mint}&outputMint={out_mint}&amount={amount}&slippageBps={slippage}")
        if not qte or qte.get("error") or not qte.get("outAmount"):
            raise RuntimeError(f"không có tuyến: {(qte or {}).get('error')}")
        sw = self.jup(f"{JUP}/swap", {"quoteResponse": qte, "userPublicKey": self.pubkey, "wrapAndUnwrapSol": True,
                                      "dynamicComputeUnitLimit": True,
                                      "prioritizationFeeLamports": {"priorityLevelWithMaxLamports": {"maxLamports": PRIORITY_MAX_LAMPORTS * fee_x,
                                                                                                     "priorityLevel": "veryHigh"}}})
        from solders.transaction import VersionedTransaction
        tx = VersionedTransaction.from_bytes(base64.b64decode(sw["swapTransaction"]))
        signed = VersionedTransaction(tx.message, [self.kp])
        return base64.b64encode(bytes(signed)).decode(), qte

    def _execute(self, kind: str, p: dict, in_mint: str, out_mint: str, amount: int, slippage: int = SLIPPAGE_BPS, fee_x: int = 1,
                 note: str | None = None) -> str:
        """One order: returns its status ('ok' / 'failed' / 'unconfirmed' / 'error')."""
        with self.s.lock:
            cur = self.s.db.execute("INSERT INTO live_order (pos_id, mint, symbol, kind, t, status, dry, req_amount, note) VALUES (?,?,?,?,?,?,?,?,?)",
                                    (p["id"], p["mint"], p.get("symbol"), kind, self.now(), "sending", int(self.dry), amount, note))
            self.s.db.commit()
            oid = cur.lastrowid
        try:
            raw, qte = self._swap(in_mint, out_mint, amount, slippage, fee_x)
            if self.dry:                                       # built + signed + simulated, never sent
                sim = (self.rpc("simulateTransaction", [raw, {"encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True}])
                       or {}).get("value") or {}
                ok = sim.get("err") is None
                self._done(oid, "ok" if ok else "failed", None, qte, kind, note="DRY-RUN: mô phỏng" + ("" if ok else f" lỗi {sim.get('err')}"))
                return "ok" if ok else "failed"
            sig = self.rpc("sendTransaction", [raw, {"encoding": "base64", "skipPreflight": True, "maxRetries": 3}])
            self.s.x("UPDATE live_order SET sig=? WHERE id=?", (sig, oid))
            st = None
            for _ in range(CONFIRM_S // 3):
                v = ((self.rpc("getSignatureStatuses", [[sig]]) or {}).get("value") or [None])[0]
                if v and v.get("confirmationStatus") in ("confirmed", "finalized"):
                    st = v
                    break
                time.sleep(3)
            if not st:
                self._done(oid, "unconfirmed", sig, qte, kind, note=f"chưa xác nhận sau {CONFIRM_S}s")
                return "unconfirmed"
            if st.get("err") is not None:
                self._done(oid, "failed", sig, qte, kind, note=f"lỗi on-chain {st['err']}")
                return "failed"
            self._done(oid, "ok", sig, qte, kind, actual=self._actual(sig, p["mint"]))
            return "ok"
        except Exception as e:                                  # never stops the bot: shown on the page
            self.stat["errors"] += 1
            self.stat["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            self.s.x("UPDATE live_order SET status='error', note=? WHERE id=?", (self.stat["last_error"], oid))
            return "error"

    def _actual(self, sig: str, mint: str) -> dict | None:
        """What really moved in the wallet: SOL (fees included) and tokens, from the confirmed transaction itself."""
        try:
            tx = self.rpc("getTransaction", [sig, {"encoding": "jsonParsed", "commitment": "confirmed", "maxSupportedTransactionVersion": 0}])
        except RuntimeError:
            return None
        if not tx:
            return None
        meta = tx.get("meta") or {}
        keys = [k.get("pubkey") if isinstance(k, dict) else k for k in ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []]
        if self.pubkey not in keys:
            return None
        i = keys.index(self.pubkey)
        sol = ((meta.get("postBalances") or [0] * (i + 1))[i] - (meta.get("preBalances") or [0] * (i + 1))[i]) / 1e9
        tok = 0
        for rows, sign in ((meta.get("preTokenBalances"), -1), (meta.get("postTokenBalances"), 1)):
            for b in rows or []:
                if b.get("owner") == self.pubkey and b.get("mint") == mint:
                    tok += sign * int((b.get("uiTokenAmount") or {}).get("amount") or 0)
        return {"sol": sol, "tokens": tok}

    def _done(self, oid, status, sig, qte, kind, note=None, actual: dict | None = None) -> None:
        """Amounts as really moved (from the confirmed transaction: SOL with every fee, tokens); the quote when that
        could not be read (marked in the note). The transaction itself is the proof (sig on Solscan)."""
        sol = int(qte["inAmount"]) / 1e9 if kind == "buy" else int(qte["outAmount"]) / 1e9
        tok = int(qte["outAmount"]) if kind == "buy" else int(qte["inAmount"])
        if actual:
            sol, tok = abs(actual["sol"]), abs(actual["tokens"]) or tok
        elif status == "ok" and not self.dry:
            note = (note + " · " if note else "") + "số liệu theo báo giá (chưa đọc được giao dịch)"
        prev = (self.s.q("SELECT note FROM live_order WHERE id=?", (oid,)) or [{}])[0].get("note")
        note = " · ".join(x for x in (prev, note) if x) or None          # the attempt's note is kept
        self.s.x("UPDATE live_order SET status=?, sig=?, sol=?, tokens=?, note=?, done_t=? WHERE id=?",
                 (status, sig, sol, tok, note, self.now(), oid))
        self.stat["orders"] += 1

    def handle(self, kind: str, p: dict, share: float) -> None:
        if kind == "open":
            px = self.sol_usd()
            if not px:
                return self._skip("chưa có giá SOL")
            if self.open_positions() >= MAX_OPEN:
                return self._skip(f"đã có {MAX_OPEN} lệnh mở")
            t = self.today()
            if t["buys"] >= MAX_TRADES_DAY:
                return self._skip(f"đã đủ {MAX_TRADES_DAY} lệnh hôm nay")
            if (t["spent_sol"] - t["back_sol"]) * px >= DAILY_LOSS_USD:   # SOL out today not yet back, open positions included
                self.s.put("livebot_stop_day", self._day())     # the day's loss limit: no new buy until tomorrow (UTC)
                return self._skip(f"chạm giới hạn lỗ {DAILY_LOSS_USD:.0f} USD hôm nay")
            sol = LIVE_USD / px
            if not self.dry and self._balance_sol() - sol < RESERVE_SOL:
                return self._skip("số dư ví bot không đủ (giữ lại phí)")
            return self._execute("buy", p, WSOL, p["mint"], int(sol * 1e9))
        held = self._held(p["id"])
        if held <= 0:
            return
        amount = held if kind == "close" else int(held * share)
        if amount <= 0:
            return
        for k, (slip, fee_x) in enumerate(SELL_TRIES, 1):           # a stop must not stay stuck: retried, wider each time
            st = self._execute("sell_all" if kind == "close" else "sell_part", p, p["mint"], WSOL, amount, slip, fee_x,
                               note=f"lần {k}/{len(SELL_TRIES)} · trượt giá tối đa {slip / 100:.0f}%" if k > 1 else None)
            if st == "ok":
                return
        self.stat["last_error"] = f"bán {p.get('symbol') or p['mint'][:6]} không thành sau {len(SELL_TRIES)} lần"

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                kind, p, share = self.q.get(timeout=1)
            except queue.Empty:
                continue
            self.handle(kind, p, share)

    def status(self) -> dict:
        t = self.today()
        px = self.sol_usd() or 0
        return {"key": bool(self.kp), "wallet": self.pubkey, "on": self.on(), "dry": self.dry, "killed": self.killed(),
                "usd_per_buy": LIVE_USD, "max_open": MAX_OPEN, "max_trades_day": MAX_TRADES_DAY, "daily_loss_usd": DAILY_LOSS_USD,
                "open": self.open_positions(), "today": {**t, "pnl_usd": round((t["back_sol"] - t["spent_sol"]) * px, 2)},
                **self.stat, "recent": self.s.q("SELECT id, pos_id, mint, symbol, kind, t, status, dry, sol, tokens, sig, note "
                                                "FROM live_order ORDER BY id DESC LIMIT 40")}
