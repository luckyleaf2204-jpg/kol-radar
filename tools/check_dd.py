"""Read-only check of the two "DD" ideas on the paper positions already taken (plan B = every SCORE signal):
  1. snipers (creation slot / first 5 s, not the dev) still holding at the signal + MC > 10K USD -> worse results?
  2. coins whose metadata has no X (Twitter) profile -> worse results?
usage: python -X utf8 tools/check_dd.py <db> [sol_usd]"""
from __future__ import annotations

import json
import sqlite3
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders import newcoins as N  # noqa: E402
from insiders import pumplog as P  # noqa: E402


def x_kind(url: str | None) -> str:
    if not url:
        return "none"
    u = url.lower().split("?")[0].rstrip("/")
    if "x.com/" not in u and "twitter.com/" not in u:
        return "other"
    tail = u.split(".com/", 1)[1]
    if "/status/" in tail:
        return "tweet"
    if tail.startswith("i/communities") or "/communities/" in tail:
        return "community"
    if tail.startswith("search") or tail.startswith("hashtag") or not tail:
        return "other"
    return "profile"


def main() -> None:
    db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    sol_usd = float(sys.argv[2]) if len(sys.argv) > 2 else 73.0
    rows = db.execute("SELECT p.*, c.uri, c.creator, c.create_slot, c.t_create FROM nc_paper p JOIN nc_coin c ON c.mint=p.mint "
                      "WHERE p.cfg IN ('B','E') AND p.status='closed' AND p.ratio IS NOT NULL").fetchall()
    out = []
    for r in rows:
        tr = db.execute("SELECT wallet, buy, tokens, t, slot, dev FROM nc_trade WHERE mint=? ORDER BY t", (r["mint"],)).fetchall()
        if not tr:
            continue
        bought, held = {}, {}
        for t in tr:
            if t["t"] > r["signal_t"]:
                break
            w = t["wallet"]
            if t["buy"] and not t["dev"] and (t["slot"] == r["create_slot"] or t["t"] - r["t_create"] <= 5):
                bought[w] = bought.get(w, 0) + t["tokens"]
            if w in bought or (t["buy"] and not t["dev"] and (t["slot"] == r["create_slot"] or t["t"] - r["t_create"] <= 5)):
                held[w] = held.get(w, 0) + (t["tokens"] if t["buy"] else -t["tokens"])
        still = [w for w in bought if held.get(w, 0) >= 0.5 * bought[w]]
        still_share = sum(max(0, held.get(w, 0)) for w in still) / P.SUPPLY
        mc_usd = (r["entry_price"] or 0) * P.SUPPLY * sol_usd
        out.append({"mint": r["mint"], "cfg": r["cfg"], "ratio": r["ratio"], "snipers": len(bought), "still": len(still),
                    "still_share": still_share, "mc_usd": mc_usd, "uri": r["uri"]})
    mints = sorted({o["mint"] for o in out})
    meta = {}
    for o in out:
        if o["mint"] not in meta:
            m = N.metadata(o["uri"])
            meta[o["mint"]] = m
    for o in out:
        m = meta.get(o["mint"])
        o["x"] = "meta?" if m is None else x_kind(m.get("twitter"))

    def show(label, xs):
        if not xs:
            print(f"  {label:44s}   n=0")
            return
        rs = [x["ratio"] - 1 for x in xs]
        print(f"  {label:44s} n={len(xs):3d}  avg {st.mean(rs):+.1%}  median {st.median(rs):+.1%}  win {sum(1 for v in rs if v > 0) / len(rs):.0%}")

    print(f"{len(mints)} coins with trades kept; SOL=${sol_usd}")
    for cfg in ("B", "E"):
        xs = [o for o in out if o["cfg"] == cfg]
        print(f"\nplan {cfg}")
        show("all", xs)
        hot = lambda o: o["still"] >= 2 and o["still_share"] >= 0.03
        show("snipers still holding (>=2 wallets, >=3%)", [o for o in xs if hot(o)])
        show("  ... and MC > 10K USD   [DD skips/waits]", [o for o in xs if hot(o) and o["mc_usd"] > 10_000])
        show("  ... and MC <= 10K USD", [o for o in xs if hot(o) and o["mc_usd"] <= 10_000])
        show("snipers gone / small", [o for o in xs if not hot(o)])
        show("MC > 10K USD (any)", [o for o in xs if o["mc_usd"] > 10_000])
        show("MC <= 10K USD (any)", [o for o in xs if o["mc_usd"] <= 10_000])
        for k in ("profile", "community", "tweet", "other", "none", "meta?"):
            show(f"X link: {k}", [o for o in xs if o["x"] == k])
        show("DD entry rule (X profile/community, not hot+MC>10K)",
             [o for o in xs if o["x"] in ("profile", "community") and not (hot(o) and o["mc_usd"] > 10_000)])
    json.dump(out, open(Path(__file__).with_name("check_dd_out.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
