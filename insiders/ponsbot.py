"""Pons paper bot (Robinhood Chain 4663), 2026-11-28. PAPER ONLY: it reads public logs, never signs or sends anything.

The rule is FROZEN as found by tools/pons_search.py (14 days, positive in all 3 time parts at 8 s latency):
  signal  the net ETH bought into a coin's curve reaches SIGNAL_FRAC (20 %) of its graduation threshold while the coin
          is <= MAX_AGE_S (900 s) old (native-ETH launches only)
  entry   the first curve trade at or after signal + LATENCY_S (8 s), at that trade's price (net of fee and tax)
  exit    plan X: -20 % stop; from +20 % a 20 % trailing stop; at most 15 min (checked on each trade); no trade for
          60 min -> the last price; graduation -> the last curve price
  size    SIZE_ETH (0.02); own price impact on a constant-product curve with a PHANTOM_ETH virtual reserve, costs =
          (1 - 1 % curve fee - the coin's creator tax) on both sides
Judged on the new trades only (pre-registered: about 200 closed trades). Data: state_dir/pons_paper.db (its own file:
the KOL-Radar database is not touched). PONS_PAPER=0 turns it off."""
from __future__ import annotations

import json
import os
import sqlite3
import statistics as st
import threading
import time
import urllib.request
from pathlib import Path

RPC = os.environ.get("PONS_RPC") or "https://rpc.mainnet.chain.robinhood.com"
FACTORY = "0x7ed598bcef8bd9edd8c97a195c6d13f40801ec7e"
T_LAUNCH = "0x8d4aad4953d0ca700d468f3753aa14432d1b35b43ec6409f051fb6aa43a89607"
T_GRAD = "0x0a44ef75df69c534f43cd6c1aa3ef8983065fe5fe79ef9e79f6494e6f258c259"
T_BUY = "0xec36bf571f136799e8dc0b0b8bea4b04d8bd3d43de838aab0d5fc21d4cbfc455"
T_SELL = "0x8113d738abdcb6b38357e9d53a54a7157861a09031b453651f0fe7fe151f59df"
ETH_PAIR = "0x" + "0" * 40

