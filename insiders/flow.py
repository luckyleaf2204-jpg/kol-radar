"""Plans X (Early Flow Entry) and S (First Pullback Entry): the owner's 2026-11-27 test plan, PAPER only.

One set of measures for both (15 / 30 / 60 s windows), computed from the trades the log stream already has; the same
functions run live (ncbot) and in the replay (tools/replay_xs.py), so both see the same rules.

  buy / sell volume (SOL), net flow = buy - sell, buyers, NEW buyers (first buy of that wallet in the window)
  independent buyers  buyers that are not the dev and not of the launch cluster (bought in the creation slot or in
                      the first EARLY_S seconds); wallets whose first buy shares a slot count as ONE buyer
  top share           the largest wallet's part of the buy volume of the last 60 s (dev excluded)
  dev                 part of the dev's tokens already sold; a dev sale in the last 30 s
  cluster selling     the launch cluster sold > CLUSTER_SELL of the tokens it held, in the last 30 s
  liquidity           real SOL in the bonding curve (exit at an acceptable price impact needs >= MIN_REAL_SOL)
  funding             (live, after the rules pass) the last SOL funder of the top buyers: 2 of them funded by the
                      same wallet = one buyer split in several wallets -> skipped. Only these few wallets are traced.

X (age 60..120 s; 0..60 s only observed): net flow > 0 in the two last 15 s windows, >= 5 independent buyers, new
buyers in the last 15 s >= 2 and not fewer than in the 15 s before, buy volume kept (>= 80 % of the window before),
dev sold <= 20 % and not in the last 30 s, the cluster not selling, >= 2 real SOL, not vertical (<= x1.6 in 30 s and
<= x5 from launch); out when one wallet is > 30 % of the buys of the last 60 s or the 60 s net flow is negative.

S (age 120..300 s): a first run (peak >= x1.5 the launch price), a pullback of 10..25 % from that peak, selling lower
than in the 15 s before, net flow > 0 in the last 15 s, >= 2 new buyers in it, the price breaking the high of the bounce
(above every trade since the low, and >= 5 % over the low), dev / cluster not distributing; out when the price is back
within 5 % of the peak (no room left), the curve lost > 40 % of its real SOL since the peak, or selling rose two
windows in a row. A deeper fall than 25 % waits for a new peak.

Exits, the same for both (and plan F): stop -20 %; from +20 % a 20 % trailing stop; at most 15 min."""
from __future__ import annotations

import math
import statistics as st

K_CURVE = 30.0 * 1_073_000_000                                 # virtual SOL x virtual tokens of a pump.fun curve
EARLY_S = 3
CLUSTER_SELL = 0.10
MIN_REAL_SOL = 2.0
X_FROM, X_TO, S_FROM, S_TO = 60, 120, 120, 300
# X numbers; X2 (2026-11-28, tools/x_variants.py: the variant that held best out of sample, still unproven) is X with
# a later window, more independent buyers, a smaller top wallet and no steep rise; it exits with a -30 % stop.
X_RULES = {"X": dict(lo=X_FROM, hi=X_TO, indep=5, top=0.30, rise30=1.6, rise0=5.0),
           "X2": dict(lo=60, hi=180, indep=12, top=0.20, rise30=1.3, rise0=3.0)}
KEEP_S = S_TO + 30                                             # trades a coin keeps in memory for these plans


def real_sol(price: float | None) -> float:
    """Real SOL in the curve from the price (constant product of the virtual reserves)."""
    return max(0.0, math.sqrt(price * K_CURVE) - 30.0) if price else 0.0


