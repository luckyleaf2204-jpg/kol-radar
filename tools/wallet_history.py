"""WHO buys: do the early buyers of a coin have a past (in our own trade record) that tells winners from losers?
Read only, research. Strictly in time order: a wallet's record only holds coins whose outcome was KNOWN before the
coin judged now (outcome window = 60 min after its 60 s mark).

Per coin at its 60 s mark (buyers of the first 60 s, dev excluded):
  hunters      early buyers that were early in >= 1 earlier WINNER (x WIN_X within 60 min of the 60 s price)
  hunters2     ... in >= 2 earlier winners
  hit          the best hit rate (winners / coins, >= 3 coins) among the early buyers
  bots         early buyers seen early in >= 30 earlier coins (serial snipers / bots), and their share
  fresh        early buyers never seen before (share)
  dev_coins    coins the creator made before (in the record); dev_wins of them winners
Outcome: winner flag, and the profit of the live X exit entered at 60 s + LAT_S (net of COST).
usage: python -X utf8 tools/wallet_history.py <insiders_track.db> [win_x]"""
from __future__ import annotations

import bisect
import collections
import heapq
import sqlite3
import statistics as st
import sys
import time

LAT_S, COST, SL, ARM, TRAIL, HOLD = 10, 0.055, 0.20, 0.20, 0.20, 900


def exit_(px):
    p0, t0, pk = px[0][1], px[0][0], 1.0
    for t, p in px[1:]:
        m = p / p0
        if t - t0 > HOLD:
            break
        pk = max(pk, m)
        if m <= 1 - SL or (pk >= 1 + ARM and m <= pk * (1 - TRAIL)):
            return m - 1 - COST
    return px[-1][1] / p0 - 1 - COST


def main(dbp: str, win_x: str = "3") -> None:
    wx = float(win_x)
    db = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=60)
    meta = {m: (t0, cr) for m, t0, cr in db.execute("SELECT mint, t_create, creator FROM nc_coin WHERE platform='pump.fun'")}
    by = collections.defaultdict(list)
    for m, t, w, b, p, dev in db.execute("SELECT mint, t, wallet, buy, price, dev FROM nc_trade WHERE price > 0 ORDER BY mint, t"):
        if m in meta:
            by[m].append((t, w, b, p, dev))
    coins = []
    for m, tr in by.items():
        t0, cr = meta[m]
        ts = [x[0] for x in tr]
        i60 = bisect.bisect_right(ts, t0 + 60) - 1
        early = {x[1] for x in tr if x[0] - t0 <= 60 and x[2] and not x[4]}
        if i60 < 7 or i60 >= len(tr) - 1 or t0 + 60 - ts[i60] > 30:
            coins.append((t0, m, cr, early, None, None))           # not alive at 60 s: still a loser in the record
            continue
        j = bisect.bisect_right(ts, t0 + 60 + 3600)
        win = max(x[3] for x in tr[i60:j]) / tr[i60][3] >= wx
        k = bisect.bisect_left(ts, t0 + 60 + LAT_S)
        ret = exit_([(x[0], x[3]) for x in tr[k:j]]) if k < j - 1 else None
        coins.append((t0, m, cr, early, win, ret))
    coins.sort()
    rec = collections.defaultdict(lambda: [0, 0])                   # wallet -> [early coins known, of them winners]
    dev = collections.defaultdict(lambda: [0, 0])
    pending = []                                                    # (known_at, idx)
    rows = []
    for i, (t0, m, cr, early, win, ret) in enumerate(coins):
        while pending and pending[0][0] <= t0 + 60:
            _, j = heapq.heappop(pending)
            _, _, cr2, early2, win2, _ = coins[j]
            for w in early2:
                rec[w][0] += 1
                rec[w][1] += bool(win2)
            dev[cr2][0] += 1
            dev[cr2][1] += bool(win2)
        if win is not None and ret is not None and len(early) >= 3:
            r = [rec[w] for w in early]
            hits = [a[1] / a[0] for a in r if a[0] >= 3]
            n = len(early)
            rows.append({"t0": t0, "win": win, "ret": ret, "f": {
                "ví săn coin thắng (>=1 lần)": sum(a[1] >= 1 for a in r),
                "ví săn coin thắng (>=2 lần)": sum(a[1] >= 2 for a in r),
                "% ví săn (>=1)": sum(a[1] >= 1 for a in r) / n,
                "tỉ lệ trúng cao nhất của ví mua": max(hits) if hits else 0,
                "tỉ lệ trúng TB của ví mua": st.mean(hits) if hits else 0,
                "ví bot (sớm >= 30 coin)": sum(a[0] >= 30 for a in r),
                "% ví bot": sum(a[0] >= 30 for a in r) / n,
                "% ví mới (chưa thấy)": sum(a[0] == 0 for a in r) / n,
                "số coin sớm TB của ví mua": st.mean(a[0] for a in r),
                "dev đã tạo coin trước": dev[cr][0],
                "dev từng có coin thắng": dev[cr][1],
                "số ví mua sớm": n}})
        heapq.heappush(pending, (t0 + 60 + 3600, i))
    warm = coins[0][0] + 4 * 3600                                     # the record needs a few hours to fill
    rows = [r for r in rows if r["t0"] >= warm]
    cut = rows[len(rows) * 2 // 3]["t0"]
    tr_, te = [r for r in rows if r["t0"] < cut], [r for r in rows if r["t0"] >= cut]
    base = lambda rs: sum(r["win"] for r in rs) / len(rs)

    def pl(rs):
        if len(rs) < 10:
            return f"n {len(rs):4d}"
        v = sorted(r["ret"] for r in rs)
        W, L = sum(x for x in v if x > 0), -sum(x for x in v if x <= 0)
        return (f"n {len(v):4d} x{wx:g}: {base(rs):4.0%}  lãi X: TB {st.mean(v):+6.1%} bỏ3 {st.mean(v[:-3]):+6.1%} "
                f"thắng {sum(x > 0 for x in v) / len(v):3.0%} PF {W / L if L else 0:4.2f}")
    print(f"{len(rows)} coin còn sống lúc 60s (sau {4} giờ khởi động sổ ví) · train {len(tr_)} / test {len(te)} · "
          f"tách {time.strftime('%d/%m %H:%M', time.localtime(cut))}")
    print(f"  tất cả   TRAIN {pl(tr_)}\n           TEST  {pl(te)}\n")
    for n in rows[0]["f"]:
        print(f"{n}:  (trung vị thắng {st.median(r['f'][n] for r in rows if r['win']):.3g} / thua {st.median(r['f'][n] for r in rows if not r['win']):.3g})")
        vals = sorted({r["f"][n] for r in tr_})
        qs = sorted({vals[int(len(vals) * q)] for q in (0.0, 0.5, 0.75, 0.9)}) if len(vals) > 4 else vals
        for q in qs[1:] if len(qs) > 1 else qs:
            a = [r for r in tr_ if r["f"][n] >= q]
            b = [r for r in te if r["f"][n] >= q]
            print(f"   >= {q:<8.3g} TRAIN {pl(a)}\n              TEST  {pl(b)}")
        for q in qs[:1]:
            a = [r for r in tr_ if r["f"][n] <= q]
            b = [r for r in te if r["f"][n] <= q]
            print(f"   <= {q:<8.3g} TRAIN {pl(a)}\n              TEST  {pl(b)}")


if __name__ == "__main__":
    main(*sys.argv[1:])
