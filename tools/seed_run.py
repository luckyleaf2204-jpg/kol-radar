"""Run a research seed list (insiders/trace_seed/*.json) on chain, in the list's priority order (development DB).

  python tools/seed_run.py <db> <seed.json> [--cache <sqlite>] [--budget 8000]

Helius (HELIUS_API_KEY, server-side env only, never printed) through scan.Chain with a SQLite cache. Writes to the
db: trace_seed, trace_tx (evidence), wallet_sigs / wallet_queue (signature coverage), edges (kind 'trace'),
wallet_trades, trace_job / trace_node (shown on /early #/trace), then <db dir>/seed_report.json."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from insiders import trace as T  # noqa: E402
from insiders.scan import Chain  # noqa: E402
from insiders.track import Store  # noqa: E402

FULL_MAX = 3000          # a wallet with more signatures than this is read in targeted mode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("seed")
    ap.add_argument("--cache", default=None)
    ap.add_argument("--budget", type=int, default=8000)
    a = ap.parse_args()
    key = os.environ.get("HELIUS_API_KEY")
    if not key:
        print("HELIUS_API_KEY missing")
        return 2
    st = Store(a.db)
    seed = json.loads(Path(a.seed).read_text(encoding="utf-8"))
    print("load", T.load_seeds(st, a.seed), flush=True)
    chain = Chain(key, a.cache or str(Path(a.db).with_name("seed_chain_cache.sqlite")), budget_calls=a.budget)
    run = T.SeedRun(st, chain, log=lambda m: print(m, flush=True))
    coins = {c["symbol"]: c for c in seed["coins"] if c.get("mint")}
    out: dict = {"list": Path(a.seed).name, "started": time.time(), "steps": []}

    def step(name, fn):
        t0, c0 = time.time(), run.calls
        try:
            r = fn()
            out["steps"].append({"step": name, "ok": True, "calls": run.calls - c0, "s": round(time.time() - t0, 1), "result": r})
        except Exception as e:                      # one failing step does not stop the list; the error is reported
            from insiders.vip import redact
            out["steps"].append({"step": name, "ok": False, "calls": run.calls - c0, "error": redact(f"{type(e).__name__}: {e}")[:300]})
        print(name, out["steps"][-1]["ok"], "calls", run.calls, flush=True)
        Path(a.db).with_name("seed_report.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))

    # P0: the shared SQI + SCINU trader
    p0 = next(w["ref"] for w in seed["wallets"] if w.get("priority") == "P0")
    step("P0 " + p0, lambda: run.targeted(p0, "P0 trader SQI+SCINU", [coins["SQI"]["mint"], coins["SCINU"]["mint"]], window=40))
    # P1: the deployers (small ones in full, a busy one targeted on its coin + the given create signature)
    for sym in ("SQI", "COGE", "SCINU", "QBTC"):
        c = coins[sym]
        n = run.page_all(c["creator"], max_pages=FULL_MAX // 1000 + 1)
        if (n["sigs"] or 0) <= FULL_MAX and n["coverage"] == "full":
            step(f"P1 {sym} deployer full", lambda c=c, sym=sym: run.full(c["creator"], f"P1 deployer {sym}", FULL_MAX))
        else:
            step(f"P1 {sym} deployer targeted", lambda c=c, sym=sym: run.targeted(
                c["creator"], f"P1 deployer {sym}", [c["mint"]], [c["create_sig"]] if c.get("create_sig") else [], window=40, max_pages=40))
    # the coins themselves: mint account + the create transaction found in the deployer's history
    for sym, c in coins.items():
        step(f"P1 {sym} mint", lambda c=c: {**run.mint_info(c["mint"]), "create": run.verify_create(c["mint"], c.get("creator"))})
    # P3 wallets with a full address and a small history (CTk branch, QBTC funding source)
    for w in seed["wallets"]:
        if w.get("priority") == "P3" and T.is_full_key(w["ref"]):
            n = run.page_all(w["ref"], max_pages=FULL_MAX // 1000 + 1)
            if (n["sigs"] or 0) <= FULL_MAX and n["coverage"] == "full":
                step(f"P3 {w['ref'][:6]} full", lambda w=w: run.full(w["ref"], f"P3 {w['role']}", FULL_MAX))
            else:
                out["steps"].append({"step": f"P3 {w['ref'][:6]}", "ok": True, "result": {"skipped": f"{n['sigs']} chữ ký ({n['coverage']}): "
                                     "không đọc toàn bộ; chỉ dùng các giao dịch nối với ví khác trong danh sách"}})
    # P2: the first transactions of each coin, so abbreviated early wallets can be matched to a full address
    for sym, c in coins.items():
        step(f"P2 {sym} early transactions", lambda c=c: run.early(c["mint"], 200))
    step("resolve abbreviations", lambda: T.resolve_abbreviations(st, T.research_addresses(ROOT / "insiders")))
    # P5: two more layers from the wallets the first pass found (in the list as next_roots)
    for r in seed.get("next_roots", []):
        step(f"P5 {r['wallet'][:6]} next hop", lambda r=r: run.next_hop(r["wallet"], f"P5 {r.get('why') or ''}", r.get("sig")))
    out["finished"] = time.time()
    out["calls"] = run.calls
    out["chain"] = {"calls": chain.calls, "cached": chain.cached}
    Path(a.db).with_name("seed_report.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    print("done calls", run.calls, "cached", chain.cached, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