def features(trades: list, t0: float, create_slot, t: float) -> dict:
    """trades: (t, wallet, buy, sol, tokens, price, slot, dev) in time order, only those <= t are used."""
    tr = [x for x in trades if x[0] <= t]
    first: dict[str, tuple] = {}
    for x in tr:
        if x[2] and not x[7] and x[1] not in first:
            first[x[1]] = x
    cluster = {w for w, x in first.items() if x[6] == create_slot or x[0] - t0 <= EARLY_S}

    def win(a, b):
        xs = [x for x in tr if a < x[0] <= b]
        buy = sum(x[3] for x in xs if x[2] and not x[7])
        sell = sum(x[3] for x in xs if not x[2])
        new = sum(1 for w, x in first.items() if a < x[0] <= b)
        return {"buy": buy, "sell": sell, "net": buy - sell, "new": new, "buyers": len({x[1] for x in xs if x[2] and not x[7]})}
    w = {k: win(t - a, t - b) for k, (a, b) in {"15": (15, 0), "15p": (30, 15), "15pp": (45, 30), "30": (30, 0), "60": (60, 0)}.items()}
    slots = {x[6] for ww, x in first.items() if ww not in cluster}
    by: dict[str, float] = {}
    for x in tr:
        if x[2] and not x[7] and x[0] > t - 60:
            by[x[1]] = by.get(x[1], 0.0) + x[3]
    dev_in = sum(x[4] for x in tr if x[7] and x[2])
    dev_out = sum(x[4] for x in tr if x[7] and not x[2])
    held = {}
    for x in tr:
        if x[1] in cluster:
            held[x[1]] = held.get(x[1], 0.0) + (x[4] if x[2] else -x[4])
    c_sold30 = sum(x[4] for x in tr if x[1] in cluster and not x[2] and x[0] > t - 30)
    c_held = sum(max(0.0, v) for v in held.values()) + c_sold30
    ps = [x[5] for x in tr if x[5]]
    p = ps[-1] if ps else None
    p30 = [x[5] for x in tr if x[5] and x[0] > t - 30]
    return {"t": t, "age": t - t0, "price": p, "p0": ps[0] if ps else None, "w": w,
            "independent": len(slots), "buyers": len(first),
            "top_share": max(by.values()) / sum(by.values()) if by and sum(by.values()) > 0 else 0.0,
            "dev_sold": dev_out / dev_in if dev_in else 0.0,
            "dev_sell_30": any(x[7] and not x[2] and x[0] > t - 30 for x in tr),
            "cluster_sell_30": c_sold30 / c_held if c_held > 0 else 0.0,
            "real_sol": real_sol(p), "rise_30": p / min(p30) if p and p30 else 1.0}


def _common_out(f: dict) -> list[str]:
    out = []
    if f["dev_sold"] > 0.20:
        out.append(f"dev đã bán {f['dev_sold']:.0%}")
    if f["dev_sell_30"]:
        out.append("dev vừa bán")
    if f["cluster_sell_30"] > CLUSTER_SELL:
        out.append(f"nhóm ví mở màn đang bán {f['cluster_sell_30']:.0%}")
    if f["real_sol"] < MIN_REAL_SOL:
        out.append(f"thanh khoản {f['real_sol']:.1f} SOL")
    return out


def x_check(f: dict, plan: str = "X") -> list[str]:
    """Plan X (or a variant of X_RULES) at one moment: [] = enter, else why not (the first reasons)."""
    w, out, r = f["w"], [], X_RULES[plan]
    if not r["lo"] <= f["age"] <= r["hi"]:
        return [f"ngoài cửa sổ {r['lo']}-{r['hi']} giây"]
    if not (w["15"]["net"] > 0 and w["15p"]["net"] > 0):
        out.append("net flow chưa dương 2 cửa sổ 15 giây")
    if f["independent"] < r["indep"]:
        out.append(f"{f['independent']} ví mua độc lập")
    if w["15"]["new"] < 2 or w["15"]["new"] < w["15p"]["new"]:
        out.append("người mua mới không tăng")
    if w["15"]["buy"] < 0.8 * w["15p"]["buy"]:
        out.append("lực mua giảm")
    if f["top_share"] > r["top"]:
        out.append(f"1 ví chiếm {f['top_share']:.0%} lực mua")
    if w["60"]["net"] < 0:
        out.append("net flow 60 giây âm")
    if f["rise_30"] > r["rise30"] or (f["p0"] and f["price"] / f["p0"] > r["rise0"]):
        out.append("giá tăng dựng đứng")
    return out + _common_out(f)


