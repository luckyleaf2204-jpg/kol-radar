"""Every coin called in t.me/s/RonniesTrades: price path after the call (GeckoTerminal). -> ronnie_calls.json. Read-only."""
import html, json, re, time, urllib.request
from datetime import datetime
D = "D:/kol_radar_data/research/tonight/"
def get(u, js=True):
    for i in range(6):
        try:
            t = urllib.request.urlopen(urllib.request.Request(u, headers={"user-agent": "Mozilla/5.0", "accept": "application/json" if js else "text/html"}), timeout=30).read().decode("utf8", "replace")
            return json.loads(t) if js else t
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            time.sleep(15)
        except Exception: time.sleep(5)
first, cur = {}, None
for _ in range(80):
    t = get("https://t.me/s/RonniesTrades" + (f"?before={cur}" if cur else ""), False); ids = []
    for b in t.split('data-post="')[1:]:
        i = int(b.split('"')[0].split("/")[1]); ids.append(i); m = re.search(r"js-message_text[^>]*>(.*?)</div>", b, re.S); d = re.search(r'<time datetime="([^"]+)', b)
        tx = html.unescape(re.sub("<[^>]+>", " ", m.group(1))) if m else ""
        for c in re.findall(r"(?<![\w/])[1-9A-HJ-NP-Za-km-z]{42,44}(?!\w)", tx):
            if c not in first or i < first[c]["post"]: first[c] = {"post": i, "ts": datetime.fromisoformat(d.group(1)).timestamp(), "text": tx[:80]}
    if not ids or min(ids) == cur or min(ids) < 275: break
    cur = min(ids); time.sleep(0.7)
for c, r in sorted(first.items(), key=lambda kv: kv[1]["ts"]):
    ps = (get(f"https://api.geckoterminal.com/api/v2/networks/solana/tokens/{c}/pools") or {}).get("data") or []; time.sleep(5)
    best = None
    for p in ps[:3]:
        a = p["attributes"]["address"]; side = "base" if p["relationships"]["base_token"]["data"]["id"].endswith(c) else "quote"
        o = get(f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{a}/ohlcv/minute?aggregate=5&limit=1000&token={side}&before_timestamp={int(min(r['ts'] + 82 * 3600, time.time()))}"); time.sleep(5)
        k = ((o or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []; v = sum(x[5] for x in k if r["ts"] - 3600 < x[0] < r["ts"] + 86400)
        if k and (best is None or v > best[0]): best = (v, a, k[::-1])
    r["sym"] = (ps[0]["attributes"]["name"].split(" / ")[0] if ps else "?")
    if best: r["pool"], r["k"] = best[1], best[2]
    print(time.strftime("%d/%m %H:%M", time.localtime(r["ts"])), r["sym"], "nến", len(r.get("k") or []), flush=True)
json.dump(first, open(D + "ronnie_calls.json", "w"))