SIGNAL_FRAC, MAX_AGE_S, LATENCY_S = 0.20, 900.0, 8.0
SL, ARM, TRAIL, MAX_HOLD_S, STALE_S = 0.20, 1.20, 0.20, 900.0, 3600.0
SIZE_ETH, PHANTOM_ETH, CURVE_FEE = 0.02, 1.68, 0.01
POLL_S, MAX_SPAN, START_BACK_S, FORGET_S = 3.0, 5000, 1200.0, 7200.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS pos (id INTEGER PRIMARY KEY AUTOINCREMENT, curve TEXT UNIQUE, token TEXT, t0 REAL,
    signal_t REAL, entry_t REAL, entry_p REAL, net_in REAL, tax REAL, impact REAL, status TEXT, peak REAL,
    exit_t REAL, exit_p REAL, ratio REAL, pnl REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


def _words(data: str) -> list[int]:
    h = data[2:]
    return [int(h[i:i + 64], 16) for i in range(0, len(h), 64)]


def _addr(topic: str) -> str:
    return "0x" + topic[-40:]


class Rpc:
    def __init__(self, url: str = RPC):
        self.url, self.calls = url, 0

    def __call__(self, method: str, params: list):
        self.calls += 1
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        req = urllib.request.Request(self.url, body, {"Content-Type": "application/json", "User-Agent": "research-client"})
        d = json.load(urllib.request.urlopen(req, timeout=30))
        if "error" in d:
            raise RuntimeError(str(d["error"])[:120])
        return d["result"]


class PonsBot:
    def __init__(self, db_path, rpc=None, now=time.time):
        self.db = sqlite3.connect(str(db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.rpc, self.now, self.lock = rpc or Rpc(), now, threading.RLock()
        self.coins: dict[str, dict] = {}                     # curve -> live state of a young coin
        self.open: dict[str, dict] = {r["curve"]: dict(r) for r in self.db.execute("SELECT * FROM pos WHERE status IN ('wait','open')")}
        self.stat = {"block": None, "lag_s": None, "launches": 0, "trades": 0, "signals": 0, "rpc_calls": 0, "error": None,
                     "last_poll": None}

    # -- one chain event at a time (the same logic as tools/pons_study.py)
    def on_launch(self, token, curve, pair, thr, t):
        if pair != ETH_PAIR or thr <= 0:
            return
        self.coins[curve] = {"token": token, "t0": t, "thr": thr, "net": 0.0, "taxes": [], "fired": False, "last_p": None}
        self.stat["launches"] += 1

    def on_trade(self, curve, t, buy, quote, tokens, fee, tax):
        if tokens <= 0:
            return
        p = (quote - fee - tax) / tokens if buy else (quote + fee + tax) / tokens
        c = self.coins.get(curve)
        if c is not None:
            self.stat["trades"] += 1
            c["net"] += quote if buy else -quote
            c["last_p"] = p
            if buy and quote > 0:
                c["taxes"].append(tax / quote)
            if not c["fired"] and t - c["t0"] <= MAX_AGE_S and c["net"] >= SIGNAL_FRAC * c["thr"] and curve not in self.open:
                c["fired"] = True
                self.stat["signals"] += 1
                row = {"curve": curve, "token": c["token"], "t0": c["t0"], "signal_t": t, "status": "wait", "peak": 1.0,
                       "tax": st.median(c["taxes"]) if c["taxes"] else 0.0}
                cur = self.db.execute("INSERT OR IGNORE INTO pos (curve, token, t0, signal_t, status, peak, tax) VALUES (?,?,?,?,?,?,?)",
                                      (curve, row["token"], row["t0"], t, "wait", 1.0, row["tax"]))
                row["id"] = cur.lastrowid
                self.open[curve] = row
                return                                       # the signal trade itself is never the entry
        p_ = self.open.get(curve)
        if p_ is None:
            return
        p_["last_p"] = p
        if p_["status"] == "wait":
            if t >= p_["signal_t"] + LATENCY_S:
                net_in = c["net"] if c is not None else 0.0
                R = PHANTOM_ETH + max(net_in, 0.0)
                self._set(p_, status="open", entry_t=t, entry_p=p, net_in=net_in, impact=(R / (R + SIZE_ETH)) ** 2, peak=1.0)
            return
        r = p / p_["entry_p"]
        if t - p_["entry_t"] > MAX_HOLD_S:
            return self._close(p_, t, p, "hết 15 phút")
        if r > (p_.get("peak") or 1.0):
            self._set(p_, peak=r)                            # kept on disk: a restart must not forget an armed trailing stop
        if r <= 1 - SL:
            return self._close(p_, t, p, "cắt lỗ -20%")
        if p_["peak"] >= ARM and r <= p_["peak"] * (1 - TRAIL):
            return self._close(p_, t, p, f"trailing -20% từ đỉnh x{p_['peak']:.2f}")

    def on_grad(self, token, t):
        for curve, p_ in list(self.open.items()):
            if p_["token"] == token:
                if p_["status"] == "wait":
                    self._set(p_, status="closed", exit_t=t, reason="không vào: tốt nghiệp khi đang chờ")
                    self.open.pop(curve, None)
                else:
                    self._close(p_, t, p_.get("last_p") or p_["entry_p"], "tốt nghiệp (giá cuối trên curve)")

    def sweep(self, t_chain):
        """No trade for STALE_S after the entry: closed at the last price; old coins forgotten."""
        for curve, p_ in list(self.open.items()):
            if p_["status"] == "open" and t_chain - p_["entry_t"] > STALE_S:
                self._close(p_, t_chain, p_.get("last_p") or p_["entry_p"], "không có giao dịch 60 phút (giá cuối)")
            elif p_["status"] == "wait" and t_chain - p_["signal_t"] > STALE_S:
                self._set(p_, status="closed", exit_t=t_chain, reason="không vào: không có giao dịch sau tín hiệu")
                self.open.pop(curve, None)
        for curve, c in list(self.coins.items()):
            if t_chain - c["t0"] > FORGET_S and curve not in self.open:
                del self.coins[curve]

    def _close(self, p_, t, price, reason):
        ratio = price / p_["entry_p"] * (p_.get("impact") or 1.0)
        keep = 1 - CURVE_FEE - (p_.get("tax") or 0.0)
        pnl = ratio * keep * keep - 1
        self._set(p_, status="closed", exit_t=t, exit_p=price, ratio=ratio, pnl=pnl, reason=reason)
        self.open.pop(p_["curve"], None)

    def _set(self, p_, **kw):
        p_.update(kw)
        cols = ", ".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE pos SET {cols} WHERE curve=?", (*kw.values(), p_["curve"]))

    # -- polling the chain
    def _block_t(self, b: int) -> float:
        return float(int(self.rpc("eth_getBlockByNumber", [hex(b), False])["timestamp"], 16))

    def poll(self) -> int:
        head = int(self.rpc("eth_blockNumber", []), 16)
        row = self.db.execute("SELECT v FROM meta WHERE k='next'").fetchone()
        if row is None:                                     # first start: the last START_BACK_S, so young coins are known
            t_head = self._block_t(head)
            start = max(0, head - int(START_BACK_S * (head - (h2 := head - 20000)) / max(1.0, t_head - self._block_t(h2))))
        else:
            start = int(row[0])
        if start > head:
            return 0
        end = min(head, start + MAX_SPAN - 1)
        t0, t1 = self._block_t(start), self._block_t(end)
        bt = (lambda b: t0 + (b - start) * (t1 - t0) / max(1, end - start))
        logs = self.rpc("eth_getLogs", [{"fromBlock": hex(start), "toBlock": hex(end), "address": FACTORY, "topics": [[T_LAUNCH, T_GRAD]]}])
        logs += self.rpc("eth_getLogs", [{"fromBlock": hex(start), "toBlock": hex(end), "topics": [[T_BUY, T_SELL]]}])
        logs.sort(key=lambda x: (int(x["blockNumber"], 16), int(x["logIndex"], 16)))
        with self.lock:
            for lg in logs:
                b, w, tp = int(lg["blockNumber"], 16), _words(lg["data"]), lg["topics"][0]
                t = bt(b)
                if tp == T_LAUNCH:
                    self.on_launch(_addr(lg["topics"][1]), _addr(lg["topics"][2]), "0x" + hex(w[0])[2:].zfill(40), w[2] / 1e18, t)
                elif tp == T_GRAD:
                    self.on_grad(_addr(lg["topics"][1]), t)
                else:
                    buy = tp == T_BUY
                    quote, tokens = (w[0], w[1]) if buy else (w[1], w[0])
                    self.on_trade(lg["address"].lower(), t, buy, quote / 1e18, tokens / 1e18, w[2] / 1e18, w[3] / 1e18)
            self.sweep(t1)
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('next', ?)", (str(end + 1),))
            self.db.commit()
        self.stat.update(block=end, lag_s=round(self.now() - t1, 1), rpc_calls=self.rpc.calls, last_poll=self.now())
        return end - start + 1

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                n = self.poll()
                self.stat["error"] = None
            except Exception as e:                               # RPC down: retried, shown on /healthz
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:100]}"
                n = 0
            stop.wait(0.2 if n >= MAX_SPAN else POLL_S)

    # -- page
    def summary(self, limit: int = 60) -> dict:
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM pos ORDER BY id DESC LIMIT ?", (limit,))]
            done = [r["pnl"] for r in self.db.execute("SELECT pnl FROM pos WHERE status='closed' AND pnl IS NOT NULL")]
            days = {}
            for t, pnl in self.db.execute("SELECT exit_t, pnl FROM pos WHERE status='closed' AND pnl IS NOT NULL"):
                d = time.strftime("%Y-%m-%d", time.localtime(t))
                days.setdefault(d, []).append(pnl)
        return {"rule": "tiền vào ròng đạt 20% curve trong 15 phút đầu · vào sau 8 giây · thoát kiểu X · 0,02 ETH (giấy)",
                "closed": len(done), "target": 200, "mean": st.mean(done) if done else None,
                "median": st.median(done) if done else None, "win": (sum(x > 0 for x in done) / len(done)) if done else None,
                "sum_eth": sum(done) * SIZE_ETH, "open": sum(1 for r in self.open.values() if r["status"] == "open"),
                "waiting": sum(1 for r in self.open.values() if r["status"] == "wait"),
                "days": [{"day": d, "n": len(v), "mean": st.mean(v), "sum_eth": sum(v) * SIZE_ETH} for d, v in sorted(days.items())],
                "rows": rows, "stat": dict(self.stat)}


def start(state_dir) -> PonsBot | None:
    if os.environ.get("PONS_PAPER") == "0":
        return None
    bot = PonsBot(Path(state_dir) / "pons_paper.db")
    threading.Thread(target=bot.run, args=(threading.Event(),), daemon=True, name="ponsbot").start()
    return bot


PAGE = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pons Paper</title><style>
:root{--bg:#f7f7f5;--fg:#1d1d1b;--mut:#6b6b66;--card:#fff;--line:#e3e3de;--up:#127a3f;--dn:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#0b0d10;--fg:#e8e8e3;--mut:#9a9a94;--card:#14171b;--line:#262a30;--up:#4cc27a;--dn:#ef6b62}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}
main{max-width:880px;margin:0 auto;padding:16px}h1{font-size:20px;margin:0 0 4px}.mut{color:var(--mut);font-size:13px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:14px 0}
.t{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}.t b{display:block;font-size:20px}
table{width:100%;border-collapse:collapse;font-size:13px;background:var(--card)}td,th{padding:6px;border-bottom:1px solid var(--line);text-align:left}
.up{color:var(--up)}.dn{color:var(--dn)}.wrap{overflow-x:auto}h2{font-size:16px;margin:18px 0 6px}
</style></head><body><main><h1>Pons · bot giấy</h1><div class="mut" id="rule"></div>
<div class="tiles" id="tiles"></div><h2>Theo ngày</h2><div class="wrap"><table id="days"></table></div>
<h2>Lệnh gần nhất</h2><div class="wrap"><table id="rows"></table></div><p class="mut" id="st"></p></main><script>
const pc=v=>v==null?"–":(v>0?"+":"")+(100*v).toFixed(1)+"%",cl=v=>v==null?"":v>0?"up":"dn";
let code="";try{code=JSON.parse(localStorage.getItem("insAccessCode")||'""')}catch(e){}
async function tick(){try{const r=await fetch("/api/pons",{headers:{"X-Access-Code":code},cache:"no-store"});const d=await r.json();
document.getElementById("rule").textContent="Quy tắc cố định: "+d.rule+" · chấm khi đủ "+d.target+" lệnh đóng. Không phải lời khuyên đầu tư.";
const T=[["Lệnh đã đóng",d.closed+" / "+d.target],["TB mỗi lệnh",pc(d.mean),cl(d.mean)],["Trung vị",pc(d.median),cl(d.median)],["Tỉ lệ thắng",d.win==null?"–":(100*d.win).toFixed(0)+"%"],["Tổng (ETH, giấy)",(d.sum_eth>0?"+":"")+d.sum_eth.toFixed(4),cl(d.sum_eth)],["Đang giữ / chờ",d.open+" / "+d.waiting]];
document.getElementById("tiles").innerHTML=T.map(x=>`<div class="t"><span class="mut">${x[0]}</span><b class="${x[2]||""}">${x[1]}</b></div>`).join("");
document.getElementById("days").innerHTML="<tr><th>Ngày</th><th>Lệnh</th><th>TB</th><th>Tổng ETH</th></tr>"+d.days.slice().reverse().map(x=>`<tr><td>${x.day}</td><td>${x.n}</td><td class="${cl(x.mean)}">${pc(x.mean)}</td><td class="${cl(x.sum_eth)}">${x.sum_eth.toFixed(4)}</td></tr>`).join("");
const tm=t=>t?new Date(t*1000).toLocaleTimeString("vi-VN",{hour:"2-digit",minute:"2-digit"}):"–";
document.getElementById("rows").innerHTML="<tr><th>Vào</th><th>Token</th><th>Trạng thái</th><th>Lãi/lỗ</th><th>Lý do</th></tr>"+d.rows.map(x=>`<tr><td>${tm(x.entry_t||x.signal_t)}</td><td><a href="https://robinhoodchain.blockscout.com/token/${x.token}" target="_blank" rel="noopener">${x.token.slice(0,8)}…</a></td><td>${x.status=="open"?"đang giữ":x.status=="wait"?"chờ 8 giây":"đã đóng"}</td><td class="${cl(x.pnl)}">${pc(x.pnl)}</td><td>${x.reason||""}</td></tr>`).join("");
const s=d.stat;document.getElementById("st").textContent=`khối ${s.block} · trễ ${s.lag_s}s · coin mới ${s.launches} · tín hiệu ${s.signals}`+(s.error?" · lỗi: "+s.error:"");
}catch(e){document.getElementById("st").textContent="lỗi tải: "+e}}
tick();setInterval(tick,15000);</script></body></html>"""
