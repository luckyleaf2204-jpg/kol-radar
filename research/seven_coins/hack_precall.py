"""Wallets that bought HACK before the call (pool trades 15/12 18:10 -> 16/12 04:22), crossed with MACCA / DEEP pre-call buyers."""
import json, time
from collections import defaultdict
from insiders.watch import Rpc
M, P, T1 = "WCv2LGZ7ySWhsEUuVzRzDQrN5qB1WaPZg4KLXRhHACK", "3PSgNzzRyA6tzJUS5gxoWziGVDU1NyE6dy6UUR7g8hv9", 1797369779
r = Rpc("https://solana-rpc.publicnode.com", gap_s=0.45); f = lambda t: time.strftime("%d/%m %H:%M", time.localtime(t)); S = {}
for a in (P, M):
    cur = None
    while True:
        pg = r("getSignaturesForAddress", [a, {"limit": 1000, **({"before": cur} if cur else {})}]) or []
        for x in pg:
            if not x["err"] and x["blockTime"] < T1: S[x["signature"]] = x["blockTime"]
        if len(pg) < 1000: break
        cur = pg[-1]["signature"]
print("giao dịch trước call:", len(S), flush=True)
B = defaultdict(lambda: [0, 0, 0, 9e18]); bad = 0; first = None; mv = []
for s, t in sorted(S.items(), key=lambda kv: kv[1]):
    try: x = r("getTransaction", [s, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}]); m = x["meta"]
    except Exception: bad += 1; continue
    k = [a["pubkey"] for a in x["transaction"]["message"]["accountKeys"]]; first = first or (k[0], f(t)); d = defaultdict(float)
    for side, g in (("preTokenBalances", -1), ("postTokenBalances", 1)):
        for q in m.get(side) or []:
            if q["mint"] == M and q.get("owner"): d[q["owner"]] += g * float(q["uiTokenAmount"]["uiAmountString"])
    sol = {w: (m["postBalances"][i] - m["preBalances"][i]) / 1e9 for i, w in enumerate(k)}
    for w, v in d.items():
        if abs(v) < 1: continue
        b = B[w]
        if v > 0: b[0] += v; b[3] = min(b[3], t)
        else: b[1] -= v
        b[2] += sol.get(w, 0)
json.dump(B, open("D:/kol_radar_data/research/tonight/hack_precall.json", "w"))
X = "D:/kol_radar_data/xgroup/deep_molt/"; mac, deep = json.load(open(X + "precall_MACCA.json")), json.load(open(X + "precall_DEEP.json"))
g = json.load(open(X + "group_seeds.json")); ext = {x["wallet"]: x["group"] for x in json.load(open("insiders/result.json", encoding="utf-8"))["vip"]["external"]}
print("ví đầu", first, "lỗi", bad, "ví", len(B))
print("CÓ Ở KÈO CŨ:")
for w, b in sorted(B.items(), key=lambda kv: -kv[1][0]):
    z = [n for n, s in (("MACCA", mac), ("DEEP", deep)) if w in s]
    if z or w in ext or w in g: print(" ", w, z, ext.get(w, ""), f"nhận {b[0]/1e6:.2f}M ra {b[1]/1e6:.2f}M SOL {b[2]:+.2f} {f(b[3]) if b[3] < 9e17 else ''}")
print("GIỮ NHIỀU NHẤT LÚC GỌI:")
for w, b in sorted(B.items(), key=lambda kv: kv[1][1] - kv[1][0])[:22]: print(" ", w, f"{(b[0]-b[1])/1e6:.2f}M (vào {b[0]/1e6:.2f} ra {b[1]/1e6:.2f}) SOL {b[2]:+.2f} {f(b[3]) if b[3] < 9e17 else ''}")
