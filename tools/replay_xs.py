"""Replay plans X and S (insiders/flow.py, the same rules as live) on the recorded pump.fun trades. Read-only.

Entry: the first trade >= LAT_S after the signal; exits as live (stop -20 %, trailing 20 % from +20 %, 15 min), on the
real trade prices; COST taken off each position (fees both sides + price impact + fixed costs of a ~10 USD buy).
Also: coins NOT picked that later ran x2 (missed), split by halves / days (stability).
usage: python -X utf8 tools/replay_xs.py <insiders_track.db> [out.json]"""
from __future__ import annotations

import bisect
import collections
import json
import sqlite3
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders import flow as F  # noqa: E402

LAT_S, COST, SL, ARM, TRAIL, HOLD = 3, 0.055, 0.20, 0.20, 0.20, 900


def sim(tr, k):
    e, t0, pk, tr_ = tr[k][5], tr[k][0], 1.0, 1.0
    for j in range(k + 1, len(tr)):
        m = tr[j][5] / e
        if tr[j][0] - t0 > HOLD:
            return tr[j - 1][5] / e - COST, pk, tr_, "hết 15 phút", tr[j - 1][0]
        pk, tr_ = max(pk, m), min(tr_, m)
        if m <= 1 - SL:
            return m - COST, pk, tr_, "cắt lỗ", tr[j][0]
        if pk >= 1 + ARM and m <= pk * (1 - TRAIL):
            return m - COST, pk, tr_, "trailing", tr[j][0]
    return tr[-1][5] / e - COST, pk, tr_, "hết dữ liệu (giá cuối)", tr[-1][0]


def main() -> None:
    db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    coins = {m: (t0, sl) for m, t0, sl in db.execute("SELECT mint, t_create, create_slot FROM nc_coin WHERE platform='pump.fun'")}
    by = collections.defaultdict(list)
    for m, t, w, b, s, tok, p, sl, dev in db.execute("SELECT mint, t, wallet, buy, sol, tokens, price, slot, dev FROM nc_trade "
                                                      "WHERE price > 0 ORDER BY mint, t"):
        by[m].append((t, w, b, s, tok, p, sl, dev))
    res = {"X": [], "S": []}
    alive60 = []
    t_start = time.time()
    for m, tr in by.items():
        if m not in coins:
            continue
        t0, cslot = coins[m]
        ts = [x[0] for x in tr]
        i60 = bisect.bisect_right(ts, t0 + 60) - 1
        if i60 >= 0 and t0 + 60 - ts[i60] <= 60 and i60 < len(tr) - 1:
            j = bisect.bisect_right(ts, t0 + 1800)
            alive60.append((m, t0, max(x[5] for x in tr[i60:j]) / tr[i60][5]))
        pb, done = F.Pullback(), set()
        for i, x in enumerate(tr):
            age = x[0] - t0
            if age > F.S_TO:
                break
            pb.feed(x[0], x[5])
            if i + 1 < len(tr) and tr[i + 1][0] == x[0]:
                continue                                       # same second: judge after the last trade of it
            for plan in ("X", "S"):
                if plan in done:
                    continue
                lo, hi = (F.X_FROM, F.X_TO) if plan == "X" else (F.S_FROM, F.S_TO)
                if not lo <= age <= hi:
                    continue
                f = F.features(tr[:i + 1], t0, cslot, x[0])
                why = F.x_check(f) if plan == "X" else F.s_check(f, pb, tr[:i + 1])
                if why:
                    continue
                done.add(plan)
                k = bisect.bisect_left(ts, x[0] + LAT_S)
                if k >= len(tr) - 1:
                    continue
                r, pk, tg, reason, te = sim(tr, k)
                res[plan].append({"mint": m, "t0": t0, "signal_age": round(age), "ratio": r, "peak": pk, "trough": tg,
                                  "reason": reason, "exit_t": te, "top": F.top_buyers(tr[:i + 1], x[0]),
                                  "sig": tr[i][1], "entry_move": tr[k][5] / x[5] - 1})
    picked = {p: {r["mint"] for r in v} for p, v in res.items()}
    print(f"{len(by)} coins with trades, {len(alive60)} alive at 60 s; replay {time.time() - t_start:.0f} s\n")
    base_x2 = sum(1 for a in alive60 if a[2] >= 2) / max(1, len(alive60))
    mid = st.median(a[1] for a in alive60) if alive60 else 0
    for plan, v in res.items():
        mt = F.metrics(v)
        print(f"== plan {plan}: " + "  ".join(f"{k} {val}" for k, val in mt.items()))
        if not v:
            continue
        for lbl, part in (("half 1", [r for r in v if r["t0"] < mid]), ("half 2", [r for r in v if r["t0"] >= mid])):
            m2 = F.metrics(part)
            print(f"   {lbl}: n {m2.get('n')} expectancy {m2.get('expectancy')} PF {m2.get('profit_factor')} win {m2.get('win')}")
        days = collections.defaultdict(list)
        for r in v:
            days[time.strftime("%m-%d", time.gmtime(r["t0"]))].append(r)
        print("   by day (UTC): " + "  ".join(f"{d} n{len(x)} {st.mean(y['ratio'] - 1 for y in x):+.1%}" for d, x in sorted(days.items())))
        print("   exits: " + str(collections.Counter(r["reason"] for r in v).most_common()))
        print(f"   price move during the {LAT_S} s latency: median {st.median(r['entry_move'] for r in v):+.1%}")
        missed = [a for a in alive60 if a[0] not in picked[plan] and a[2] >= 2]
        print(f"   missed: {len(missed)} coins alive at 60 s ran x2+ in 30 min without this plan (base rate {base_x2:.1%} of all)")
    if len(sys.argv) > 2:
        json.dump(res, open(sys.argv[2], "w"), indent=1)


if __name__ == "__main__":
    main()
