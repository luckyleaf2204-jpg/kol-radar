import sys, time, json
from insiders.watch import Rpc, analyse
w = sys.argv[1]; r = Rpc(gap_s=0.6); f = lambda t: time.strftime("%d/%m %H:%M", time.localtime(t)); out = []; bad = 0
s = r("getSignaturesForAddress", [w, {"limit": int(sys.argv[2])}])
for x in s[::-1]:
    if x["err"]: continue
    try: t = r("getTransaction", [x["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}]) or {}
    except Exception: bad += 1; print("lỗi đọc", f(x["blockTime"])); continue
    for e in analyse(t, w):
        out.append(e)
        if e["kind"] in ("BUY", "SELL", "CREATE") or (e.get("sol") or 0) > .5 or e["kind"] in ("SEND", "RECEIVE"): print(f(x["blockTime"]), e["kind"], e.get("mint") or e.get("to") or e.get("from"), round(e.get("sol") or 0, 2), flush=True)
json.dump(out, open(f"D:/kol_radar_data/research/tonight/wallet_{w[:6]}.json", "w")); print("XONG", len(s), "lỗi", bad)
