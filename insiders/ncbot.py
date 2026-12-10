"""New Coins: the "Điểm chú ý" score and the PAPER bot that buys on it (nothing is ever signed or sent).

Score (v1.1, 2026-11-27): computed for every coin at 1, 3, 5 and 10 minutes from what the log stream already has
(no RPC call). A coin is EXCLUDED when one gate fails; otherwise it gets 0..90 points:
  gates     dev holds > 10 % · bundle (wallets of the creation slot hold > 20 %) · top-10 holders > 50 %
            · sells > 80 % of buys (dumping) · fewer than 10 buyers.  ("dev sold" is shown, no longer a gate: the
            replay of 1 969 coins showed it kept winners out)
  momentum  40  real SOL in the curve per minute (4 SOL / min = full)                   [strongest signal in the research]
  buyers    25  new buyers per minute (15 = full) + buy pressure (sells < 50 % of buys)
  watched   25  OWNER GROUPS of watched wallets that bought >= 1 SOL (V2 grouping): 1 group = 12, >= 2 groups = 25
  project   10  not scored yet (needs the metadata fetch; kept out of the stream thread)
Every evaluation is stored (nc_score); the first one >= SCORE_MIN (65: few, better coins) raises SCORE.

Paper bot: on SCORE, each plan of OPEN_PLANS buys ~PAPER_USD (in SOL at the entry) at the curve state LATENCY_S later
(the first trade at or after it), pays FEE each side and the bonding-curve price impact. Plan E sells in parts:
stop -35 % until x2; x2 -> sell 50 % (the stake is back); x5 -> sell 25 %; the last 25 % rides a 40 % trailing stop
with no price cap; a coin that stops trading for 30 min before x2 is sold at its last price. When the coin leaves the
curve (graduation) or its 120-minute window, E follows the Jupiter USD price (a side thread, free API) up to 72 h.
Plan B (x2 / -40 % / 30 min) runs beside it for comparison. Positions: table nc_paper.

Plan DD (the owner's entry filter, paper, 2026-11-27): same exits as E, but the ENTRY waits / is skipped:
  - the coin's metadata must link an X PROFILE (or community) of its own; a link to someone else's tweet or no X = skip.
    When the X API is on (X_BEARER_TOKEN + X_MONTHLY_BUDGET_USD: the owner's own account, ledger shared with the callers
    page) the profile must also be >= DD_X_MIN_DAYS old with >= DD_X_MIN_TWEETS posts ("an account that has been active").
  - snipers (creation slot / same tx / first 5 s, not the dev) still holding: >= DD_SNIPER_WALLETS wallets and
    >= DD_SNIPER_SHARE of the supply while the MC is > DD_MC_USD: likely to dump, so no entry now; it waits until they
    have sold (or the MC is back under DD_MC_USD) and the gates still pass, at most DD_WAIT_S, else skipped.
First check on 141 signals (tools/check_dd.py): snipers holding + MC > 10K = 0 wins of 11 (B) / 7 (E).

Plan F (paper, 2026-11-27): NOT tied to SCORE. Every pump.fun coin still trading at F_AGE_S (45 s) whose MC is
F_MC_LO..F_MC_HI USD ($6-10K) is bought F_LATENCY_S later; stop -20 %, from +20 % a 20 % trailing stop, at most 15 min.
The only cell that was positive in the replay of ~12 000 coins against a random-entry baseline (+1.5 % without the
top 3 at 3 s latency; the baseline lost 6-10 %): kept on paper to confirm or kill it, never followed by the real bot.

Plans X (Early Flow) and S (First Pullback), the owner's test plan of 2026-11-27: rules in insiders/flow.py (one set of
measures for both; the replay tools/replay_xs.py uses the same functions). When the rules pass, the top buyers' last SOL
funder is looked up (FundCheck, side thread, at most XS_FUND_WAIT_S): 2 of them funded by the same wallet = skipped.
Exits as F. Paper only, never followed by the real bot.
Plan XS (2026-11-27, from the replay): X's entry; when X did not take the coin, S's; never a second entry on one coin
(S after X on the same coin lost 21 % in the replay). XSF = XS only when the MC is F's band ($6-10K) at the signal.

Plan M (the owner's own way of entering, 2026-11-27 evening): the coin's OWN X account (metadata links its profile /
community, not someone else's post; XCheck, as DD) and the MC between M_MC_LO and M_MC_HI USD ($5-7K), never above:
a coin whose MC already went over M_PEAK_MAX is not bought later, and the entry is dropped if the MC is over $7K when
the X check answers. Exits: stop -35 % until x2; x2 -> sell 50 %; the rest rides E's 40 % trailing stop. Replay:
tools/replay_mx.py."""
from __future__ import annotations

import json
import os
import queue
import statistics as st
import threading
import time
import urllib.request

from insiders import pumplog as P
from insiders.flow import metrics as FL_metrics

CHECKS = (60, 180, 300, 600)                                   # seconds after creation
SCORE_MIN = int(os.environ.get("NC_SCORE_MIN") or 65)
PAPER_USD = float(os.environ.get("NC_PAPER_USD") or 10)        # size of one buy: the user plans ~10 USD for the real bot
SIZE_SOL = float(os.environ.get("NC_PAPER_SOL") or 0.03)       # used when the SOL price is not known yet
LATENCY_S = float(os.environ.get("NC_PAPER_LATENCY_S") or 10)
FEE = 0.0125                                                   # pump.fun fee + creator fee, each side (approx.)
GRAD_NO_PRICE = 0.5                                            # a graduated position with no pool price for 30 min: half the last curve value
TX_SOL = 0.0004                                                # network + priority fee of one transaction (a real bot pays it)
RENT_SOL = 0.00204                                             # rent of the token account the first buy opens (not reclaimed)


from insiders import xalloc as XA  # noqa: E402


def fixed_cost(stage: int, closed: bool) -> float:
    """SOL a real position pays whatever its size: the buy, each part sold, the final sell, and the token account's rent
    while it is open (2026-11-29 owner: a real bot closes the empty account with the last sell and gets the rent back)."""
    return TX_SOL * (1 + stage + (1 if closed else 0)) + (0.0 if closed else RENT_SOL)