# XB (2026-11-28, tools/x_traits.py): at the FIRST moment of age 60..180 s with net 15 s > 0, >= 5 independent buyers
# and >= 2 real SOL ("loose X"), enter only when few buys are dust (< DUST_SOL; bots) and new buyers keep coming.
# Measured on ~13 h of trades: train +15.5 % (without top 3 +9.3 %, n 147), test +19.2 % (+6.5 %, n 97). Unproven.
XB_FROM, XB_TO, DUST_SOL, XB_DUST_MAX, XB_NEW_MIN = 60, 180, 0.05, 0.16, 5
# XB30 (same day, after 4 live XB losses): XB + >= 30 independent buyers. Inside the XB entries the thin coins lost
# (< 20 independent buyers: -7 %, 21 % won); at 10 s latency XB30 = +23.5 % (n 136, both halves ~+23 %, 10/13 hours > 0).
# XG (owner 2026-12-10, PRE-REGISTERED, thresholds frozen): XB + curve MC >= XG_MIN_MC_SOL at that moment. The only
# variant that held on every slice with real (Jupiter shadow) prices: old 27/11-2/12 n 85 +8 %, 2-7/12 n 45 +20 %,
# 7-10/12 n 18 +20 %, shadow n 38 +23 %; 70-80 % of them graduate. Judge at ~100 new trades.
XG_MIN_MC_SOL = 300.0
XB_INDEP = {"XB": 5, "XB30": 30, "XG": 5}


def dust_share(trades: list, t: float) -> float:
    """Part of the (non-dev) buys up to t smaller than DUST_SOL."""
    b = [x[3] for x in trades if x[0] <= t and x[2] and not x[7]]
    return sum(v < DUST_SOL for v in b) / len(b) if b else 1.0


def xb_loose(f: dict) -> bool:
    return f["w"]["15"]["net"] > 0 and f["independent"] >= 5 and f["real_sol"] >= MIN_REAL_SOL


def xb_check(f: dict, trades: list, plan: str = "XB") -> list[str]:
    """XB / XB30 at the first loose-X moment: [] = enter, else why not (no second chance on that coin)."""
    out, d = [], dust_share(trades, f["t"])
    if f["independent"] < XB_INDEP[plan]:
        out.append(f"{f['independent']} ví độc lập")
    if d >= XB_DUST_MAX:
        out.append(f"{d:.0%} lệnh mua là bụi < {DUST_SOL} SOL")
    if plan == "XG" and (f.get("price") or 0) * 1e9 < XG_MIN_MC_SOL:
        out.append(f"MC {(f.get('price') or 0) * 1e9:.0f} SOL < {XG_MIN_MC_SOL:.0f}")
    if f["w"]["15"]["new"] < XB_NEW_MIN:
        out.append(f"{f['w']['15']['new']} người mua mới 15 giây")
    return out


class Pullback:
    """Plan S state of one coin: the peak of the current run and the low of its pullback."""

    def __init__(self):
        self.peak = self.peak_t = self.low = self.low_t = None
        self.peak_real = 0.0

    def feed(self, t: float, price: float) -> None:
        if self.peak is None or price > self.peak:
            self.peak, self.peak_t, self.low, self.low_t, self.peak_real = price, t, None, None, real_sol(price)
        elif self.low is None or price < self.low:
            self.low, self.low_t = price, t


