"""Replay of the owner's plan of 2026-11-27 evening (plan M), read-only:
  entry  the coin's own X account (metadata links a profile / community of its own, not someone else's post) and the
         MC between MC_LO and MC_HI USD, never above (a coin whose MC already went over PEAK_MAX is not bought later)
  exits  as E's first part: stop -35 % until x2; at x2 sell 50 %; the rest rides a 40 % trailing stop from the peak
Prices = the recorded trades (on the curve; a coin that left the curve is valued at its last recorded price).
COST is taken off each position (fees both sides + impact + fixed costs of a ~10 USD buy).
usage: python -X utf8 tools/replay_mx.py <insiders_track.db> <sol_usd> [out.json]"""
from __future__ import annotations

import bisect
import collections
import json
import sqlite3
import statistics as st
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders import flow as FL  # noqa: E402
from insiders import ncbot as B  # noqa: E402
from insiders import newcoins as N  # noqa: E402

MC_LO, MC_HI, PEAK_MAX, MAX_AGE_S, LAT_S, COST = 5_000, 7_000, 10_000, 3600, 5, 0.055
SL, FIRST, PART, TRAIL = 0.35, 2.0, 0.5, 0.40


def sim(tr, k):
    """E-like exit on the trade prices: (net multiple, peak, trough, reason, exit t)."""
    e, pk, tg, got, held = tr[k][5], 1.0, 1.0, 0.0, 1.0
    for j in range(k + 1, len(tr)):
        m = tr[j][5] / e
        pk, tg = max(pk, m), min(tg, m)
        if held == 1.0 and m <= 1 - SL:
            return m - COST, pk, tg, "cắt lỗ -35%", tr[j][0]
        if held == 1.0 and m >= FIRST:
            got, held = PART * m, 1 - PART
        if held < 1.0 and m <= pk * (1 - TRAIL):
            return got + held * m - COST, pk, tg, f"trailing từ x{pk:.1f}", tr[j][0]
    m = tr[-1][5] / e
    return got + held * m - COST, pk, tg, "hết dữ liệu (giá cuối)", tr[-1][0]


def main() -> None:
    db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    sol = float(sys.argv[2])
    coins = {r[0]: r[1:] for r in db.execute("SELECT mint, t_create, uri, symbol, name FROM nc_coin WHERE platform='pump.fun'")}
    by = collections.defaultdict(list)
    for m, t, w, b, s, tok, p, sl, dev in db.execute("SELECT mint, t, wallet, buy, sol, tokens, price, slot, dev FROM nc_trade "
                                                      "WHERE price > 0 ORDER BY mint, t"):
        by[m].append((t, w, b, s, tok, p, sl, dev))
    cand = []
    for m, tr in by.items():
        if m not in coins:
            continue
        t0 = coins[m][0]
        peak = 0.0
        for i, x in enumerate(tr):
            mc = x[5] * 1e9 * sol
            peak = max(peak, mc)
            if x[0] - t0 > MAX_AGE_S or peak > PEAK_MAX:
                break
            if MC_LO <= mc <= MC_HI:
                cand.append((m, i))
                break
    print(f"{len(by)} coins; {len(cand)} reached MC ${MC_LO / 1e3:.0f}-{MC_HI / 1e3:.0f}K (peak never > ${PEAK_MAX / 1e3:.0f}K before)")
    def get(url):                                              # the gateway rate-limits: retry with a pause
        import time
        import urllib.request
        for k in range(4):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
                return json.loads(urllib.request.urlopen(req, timeout=10).read(65536))
            except Exception:
                time.sleep(1.5 * (k + 1))
        raise OSError("metadata")
    xc = B.XCheck(meta=lambda uri: N.metadata(uri, get=get))
    with ThreadPoolExecutor(4) as ex:
        xs = list(ex.map(lambda c: xc.check(coins[c[0]][1], (coins[c[0]][2], coins[c[0]][3])), cand))
    rows = []
    for (m, i), x in zip(cand, xs):
        tr = by[m]
        ts = [y[0] for y in tr]
        k = bisect.bisect_left(ts, tr[i][0] + LAT_S)
        if k >= len(tr) - 1:
            continue
        r, pk, tg, why, te = sim(tr, k)
        rows.append({"mint": m, "t0": coins[m][0], "kind": x.get("kind"), "ok": x.get("ok"), "why": x.get("why"), "ratio": r,
                     "peak": pk, "trough": tg, "reason": why, "exit_t": te, "age": tr[i][0] - coins[m][0],
                     "mc_entry": tr[k][5] * 1e9 * sol})
    mid = st.median(r["t0"] for r in rows) if rows else 0

    def show(lbl, v):
        m = FL.metrics(v)
        if not m.get("n"):
            print(f"  {lbl:40s} n=0")
            return
        h1, h2 = [x for x in v if x["t0"] < mid], [x for x in v if x["t0"] >= mid]
        e1, e2 = (FL.metrics(h)["expectancy"] if h else None for h in (h1, h2))
        print(f"  {lbl:40s} n={m['n']:4d} E[r] {m['expectancy']:+.1%}  PF {m['profit_factor']}  win {m['win']:.0%}  "
              f"no-top3 {m['no_top3'] if m['no_top3'] is None else format(m['no_top3'], '+.1%')}  halves "
              f"{'-' if e1 is None else format(e1, '+.1%')} / {'-' if e2 is None else format(e2, '+.1%')}  rug {m['rug']:.0%}")
    print("\nplan M (own X + MC band), exits x2 sell 50 % / rest trailing -40 %:")
    show("PLAN M: own X profile / community", [r for r in rows if r["ok"]])
    show("all coins in the MC band (no X filter)", rows)
    for k in ("profile", "community", "tweet", "other", "none", "meta?"):
        show(f"  X link: {k}", [r for r in rows if r["kind"] == k])
    show("no X / borrowed post (skipped by M)", [r for r in rows if not r["ok"]])
    ok = [r for r in rows if r["ok"]]
    if ok:
        print("\n  exits of M: " + str(collections.Counter(r["reason"].split(" từ")[0] for r in ok).most_common()))
        print(f"  entry age median {st.median(r['age'] for r in ok) / 60:.1f} min; MC at fill median ${st.median(r['mc_entry'] for r in ok):,.0f}")
    if len(sys.argv) > 3:
        json.dump(rows, open(sys.argv[3], "w"), indent=1)


if __name__ == "__main__":
    main()
