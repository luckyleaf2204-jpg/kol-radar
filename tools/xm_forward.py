"""XM: a frozen score over XB30 signals, judged on REAL Jupiter quotes of new trades only (research, read only).

Found 2026-12-15: ridge on the five numbers in the XB30 note (age, independent wallets, net 15 s, new buyers, MC) + quote
impact + hour; walk-forward over 2 275 shadow trades 3-15/12: top 10 % n 149 +6.0 % [-2.3, +14.6], without the top 3 +1.5 %,
all trades -3.4 %, shuffled-label p = 0.015. Weak, hence this forward test. `freeze` is run ONCE; afterwards weights and
threshold never change. PASS at N_JUDGE selected trades: lower end of the 90 % interval > 0 AND mean without the top 3 > 0.
usage: python -X utf8 tools/xm_forward.py [freeze]"""
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from insiders.liveshadow import ratio  # noqa: E402

DB, MODEL, N_JUDGE = "D:/kol_radar_data/insiders_track.db", Path(__file__).with_name("xm_model.json"), 300
PAT = re.compile(r"(\d+) giây · (\d+) ví độc lập · net 15s ([+-][\d.]+) SOL · (\d+) người mua mới · MC (\d+)")


def feats(note: str, impact, t: float):
    m = PAT.search(note or "")
    if not m:
        return None
    a, i, n, w, mc = map(float, m.groups())
    n, h = max(n, .01), time.gmtime(t + 7 * 3600).tm_hour       # Vietnam hour, whatever the PC says
    f = [np.log(a), np.log(i), np.log(n), np.log(w + 1), np.log(mc), w / i, n / mc, n / w, float(impact or 0) * 100]
    return f + [f[4] ** 2, f[1] * f[4], f[2] * f[4], f[1] ** 2, np.sin(h / 24 * 2 * np.pi), np.cos(h / 24 * 2 * np.pi)]


def load(since: float):
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=60)
    db.row_factory = sqlite3.Row
    X, Y, miss = [], [], 0
    for r in db.execute("SELECT s.*, p.note, p.signal_t FROM nc_shadow s JOIN nc_paper p ON p.id=s.pos_id WHERE p.cfg='XB30' "
                        "AND p.status='closed' AND p.signal_t>=? ORDER BY p.signal_t", (since,)):
        r = dict(r)
        f, y = feats(r["note"], r["buy_impact"], r["signal_t"]), ratio(r)
        if f is None or not all(np.isfinite(f)):
            continue
        if y is None:
            miss += r["buy_err"] is None                         # bought, the sell quote failed
            continue
        X.append(f)
        Y.append(min(y, 5) - 1)
    db.close()
    return np.array(X), np.array(Y), miss


def ci(v):
    r = np.random.default_rng(1)
    b = np.sort([r.choice(v, len(v)).mean() for _ in range(4000)])
    return 100 * b[200], 100 * b[3800]


def main() -> None:
    if sys.argv[1:] == ["freeze"]:
        if MODEL.exists():
            sys.exit("đã đóng băng: không sửa")
        X, Y, _ = load(0)
        mu, sd = X.mean(0), X.std(0) + 1e-9
        Z, y = (X - mu) / sd, np.clip(Y, -.5, 1.5)
        w = np.linalg.solve(Z.T @ Z + 50 * np.eye(Z.shape[1]), Z.T @ (y - y.mean()))
        thr = float(np.quantile(Z @ w, .9))
        MODEL.write_text(json.dumps({"frozen_at": time.time(), "n": len(Y), "mu": mu.tolist(), "sd": sd.tolist(), "w": w.tolist(),
                                     "thr": thr}, indent=1), encoding="utf-8")
        print("đóng băng trên", len(Y), "lệnh, ngưỡng", round(thr, 4))
        return
    m = json.loads(MODEL.read_text(encoding="utf-8"))
    X, Y, miss = load(m["frozen_at"])
    print(f"từ {time.strftime('%d/%m %H:%M', time.localtime(m['frozen_at']))}: XB30 mới {len(Y)} lệnh · thiếu giá bán {miss}")
    if not len(Y):
        return
    k = (X - m["mu"]) / m["sd"] @ np.array(m["w"]) >= m["thr"]
    for name, v in (("tất cả", Y), ("XM", Y[k])):
        if len(v) > 3:
            lo, hi = ci(v)
            n3 = 100 * np.sort(v)[:-3].mean()
            print(f"{name}: n={len(v)} {100 * v.mean():+.1f}% [{lo:+.1f},{hi:+.1f}] bỏ top 3 {n3:+.1f}%")
            if name == "XM" and len(v) >= N_JUDGE:
                print("ĐẠT" if lo > 0 and n3 > 0 else "KHÔNG ĐẠT")


if __name__ == "__main__":
    main()