EXT_EVERY_S, EXT_STALE_S, MAX_HOLD_S, DEAD_S = 15, 1800, 72 * 3600, 1800
CONFIGS = {                                                    # exit plans; A, C, D only close positions opened earlier
    "E": {"scale": True, "sl": 0.35, "first": 2.0, "part1": 0.5, "second": 5.0, "part2": 0.25, "trail": 0.40,
          "label": "bán dần: cắt -35% · x2 bán 50% · x5 bán 25% · còn lại trailing -40% từ đỉnh, theo cả sau tốt nghiệp"},
    "B": {"tp": 2.0, "sl": 0.40, "hold": 1800, "label": "so sánh: chốt x2 · cắt -40% · tối đa 30 phút"},
    "DD": {"scale": True, "sl": 0.35, "first": 2.0, "part1": 0.5, "second": 5.0, "part2": 0.25, "trail": 0.40, "entry": "dd",
           "label": "như E, nhưng chỉ vào coin dev có X riêng; sniper còn ôm hàng mà MC > $10K thì chờ chúng xả rồi mới vào"},
    "F": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "f",
          "label": "mọi coin 45 giây tuổi có MC $6-10K (không cần điểm): cắt -20% · từ +20% trailing -20% · tối đa 15 phút"},
    "X": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
          "label": "Early Flow: 60-120 giây, net flow dương 2 cửa sổ 15s, ≥5 ví độc lập, người mua mới tăng · thoát như F"},
    "X2": {"sl": 0.30, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
           "label": "biến thể X: 60-180 giây, ≥12 ví độc lập, 1 ví ≤20% lực mua, không dựng (≤x1.3/30s, ≤x3 từ đầu) · cắt -30% · còn lại như X"},
    "XB": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
           "label": "X lỏng (60-180 giây, net 15s dương, ≥5 ví độc lập) + < 16% lệnh mua là bụi < 0.05 SOL + ≥5 người mua mới 15s · thoát như X"},
    "XB30": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
             "label": "như XB, thêm ≥30 ví độc lập (coin ít người mua thật là nhóm thua của XB) · thoát như X"},
    "XG": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
           "label": "như XB, thêm MC trên curve ≥ 300 SOL lúc có tín hiệu (chốt 10/12, không chỉnh ngưỡng) · thoát như X"},
    "S": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
          "label": "First Pullback: phút 2-5, nhịp tăng đầu rồi điều chỉnh 10-25%, lực mua quay lại, vượt đỉnh nhịp hồi · thoát như F"},
    "XS": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
           "label": "gộp X + S: vào theo X; coin X không vào thì xét S; mỗi coin chỉ vào 1 lần (không vào sóng hai) · thoát như F"},
    "XSF": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs",
            "label": "như XS, chỉ khi MC lúc tín hiệu $6-10K (vùng của F) · thoát như F"},
    "M": {"scale": True, "sl": 0.35, "first": 2.0, "part1": 0.5, "second": 1e12, "part2": 0.0, "trail": 0.40, "entry": "m",
          "label": "X riêng của coin + MC $5-7K (không vào khi cao hơn) · cắt -35% · x2 bán 50% · còn lại trailing -40% từ đỉnh"},
    "W": {"scale": True, "sl": 0.35, "first": 2.0, "part1": 0.5, "second": 5.0, "part2": 0.25, "trail": 0.40, "entry": "w",
          "label": "dev watch: coin do ví dev đã theo dõi tạo (hoặc ví mới do ví đó cấp tiền) · thoát như E"},
    **{k: {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "xs", "alloc": True, "label": v["label"]}
       for k, v in XA.PLANS.items()},                         # split allocation of the X signal (insiders.xalloc)
    # 2026-11-29 owner: test the dev side at the coin's birth (paper only). Entry F_LATENCY_S after the create.
    "DH": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "dev",
           "label": "dev có lịch sử: người tạo hoặc ví bấm tạo từng có coin ATH ≥ $20K (trước lúc tạo) · vào 3 giây sau khi tạo · thoát như X"},
    "DHR": {"sl": 0.35, "arm": 1.5, "trail": 0.35, "hold": 3600, "entry": "dev",
            "label": "như DH, để coin chạy: cắt -35% · từ x1.5 trailing -35% · tối đa 60 phút"},
    "DS": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "dev",
           "label": "2 ví phía dev: lệnh tạo do ví khác ví tạo coin bấm · vào 3 giây sau khi tạo · thoát như X"},
    "DSR": {"sl": 0.35, "arm": 1.5, "trail": 0.35, "hold": 3600, "entry": "dev",
            "label": "như DS, để coin chạy: cắt -35% · từ x1.5 trailing -35% · tối đa 60 phút"},
    "DB": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "dev",
           "label": "dev nhiều tiền: người tạo hoặc ví bấm tạo có ≥ 10 SOL lúc tạo coin · vào 3 giây sau khi kiểm xong · thoát như X"},
    "DBR": {"sl": 0.35, "arm": 1.5, "trail": 0.35, "hold": 3600, "entry": "dev",
            "label": "như DB, để coin chạy: cắt -35% · từ x1.5 trailing -35% · tối đa 60 phút"},
    "DF": {"sl": 0.20, "arm": 1.2, "trail": 0.20, "hold": 900, "entry": "dev",
           "label": "dev nhiều follower: hồ sơ pump.fun ≥ 1.000 follower (kiểm trong 90 giây đầu) · vào 3 giây sau khi biết · thoát như X"},
    "DFR": {"sl": 0.35, "arm": 1.5, "trail": 0.35, "hold": 3600, "entry": "dev",
            "label": "như DF, để coin chạy: cắt -35% · từ x1.5 trailing -35% · tối đa 60 phút"},
    # 2026-11-29 owner: copy a trader's wallet (insiders.copytrade). Sells follow the wallet's own selling.
    "CP": {"scale": True, "copy": True, "entry": "copy",
           "label": "chép ví trader (cupsey): mua $10 sau khi stream thấy ví mua 3 giây (không chép khi MC > $1M) · bán theo đúng tỉ lệ ví gốc bán"},
    "CP0": {"scale": True, "copy": True, "entry": "copy",
            "label": "mốc so sánh: chép ví trader KHÔNG trễ (giá ngay sau lệnh của ví gốc) · bán theo ví gốc"},
    "A": {"tp": 1.5, "sl": 0.30, "hold": 900, "label": "(cũ) chốt +50% · cắt -30% · 15 phút"},
    "C": {"arm": 1.3, "trail": 0.25, "sl": 0.35, "hold": 3600, "label": "(cũ) trailing từ +30% bám đỉnh -25% · 60 phút"},
    "D": {"tp": 3.0, "sl": 0.50, "hold": 3600, "label": "(cũ) chốt x3 · cắt -50% · 60 phút"},
}
OPEN_PLANS = ("E", "B", "DD")
# plans that still OPEN new paper positions (2026-11-29 owner: the dev plans DH..DFR, XPY are off: no lift; W back on for the group wallets only, 1 Dec launch); positions
# already open run to their exit. NC_PLANS="E,B,..." brings others back.
ACTIVE = frozenset(x.strip() for x in (os.environ.get("NC_PLANS") or "X,X2,XB,XB30,XG,XA,XAV,XRS,CP,CP0,W").split(",") if x.strip())
DD_MC_USD = float(os.environ.get("NC_DD_MC_USD") or 10_000)
DD_SNIPER_WALLETS, DD_SNIPER_SHARE, DD_SNIPER_MIN = 2, 0.03, 0.001   # >= 2 wallets each holding >= 0.1 %, together >= 3 %
DD_WAIT_S, DD_META_S = 1800, 25                                 # longest wait for the snipers; for the metadata / X check
DD_X_MIN_DAYS, DD_X_MIN_TWEETS = 30, 20
F_AGE_S, F_ALIVE_S = 45, 60                                     # F: age of the check; a trade in the last 60 s = still alive
F_MC_LO, F_MC_HI = 6_000.0, 10_000.0
F_LATENCY_S = float(os.environ.get("NC_F_LATENCY_S") or 3)
XS_PLANS = ("X", "X2", "XB", "XB30", "XG", "S")                                           # the rules judged per coin (insiders.flow)
from insiders.copytrade import OUT_LEFT  # noqa: E402

FUND_PLANS = ("X", "X2", "XB", "XB30", "XG", "S", "XS", "XSF", "XA", "XPY", "XAV", "XRS")                             # positions that wait for the funding check
M_MC_LO, M_MC_HI, M_PEAK_MAX, M_MAX_AGE_S, M_ASK_MC = 5_000.0, 7_000.0, 10_000.0, 3600, 4_000.0
XS_FUND_WAIT_S = 20                                             # longest wait for the funding check of the top buyers


def x_link(url: str | None) -> tuple[str, str | None]:
    """What the coin's X link points at: ('profile', handle) / ('community', id) / ('tweet', author) / ('other', None) /
    ('none', None). A tweet link is usually someone else's post borrowed for the story, not the dev's own account."""
    if not url:
        return "none", None
    u = url.strip().split("?")[0].split("#")[0].rstrip("/")
    low = u.lower()
    for host in ("://x.com/", "://www.x.com/", "://twitter.com/", "://www.twitter.com/", "://mobile.twitter.com/", "://mobile.x.com/"):
        if host in low:
            tail = u[low.index(host) + len(host):]
            break
    else:
        return "other", None
    parts = [x for x in tail.split("/") if x]
    if not parts:
        return "other", None
    if parts[0].lower() == "i" and len(parts) > 2 and parts[1].lower() == "communities":
        return "community", parts[2]
    if len(parts) > 1 and parts[1].lower() == "status":
        return "tweet", parts[0]
    if len(parts) > 2 and parts[1].lower() == "communities":
        return "community", parts[2]
    h = parts[0]
    if (h.lower() in ("i", "home", "search", "hashtag", "intent", "share", "explore")
            or not all(ch.isalnum() or ch == "_" for ch in h) or len(h) > 15):
        return "other", None
    return "profile", h


def own_handle(handle: str | None, names: tuple) -> bool:
    """The X handle carries the coin's symbol or name (>= 3 letters): the project's own account, not a borrowed post."""
    h = "".join(ch for ch in (handle or "").lower() if ch.isalnum())
    for n in names or ():
        k = "".join(ch for ch in (n or "").lower() if ch.isalnum())
        if len(k) >= 3 and (k in h or (len(h) >= 4 and h in k)):
            return True
    return False


def snipers_holding(c) -> tuple[int, float]:
    """Snipers (creation slot, the creation tx, first 5 s; not the dev) still holding: (wallets, share of supply)."""
    ws = (c.snipe5 | c.slot_buyers | c.tx_buyers) - {c.creator, getattr(c, "signer", None)}
    held = [h for h in (c.hold.get(w, 0.0) for w in ws) if h >= DD_SNIPER_MIN * P.SUPPLY]
    return len(held), sum(held) / P.SUPPLY


