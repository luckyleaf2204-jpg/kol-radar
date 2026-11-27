"""What happens AFTER graduation (data of insiders.gradwatch): for every followed coin, the price change from a
possible entry point (first price seen, +10 min, +30 min after graduation) to later marks, before costs.
Read only. Usage: python tools/grad_report.py <insiders_track.db>"""
from __future__ import annotations

import sqlite3
import statistics as st
import sys

ENTRIES = (("first price", 0), ("+10 min", 600), ("+30 min", 1800))
MARKS = (("+1 h", 3600), ("+6 h", 6 * 3600), ("+24 h", 86400), ("+72 h", 72 * 3600))


def at(px, t):
    """The first sample at or after time t (None when the coin was not followed that long)."""
    for ts, usd in px:
        if ts >= t:
            return usd
    return None


def main(dbp: str) -> None:
    db = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
    coins = db.execute("SELECT mint, t_grad FROM nc_grad").fetchall()
    print(f"{len(coins)} graduated coins followed")
    for name, off in ENTRIES:
        print(f"\nentry at {name}:")
        for mname, m in MARKS:
            r = []
            for mint, tg in coins:
                px = db.execute("SELECT t, usd FROM nc_grad_px WHERE mint=? ORDER BY t", (mint,)).fetchall()
                a, b = at(px, tg + off), at(px, tg + off + m)
                if a and b:
                    r.append(b / a - 1)
            if r:
                print(f"  {mname:>6}: n={len(r):4d}  median {st.median(r):+.1%}  mean {st.mean(r):+.1%}  "
                      f"up {sum(x > 0 for x in r) / len(r):.0%}  -90% or worse {sum(x <= -0.9 for x in r) / len(r):.0%}")


if __name__ == "__main__":
    main(*sys.argv[1:])
