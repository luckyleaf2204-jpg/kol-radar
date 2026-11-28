"""Pons (Robinhood Chain) study, the same tests as the pump.fun ones (2026-11-28): base graduation rate, a no-filter
control (every coin at a fixed age, like plan F), the trading-speed filter (arXiv 2602.14860: fewer trades to reach a
curve level), an X-like flow filter; each with an entry latency, split in 3 equal time parts, after Pons' own costs
(1% curve fee each way + the coin's creator tax each way). Read only on the file from tools/pons_backfill.py.

Prices: per-trade price net of fee and tax (buy: (quote - fee - tax) / tokens, sell: (quote + fee + tax) / tokens).
A graduated coin is valued at its last curve price (the pump.fun check: +30-60 s after graduation the median was
1.04-1.09x of it; NOT re-checked on Pons). Native-ETH launches only.
usage: python -I tools/pons_study.py D:/kol_radar_data/research/pons.db [latency_s ...]"""
from __future__ import annotations

import bisect
import collections
import sqlite3
import statistics as st
import sys

CURVE_FEE = 0.01
HOLD_S = 3600
SL, ARM, TRAIL, MAXH = 0.20, 1.2, 0.20, 900                  # the exits of plans F / X


def load(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    L = {cv: (tok, t, thr) for tok, cv, t, thr in db.execute(
        "SELECT token, curve, t, threshold FROM launch WHERE pair='0x0000000000000000000000000000000000000000'")}
    grads = {tok: t for tok, t in db.execute("SELECT token, t FROM grad")}
    T = collections.defaultdict(list)
    for cv, t, buy, w, q, k, fee, tax in db.execute("SELECT curve, t, buy, wallet, quote, tokens, fee, tax FROM trade ORDER BY block, idx"):
        if cv in L and k > 0:
            p = (q - fee - tax) / k if buy else (q + fee + tax) / k
            T[cv].append((t, buy, w, q, p, tax / q if q else 0.0))
    last_t = max((x[-1][0] for x in T.values() if x), default=0)
    coins = []
    for cv, (tok, t0, thr) in L.items():
        tr = T.get(cv) or []
        if not tr or t0 > last_t - HOLD_S - 600:
            continue                                         # too young to know its outcome
        taxes = [x[5] for x in tr if x[1]]
        coins.append({"curve": cv, "t0": t0, "thr": thr, "tr": tr, "g": tok in grads, "gt": grads.get(tok),
                      "tax": st.median(taxes) if taxes else 0.0})
    coins.sort(key=lambda c: c["t0"])
    for i, c in enumerate(coins):
        c["part"] = 1 + 3 * i // len(coins)
    return coins


def exit_hold(c, i0, p0):
    """Held to graduation (last curve price) or HOLD_S."""
    tr = c["tr"]
    if c["g"]:
        pre = [x for x in tr if x[0] <= c["gt"]]
        return (pre or tr)[-1][4] / p0
    t_end = tr[i0][0] + HOLD_S
    j = bisect.bisect_right([x[0] for x in tr], t_end) - 1
    return tr[max(j, i0)][4] / p0


def exit_x(c, i0, p0):
    """Plan X / F exits: -20% stop, from +20% a 20% trailing stop, at most 15 min (graduation: last curve price)."""
    peak, armed = 1.0, False
    t_in = c["tr"][i0][0]
    for t, _b, _w, _q, p, _x in c["tr"][i0 + 1:]:
        if c["g"] and t > c["gt"]:
            break
        r = p / p0
        if t - t_in > MAXH:
            return r
        peak = max(peak, r)
        if r <= 1 - SL:
            return r
        armed = armed or peak >= ARM
        if armed and r <= peak * (1 - TRAIL):
            return r
    return exit_hold(c, i0, p0)


def enter(c, t_sig, lat):
    """The first trade at or after t_sig + latency: (index, price) or None."""
    tr = c["tr"]
    i = bisect.bisect_left([x[0] for x in tr], t_sig + lat)
    if i >= len(tr) or (c["g"] and tr[i][0] >= c["gt"]):
        return None
    return i, tr[i][4]


def net(c, r):
    return r * (1 - CURVE_FEE - c["tax"]) * (1 - CURVE_FEE - c["tax"]) - 1


def table(name, coins, signal, lat, exit_fn):
    rows = []
    for c in coins:
        t = signal(c)
        if t is None:
            continue
        e = enter(c, t, lat)
        if e is None:
            continue
        rows.append((c["part"], c["g"], net(c, exit_fn(c, *e))))
    cells = []
    for p in (1, 2, 3):
        s = [r for r in rows if r[0] == p]
        cells.append(f"{len(s):5d} / {sum(r[1] for r in s) / max(1, len(s)):5.1%} / {100 * st.mean(r[2] for r in s) if s else 0:+6.1f}%"
                     f" (tv {100 * st.median(r[2] for r in s) if s else 0:+4.0f}%)")
    print(f"  {name:34s} " + " | ".join(cells))


def at_age(a):
    return lambda c: c["t0"] + a if c["tr"][-1][0] > c["t0"] + a else None


def level(frac, max_trades=None):
    """When net ETH into the curve first reaches frac x threshold (optionally within max_trades trades)."""
    def f(c):
        v, n = 0.0, 0
        for t, b, _w, q, _p, _x in c["tr"]:
            n += 1
            v += q if b else -q
            if v >= frac * c["thr"]:
                return t if max_trades is None or n <= max_trades else None
        return None
    return f


def xlike(c):
    """The first moment at age 60-180 s with >= 5 distinct buyers and positive net flow in the last 15 s."""
    buyers, tr = set(), c["tr"]
    for i, (t, b, w, q, _p, _x) in enumerate(tr):
        if b:
            buyers.add(w)
        age = t - c["t0"]
        if age > 180:
            return None
        if age >= 60 and len(buyers) >= 5:
            fl = sum((x[3] if x[1] else -x[3]) for x in tr[:i + 1] if x[0] >= t - 15)
            if fl > 0:
                return t
    return None


def main(path, *lats):
    coins = load(path)
    lats = [float(x) for x in lats] or [2.0, 8.0]
    g = sum(c["g"] for c in coins)
    print(f"{len(coins)} coin (ETH) · tốt nghiệp {g} ({g / max(1, len(coins)):.2%}) · thuế người tạo trung vị "
          f"{st.median(c['tax'] for c in coins):.1%} · 3 phần thời gian bằng nhau")
    by_part = [sum(1 for c in coins if c["part"] == p) for p in (1, 2, 3)]
    print(f"coin mỗi phần: {by_part}")
    q = {}
    for frac in (0.3, 0.5, 0.7):
        ns = []
        for c in coins:
            v, n = 0.0, 0
            for t, b, _w, qq, _p, _x in c["tr"]:
                n += 1
                v += qq if b else -qq
                if v >= frac * c["thr"]:
                    ns.append(n)
                    break
        q[frac] = st.quantiles(ns, n=4)[0] if len(ns) > 4 else None
    for lat in lats:
        for ex_name, ex in (("giữ tới tốt nghiệp / 60 phút", exit_hold), ("thoát kiểu X (-20%, trailing, 15 phút)", exit_x)):
            print(f"\n=== trễ {lat:.0f} giây · {ex_name} · mỗi ô: n / tốt nghiệp / EV sau phí (trung vị) · phần 1 | 2 | 3")
            for a in (45, 120, 300):
                table(f"đối chứng: mọi coin ở giây {a}", coins, at_age(a), lat, ex)
            table("kiểu X (60-180s, ≥5 ví, net 15s > 0)", coins, xlike, lat, ex)
            for frac in (0.3, 0.5, 0.7):
                table(f"đạt {frac:.0%} curve", coins, level(frac), lat, ex)
                if q[frac]:
                    table(f"đạt {frac:.0%} curve NHANH (≤{q[frac]:.0f} lệnh)", coins, level(frac, q[frac]), lat, ex)


if __name__ == "__main__":
    main(*sys.argv[1:])