class XCheck:
    """Side thread: the coin's metadata (its X link) and, when the X API is on, the account's age and posts.
    Never in the stream / engine thread. Results: self.res[mint] = {kind, handle, ok, why, ...}."""

    def __init__(self, meta=None, xclient=None):
        self.meta, self.x = meta, xclient
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self.res: dict[str, dict] = {}
        self.stat = {"checked": 0, "x_lookups": 0, "x_error": None}

    def ask(self, mint: str, uri: str | None, names: tuple = ()) -> None:
        if mint not in self.res:
            try:
                self.q.put_nowait((mint, uri, names))
            except queue.Full:
                self.res[mint] = {"kind": "meta?", "ok": False, "why": "hàng đợi kiểm tra đầy"}

    def check(self, uri: str | None, names: tuple = ()) -> dict:
        if self.meta is None:
            from insiders.newcoins import metadata
            self.meta = metadata
        m = self.meta(uri)
        if m is None:
            return {"kind": "meta?", "ok": False, "why": "không đọc được metadata"}
        kind, handle = x_link(m.get("twitter"))
        if kind == "tweet" and own_handle(handle, names):       # a post of the project's own account (@retrofunlive for Retro)
            kind = "profile"
        out = {"kind": kind, "handle": handle}
        if kind == "none":
            return {**out, "ok": False, "why": "dev không gắn X"}
        if kind == "tweet":
            return {**out, "ok": False, "why": f"chỉ gắn bài đăng của người khác (@{handle})"}
        if kind == "other":
            return {**out, "ok": False, "why": "link X không phải tài khoản"}
        if kind == "community":
            return {**out, "ok": True, "why": "có cộng đồng X"}
        if self.x is None or not getattr(self.x, "enabled", False):
            return {**out, "ok": True, "verified": None, "why": f"có X @{handle} (chưa kiểm tra tuổi tài khoản: X API chưa bật)"}
        try:
            u = self.x.user(handle, fields="public_metrics,created_at")
            self.stat["x_lookups"] += 1
            self.stat["x_error"] = None
        except Exception as e:                                   # budget / HTTP: the link alone decides (shown)
            self.stat["x_error"] = f"{type(e).__name__}: {str(e)[:80]}"
            return {**out, "ok": True, "verified": None, "why": f"có X @{handle} (không kiểm tra được: {type(e).__name__})"}
        if not u:
            return {**out, "ok": False, "verified": False, "why": f"X @{handle} không tồn tại / bị khoá"}
        from datetime import datetime
        try:
            days = (time.time() - datetime.fromisoformat(u["created_at"].replace("Z", "+00:00")).timestamp()) / 86400
        except Exception:
            days = None
        pm = u.get("public_metrics") or {}
        tw, fol = pm.get("tweet_count"), pm.get("followers_count")
        ok = days is not None and days >= DD_X_MIN_DAYS and (tw or 0) >= DD_X_MIN_TWEETS
        age = f"{days:.0f} ngày" if days is not None else "? ngày"
        return {**out, "ok": ok, "verified": ok, "age_days": round(days, 1) if days is not None else None, "tweets": tw, "followers": fol,
                "why": f"X @{handle}: {age}, {tw} bài, {fol} follower" + ("" if ok else " (quá mới / ít hoạt động)")}

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                mint, uri, names = self.q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.res[mint] = self.check(uri, names)
            except Exception as e:
                self.res[mint] = {"kind": "meta?", "ok": False, "why": f"lỗi kiểm tra {type(e).__name__}"}
            self.stat["checked"] += 1
            if len(self.res) > 5000:
                for k in list(self.res)[:1000]:
                    del self.res[k]


