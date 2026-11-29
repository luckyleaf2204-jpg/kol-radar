"""Out-of-sample check of the Pons rule search (2026-11-29). Everything is FROZEN on the data the search saw (coins
launched up to CUT): the grid, the trade-count quantile limits, and which rules passed. Those rules are then scored
only on coins launched after CUT, at 8 s latency after Pons' costs, at zero size and with our own 0.02 ETH impact.
Baselines on the same new coins: every rule of the grid (how many are positive by chance) and random coins entered
at the same ages.
usage: python -I -X utf8 tools/pons_forward.py D:/kol_radar_data/research/pons.db [CUT_UNIX]"""
from __future__ import annotations

import itertools
import random
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pons_search as S  # noqa: E402
import pons_study as P  # noqa: E402

CUT = 1795853663.58 - P.HOLD_S - 600          # last coin the 2026-11-28 search could judge (its data ended 15:14)
FROZEN = (0.2, None, 0, 900, "kiểu X")         # the rule the live paper bot runs
SIZE, PHANTOM = 0.02, 1.68


def boot(v, n=4000, seed=1):
    r = random.Random(seed)
    m = sorted(st.mean(r.choices(v, k=len(v))) for _ in range(n))
    return m[int(0.05 * n)], m[int(0.95 * n)]


def trades(coins, picks, exit_fn, size=0.0):
    out = []
    for c, t in picks:
        e = P.enter(c, t, S.LAT)
        if e is None:
            continue
        r = exit_fn(c, *e)
        if size:
            net_in = sum(q if b else -q for _t, b, _w, q, _p, _x in c["tr"][:e[0]])
            R = PHANTOM + max(net_in, 0.0)
            r *= (R / (R + size)) ** 2
        out.append((c["t0"], P.net(c, r)))
    return out


def pick(coins, rule, qn):
    f, mq, mb, ma, _ex = rule
    lim = None if mq is None else (qn[f][1] if mq == 0.5 else qn[f][0])
    return [(c, c["lv"][f][0]) for c in coins if f in c["lv"]
            and (lim is None or c["lv"][f][1] <= lim) and c["lv"][f][2] >= mb and (ma is None or c["lv"][f][3] <= ma)]


def name(rule):
    f, mq, mb, ma, ex = rule
    return (f"{f:.0%} curve · lệnh ≤ {'mọi' if mq is None else ('trung vị' if mq == 0.5 else 'q25')} · ≥{mb} ví · "
            f"tuổi ≤ {ma or '∞'}s · {ex}")


def line(v):
    if not v:
        return "   0 lệnh"
    lo, hi = boot(v) if len(v) >= 5 else (float("nan"), float("nan"))
    return (f"{len(v):4d} lệnh  TB {100 * st.mean(v):+6.1f}%  (KTC90 {100 * lo:+5.1f}..{100 * hi:+5.1f})  "
            f"tv {100 * st.median(v):+5.1f}%  thắng {100 * sum(x > 0 for x in v) / len(v):3.0f}%")


def main(path, cut=None):
    cut = float(cut) if cut else CUT
    allc = P.load(path)
    for c in allc:
        c["lv"] = S.reach(c)
    old = [c for c in allc if c["t0"] <= cut]
    new = [c for c in allc if c["t0"] > cut]
    for i, c in enumerate(old):
        c["part"] = 1 + 3 * i // len(old)
    for c in new:
        c["part"] = 4
    qn = {f: st.quantiles([c["lv"][f][1] for c in old if f in c["lv"]], n=4) for f in S.FRACS}
    rules = list(itertools.product(S.FRACS, S.MAXN, S.MINB, S.MAXAGE, S.EXITS))
    span = (max(c["t0"] for c in new) - min(c["t0"] for c in new)) / 86400 if new else 0
    print(f"cũ: {len(old)} coin (đến {time.strftime('%d/%m %H:%M', time.localtime(cut))}) · "
          f"mới: {len(new)} coin, {span:.1f} ngày · trễ {S.LAT:.0f}s · sau phí và thuế")
    passed, every = [], []
    for rule in rules:
        po = pick(old, rule, qn)
        if len(po) < 3 * S.MIN_N:
            continue
        if S.passes(S.run(old, po, S.EXITS[rule[4]])):
            passed.append(rule)
        v = [x for _t, x in trades(new, pick(new, rule, qn), S.EXITS[rule[4]])]
        if len(v) >= 20:
            every.append(st.mean(v))
    print(f"\nquy tắc đậu trên dữ liệu cũ: {len(passed)} (phải là 10 như hôm qua)")
    print("\n— trên coin MỚI (chưa từng thấy), cỡ 0, rồi cỡ 0,02 ETH (tính cả trượt giá của mình):")
    pooled = []
    for rule in passed:
        pn = pick(new, rule, qn)
        z = [x for _t, x in trades(new, pn, S.EXITS[rule[4]])]
        w = [x for _t, x in trades(new, pn, S.EXITS[rule[4]], SIZE)]
        pooled.append(st.mean(w) if w else 0.0)
        tag = "  ◀ bot giấy đang chạy" if rule == FROZEN else ""
        print(f"  {name(rule)}{tag}\n      cỡ 0     {line(z)}\n      0,02 ETH {line(w)}")
    if every:
        print(f"\n— mọi quy tắc của lưới (n ≥ 20 trên coin mới): {len(every)} quy tắc, dương {sum(m > 0 for m in every)} "
              f"({100 * sum(m > 0 for m in every) / len(every):.0f}%), trung vị TB {100 * st.median(every):+.1f}%")
    if pooled:
        print(f"— 10 quy tắc đậu, 0,02 ETH: dương {sum(m > 0 for m in pooled)}/{len(pooled)}")
    rng = random.Random(7)
    pf = pick(new, FROZEN, qn)
    ctrl = []
    for _ in range(20):
        for c, t in pf:
            d = rng.choice(new)
            ctrl.append((d, d["t0"] + (t - c["t0"])))
    cv = [x for _t, x in trades(new, ctrl, S.EXITS["kiểu X"], SIZE)]
    print(f"— đối chứng: coin ngẫu nhiên vào cùng tuổi, thoát kiểu X, 0,02 ETH (20 lần rút): {line(cv)}")
    fz = trades(new, pf, S.EXITS["kiểu X"], SIZE)
    days = {}
    for t, x in fz:
        days.setdefault(time.strftime("%d/%m", time.localtime(t)), []).append(x)
    print("— quy tắc của bot theo ngày (0,02 ETH): " + " · ".join(f"{d} {len(v)} lệnh {100 * st.mean(v):+.1f}%" for d, v in sorted(days.items())))


if __name__ == "__main__":
    main(*sys.argv[1:])
