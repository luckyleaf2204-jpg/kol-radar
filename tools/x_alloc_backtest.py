"""Backtest of the 4 split allocations of plan X (insiders.xalloc) on the X signals the paper bot actually took, over
the trades still stored (nc_trade keeps NC_KEEP_TRADES_H, 12 h by default). Read only.

Same signal, same first fill for every plan: the X position's own entry (time, curve state). After it each trade of
the coin is replayed in order: a pending add-on fills at the first trade >= its time (not when an exit is hit), the
exits of plan X act on the whole position (value after fee / SOL in) and on the first fill's price x 0.8, the add-on
look runs on every trade (insiders.flow.features of the trades so far, nothing later). Costs: the curve fee each way
(ncbot.FEE, the size moves the price on the curve), the token-account rent, one transaction per buy and per sell.
usage: python -I -X utf8 tools/x_alloc_backtest.py [db]"""
from __future__ import annotations

import collections
import math
import sqlite3
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders import flow as FL  # noqa: E402
from insiders import ncbot as NB  # noqa: E402
from insiders import xalloc as XA  # noqa: E402

DB = "D:/kol_radar_data/insiders_track.db"
SL, ARM, TRAIL, HOLD = 0.20, 1.2, 0.20, 900
K_RAW = 30_000_000_000 * 1_073_000_000_000_000                 # virtual lamports x virtual raw tokens


def state(price):
    """Curve state (lamports, raw tokens) from a price in SOL per whole token."""
    vsol = math.sqrt(price * 1e9 / 1e6 * K_RAW)                  # price = (vsol / 1e9) / (vtok / 1e6)
    return vsol, K_RAW / vsol


def load(db):
    tmin = db.execute("SELECT MIN(t) FROM nc_trade WHERE smart=0").fetchone()[0]
    sigs = db.execute("SELECT p.mint, p.symbol, p.signal_t, p.entry_t, c.t_create, c.create_slot, p.size_sol FROM nc_paper p "
                      "JOIN nc_coin c ON c.mint = p.mint WHERE p.cfg='X' AND p.mode='curve' AND p.entry_t IS NOT NULL "
                      "AND p.entry_t > ? ORDER BY p.entry_t", (tmin + 60,)).fetchall()
    out = []
    for mint, sym, ts, te, t0, slot, size in sigs:
        tr = [(t, w, b, s, k, p, sl, d, sig) for t, w, b, s, k, p, sl, d, sig in db.execute(
            "SELECT t, wallet, buy, sol, tokens, price, slot, dev, sig FROM nc_trade WHERE mint=? AND t <= ? AND price > 0 ORDER BY t",
            (mint, te + HOLD + 60))]
        if any(x[0] >= te for x in tr):
            out.append({"mint": mint, "sym": sym or mint[:6], "signal_t": ts, "entry_t": te, "t0": t0, "slot": slot, "tr": tr,
                        "cap": size * XA.CAP_USD / NB.PAPER_USD})       # X bought PAPER_USD: the cap is CAP_USD at that SOL price
    return out


