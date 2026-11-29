"""Paper copy trading of chosen wallets (owner, 2026-11-29: "@cupsey", a trader he follows). PAPER ONLY.

Entry: the stream sees a followed wallet BUY a coin on the pump.fun curve for >= COPY_MIN_SOL (dust and token moves are
ignored), once per coin and wallet:
  CP   our real path: a $ buy F_LATENCY_S after the stream saw it (the stream itself is ~1.5 s behind the chain)
  CP0  the benchmark: filled at the curve right after the wallet's own buy, no delay (what copying could at best give)
Exit: the wallet's own selling, wherever it sells (curve, PumpSwap, any DEX): a side thread reads the wallet's balance of
each copied token (getTokenAccountsByOwner, mint filter) every POLL_S; when it holds a smaller share of its peak
balance, the paper position sells the same share. Closed when the wallet is (nearly) out, after 72 h, or when the coin
stops trading. The difference CP0 - CP is what the delay costs."""
from __future__ import annotations

import os
import threading
import time

COPY_MIN_SOL = 0.1
POLL_S = 10.0
FIRST_POLL_S = 5.0                    # the chain view of a public RPC can lag the buy by a few seconds
OUT_LEFT = 0.02                       # the wallet keeps <= 2 % of its peak: it is out
DEFAULT_WALLETS = {"6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP": "cupsey"}   # given by the owner 2026-11-29


def wallets() -> dict[str, str]:
    """wallet -> label: COPY_WALLETS env ("addr:label,addr:label") or the default list."""
    raw = os.environ.get("COPY_WALLETS")
    if not raw:
        return dict(DEFAULT_WALLETS)
    out = {}
    for part in raw.split(","):
        a, _, label = part.strip().partition(":")
        if a:
            out[a] = label or a[:6]
    return out


def token_balance(rpc, wallet: str, mint: str) -> float:
    """The wallet's raw token amount of this mint over all its token accounts (0 when it has none)."""
    res = rpc("getTokenAccountsByOwner", [wallet, {"mint": mint}, {"encoding": "jsonParsed"}]) or {}
    tot = 0
    for a in res.get("value") or []:
        info = ((a.get("account") or {}).get("data") or {}).get("parsed", {}).get("info") or {}
        tot += int((info.get("tokenAmount") or {}).get("amount") or 0)
    return float(tot)


class CopyWatch:
    """Reads the copied wallets' balances of the tokens the paper positions hold; sets p["his_left"] (share of the
    wallet's peak balance it still holds). Never trades."""

    def __init__(self, bot, rpc, now=time.time):
        self.bot, self.rpc, self.now = bot, rpc, now
        self.stat = {"polls": 0, "errors": 0, "error": None, "watching": 0}

    def targets(self) -> dict[tuple[str, str], list[dict]]:
        out: dict[tuple[str, str], list[dict]] = {}
        for mint, ps in list(self.bot.pos.items()):
            for p in list(ps):
                if p.get("copy_wallet") and p["status"] in ("pending", "open"):
                    out.setdefault((p["copy_wallet"], mint), []).append(p)
        return out

    def poll_once(self) -> int:
        tg = self.targets()
        self.stat["watching"] = len(tg)
        now, n = self.now(), 0
        for (w, mint), ps in tg.items():
            if now - min(p.get("copy_t") or now for p in ps) < FIRST_POLL_S:
                continue
            last = min(p.get("his_polled") or 0 for p in ps)
            if now - last < POLL_S:
                continue
            try:
                bal = token_balance(self.rpc, w, mint)
                self.stat["polls"] += 1
                n += 1
            except Exception as e:                               # tried again next round, shown on /healthz
                self.stat["errors"] += 1
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
                continue
            for p in ps:
                peak = max(p.get("his_peak") or 0.0, bal)
                p["his_peak"], p["his_polled"] = peak, now
                p["his_left"] = (bal / peak) if peak > 0 else 0.0
        return n

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.poll_once()
            except Exception as e:
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
            stop.wait(2)


def note(label: str, wallet: str, sol: float, sec: float) -> str:
    """The position's note; it carries the full wallet so a restart knows which wallet to follow (wallet_of)."""
    return f"chép {label}: ví gốc mua {sol:.2f} SOL ở giây {sec:.0f} của coin · ví {wallet}"


def wallet_of(note_text: str | None) -> str | None:
    import re
    m = re.search(r"· ví ([1-9A-HJ-NP-Za-km-z]{32,44})$", note_text or "")
    return m.group(1) if m else None
