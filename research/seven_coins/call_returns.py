import json, time, statistics as st
d = json.load(open("D:/kol_radar_data/research/tonight/ronnie_calls.json")); COST = .05
W = {"C5eGEX": time.mktime((2026,11,20,7,42,0,0,0,-1)), "DpyVL7": time.mktime((2026,11,30,9,28,0,0,0,-1)), "WCv2LG": time.mktime((2026,12,16,0,49,0,0,0,-1))}
def sim(k, t0, tp, sl, hold):
    k = [x for x in k if x[0] >= t0 - 299]
    if len(k) < 3: return None
    e = k[0][4]; end = k[0][0] + hold * 3600; last = e      # entry = close of the candle that holds the signal
    for x in k[1:]:
        if x[0] > end: break
        if x[3] <= e * (1 - sl): return -sl - COST          # stop first when both touched
        if tp and x[2] >= e * (1 + tp): return tp - COST
        last = x[4]
    return last / e - 1 - COST
def row(n, k, t0):
    z = [x for x in k if x[0] >= t0 - 299]
    if len(z) < 3: print(f"{n:10} thiếu nến"); return
    e = z[0][4]; h = [x for x in z[1:] if x[0] <= z[0][0] + 86400]; pk = max(h, key=lambda x: x[2]); print(f"{n:10} {time.strftime('%d/%m %H:%M', time.localtime(t0))} đỉnh 24h x{pk[2]/e:.2f} sau {(pk[0]-z[0][0])/60:.0f}p · đáy trước đỉnh {min([x[3] for x in h if x[0] <= pk[0]])/e-1:+.0%} · sau 1h {next((x[4] for x in h[::-1] if x[0] <= z[0][0]+3600), e)/e-1:+.0%} · 24h {h[-1][4]/e-1:+.0%}")
C = sorted(((c, r) for c, r in d.items() if r.get("k")), key=lambda q: q[1]["ts"])
print("== VÀO LÚC RONNIE GỌI"); [row(r["sym"], r["k"], r["ts"]) for c, r in C]
print("== VÀO NGAY SAU 8rJB1pHY"); [row(r["sym"], r["k"], W[c[:6]]) for c, r in C if c[:6] in W]
print("== LỜI LỖ SAU PHÍ 5%")
for tp, sl, h in ((.3,.2,4),(.5,.25,6),(.5,.3,24),(1,.3,24),(1,.5,24),(None,.3,24),(None,.5,1),(.2,.2,1)):
    a = [x for x in (sim(r["k"], r["ts"], tp, sl, h) for c, r in C) if x is not None]; b = [x for x in (sim(r["k"], W[c[:6]], tp, sl, h) for c, r in C if c[:6] in W) if x is not None]
    print(f"chốt {tp} cắt {sl} giữ {h}h · theo Ronnie n={len(a)} TB {st.mean(a):+.1%} trung vị {st.median(a):+.1%} thắng {sum(x>0 for x in a)}/{len(a)} · theo 8rJB n={len(b)} {[f'{x:+.0%}' for x in b]}")
