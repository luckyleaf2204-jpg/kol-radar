"""The old research network (insiders/result.json: the "SOL Pump Insiders" coins traced 8 hops deep) as a dev-watch
list: insiders/devwatch_network.json. Read only on the research file.

The owner wants the GROUP's wallets, not independent investors (2026-11-28). Taken: every wallet of the funding
trees (the creators' money), vip.external (bundle / operator / sweeper / creator / sellers-at-the-rug, but not the
"holds STANK" holders), entities and deep.top in >= MIN_COINS of the group's coins, repeat_wallets that bought early
in >= MIN_COINS of them. Not taken: vip.holders and their successors / linked wallets (investors), deep.hubs,
insiders.devwatch BOTS / HUBS, exchange deposit addresses, wallets labelled busy / exchange.
usage: python -X utf8 tools/build_network_watch.py [insiders/result.json] [insiders/devwatch_network.json]"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders.devwatch import BOTS, HUBS  # noqa: E402

BAD = ("deposit", "exchange", "busy", "binance", "coinbase", "okx", "bybit", "kraken")
INVESTOR = ("giữ stank",)                                       # holders: investors, not the group
MIN_COINS = 3


def main(src: str = "insiders/result.json", out: str = "insiders/devwatch_network.json") -> None:
    r = json.loads(Path(src).read_text(encoding="utf-8"))
    hubs = {h["address"] for h in r["deep"]["hubs"]} | HUBS
    ws: dict[str, dict] = {}
    dropped: dict[str, str] = {}

    def add(w, source, label=None, kind=None):
        if not w or len(w) < 32:
            return
        txt = f"{label or ''} {kind or ''}".lower()
        if w in BOTS or w in hubs or any(b in txt for b in BAD) or any(b in txt for b in INVESTOR):
            dropped[w] = f"{source}: {label or kind or 'hub/bot'}"
            return
        x = ws.setdefault(w, {"src": [], "label": label})
        if source not in x["src"]:
            x["src"].append(source)

    for x in r["vip"]["external"]:
        add(x["wallet"], f"nhóm {x.get('group') or ''}: {x.get('role') or ''}", x.get("role"))
    for x in r["deep"]["top"]:
        if (x.get("n_tokens") or 0) >= MIN_COINS:
            add(x["address"], f"truy sâu ({x.get('n_tokens')} coin của nhóm)")

    def walk(n):
        add(n.get("a"), "cây dòng tiền", n.get("l"), n.get("k"))
        for c in n.get("c") or []:
            walk(c)
    for t in r["trees"]["trees"]:
        walk(t)
    for x in r["repeat_wallets"]:
        if (x.get("n_tokens") or 0) >= MIN_COINS:
            add(x["wallet"], f"mua sớm {x.get('n_tokens')} coin của nhóm")
    for x in r["entities"]:
        if (x.get("n_tokens") or 0) >= MIN_COINS:
            add(x["address"], f"thực thể ({x.get('n_tokens')} coin của nhóm)")
    for w in dropped:                                        # an exchange / hub seen from any source is never watched
        ws.pop(w, None)
    Path(out).write_text(json.dumps({"built_at": time.time(), "source": src, "wallets": ws, "dropped": dropped},
                                    ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"{len(ws)} ví theo dõi · bỏ {len(dropped)} (hub / sàn / bot) -> {out}")


if __name__ == "__main__":
    main(*sys.argv[1:])
