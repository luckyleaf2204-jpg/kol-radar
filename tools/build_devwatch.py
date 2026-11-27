"""Build insiders/devwatch_seed.json: the wallets the dev watch follows (read only, public chain data, no keys).

Input: the research file of the creators of the called coins and their funders (devnet.json: the owner's ESM seed
coins + the pump.fun coins of the Telegram "SOL Pump Insiders" export; creator = pump.fun bonding-curve 'creator',
f1 = the creator's first SOL funder, n2 = "busy" when f1 itself has > 3000 transactions) and the KOL-Radar database
(read only) for how many coins each creator made in the stream.

Rules agreed with the owner (2026-11-27):
  - the creators are watched (they may use the old wallet again);
  - a funder is watched only when it is not a busy hub / exchange (n2 != busy) and funded < 3 of the creators;
  - a creator that makes many junk coins is dropped (>= SPAM_MIN coins seen, >= SPAM_DEAD of them died at launch);
  - the 3 bot wallets (sniper / flippers) are never watched.
Usage: python tools/build_devwatch.py <devnet.json> <insiders_track.db> [out.json]
"""
from __future__ import annotations

import collections
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders.devwatch import BOTS, SPAM_DEAD, SPAM_DEAD_MC_SOL, SPAM_MIN, HUBS  # noqa: E402


def main(src: str, dbp: str, out: str = "insiders/devwatch_seed.json") -> None:
    d = json.load(open(src, encoding="utf-8"))
    db = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
    fund = collections.Counter(o["f1"] for o in d if o.get("f1"))
    wallets, dropped = {}, []
    for o in d:
        cr = o.get("creator")
        if not cr:
            continue
        n, dead = db.execute("SELECT COUNT(*), COALESCE(SUM(mc_sol < ?), 0) FROM nc_coin WHERE creator=?", (SPAM_DEAD_MC_SOL, cr)).fetchone()
        coin = {"mint": o["mint"], "symbol": o.get("tick")}
        if cr in BOTS:
            dropped.append({"wallet": cr, "why": "ví bot"})
        elif n >= SPAM_MIN and dead / n >= SPAM_DEAD:
            dropped.append({"wallet": cr, "why": f"tạo nhiều coin rác: {n} coin, {dead} chết ngay", **coin})
        else:
            wallets[cr] = {"role": "creator", **coin, "seen_coins": n}
        f1 = o.get("f1")
        if not f1 or f1 in wallets:
            continue
        if f1 in BOTS or f1 in HUBS or o.get("n2") == "busy" or fund[f1] >= 3:
            why = "sàn / ví trung chuyển (> 3000 giao dịch)" if o.get("n2") == "busy" or f1 in HUBS else \
                  f"cấp vốn cho {fund[f1]} dev (ví trung chuyển)" if fund[f1] >= 3 else "ví bot"
            if not any(x["wallet"] == f1 for x in dropped):
                dropped.append({"wallet": f1, "why": why})
        else:
            wallets[f1] = {"role": "funder", "of": cr, **coin}
    Path(out).write_text(json.dumps({"built_at": int(time.time()), "source": Path(src).name, "wallets": wallets, "dropped": dropped},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
    roles = collections.Counter(w["role"] for w in wallets.values())
    print(f"{len(wallets)} watched ({dict(roles)}), {len(dropped)} dropped -> {out}")
    for x in dropped:
        if "rác" in x["why"]:
            print("  drop", x["wallet"][:8], x["why"])


if __name__ == "__main__":
    main(*sys.argv[1:])