# ---------------------------------------------------------------------------------------------------------- score
class FundCheck:
    """Side thread: the last SOL funder of the few top buyers of a coin (plans X / S). Two of them funded by the same
    wallet (that is not a busy hub / exchange) = one buyer split in several wallets. res[pos_id] = {ok, why}."""

    BUSY_SIGS = 1000                                            # a funder with this many transactions = hub / exchange

    def __init__(self, rpc=None):
        self.rpc = rpc
        self.q: queue.Queue = queue.Queue(maxsize=500)
        self.res: dict[int, dict] = {}
        self.cache: dict[str, str | None] = {}
        self.busy: dict[str, bool] = {}
        self.stat = {"checked": 0, "calls": 0, "error": None}

    def ask(self, pos_id: int, buys: list) -> None:
        """buys: [(wallet, signature of its first buy in the coin)]"""
        try:
            self.q.put_nowait((pos_id, buys))
        except queue.Full:
            self.res[pos_id] = {"ok": True, "why": "không kiểm nguồn vốn (hàng đợi đầy)"}

    def _call(self, m, p):
        self.stat["calls"] += 1
        return self.rpc(m, p)

    def funder(self, wallet: str, before: str | None) -> str | None:
        if wallet in self.cache:
            return self.cache[wallet]
        out = None
        p = {"limit": 12, **({"before": before} if before else {})}
        for s in (self._call("getSignaturesForAddress", [wallet, p]) or [])[:4]:
            try:
                tx = self._call("getTransaction", [s["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}]) or {}
            except RuntimeError:                                 # e.g. a newer transaction version the RPC will not return
                continue
            ins = list((tx.get("transaction") or {}).get("message", {}).get("instructions") or [])
            for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
                ins += inner.get("instructions") or []
            for i in ins:
                pr = i.get("parsed") if isinstance(i, dict) else None
                if not isinstance(pr, dict):
                    continue
                info = pr.get("info") or {}
                if i.get("program") == "system" and pr.get("type") == "transfer" and info.get("destination") == wallet \
                        and info.get("source") != wallet:
                    out = info.get("source")
                    break
            if out:
                break
        self.cache[wallet] = out
        return out

    def is_busy(self, w: str) -> bool:
        if w not in self.busy:
            sigs = self._call("getSignaturesForAddress", [w, {"limit": self.BUSY_SIGS}]) or []
            self.busy[w] = len(sigs) >= self.BUSY_SIGS
        return self.busy[w]

    def check(self, buys: list) -> dict:
        if self.rpc is None:
            return {"ok": True, "why": "không kiểm nguồn vốn (chưa có RPC)"}
        by: dict[str, list] = {}
        for w, sig in buys:
            f = self.funder(w, sig)
            if f:
                by.setdefault(f, []).append(w)
        for f, ws in by.items():
            if len(ws) >= 2 and not self.is_busy(f):
                return {"ok": False, "why": f"{len(ws)} ví mua lớn cùng nguồn vốn {f[:6]}…"}
        return {"ok": True, "why": f"{len(buys)} ví mua lớn: nguồn vốn khác nhau"}

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                pid, buys = self.q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.res[pid] = self.check(buys)
                self.stat["error"] = None
            except Exception as e:                               # RPC down: the rules alone decide (shown)
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
                self.res[pid] = {"ok": True, "why": f"không kiểm được nguồn vốn ({type(e).__name__})"}
            self.stat["checked"] += 1
            if len(self.cache) > 20000:
                self.cache.clear()
            if len(self.res) > 3000:
                for k in list(self.res)[:500]:
                    del self.res[k]


def xs_eval(engine, db, c) -> None:
    """Plans X / S on the coin's newest trade (same rules as the replay): the first pass opens the paper position."""
    from insiders import flow as FL
    if not c.tr:
        return
    t = c.tr[-1][0]
    age = t - c.t0
    for plan in XS_PLANS:
        if plan in c.xs_done:
            continue
        if plan not in ACTIVE and not (plan in ("X", "S") and "XS" in ACTIVE):
            c.xs_done.add(plan)                                  # not running: not judged
            continue
        r = FL.X_RULES.get(plan)
        lo, hi = (r["lo"], r["hi"]) if r else (FL.XB_FROM, FL.XB_TO) if plan in FL.XB_INDEP else (FL.S_FROM, FL.S_TO)
        if age > hi:
            c.xs_done.add(plan)
            if plan == "S":
                c.xs_done.add("XS")
            continue
        if age < lo:
            continue
        f = FL.features(c.tr, c.t0, c.create_slot, t)
        if plan in FL.XB_INDEP:
            if not FL.xb_loose(f):
                continue
            c.xs_done.add(plan)                                  # judged once, at the first loose-X moment
            why = FL.xb_check(f, c.tr, plan)
        else:
            why = FL.x_check(f, plan) if r else FL.s_check(f, c.pb, c.tr)
        if why:
            continue
        c.xs_done.add(plan)
        top = FL.top_buyers(c.tr, t)
        first = {}
        for x in c.tr:
            if x[2] and x[1] in top and x[1] not in first:
                first[x[1]] = x[8]
        w15 = f["w"]["15"]
        note = (f"{plan} · {age:.0f} giây · {f['independent']} ví độc lập · net 15s {w15['net']:+.2f} SOL · "
                f"{w15['new']} người mua mới · MC {f['price'] * P.SUPPLY:.0f} SOL")
        plans = [plan] + (list(XA.PLANS) if plan == "X" else [])   # the same X signal: the 4 split allocations
        if plan in ("X", "S") and "XS" not in c.xs_done:                                # XS: one entry per coin, X first, else S
            c.xs_done.add("XS")
            plans.append("XS")
            px = engine.bot.sol_usd()
            if px and F_MC_LO <= f["price"] * P.SUPPLY * px < F_MC_HI:
                plans.append("XSF")
        plans = [x for x in plans if x in ACTIVE]
        if plans:
            engine.bot.open_xs(db, c, plans, engine.now(), note, [(w, first.get(w)) for w in top])


def features(c, book, now: float) -> dict:
    r = c.row
    minute = max(1 / 60, (now - c.t0) / 60)
    hold = sorted((v for w, v in c.hold.items() if v > 0), reverse=True)
    slot_tok = sum(max(0.0, c.hold.get(w, 0)) for w in c.slot_buyers | c.tx_buyers)
    g = book.groups(set(c.smart)) if c.smart else {"groups": 0, "verified_independent": 0, "linked": 0, "unverified": 0}
    buy, sell = r["buy_sol"] or 0, r["sell_sol"] or 0
    # real SOL in the curve = virtual SOL - the 30 SOL the standard pump.fun curve starts with (exact, from each trade)
    curve = max(0.0, c.vs[0] / 1e9 - 30) if c.vs else (r.get("liq_sol") or 0)
    return {"minute": round(minute, 2), "curve_sol": round(curve, 3), "sol_per_min": round(curve / minute, 3),
            "buyers": len(c.buyers), "buyers_per_min": round(len(c.buyers) / minute, 2), "buy_sol": round(buy, 3), "sell_sol": round(sell, 3),
            "sell_ratio": round(sell / buy, 3) if buy else None, "dev_share": round(c.dev_tokens / P.SUPPLY, 4), "dev_sold": bool(c.dev_sold),
            "bundle_share": round(slot_tok / P.SUPPLY, 4), "top10_share": round(sum(hold[:10]) / P.SUPPLY, 4),
            "snipers": len(c.snipe5), "watched": len(c.smart), **{"w_" + k: v for k, v in g.items()}, "mc_sol": r.get("mc_sol")}


def gates(f: dict) -> list[str]:
    out = []
    if f["dev_share"] > 0.10:
        out.append(f"dev giữ {f['dev_share']:.0%}")
    if f["bundle_share"] > 0.20:
        out.append(f"bundle giữ {f['bundle_share']:.0%}")
    if f["top10_share"] > 0.50:
        out.append(f"10 ví lớn giữ {f['top10_share']:.0%}")
    if f["sell_ratio"] is not None and f["sell_ratio"] > 0.8:
        out.append(f"bán {f['sell_ratio']:.0%} lượng mua")
    if f["buyers"] < 10:
        out.append(f"mới {f['buyers']} người mua")
    return out


def score(f: dict) -> tuple[int, list[str]]:
    mom = min(40.0, 40 * f["sol_per_min"] / 4)
    buy = min(15.0, 15 * f["buyers_per_min"] / 15) + (10 if f["sell_ratio"] is not None and f["sell_ratio"] < 0.5 else
                                                         5 if f["sell_ratio"] is not None and f["sell_ratio"] < 0.7 else 0)
    wat = 25 if f["w_groups"] >= 2 else 12 if f["w_groups"] == 1 else 0
    why = [f"{f['sol_per_min']:.1f} SOL/phút vào curve", f"{f['buyers_per_min']:.0f} ví mua mới/phút"]
    if f["sell_ratio"] is not None:
        why.append(f"bán {f['sell_ratio']:.0%} lượng mua")
    if f["w_groups"]:
        why.insert(0, f"{f['w_groups']} nhóm ví theo dõi ({f['w_verified_independent']} độc lập đã xác minh)")
    if f.get("dev_sold"):
        why.append("⚠ dev đã bán")
    return int(round(mom + buy + wat)), why


def evaluate(engine, db, c, now: float) -> None:
    """At each checkpoint: store the evaluation; the first passing one raises SCORE and opens the paper positions."""
    for chk in CHECKS:
        if chk in c.scored or now < c.t0 + chk:
            continue
        c.scored.add(chk)
        f = features(c, engine.book, c.t0 + chk if now - (c.t0 + chk) < 30 else now)
        g = gates(f)
        s, why = score(f)
        db.execute("INSERT OR IGNORE INTO nc_score VALUES (?,?,?,?,?,?,?)",
                   (c.mint, chk, now, s, int(not g), json.dumps(g, ensure_ascii=False), json.dumps(f)))
        if not g and s >= SCORE_MIN and "SCORE" not in c.signals:
            engine._signal(db, c, "SCORE", now, now, list(c.smart), {"score": s, "minute": f["minute"], "why": why, "features": f})
            engine.bot.open(db, c, now, s, f["minute"])


# ---------------------------------------------------------------------------------------------------------- paper bot
def tokens_for(sol: float, vsol: int, vtok: int) -> float:
    """Raw tokens a buy of `sol` (after fee) gets on the curve (constant product on the virtual reserves)."""
    net = sol * (1 - FEE) * 1e9
    return vtok * net / (vsol + net)


def sol_for(tokens: float, vsol: int, vtok: int) -> float:
    """SOL a sale of `tokens` (raw) gets back on the curve, after fee."""
    return vsol * tokens / (vtok + tokens) / 1e9 * (1 - FEE)


class _NoBook:
    def groups(self, ws):
        return {"groups": 0, "verified_independent": 0, "linked": 0, "unverified": 0}


class _Gone:
    """A coin seen for the last time: its last curve state, flagged as having left."""
    def __init__(self, c):
        self.vs, self.migrated, self.gone = c.vs, bool(getattr(c, "migrated", False)), True


JUP_GAP_S = 1.2                        # the free Jupiter API answers 429 when asked too often: one request per gap,
_JUP_LOCK = threading.Lock()           # shared by every thread (paper prices, graduations, copy trading)
_JUP_LAST = [0.0]
JUP_STAT = {"calls": 0, "throttled": 0, "error": None}


def jup_get(url: str, sleep=time.sleep):
    """One Jupiter request, paced across threads; a 429 waits and tries once more."""
    import urllib.error
    for k in range(2):
        with _JUP_LOCK:
            wait = JUP_GAP_S - (time.time() - _JUP_LAST[0])
            if wait > 0:
                sleep(wait)
            _JUP_LAST[0] = time.time()
        try:
            JUP_STAT["calls"] += 1
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "research-client"})
            return json.loads(urllib.request.urlopen(req, timeout=20).read())
        except urllib.error.HTTPError as e:
            if e.code != 429 or k:
                raise
            JUP_STAT["throttled"] += 1
            sleep(5)


def _jup(mints: list[str]) -> dict[str, float]:
    """USD prices, 50 mints a request. A failed request keeps what the others got (raises only when nothing came)."""
    out, err = {}, None
    for i in range(0, len(mints), 50):
        try:
            d = jup_get("https://lite-api.jup.ag/price/v3?ids=" + ",".join(mints[i:i + 50])) or {}
        except Exception as e:
            err = e
            JUP_STAT["error"] = f"{type(e).__name__}: {str(e)[:80]}"
            break
        out.update({m: float(v["usdPrice"]) for m, v in d.items() if isinstance(v, dict) and v.get("usdPrice")})
    if err is not None and not out:
        raise err
    return out


class PaperBot:
    """Paper positions. `m` = the position's multiple: what selling ALL of it now would give back / its cost."""

    def __init__(self, store, now, sol_usd=lambda: None, prices=_jup):
        self.s, self.now, self.sol_usd, self.prices = store, now, sol_usd, prices
        self.pos: dict[str, list[dict]] = {}                    # mint -> open / pending positions
        self.px: dict[str, tuple[float, float]] = {}            # mint -> (USD price, time) for positions off the curve
        self.stat = {"price_calls": 0, "price_error": None}
        self.live = None                                        # insiders.livebot.LiveBot when the owner turned it on
        self.xcheck = XCheck()                                  # DD: metadata / X account (side thread, started in site.py)
        self.book = None                                        # the engine's SmartBook (DD re-checks the gates)
        self.fund = FundCheck()                                 # X / S: funders of the top buyers (side thread, site.py)
        self.on_copy = None                                     # (label, wallet, mint, symbol, text): a copy opened (Telegram)
        for p in store.q("SELECT * FROM nc_paper WHERE status IN ('wait', 'pending', 'open')"):
            if p["cfg"] in XA.PLANS:                             # split allocation: its legs so far
                legs = store.q("SELECT n, price, cap_sol FROM nc_leg WHERE pos_id=? ORDER BY n", (p["id"],))
                p.update(legs=len(legs), cap_sol=(legs[0]["cap_sol"] if legs else p["size_sol"] / XA.PLANS[p["cfg"]]["legs"][0]),
                         **({"p1": legs[0]["price"], "hi_tick": legs[0]["price"]} if legs else {}))
            if CONFIGS.get(p["cfg"], {}).get("copy"):            # copy trading: the wallet it follows
                from insiders.copytrade import wallet_of
                p["copy_wallet"], p["copy_t"] = wallet_of(p.get("note")), p.get("signal_t")
            self.pos.setdefault(p["mint"], []).append(p)

    # -- opening
    def open(self, db, c, t: float, s: int, minute: float) -> None:
        px = self.sol_usd()
        size = round(PAPER_USD / px, 6) if px else SIZE_SOL
        for name in OPEN_PLANS:
            if name not in ACTIVE:
                continue
            wait = CONFIGS[name].get("entry") == "dd"            # DD: the X check and the sniper rule come first
            due, status, why = (None, "wait", "đang kiểm tra X") if wait else (t + LATENCY_S, "pending", None)
            cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                             "stage, mode, reason) VALUES (?,?,?,?,?,?,?,?,?,0,0,0,'curve',?)",
                             (c.mint, c.row.get("symbol"), name, t, due, s, minute, size, status, why))
            p = {"id": cur.lastrowid, "mint": c.mint, "symbol": c.row.get("symbol"), "cfg": name, "due_t": due, "status": status,
                 "reason": why, "signal_t": t, "size_sol": size, "peak": 1.0, "sold": 0.0, "got_sol": 0.0, "stage": 0, "mode": "curve"}
            if wait:
                self.xcheck.ask(c.mint, c.row.get("uri"), (c.row.get("symbol"), c.row.get("name")))
            self.pos.setdefault(c.mint, []).append(p)
            if self.live is not None:
                self.live.paper_event("open", p)                 # the real bot buys at once (only queued here)

    def open_f(self, db, c, now: float) -> bool:
        """Plan F: one look at F_AGE_S; buys when the coin still trades and its MC is in the band (no score, no live bot)."""
        px = self.sol_usd()
        if "F" not in ACTIVE:
            return False
        if not px or not c.last_t or now - c.last_t > F_ALIVE_S or not c.row.get("mc_sol"):
            return False
        if not F_MC_LO <= c.row["mc_sol"] * px < F_MC_HI:
            return False
        size, due = round(PAPER_USD / px, 6), now + F_LATENCY_S
        cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                         "stage, mode, note) VALUES (?,?,'F',?,?,0,?,?,'pending',0,0,0,'curve',?)",
                         (c.mint, c.row.get("symbol"), now, due, round((now - c.t0) / 60, 2), size,
                          f"MC ${c.row['mc_sol'] * px / 1000:.1f}K lúc {now - c.t0:.0f} giây"))
        self.pos.setdefault(c.mint, []).append({"id": cur.lastrowid, "mint": c.mint, "symbol": c.row.get("symbol"), "cfg": "F",
                                                "due_t": due, "status": "pending", "signal_t": now, "size_sol": size, "peak": 1.0,
                                                "sold": 0.0, "got_sol": 0.0, "stage": 0, "mode": "curve"})
        return True

    def open_w(self, db, c, now: float, note: str, plan: str = "W") -> None:
        """Plan W (dev watch hit) and the dev plans DH / DHR / DS / DSR: one paper entry F_LATENCY_S later at the curve
        price; each plan's own exits (no live bot)."""
        if plan not in ACTIVE or c.migrated or any(p["cfg"] == plan for p in self.pos.get(c.mint) or []):
            return
        px = self.sol_usd()
        size, due = (round(PAPER_USD / px, 6) if px else SIZE_SOL), now + F_LATENCY_S
        mc = f"MC ${c.row['mc_sol'] * px / 1000:.1f}K · " if px and c.row.get("mc_sol") else ""
        cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                         "stage, mode, note) VALUES (?,?,?,?,?,0,?,?,'pending',0,0,0,'curve',?)",
                         (c.mint, c.row.get("symbol"), plan, now, due, round((now - c.t0) / 60, 2), size, mc + note))
        self.pos.setdefault(c.mint, []).append({"id": cur.lastrowid, "mint": c.mint, "symbol": c.row.get("symbol"), "cfg": plan,
                                                "due_t": due, "status": "pending", "signal_t": now, "size_sol": size, "peak": 1.0,
                                                "sold": 0.0, "got_sol": 0.0, "stage": 0, "mode": "curve"})

    def open_copy(self, db, c, wallet: str, label: str, sol: float, t: float, now: float, vsol, vtok) -> None:
        """Copy trading (insiders.copytrade): CP fills F_LATENCY_S after the stream saw the wallet's buy; CP0 at once,
        on the curve right after it (the no-delay benchmark). Once per coin and copied wallet."""
        from insiders.copytrade import COPY_MAX_MC_USD
        from insiders.copytrade import note as cnote
        px = self.sol_usd()
        if px and vsol and vtok and P.price_sol(vsol, vtok) * P.SUPPLY * px > COPY_MAX_MC_USD:
            self.stat["copy_skipped_mc"] = self.stat.get("copy_skipped_mc", 0) + 1
            return                                               # owner: no copy over an MC of $1M
        size = round(PAPER_USD / px, 6) if px else SIZE_SOL
        why = cnote(label, wallet, sol, t - c.t0)
        for plan in ("CP", "CP0"):
            if plan not in ACTIVE or c.migrated or any(p["cfg"] == plan and p.get("copy_wallet") == wallet
                                                       for p in self.pos.get(c.mint) or []):
                continue
            if any(r for r in db.execute("SELECT 1 FROM nc_paper WHERE mint=? AND cfg=? AND note LIKE ?",
                                         (c.mint, plan, f"%{wallet}")).fetchall()):
                continue                                         # already copied this coin (and closed)
            due = now + F_LATENCY_S if plan == "CP" else None
            cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                             "stage, mode, note) VALUES (?,?,?,?,?,0,?,?,'pending',0,0,0,'curve',?)",
                             (c.mint, c.row.get("symbol"), plan, now, due, round((now - c.t0) / 60, 2), size, why))
            p = {"id": cur.lastrowid, "mint": c.mint, "symbol": c.row.get("symbol"), "cfg": plan, "due_t": due, "status": "pending",
                 "signal_t": now, "size_sol": size, "peak": 1.0, "sold": 0.0, "got_sol": 0.0, "stage": 0, "mode": "curve",
                 "copy_wallet": wallet, "copy_t": now, "note": why}
            self.pos.setdefault(c.mint, []).append(p)
            if plan == "CP0" and vsol and vtok:                  # no delay: the curve right after the wallet's buy
                tok = tokens_for(size, vsol, vtok)
                self._set(db, p, status="open", entry_t=t, tokens=tok, entry_price=P.price_sol(vsol, vtok), peak=1.0, last_t=t)
            if plan == "CP":
                mc = P.price_sol(vsol, vtok) * P.SUPPLY * px if px and vsol and vtok else None
                self._copy_note(label, wallet, c.mint, c.row.get("symbol"),
                                f"mua {sol:.2f} SOL trên pump.fun ở giây {t - c.t0:.0f} của coin" + (f" · MC ${mc / 1000:,.1f}K" if mc else ""), sol, mc)

    def open_copy_ext(self, db, mint: str, wallet: str, label: str, info: dict, usd: float | None, now: float) -> None:
        """CP off the curve (insiders.copytrade scan): the wallet bought on a DEX; a $ buy at the Jupiter price when it is
        seen, then followed by that price (mode ext) and sold as the wallet sells. Once per coin and copied wallet."""
        from insiders.copytrade import COPY_MAX_MC_USD
        px, sol = info.get("usdPrice"), self.sol_usd()
        mc = info.get("mcap") or info.get("fdv")
        if "CP" not in ACTIVE or not px or not sol:
            return
        if mc and mc > COPY_MAX_MC_USD:
            self.stat["copy_skipped_mc"] = self.stat.get("copy_skipped_mc", 0) + 1
            return
        if any(p["cfg"] == "CP" and p.get("copy_wallet") == wallet for p in self.pos.get(mint) or []):
            return
        if db.execute("SELECT 1 FROM nc_paper WHERE mint=? AND cfg='CP' AND note LIKE ?", (mint, f"%{wallet}")).fetchall():
            return
        size = round(PAPER_USD / sol, 6)
        tok = PAPER_USD * (1 - FEE) / px * 10 ** P.TOKEN_DEC      # UI amount on the 6-decimal scale _ext_m reads
        why = (f"chép {label} trên sàn (PumpSwap/DEX): ví gốc mua ${usd or 0:,.0f} lúc MC ${(mc or 0) / 1000:,.1f}K · "
               f"vào theo giá Jupiter · ví {wallet}")
        cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                         "stage, mode, note, entry_t, tokens, entry_price, peak, last_t) "
                         "VALUES (?,?,?,?,NULL,0,NULL,?,'open',0,0,0,'ext',?,?,?,?,1.0,?)",
                         (mint, info.get("symbol"), "CP", now, size, why, now, tok, px, now))
        p = {"id": cur.lastrowid, "mint": mint, "symbol": info.get("symbol"), "cfg": "CP", "due_t": None, "status": "open",
             "signal_t": now, "size_sol": size, "peak": 1.0, "sold": 0.0, "got_sol": 0.0, "stage": 0, "mode": "ext",
             "copy_wallet": wallet, "copy_t": now, "note": why, "entry_t": now, "tokens": tok, "entry_price": px, "last_t": now}
        self.pos.setdefault(mint, []).append(p)
        self.px[mint] = (px, time.time())
        self._copy_note(label, wallet, mint, info.get("symbol"), f"mua ${usd or 0:,.0f} trên sàn · MC ${(mc or 0) / 1000:,.1f}K",
                        (usd or 0) / sol, mc)

    def _copy_note(self, label, wallet, mint, symbol, text, sol: float, mc: float | None = None) -> None:
        if self.on_copy is None:
            return
        try:
            self.on_copy(label, wallet, mint, symbol, text, sol, mc)
        except Exception as e:                                   # a note never stops the bot
            self.stat["copy_note_error"] = type(e).__name__

    def open_xs(self, db, c, plans, now: float, note: str, buys: list) -> None:
        """Plans X / S (and XS / XSF on the same signal): the rules passed; ONE funding check of the top buyers runs
        before the entry (status 'wait'), shared by the positions of this signal."""
        px = self.sol_usd()
        size = round(PAPER_USD / px, 6) if px else SIZE_SOL
        why, key = "đang kiểm nguồn vốn của các ví mua lớn", None
        for plan in ([plans] if isinstance(plans, str) else plans):
            cap = round(XA.CAP_USD / px, 6) if px and plan in XA.PLANS else None
            size_p = XA.leg_sol(plan, cap, 1) if cap else size
            cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                             "stage, mode, reason, note) VALUES (?,?,?,?,NULL,0,?,?,'wait',0,0,0,'curve',?,?)",
                             (c.mint, c.row.get("symbol"), plan, now, round((now - c.t0) / 60, 2), size_p, why, note))
            key = key or cur.lastrowid
            self.pos.setdefault(c.mint, []).append({"id": cur.lastrowid, "fund_key": key, "mint": c.mint, "symbol": c.row.get("symbol"),
                                                    "cfg": plan, "due_t": None, "status": "wait", "reason": why, "note": note,
                                                    "signal_t": now, "size_sol": size_p, "peak": 1.0, "sold": 0.0, "got_sol": 0.0,
                                                    "stage": 0, "mode": "curve", **({"cap_sol": cap, "legs": 0} if cap else {})})
            if cap:
                c.keep_tr = True                                 # its trades stay in memory while the position lives
        self.fund.ask(key, [b for b in buys if b[1]])

    def m_look(self, db, c, now: float) -> None:
        """Plan M on each step of a young coin: the X check is asked from MC $4K; one entry when the MC is in the band."""
        if "M" not in ACTIVE:
            c.mdone = True
            return
        px = self.sol_usd()
        if not px or not c.row.get("mc_sol") or now - c.t0 > M_MAX_AGE_S:
            if now - c.t0 > M_MAX_AGE_S:
                c.mdone = True
            return
        mc, peak = c.row["mc_sol"] * px, (c.maxp or 0) * P.SUPPLY * px
        if peak > M_PEAK_MAX:
            c.mdone = True                                     # it already went higher: never bought later
            return
        if mc >= M_ASK_MC:
            self.xcheck.ask(c.mint, c.row.get("uri"), (c.row.get("symbol"), c.row.get("name")))
        if not M_MC_LO <= mc <= M_MC_HI:
            return
        c.mdone = True
        size = round(PAPER_USD / px, 6)
        why = "đang kiểm X của coin"
        cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                         "stage, mode, reason, note) VALUES (?,?,'M',?,NULL,0,?,?,'wait',0,0,0,'curve',?,?)",
                         (c.mint, c.row.get("symbol"), now, round((now - c.t0) / 60, 2), size, why, f"MC ${mc / 1000:.1f}K"))
        self.pos.setdefault(c.mint, []).append({"id": cur.lastrowid, "mint": c.mint, "symbol": c.row.get("symbol"), "cfg": "M",
                                                "due_t": None, "status": "wait", "reason": why, "note": f"MC ${mc / 1000:.1f}K",
                                                "signal_t": now, "size_sol": size, "peak": 1.0, "sold": 0.0, "got_sol": 0.0,
                                                "stage": 0, "mode": "curve"})

    def _m_wait(self, db, p, c, now: float) -> None:
        if c is None or c.migrated or getattr(c, "gone", False):
            self._set(db, p, status="closed", reason="không vào: coin rời curve khi đang kiểm X", ratio=None, exit_t=now)
            return
        x = self.xcheck.res.get(p["mint"])
        if x is None:
            if now - p["signal_t"] > DD_META_S:
                self._set(db, p, status="closed", reason="không vào: không đọc được metadata / X kịp", ratio=None, exit_t=now)
            return
        if not x["ok"]:
            self._set(db, p, status="closed", reason="không vào: " + x["why"], ratio=None, exit_t=now)
            return
        px = self.sol_usd()
        mc = (c.row.get("mc_sol") or 0) * px if px else None
        if mc is not None and mc > M_MC_HI:
            self._set(db, p, status="closed", reason=f"không vào: MC đã lên ${mc / 1000:.1f}K khi kiểm X xong", ratio=None, exit_t=now)
            return
        self._set(db, p, status="pending", due_t=now + F_LATENCY_S, reason=None, note=f"{p.get('note') or ''} · {x['why']}")

    def _xs_wait(self, db, p, c, now: float) -> None:
        if c is None or c.migrated or getattr(c, "gone", False):
            self._set(db, p, status="closed", reason="không vào: coin rời curve khi đang kiểm", ratio=None, exit_t=now)
            return
        r = self.fund.res.get(p.get("fund_key") or p["id"])
        if r is None and now - p["signal_t"] < XS_FUND_WAIT_S:
            return
        if r is not None and not r["ok"]:
            self._set(db, p, status="closed", reason="không vào: " + r["why"], ratio=None, exit_t=now)
            return
        why = r["why"] if r else "không kiểm kịp nguồn vốn"
        self._set(db, p, status="pending", due_t=now + F_LATENCY_S, reason=None, note=f"{p.get('note') or ''} · {why}")
        if self.live is not None:
            self.live.paper_event("open", p)                     # funding passed: a real bot would buy now

    def _set(self, db, p, **kw):
        p.update(kw)
        db.execute(f"UPDATE nc_paper SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), p["id"]))

    # -- marks: on the curve (every trade) and off it (Jupiter USD price)
    def on_trade(self, db, mint: str, t: float, vsol, vtok) -> None:
        for p in self.pos.get(mint) or []:
            if p.get("mode", "curve") != "curve":
                continue
            if p["status"] == "pending" and p.get("due_t"):
                if t >= p["due_t"]:
                    tok = tokens_for(p["size_sol"], vsol, vtok)
                    self._set(db, p, status="open", entry_t=t, tokens=tok, entry_price=P.price_sol(vsol, vtok), peak=1.0, last_t=t)
                    if p.get("cap_sol"):
                        self._leg(db, p, t, p["size_sol"], tok, P.price_sol(vsol, vtok), "tín hiệu X")
                continue
            if p["status"] == "open":
                force = None
                if p.get("cap_sol"):
                    price, sl = P.price_sol(vsol, vtok), CONFIGS[p["cfg"]]["sl"]
                    if p.get("p1") and price <= p["p1"] * (1 - sl):
                        force = f"cắt lỗ -{sl:.0%} (giá lần mua 1)"
                    if p.get("add_due") and t >= p["add_due"]:
                        p["add_due"] = None
                        if force or sol_for(p["tokens"], vsol, vtok) / p["size_sol"] <= 1 - sl:
                            p.pop("add_why", None)               # an exit is hit: never buy more
                        else:
                            sol = XA.leg_sol(p["cfg"], p["cap_sol"], p["legs"] + 1)
                            tok = tokens_for(sol, vsol, vtok)
                            self._set(db, p, tokens=p["tokens"] + tok, size_sol=round(p["size_sol"] + sol, 9))
                            self._leg(db, p, t, sol, tok, price, p.pop("add_why", ""))
                self._step(db, p, t, sol_for(p["tokens"], vsol, vtok) / p["size_sol"], force=force)
        self._drop(mint)

    def _leg(self, db, p, t, sol, tok, price, why) -> None:
        """One buy of a split-allocation plan: logged in nc_leg (n, time, SOL, tokens, fill price, cap, why)."""
        p["legs"] = (p.get("legs") or 0) + 1
        if p["legs"] == 1:
            p["p1"], p["hi_tick"] = price, price
        db.execute("INSERT OR REPLACE INTO nc_leg VALUES (?,?,?,?,?,?,?,?)", (p["id"], p["legs"], t, sol, tok, price, p["cap_sol"], why))

    def alloc_look(self, db, p, c, now: float) -> None:
        """Split allocation: the next leg is asked when insiders.xalloc says so; it fills F_LATENCY_S later."""
        from insiders import flow as FL
        if not c.tr or not c.vs or p.get("add_due") or not p.get("p1") or (p.get("legs") or 0) >= len(XA.PLANS[p["cfg"]]["legs"]):
            return
        f = FL.features(c.tr, c.t0, c.create_slot, now)
        if p.get("f0") is None:
            p["f0"] = f                                          # the flow at the first fill (reference of XAV / XRS)
            return
        price = P.price_sol(*c.vs)
        ok, why = XA.next_add(p["cfg"], p["legs"], f, p["f0"], price, p["p1"], p.get("hi_tick") or p["p1"], now - p["entry_t"])
        p["hi_tick"] = max(p.get("hi_tick") or price, price)
        if ok:
            p["add_due"], p["add_why"] = now + F_LATENCY_S, why

    def _ext_m(self, p) -> float | None:
        px, sol = self.px.get(p["mint"]), self.sol_usd()
        if not px or not sol or self.now() - px[1] > 120:
            return None
        return p["tokens"] / 10 ** P.TOKEN_DEC * px[0] / sol * (1 - FEE) / p["size_sol"]

    def _step(self, db, p, t: float, m: float, force: str | None = None) -> None:
        """One mark at multiple m: the plan's sells, then the close when nothing is left."""
        cfg = CONFIGS[p["cfg"]]
        peak = max(p.get("peak") or 1.0, m)
        p["peak"], p["last_m"], p["last_t"] = peak, m, t
        p["trough"] = min(p.get("trough") or 1.0, m)
        sold, got, stage = p.get("sold") or 0.0, p.get("got_sol") or 0.0, p.get("stage") or 0
        size, reason = p["size_sol"], force
        if cfg.get("copy"):                                      # sell the share the copied wallet sold, nothing else
            left = p.get("his_left")
            if not reason and left is not None and left <= OUT_LEFT:
                reason = "ví gốc đã bán hết"
            elif not reason and left is not None and (1 - left) > sold + 0.01:
                part = (1 - left) - sold
                got, sold, stage = got + part * m * size, 1 - left, stage + 1
                self._set(db, p, sold=round(sold, 4), got_sol=round(got, 9), stage=stage, peak=round(peak, 4))
            if not reason and p.get("entry_t") and t - p["entry_t"] >= MAX_HOLD_S:
                reason = "hết 72 giờ"
        elif cfg.get("scale"):
            if not reason and stage == 0 and m <= 1 - cfg["sl"]:
                reason = f"cắt lỗ -{cfg['sl']:.0%}"
            if not reason and stage == 0 and m >= cfg["first"]:
                got, sold, stage = got + cfg["part1"] * m * size, sold + cfg["part1"], 1
                self._set(db, p, sold=sold, got_sol=round(got, 9), stage=stage, peak=round(peak, 4))
                if self.live is not None:
                    self.live.paper_event("part", p, cfg["part1"])                       # 50 % of what is held
            if not reason and stage == 1 and m >= cfg["second"]:
                got, sold, stage = got + cfg["part2"] * m * size, sold + cfg["part2"], 2
                self._set(db, p, sold=sold, got_sol=round(got, 9), stage=stage, peak=round(peak, 4))
                if self.live is not None:
                    self.live.paper_event("part", p, cfg["part2"] / (1 - cfg["part1"]))  # 25 % of the start = 50 % of the rest
            if not reason and stage >= 1 and m <= peak * (1 - cfg["trail"]):
                reason = f"trailing -{cfg['trail']:.0%} từ đỉnh x{peak:.2f}"
            if not reason and p.get("entry_t") and t - p["entry_t"] >= MAX_HOLD_S:
                reason = "hết 72 giờ"
        else:
            if not reason and cfg.get("tp") and m >= cfg["tp"]:
                reason = f"chốt lời x{cfg['tp']}"
            elif not reason and m <= 1 - cfg["sl"]:
                reason = f"cắt lỗ -{cfg['sl']:.0%}"
            elif not reason and cfg.get("arm") and peak >= cfg["arm"] and m <= peak * (1 - cfg["trail"]):
                reason = f"trailing -{cfg['trail']:.0%} từ đỉnh x{peak:.2f}"
            elif not reason and t - p["entry_t"] >= cfg["hold"]:
                reason = f"hết {cfg['hold'] // 60} phút"
        if reason:
            got += (1 - sold) * m * size
            net = got - fixed_cost(stage, True) - TX_SOL * max(0, (p.get("legs") or 1) - 1)   # what a real wallet would see
            self._set(db, p, status="closed", exit_t=t, ratio=round(net / size, 4), exit_sol=round(net, 9), reason=reason,
                      peak=round(peak, 4), sold=1.0, got_sol=round(got, 9), stage=stage, trough=round(p["trough"], 4))
            if self.live is not None:
                self.live.paper_event("close", p)

    def tick(self, db, coins: dict, now: float) -> None:
        """Quiet coins, coins that left the curve / the window, and positions followed by price."""
        for mint in list(self.pos):
            self._tick_mint(db, mint, coins.get(mint), now)

    def _dd(self, db, p, c, now: float) -> None:
        """DD entry: skip without the dev's own X; wait while snipers still hold and the MC is over DD_MC_USD."""
        if c is None or c.migrated or getattr(c, "gone", False):
            self._set(db, p, status="closed", reason="không vào: coin rời curve khi đang chờ", ratio=None, exit_t=now)
            return
        x = self.xcheck.res.get(p["mint"])
        if x is None:
            if now - p["signal_t"] > DD_META_S:
                self._set(db, p, status="closed", reason="không vào: không đọc được metadata / X kịp", ratio=None, exit_t=now)
            return
        if not x["ok"]:
            self._set(db, p, status="closed", reason="không vào: " + x["why"], ratio=None, exit_t=now)
            return
        n, share = snipers_holding(c)
        px = self.sol_usd()
        mc_usd = (c.row.get("mc_sol") or 0) * px if px else None
        hot = n >= DD_SNIPER_WALLETS and share >= DD_SNIPER_SHARE and (mc_usd is None or mc_usd > DD_MC_USD)
        waited = now - p["signal_t"]
        if not hot:
            g = gates(features(c, self.book or _NoBook(), now)) if p.get("waited") else []
            if not g:
                note = x["why"] + (f" · đã chờ {waited / 60:.0f} phút cho sniper xả" if p.get("waited") else " · sniper không đáng ngại")
                self._set(db, p, status="pending", due_t=now + LATENCY_S, reason=None, note=note)
                if self.live is not None:
                    self.live.paper_event("open", p)
                return
            why = "sniper đã xả nhưng coin không còn qua bộ lọc: " + "; ".join(g)
        else:
            p["waited"] = True
            mc = f" · MC ${mc_usd / 1000:.1f}K" if mc_usd else ""
            why = f"chờ {n} ví sniper đang ôm {share:.0%} xả{mc}"
        if waited > DD_WAIT_S:
            self._set(db, p, status="closed", reason=f"không vào: {why} (quá {DD_WAIT_S // 60} phút)", ratio=None, exit_t=now)
        elif p.get("reason") != why:
            self._set(db, p, reason=why)

    def _tick_mint(self, db, mint: str, c, now: float) -> None:
        for p in self.pos.get(mint) or []:
            if p["status"] == "wait":
                if p["cfg"] in FUND_PLANS:
                    self._xs_wait(db, p, c, now)
                elif p["cfg"] == "M":
                    self._m_wait(db, p, c, now)
                else:
                    self._dd(db, p, c, now)
                continue
            if p["status"] == "pending":
                if c is None or c.migrated or getattr(c, "gone", False):
                    self._set(db, p, status="closed", reason="không khớp: coin rời curve / hết cửa sổ", ratio=None, exit_t=now)
                continue
            if p.get("mode", "curve") == "curve":
                left = c is None or c.migrated or getattr(c, "gone", False)
                if not left and p.get("cap_sol") and p["status"] == "open":
                    self.alloc_look(db, p, c, now)
                if not left:
                    if (CONFIGS[p["cfg"]].get("scale") and (p.get("stage") or 0) == 0 and p.get("last_t")
                            and now - p["last_t"] >= DEAD_S and c.vs):
                        self._step(db, p, now, sol_for(p["tokens"], *c.vs) / p["size_sol"], force="không còn giao dịch 30 phút")
                    elif not CONFIGS[p["cfg"]].get("scale") and c.vs and now - p["entry_t"] >= CONFIGS[p["cfg"]].get("hold", 1e12):
                        self._step(db, p, now, sol_for(p["tokens"], *c.vs) / p["size_sol"])
                    continue
                m = sol_for(p["tokens"], *c.vs) / p["size_sol"] if c is not None and c.vs else p.get("last_m")
                if CONFIGS[p["cfg"]].get("scale"):           # E keeps riding: followed by the USD price from now on
                    self._set(db, p, mode="ext", last_t=now)
                    p["last_m"] = m
                elif c is not None and c.migrated and not CONFIGS[p["cfg"]].get("copy"):
                    # 2026-12-02 owner: the last curve price at migration is not sellable (it inflated XB30 to +3.7 %, real
                    # ~ -1..-4 %): the position is sold at the first price of the graduated pool (Jupiter) instead
                    self._set(db, p, mode="grad", last_t=now)
                    p["last_m"] = m
                else:
                    self._step(db, p, now, m or 0.0, force="coin rời curve / hết cửa sổ 120 phút")
            elif p.get("mode") == "grad":                    # graduated: sold at the pool's first price
                m = self._ext_m(p)
                if m is not None:
                    self._step(db, p, now, m, force="tốt nghiệp: bán ở giá đầu tiên trên pool")
                elif now - (p.get("last_t") or now) >= EXT_STALE_S:
                    self._step(db, p, now, (p.get("last_m") or 0.0) * GRAD_NO_PRICE,
                               force="tốt nghiệp: không có giá pool 30 phút (ghi 50% giá curve cuối)")
            else:                                            # off the curve: Jupiter price
                m = self._ext_m(p)
                if m is not None:
                    self._step(db, p, now, m)
                elif now - (p.get("last_t") or now) >= EXT_STALE_S:
                    self._step(db, p, now, p.get("last_m") or 0.0, force="không có giá 30 phút (ghi theo giá cuối)")
        self._drop(mint)

    def ext_mints(self) -> list[str]:
        return sorted({m for m, ps in self.pos.items() for p in ps if p.get("mode") in ("ext", "grad") and p["status"] == "open"})

    def run_prices(self, stop: threading.Event) -> None:
        """Side thread: USD prices of the tokens followed off the curve (never in the stream thread)."""
        while not stop.is_set():
            ms = self.ext_mints()
            if ms:
                try:
                    got = self.prices(ms)
                    self.stat["price_calls"] += 1
                    t = time.time()
                    for k, v in got.items():
                        self.px[k] = (v, t)
                    self.stat["price_error"] = None
                except Exception as e:                           # retried next round, shown on /healthz
                    self.stat["price_error"] = f"{type(e).__name__}: {str(e)[:80]}"
            stop.wait(EXT_EVERY_S)

    def close_coin(self, db, c, now: float) -> None:
        """This coin leaves the engine (120-minute window): E moves to the price feed, the other plans close."""
        if c.mint in self.pos:
            self._tick_mint(db, c.mint, _Gone(c), now)

    def _drop(self, mint):
        ps = [p for p in self.pos.get(mint) or [] if p["status"] in ("wait", "pending", "open")]
        if ps:
            self.pos[mint] = ps
        else:
            self.pos.pop(mint, None)


def report(store, since: float = 0, engine=None) -> dict:
    """Per exit plan: trades, wins, net result after fees / impact / latency, and by score band."""
    rows = store.q("SELECT * FROM nc_paper WHERE signal_t >= ?", (since,))
    out = {"configs": {}, "size_sol": SIZE_SOL, "paper_usd": PAPER_USD, "latency_s": LATENCY_S, "fee": FEE, "score_min": SCORE_MIN,
           "signals": len({r["mint"] for r in rows}), "since": since}
    for name, cfg in CONFIGS.items():
        rs = [r for r in rows if r["cfg"] == name]
        # owner 2026-12-10: the table shows only running plans (ACTIVE) and stopped ones still holding a position
        if name not in ACTIVE and not any(r["status"] in ("open", "pending", "wait") for r in rs):
            continue
        done = [r for r in rs if r["status"] == "closed" and r["ratio"] is not None]
        nets = [r["ratio"] - 1 for r in done]
        eq, peak, dd = 0.0, 0.0, 0.0
        for r in sorted(done, key=lambda r: r["exit_t"] or 0):
            eq += (r["ratio"] - 1) * (r["size_sol"] or 0)
            peak = max(peak, eq)
            dd = min(dd, eq - peak)
        bands = {}
        for lo, hi in ((55, 65), (65, 75), (75, 101)):
            b = [r["ratio"] - 1 for r in done if lo <= (r["score"] or 0) < hi]
            bands[f"{lo}-{hi - 1}"] = {"n": len(b), "avg": round(st.mean(b), 4) if b else None, "win": round(sum(x > 0 for x in b) / len(b), 3) if b else None}
        out["configs"][name] = {"label": cfg["label"], "opened": len(rs), "closed": len(done), "open": sum(r["status"] == "open" for r in rs),
                                "unfilled": sum(1 for r in rs if r["status"] == "closed" and r["ratio"] is None),
                                "win": round(sum(x > 0 for x in nets) / len(nets), 3) if nets else None,
                                "avg": round(st.mean(nets), 4) if nets else None, "median": round(st.median(nets), 4) if nets else None,
                                "pnl_sol": round(sum((r["ratio"] - 1) * (r["size_sol"] or 0) for r in done), 4), "max_dd_sol": round(dd, 4),
                                "riding": sum(1 for r in rs if r["status"] == "open" and r.get("mode") == "ext"),
                                "partial": sum(1 for r in rs if r["status"] == "open" and (r.get("stage") or 0) > 0),
                                "best": round(max(nets), 3) if nets else None, "worst": round(min(nets), 3) if nets else None,
                                "top3_share": round(sum(sorted((x for x in nets if x > 0), reverse=True)[:3]) / sum(x for x in nets if x > 0), 3)
                                if any(x > 0 for x in nets) else None, "by_score": bands,
                                "metrics": FL_metrics(done)}
    out["recent"] = positions(store, engine)
    return out


def positions(store, engine=None, limit: int = 60) -> list[dict]:
    """The latest positions, each with: what was bought, for how much, what was sold and got back, what is still held,
    the coin's price now and the position's multiple now (what selling everything now would give / its cost)."""
    sol_usd = getattr(engine, "sol_usd", None) if engine else None
    live = {p["id"]: p for ps in (engine.bot.pos.values() if engine else []) for p in ps}
    rows = store.q("SELECT p.*, c.price AS coin_price, c.mc_sol AS coin_mc_sol, c.t_create FROM nc_paper p LEFT JOIN nc_coin c ON c.mint=p.mint "
                   "ORDER BY p.id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        mem = live.get(r["id"]) or {}
        size, sold, got = r["size_sol"] or 0, (mem.get("sold") if mem else r["sold"]) or 0, (mem.get("got_sol") if mem else r["got_sol"]) or 0
        m = mem.get("last_m")
        x = {"id": r["id"], "mint": r["mint"], "symbol": r["symbol"], "cfg": r["cfg"], "score": r["score"], "minute": r["minute"],
             "status": r["status"], "mode": mem.get("mode") or r["mode"], "reason": (mem.get("reason") if mem else None) or r["reason"], "note": r.get("note"), "signal_t": r["signal_t"],
             "entry_t": r["entry_t"], "exit_t": r["exit_t"], "size_sol": size, "size_usd": round(size * sol_usd, 2) if sol_usd else None,
             "entry_mc_sol": round(r["entry_price"] * P.SUPPLY, 1) if r["entry_price"] else None,
             "sold_pct": round(sold * 100), "got_sol": round(got, 6), "held_pct": round((1 - sold) * 100) if r["status"] != "closed" else 0,
             "peak": mem.get("peak") or r["peak"], "ratio": r["ratio"], "sol_usd": sol_usd}
        if r["status"] == "open":
            x["now_mult"] = round(m, 4) if m is not None else None                        # x of the entry price (full position)
            x["now_held_sol"] = round((1 - sold) * m * size, 6) if m is not None else None  # what the part still held is worth now
            stage = (mem.get("stage") if mem else r["stage"]) or 0
            x["now_total"] = (round((got + (1 - sold) * m * size - fixed_cost(stage, True)) / size, 4)   # if all sold now, fees in
                              if m is not None and size else None)
            if x["mode"] == "ext" and engine is not None and engine.bot.px.get(r["mint"]):
                x["now_price_usd"] = engine.bot.px[r["mint"]][0]
                x["now_mc_usd"] = round(engine.bot.px[r["mint"]][0] * P.SUPPLY)
            elif r["coin_mc_sol"]:
                x["now_mc_sol"] = round(r["coin_mc_sol"], 1)
        out.append(x)
    _attach_live(store, out)
    return out


def _attach_live(store, rows: list[dict]) -> None:
    """The real bot's fills beside the paper numbers: entry price vs the paper entry, and the real result."""
    ids = [x["id"] for x in rows if x["cfg"] == "E"]
    if not ids:
        return
    try:
        orders = store.q(f"SELECT pos_id, kind, status, dry, sol, tokens FROM live_order WHERE pos_id IN ({','.join('?' * len(ids))}) "
                         "AND status='ok' ORDER BY id", ids)
    except Exception:                                           # no live_order table yet (older schema)
        return
    by: dict[int, list] = {}
    for o in orders:
        by.setdefault(o["pos_id"], []).append(o)
    entry = {r["id"]: r["entry_price"] for r in store.q(f"SELECT id, entry_price FROM nc_paper WHERE id IN ({','.join('?' * len(ids))})", ids)}
    for x in rows:
        os_ = by.get(x["id"])
        if not os_:
            continue
        buy = next((o for o in os_ if o["kind"] == "buy"), None)
        back = sum(o["sol"] or 0 for o in os_ if o["kind"] != "buy")
        x["live"] = {"dry": bool(buy and buy["dry"]), "spent_sol": buy["sol"] if buy else None, "back_sol": round(back, 6),
                     "sells": sum(1 for o in os_ if o["kind"] != "buy")}
        if buy and buy["tokens"] and entry.get(x["id"]):
            live_px = buy["sol"] / (buy["tokens"] / 10 ** P.TOKEN_DEC)          # SOL per token really paid (fees in)
            x["live"]["entry_vs_paper"] = round(live_px / entry[x["id"]] - 1, 4)  # > 0: the real bot paid more than the paper
        if buy and x["status"] == "closed" and buy["sol"]:
            x["live"]["result"] = round(back / buy["sol"] - 1, 4)
