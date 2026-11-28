"""Search the Pons history for an entry rule, judged the honest way (2026-11-28): every rule of a grid is run with an
8 s entry latency after Pons' costs; a rule only counts if its mean is positive in EACH of the 3 equal time parts
(n >= MIN_N in each). The same grid is run on CONTROL draws (the rule's coins replaced by random coins of the same
age, same count): how many rules "pass" by luck tells how much a pass is worth.
usage: python -I -X utf8 tools/pons_search.py D:/kol_radar_data/research/pons.db"""
from __future__ import annotations

import itertools
import random
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pons_study as P  # noqa: E402

LAT, MIN_N = 8.0, 20
FRACS = (0.2, 0.3, 0.4, 0.5, 0.6, 0.7)
MAXN = (None, 0.5, 0.25)                 # trades to reach the level: any / <= median / <= q25
MINB = (0, 10, 20)                       # distinct buyers by then
MAXAGE = (None, 300, 900)                # age when the level is reached (s)


def exit_tp(c, i0, p0):
    """Take profit at 2x, stop at -30 %, at most 60 min (graduation: last curve price)."""
    t_in = c["tr"][i0][0]
    for t, _b, _w, _q, p, _x in c["tr"][i0 + 1:]:
        if c["g"] and t > c["gt"]:
            break
        r = p / p0
        if r >= 2.0 or r <= 0.7 or t - t_in > 3600:
            return r
    return P.exit_hold(c, i0, p0)


EXITS = {"giữ": P.exit_hold, "kiểu X": P.exit_x, "chốt 2x / cắt 30%": exit_tp}


def reach(c):
    """For every level: (time, trades, distinct buyers, age) when net ETH in first reaches it."""
    out, v, n, buyers, k = {}, 0.0, 0, set(), 0
    for t, b, w, q, _p, _x in c["tr"]:
        n += 1
        v += q if b else -q
        if b:
            buyers.add(w)
        while k < len(FRACS) and v >= FRACS[k] * c["thr"]:
            out[FRACS[k]] = (t, n, len(buyers), t - c["t0"])
            k += 1
    return out


def run(coins, picks, exit_fn):
    """picks: [(coin, t_signal)] -> per part mean / n."""
    res = {1: [], 2: [], 3: []}
    for c, t in picks:
        e = P.enter(c, t, LAT)
        if e is not None:
            res[c["part"]].append(P.net(c, exit_fn(c, *e)))
    return {p: (len(v), st.mean(v) if v else 0.0) for p, v in res.items()}


def passes(r):
    return all(r[p][0] >= MIN_N and r[p][1] > 0 for p in (1, 2, 3))


def main(path):
    coins = P.load(path)
    for c in coins:
        c["lv"] = reach(c)
    qn = {f: st.quantiles([c["lv"][f][1] for c in coins if f in c["lv"]], n=4) for f in FRACS}
    rules = list(itertools.product(FRACS, MAXN, MINB, MAXAGE, EXITS))
    rng = random.Random(7)
    found, luck = [], 0
    for f, mq, mb, ma, ex in rules:
        lim = None if mq is None else (qn[f][1] if mq == 0.5 else qn[f][0])
        picks = [(c, c["lv"][f][0]) for c in coins if f in c["lv"]
                 and (lim is None or c["lv"][f][1] <= lim) and c["lv"][f][2] >= mb and (ma is None or c["lv"][f][3] <= ma)]
        if len(picks) < 3 * MIN_N:
            continue
        r = run(coins, picks, EXITS[ex])
        if passes(r):
            found.append(((f, mq, mb, ma, ex), r))
        # control: the same number of random coins of each part, entered at the same ages
        ctrl = []
        for c, t in picks:
            d = rng.choice([x for x in coins if x["part"] == c["part"]]) if False else rng.choice(coins)
            ctrl.append((d, d["t0"] + (t - c["t0"])))
        if passes(run(coins, ctrl, EXITS[ex])):
            luck += 1
    tested = sum(1 for f, mq, mb, ma, ex in rules)
    print(f"{len(coins)} coin · {tested} quy tắc thử · trễ {LAT:.0f}s · đậu = dương ở cả 3 phần (n ≥ {MIN_N} mỗi phần)")
    print(f"đậu: {len(found)} quy tắc · nhóm đối chứng ngẫu nhiên đậu: {luck}")
    for (f, mq, mb, ma, ex), r in sorted(found, key=lambda x: -min(v[1] for v in x[1].values()))[:15]:
        cells = " | ".join(f"{r[p][0]:3d} lệnh {100 * r[p][1]:+6.1f}%" for p in (1, 2, 3))
        print(f"  đạt {f:.0%} curve · lệnh ≤ {'mọi' if mq is None else ('trung vị' if mq == 0.5 else 'q25')} · ≥{mb} ví · "
              f"tuổi ≤ {ma or '∞'}s · {ex}: {cells}")


if __name__ == "__main__":
    main(*sys.argv[1:])