def run(sig, plan, up=(XA.UP_1, XA.UP_2), down=(XA.DOWN_1, XA.DOWN_2)):
    """One plan on one signal -> dict (pnl SOL, invested, legs, reason, slippage of each fill)."""
    tr, cap = sig["tr"], sig["cap"]
    i0 = next(i for i, x in enumerate(tr) if x[0] >= sig["entry_t"])
    t_in, p1 = tr[i0][0], tr[i0][5]

    def buy(sol, price):
        vs, vt = state(price)
        tok = NB.tokens_for(sol, vs, vt)
        return tok, (sol / (tok / 1e6)) / price - 1            # paid per token vs the spot price: fee + own impact

    sol1 = XA.leg_sol(plan, cap, 1)
    tok, slip = buy(sol1, p1)
    tokens, inv, legs, slips = tok, sol1, 1, [slip]
    f0 = FL.features(tr, sig["t0"], sig["slot"], t_in)
    hi, peak, due, why_add, reason, m = p1, 1.0, None, None, None, 1.0
    adds = []
    for j in range(i0 + 1, len(tr)):
        t, price = tr[j][0], tr[j][5]
        vs, vt = state(price)
        m = NB.sol_for(tokens, vs, vt) / inv
        if price <= p1 * (1 - SL):
            reason = "cắt lỗ (giá lần 1)"
        if due is not None and t >= due:
            due = None
            if reason is None and m > 1 - SL:
                sol = XA.leg_sol(plan, cap, legs + 1)
                tk, sp = buy(sol, price)
                tokens, inv, legs = tokens + tk, inv + sol, legs + 1
                slips.append(sp)
                adds.append((t - t_in, why_add))
                m = NB.sol_for(tokens, vs, vt) / inv
        peak = max(peak, m)
        if reason is None:
            if m <= 1 - SL:
                reason = "cắt lỗ"
            elif peak >= ARM and m <= peak * (1 - TRAIL):
                reason = "trailing"
            elif t - t_in >= HOLD:
                reason = "hết 15 phút"
        if reason:
            break
        if due is None and legs < len(XA.PLANS[plan]["legs"]):
            f = FL.features(tr[:j + 1], sig["t0"], sig["slot"], t)
            ok, why_add = XA.next_add(plan, legs, f, f0, price, p1, hi, t - t_in, up=up, down=down)
            if ok:
                due = t + NB.F_LATENCY_S
        hi = max(hi, price)
    reason = reason or "hết dữ liệu (rời curve / im lặng)"
    got = m * inv
    pnl = got - NB.fixed_cost(0, True) - NB.TX_SOL * (legs - 1) - inv
    return {"pnl": pnl, "inv": inv, "cap": cap, "legs": legs, "full": legs == len(XA.PLANS[plan]["legs"]), "reason": reason,
            "sl": reason.startswith("cắt lỗ"), "slip": st.mean(slips), "peak": peak, "adds": adds,
            "t": t_in, "sym": sig["sym"], "mint": sig["mint"], "early": tr[min(len(tr) - 1, i0 + 5)][5] / p1}


def table(res):
    """The owner's comparison table, one dict of rows per plan."""
    out = {}
    for plan, rs in res.items():
        pn = [r["pnl"] for r in rs]
        wins, losses = [x for x in pn if x > 0], [x for x in pn if x <= 0]
        cum, top, dd = 0.0, 0.0, 0.0
        for r in sorted(rs, key=lambda r: r["t"]):
            cum += r["pnl"]
            top = max(top, cum)
            dd = min(dd, cum - top)
        inv = sum(r["inv"] for r in rs)
        out[plan] = {"Tổng số tín hiệu": len(rs), "Số lệnh có khớp": len(rs),
                     "Win Rate": f"{len(wins) / len(rs):.0%}" if rs else "–",
                     "Tổng vốn đã giải ngân (SOL)": f"{inv:.3f}", "PnL sau phí (SOL)": f"{sum(pn):+.4f}",
                     "Expectancy/lệnh (SOL)": f"{st.mean(pn):+.5f}" if rs else "–",
                     "Expectancy (% vốn giải ngân)": f"{100 * sum(pn) / inv:+.1f}%" if inv else "–",
                     "Profit Factor": f"{sum(wins) / -sum(losses):.2f}" if losses and sum(losses) else "–",
                     "Average Win (SOL)": f"{st.mean(wins):+.5f}" if wins else "–",
                     "Average Loss (SOL)": f"{st.mean(losses):+.5f}" if losses else "–",
                     "Max Drawdown (SOL)": f"{dd:.4f}",
                     "Tỷ lệ chạm Stop Loss": f"{sum(r['sl'] for r in rs) / len(rs):.0%}" if rs else "–",
                     "Tỷ lệ không mua đủ vốn": f"{sum(not r['full'] for r in rs) / len(rs):.0%}" if rs else "–",
                     "Slippage trung bình (gồm phí)": f"{100 * st.mean(r['slip'] for r in rs):.2f}%" if rs else "–",
                     "Bỏ 3 lệnh lãi nhất (SOL)": f"{sum(sorted(pn)[:-3]):+.4f}" if len(pn) > 3 else "–"}
    return out


def show(tab, plans):
    keys = list(next(iter(tab.values())))
    print(f"{'Chỉ tiêu':32s}" + "".join(f"{p:>14s}" for p in plans))
    for k in keys:
        print(f"{k:32s}" + "".join(f"{str(tab[p][k]):>14s}" for p in plans))


