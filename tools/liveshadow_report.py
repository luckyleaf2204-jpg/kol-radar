"""Shadow vs paper (owner's plan A, 2026-12-03): for each paper position of the shadowed plans, the paper result and
what the real Jupiter quotes at the same moments would have returned. usage: python -X utf8 tools/shadow_report.py [DB]"""
import sqlite3
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from insiders.liveshadow import ratio  # noqa: E402

db = sqlite3.connect(f"file:{sys.argv[1] if len(sys.argv) > 1 else 'D:/kol_radar_data/insiders_track.db'}?mode=ro", uri=True, timeout=30)
db.row_factory = sqlite3.Row
rows = [dict(r) for r in db.execute("SELECT s.*, p.cfg AS cfg, p.ratio AS paper, p.status, p.reason, p.entry_t, p.signal_t, p.note FROM nc_shadow s "
                                    "JOIN nc_paper p ON p.id = s.pos_id ORDER BY s.buy_t")]
print(f"vị thế bóng: {len(rows)} · lỗi báo giá mua {sum(1 for r in rows if r['buy_err'])} · bán {sum(1 for r in rows if r['sell_err'])}")
done = [r for r in rows if r["status"] == "closed" and r["paper"] is not None and ratio(r) is not None]
if done:
    pa, sh = [r["paper"] - 1 for r in done], [ratio(r) - 1 for r in done]
    print(f"đã đóng cả hai: {len(done)} · giấy TB {100 * st.mean(pa):+.1f}% · bóng (giá Jupiter thật) TB {100 * st.mean(sh):+.1f}% · "
          f"chênh trung vị {100 * st.median(b - a for a, b in zip(pa, sh)):+.1f} điểm")
    print(f"tác động giá mua trung vị {100 * st.median(float(r['buy_impact'] or 0) for r in done):.2f}% · "
          f"bán {100 * st.median(float(r['sell_impact'] or 0) for r in done):.2f}%")
    g = [r for r in done if (r["reason"] or "").startswith("tốt nghiệp")]
    if g:
        print(f"lệnh thoát lúc tốt nghiệp: {len(g)} · giấy {100 * st.mean(r['paper'] - 1 for r in g):+.1f}% · bóng {100 * st.mean(ratio(r) - 1 for r in g):+.1f}%")
# 2026-12-15 (owner's choice B): rules unchanged when the funding check cannot run, those trades are scored apart
for cfg in ("XG", "XB30"):
    for name, un in (("đã kiểm nguồn vốn", False), ("chưa kiểm", True)):
        g = [r for r in done if r["cfg"] == cfg and ("không kiểm kịp" in (r["note"] or "")) == un]
        if g:
            print(f"{cfg} · {name}: {len(g)} · giấy {100 * st.mean(r['paper'] - 1 for r in g):+.1f}% · bóng {100 * st.mean(ratio(r) - 1 for r in g):+.1f}%")
skipped = [r for r in rows if r["status"] == "closed" and r["paper"] is None]
if skipped:
    print(f"giấy không khớp lệnh nhưng bot thật đã mua: {len(skipped)} (bóng TB "
          f"{100 * st.mean([ratio(r) - 1 for r in skipped if ratio(r) is not None] or [0]):+.1f}%)")
