"""Owner 2026-12-15: every wallet in a Telegram alert comes with its pump.fun name, a new wallet included."""
import io
import json
import urllib.error

from insiders import pumpname as PN
from insiders import site as S
from insiders import watch as WT

A, B, C = "A" * 43, "B" * 43, "C" * 43


def names(tmp_path, answers, **k):
    t = [1_000.0]
    asked = []

    def title(a):
        asked.append(a)
        v = answers[a]
        if isinstance(v, Exception):
            raise v
        return v
    (tmp_path / "s.json").write_text(json.dumps({C: "savedname"}), encoding="utf-8")
    return PN.Names(tmp_path / "c.json", tmp_path / "s.json", title, lambda: t[0], lambda s: None), asked, t


def test_name_no_name_and_failure_are_three_answers_and_are_kept(tmp_path):
    n, asked, t = names(tmp_path, {A: "wan<b> | Pump", B: B + " | Pump", C: OSError("down")})
    assert n.get(A) == {"username": "wan<b>"} and n.get(B) == {} and n.get(C) == {"username": "savedname"}
    assert n.get(A) and n.get(B) == {} and asked == [A, B, C]                      # kept, not asked again
    assert "wan&lt;b&gt;" in n.link(A) and "chưa đặt tên" in n.link(B) and n.get("not an address") is None
    again, asked2, _ = names(tmp_path, {})
    assert again.get(A) == {"username": "wan<b>"} and asked2 == []                 # survives a restart


def test_a_refusal_stops_the_lookups(tmp_path):
    n, asked, t = names(tmp_path, {A: urllib.error.HTTPError("u", 403, "no", None, None), B: "x | Pump"})
    assert n.get(A) is None and n.get(B) is None and asked == [A]
    assert "chưa tra được tên" in n.link(A)
    t[0] += PN.REFUSED_S + 1
    assert n.get(B) == {"username": "x"}


def test_reading_stops_at_the_title():
    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    body = b"x" * 65_530 + b"<title>wan &amp; co | Pump</title>" + b"y" * 500_000
    r = R(body)
    assert PN.read_title(A, lambda q, timeout: r) == "wan & co | Pump" and r.tell() < 200_000


def test_every_wallet_of_every_alert_is_named():
    who = {A: {"username": "anna"}, B: {"username": "bob"}, C: {}}.get
    t = S.newcoin_text({"kind": "SMART_MONEY", "mint": "M", "symbol": "X", "minute": 1.5, "wallet": A, "sol": 2.0, "why": ["a<b", "c"]}, who)
    assert "anna" in t and A in t and "mua 2.00 SOL" in t and "a&lt;b · c" in t
    t = S.newcoin_text({"kind": "HIGH_ALERT", "mint": "M", "symbol": "X", "minute": 2, "wallets": [A, B, C]}, who)
    assert "anna" in t and "bob" in t and "chưa đặt tên" in t
    t = WT.alert_text({"level": "vipstrong", "kind": "VIPSTRONG", "wallet": A, "holders": [A, B], "mint": "M", "sig": "s", "why": "w"}, {}, who)
    assert t.count("anna") == 1 and "Cùng vào" in t and "bob" in t
    sent = []
    note = S.win_alert(sent.append, "", names=who)
    note("ví 1", A, "M", "X", "mua", 3.0)
    note("ví 2", B, "M", "X", "mua", 3.0)
    assert len(sent) == 1 and "anna" in sent[0] and "bob" in sent[0]


def test_the_sender_thread_survives_a_bad_message():
    out = []
    s = PN.Sender(out.append)
    s(lambda: 1 / 0)
    s(lambda: "ok")
    s.q.join()
    assert out == ["ok"] and s.stat["sent"] == 1 and s.stat["error"] == "ZeroDivisionError"