def main(path=DB):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    sigs = load(db)
    plans = list(XA.PLANS)
    if not sigs:
        print("không có tín hiệu X nào còn dữ liệu giao dịch")
        return
    t_a, t_b = time.localtime(sigs[0]["entry_t"]), time.localtime(sigs[-1]["entry_t"])
    print(f"{len(sigs)} tín hiệu X ({time.strftime('%d/%m %H:%M', t_a)} - {time.strftime('%d/%m %H:%M', t_b)}), "
          f"vốn tối đa ${XA.CAP_USD:.0f}/kèo (~{sigs[0]['cap']:.3f} SOL), ngưỡng mặc định {XA.UP_1:.0%}/{XA.UP_2:.0%}")
    res = {p: [run(s, p) for s in sigs] for p in plans}
    print("\n== Bảng so sánh (toàn bộ)")
    show(table(res), plans)
    n = len(sigs)
    print("\n== Theo 3 giai đoạn thời gian (PnL SOL / Expectancy % vốn)")
    for k in range(3):
        part = {p: rs[k * n // 3:(k + 1) * n // 3] for p, rs in res.items()}
        print(f"  giai đoạn {k + 1} ({len(part[plans[0]])} tín hiệu): " + " | ".join(
            f"{p} {sum(r['pnl'] for r in part[p]):+.4f} ({100 * sum(r['pnl'] for r in part[p]) / max(1e-9, sum(r['inv'] for r in part[p])):+.1f}%)"
            for p in plans))
    print("\n== Độ nhạy: ngưỡng tăng / giảm (lần 2 = s, lần 3 = 2s); PnL SOL")
    for s in (0.03, 0.05, 0.08, 0.10):
        r_b = [run(x, "XPY", up=(s, 2 * s)) for x in sigs]
        r_c = [run(x, "XAV", down=(s, 2 * s)) for x in sigs]
        print(f"  {s:.0%}: XPY {sum(r['pnl'] for r in r_b):+.4f} (đủ vốn {sum(r['full'] for r in r_b)}) · "
              f"XAV {sum(r['pnl'] for r in r_c):+.4f} (đủ vốn {sum(r['full'] for r in r_c)})")
    print("\n== Theo ngày (PnL SOL)")
    days = collections.defaultdict(lambda: collections.defaultdict(float))
    for p, rs in res.items():
        for r in rs:
            days[time.strftime("%d/%m", time.localtime(r["t"]))][p] += r["pnl"]
    for d in sorted(days):
        print(f"  {d}: " + " | ".join(f"{p} {days[d][p]:+.4f}" for p in plans))
    print("\n== Lãi / lỗ theo phương án")
    for p in plans:
        print(f"  {p}: {sum(r['pnl'] > 0 for r in res[p])} lãi / {sum(r['pnl'] <= 0 for r in res[p])} lỗ")
    print("\n== 10 lệnh lỗ lớn nhất của A và cách B/C/D xử lý cùng tín hiệu (PnL SOL, số lần mua)")
    worst = sorted(range(n), key=lambda i: res["XA"][i]["pnl"])[:10]
    for i in worst:
        print(f"  {res['XA'][i]['sym'][:10]:10s} " + " | ".join(
            f"{p} {res[p][i]['pnl']:+.4f} ({res[p][i]['legs']} lần, {res[p][i]['reason']})" for p in plans))
    print("\n== Lệnh giá tăng mạnh sau khi mua (đỉnh ≥ +50%): PnL SOL")
    for i in [i for i in range(n) if res["XA"][i]["peak"] >= 1.5]:
        print(f"  {res['XA'][i]['sym'][:10]:10s} đỉnh x{res['XA'][i]['peak']:.2f}: " + " | ".join(f"{p} {res[p][i]['pnl']:+.4f}" for p in plans))
    drop = [i for i in range(n) if res["XA"][i]["early"] < 0.95]
    print(f"\n== Lệnh giá giảm ngay sau khi mua (5 giao dịch sau < -5%): {len(drop)} lệnh · tổng PnL " + " | ".join(
        f"{p} {sum(res[p][i]['pnl'] for i in drop):+.4f}" for p in plans))
    print("\n== Vốn được giữ lại (không đạt điều kiện mua thêm)")
    for p in plans:
        kept, capt = sum(r["cap"] - r["inv"] for r in res[p]), sum(r["cap"] for r in res[p])
        print(f"  {p}: giữ lại {kept:.3f} SOL trên {capt:.2f} SOL tối đa ({kept / capt:.0%})")
    print("\n== PnL theo token (10 token tác động lớn nhất, theo A)")
    for i in sorted(range(n), key=lambda i: -abs(res["XA"][i]["pnl"]))[:10]:
        print(f"  {res['XA'][i]['sym'][:10]:10s} {res['XA'][i]['mint'][:8]} " + " | ".join(f"{p} {res[p][i]['pnl']:+.4f}" for p in plans))


if __name__ == "__main__":
    main(*sys.argv[1:])
