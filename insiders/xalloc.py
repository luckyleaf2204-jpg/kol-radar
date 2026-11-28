"""Four ways to put the money of ONE plan-X signal into the position (owner's spec, 2026-11-28). The X signal, its
funding check, the 3 s entry delay and the exits (-20 % stop, from +20 % a 20 % trailing stop, 15 min) are those of
plan X; only how much is bought, and when, differs. Every plan has the same cap per signal: CAP_USD (the owner: "about
20 USD in total per trade"), converted to SOL at the signal.

  XA   baseline     100 % at the signal
  XPY  pyramiding   40 % at the signal; +30 % when the price is UP_1 over the first fill and the flow confirms;
                    +30 % when it is UP_2 over it (or breaks the high since the entry) and the flow still confirms
  XAV  averaging    40 % at the signal; +30 % at DOWN_1 under the first fill; +30 % at DOWN_2 under it, only while
                    the coin trades normally (high-risk control, never a default)
  XRS  reserve      50 % at the signal; +50 % once, if within RS_WINDOW_S the flow confirms more strongly and the
                    price is not more than RS_MAX_UP over the first fill

Each add-on is filled like an entry: F_LATENCY_S later at the curve. The stop is checked on the WHOLE position (value
/ money in) AND at the first fill's price x (1 - stop) (an add-on never moves the stop lower). Only the measures of
insiders.flow.features() are used; no new measure, no future data."""
from __future__ import annotations

CAP_USD = 20.0
PLANS = {
    "XA": {"legs": (1.0,), "add": None,
           "label": "chia vốn A (đối chứng): tín hiệu X, mua cả $20 một lần · thoát như X"},
    "XPY": {"legs": (0.4, 0.3, 0.3), "add": "up",
            "label": "chia vốn B: 40% lúc tín hiệu X · +30% khi giá +5% và dòng tiền xác nhận · +30% khi +10% / vượt đỉnh · thoát như X"},
    "XAV": {"legs": (0.4, 0.3, 0.3), "add": "down",
            "label": "chia vốn C (rủi ro cao, đối chứng): 40% lúc tín hiệu X · +30% khi giá -5% · +30% khi -10% (coin còn bình thường) · thoát như X"},
    "XRS": {"legs": (0.5, 0.5), "add": "reserve",
            "label": "chia vốn D: 50% lúc tín hiệu X · +50% nếu trong 2 phút dòng tiền xác nhận mạnh hơn, giá chưa quá +10% · thoát như X"},
}
UP_1, UP_2 = 0.05, 0.10
DOWN_1, DOWN_2 = 0.05, 0.10
RS_WINDOW_S, RS_MIN_S, RS_MAX_UP, RS_TOP = 120.0, 10.0, 0.10, 0.30
LIQ_DROP = 0.70                       # XAV: no add-on when the real SOL in the curve fell under 70 % of the entry's


def flow_ok(f: dict) -> list[str]:
    """The buying is still there (insiders.flow measures only): [] = yes, else why not."""
    from insiders.flow import _common_out
    w, out = f["w"], []
    if w["15"]["net"] <= 0:
        out.append("net 15s không dương")
    if w["15"]["buy"] < 0.8 * w["15p"]["buy"]:
        out.append("lực mua yếu đi")
    if w["15"]["new"] < 1 or w["15"]["new"] < w["15p"]["new"]:
        out.append("người mua mới giảm")
    return out + _common_out(f)


def next_add(plan: str, legs: int, f: dict, f0: dict, price: float, p1: float, hi: float, held_s: float,
             up=(UP_1, UP_2), down=(DOWN_1, DOWN_2)) -> tuple[bool, str]:
    """Should leg number legs + 1 be bought now? f: features now, f0: features at the first fill, p1: first fill price,
    hi: the highest price seen since the first fill (before now). Returns (yes, why)."""
    cfg = PLANS[plan]
    if cfg["add"] is None or legs >= len(cfg["legs"]) or not price or not p1:
        return False, ""
    r = price / p1
    if cfg["add"] == "up":
        if legs == 1:
            if r < 1 + up[0]:
                return False, ""
            bad = flow_ok(f)
            return (not bad), (f"giá +{r - 1:.0%} so với lần 1, dòng tiền xác nhận" if not bad else "; ".join(bad))
        if r < 1 + up[1] and not (hi and price > hi and r > 1 + up[0]):
            return False, ""
        bad = flow_ok(f)
        why = f"giá +{r - 1:.0%}" + (" (vượt đỉnh)" if r < 1 + up[1] else "") + ", dòng tiền vẫn mạnh"
        return (not bad), (why if not bad else "; ".join(bad))
    if cfg["add"] == "down":
        need = 1 - (down[0] if legs == 1 else down[1])
        if r > need:
            return False, ""
        from insiders.flow import _common_out
        bad = _common_out(f)
        if f["w"]["15"]["sell"] > f["w"]["15"]["buy"]:
            bad.append("lực bán áp đảo 15s")
        if f0.get("real_sol") and f["real_sol"] < LIQ_DROP * f0["real_sol"]:
            bad.append(f"thanh khoản giảm còn {f['real_sol']:.1f} SOL")
        return (not bad), (f"giá {r - 1:.0%} so với lần 1, coin còn bình thường" if not bad else "; ".join(bad))
    if cfg["add"] == "reserve":
        if held_s < RS_MIN_S or held_s > RS_WINDOW_S:
            return False, ""
        bad = flow_ok(f)
        if f["independent"] <= f0.get("independent", 0):
            bad.append("số ví độc lập chưa tăng")
        if f["top_share"] > RS_TOP:
            bad.append(f"1 ví chiếm {f['top_share']:.0%} lực mua")
        if r > 1 + RS_MAX_UP:
            bad.append(f"giá đã +{r - 1:.0%}")
        return (not bad), ("xác nhận mạnh hơn: ví độc lập tăng, lực mua giữ, net dương" if not bad else "; ".join(bad))
    return False, ""


def leg_sol(plan: str, cap_sol: float, n: int) -> float:
    """SOL of leg n (1-based) for a cap."""
    return round(cap_sol * PLANS[plan]["legs"][n - 1], 9)