def s_check(f: dict, pb: Pullback, trades: list) -> list[str]:
    """Plan S at one moment (pb fed with every trade up to f['t'])."""
    w, p = f["w"], f["price"]
    if not S_FROM <= f["age"] <= S_TO:
        return ["ngoài cửa sổ 2-5 phút"]
    if not pb.peak or not f["p0"] or pb.peak < 1.5 * f["p0"]:
        return ["chưa có nhịp tăng đầu (x1.5)"]
    if pb.low is None:
        return ["đang ở đỉnh, chưa điều chỉnh"]
    dd = 1 - pb.low / pb.peak
    if dd < 0.10:
        return [f"mới điều chỉnh {dd:.0%}"]
    if dd > 0.25:
        return [f"giảm {dd:.0%} từ đỉnh (quá 25%)"]
    out = []
    if p >= 0.95 * pb.peak:
        out.append("đã hồi gần hết, không còn điểm vào")
    if f["real_sol"] < 0.6 * pb.peak_real:
        out.append("thanh khoản giảm mạnh từ đỉnh")
    if w["15"]["sell"] >= w["15p"]["sell"]:
        out.append("áp lực bán chưa giảm")
    if w["15p"]["sell"] > w["15pp"]["sell"] and w["15"]["sell"] > w["15p"]["sell"]:
        out.append("bán tăng liên tục")
    if w["15"]["net"] <= 0:
        out.append("net flow 15 giây chưa dương")
    if w["15"]["new"] < 2:
        out.append("chưa có người mua mới")
    since = [x[5] for x in trades if x[5] and pb.low_t <= x[0] < f["t"]]
    if not (p >= pb.low * 1.05 and since and p > max(since[:-1] or since)):
        out.append("giá chưa vượt đỉnh nhịp hồi")
    return out + _common_out(f)


def top_buyers(trades: list, t: float, n: int = 3) -> list[str]:
    """The wallets with the most buy volume in the last 60 s (dev excluded): the ones worth tracing."""
    by: dict[str, float] = {}
    for x in trades:
        if x[2] and not x[7] and t - 60 < x[0] <= t:
            by[x[1]] = by.get(x[1], 0.0) + x[3]
    return [w for w, _ in sorted(by.items(), key=lambda kv: -kv[1])[:n]]


def halves(rows: list[dict]) -> list | None:
    """Expectancy of the first and the second half of the positions in entry order (the same rule must hold in both)."""
    xs = [x["ratio"] - 1 for x in sorted(rows, key=lambda x: x.get("signal_t") or x.get("exit_t") or 0)]
    if len(xs) < 10:
        return None
    h = len(xs) // 2
    return [round(st.mean(xs[:h]), 4), round(st.mean(xs[h:]), 4)]


def metrics(rows: list[dict]) -> dict:
    """The owner's required figures from closed positions: ratio (net multiple), peak, trough, exit_t, reason."""
    r = [x["ratio"] - 1 for x in rows]
    if not r:
        return {"n": 0}
    wins, losses = [v for v in r if v > 0], [v for v in r if v <= 0]
    eq = pk = dd = 0.0
    for x in sorted(rows, key=lambda x: x.get("exit_t") or 0):
        eq += x["ratio"] - 1
        pk = max(pk, eq)
        dd = min(dd, eq - pk)
    mfe = [x["peak"] - 1 for x in rows if x.get("peak")]
    mae = [x["trough"] - 1 for x in rows if x.get("trough")]
    return {"n": len(r), "win": round(len(wins) / len(r), 3),
            "avg_win": round(st.mean(wins), 4) if wins else None, "avg_loss": round(st.mean(losses), 4) if losses else None,
            "net": round(sum(r), 4), "expectancy": round(st.mean(r), 4),
            "profit_factor": round(sum(wins) / -sum(losses), 3) if losses and sum(losses) < 0 else None,
            "max_dd": round(dd, 4), "no_top3": round(st.mean(sorted(r)[:-3]), 4) if len(r) > 3 else None,
            "mfe_median": round(st.median(mfe), 4) if mfe else None, "mae_median": round(st.median(mae), 4) if mae else None,
            "rug": round(sum(1 for v in r if v <= -0.7) / len(r), 3), "halves": halves(rows),
            "no_exit": round(sum(1 for x in rows if "không có giá" in (x.get("reason") or "")) / len(r), 3)}
