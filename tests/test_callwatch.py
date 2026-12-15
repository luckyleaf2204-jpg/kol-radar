"""Owner 2026-12-15: a new post of the caller's public channel reaches Telegram at once, with the coin address."""
from insiders import callwatch as CW

CA = "jnBQ9iMRbJDWWTTXQYGy6tsDMb3pqkrvtnC8xMjSRAY"


def page(*ps):
    return "<html>" + "".join(f'<div class="tgme_widget_message_wrap x"><div data-post="Ch/{i}"><div class="tgme_widget_message_text js" dir="auto">{t}</div></div></div>'
                              for i, t in ps)


def test_posts_find_the_address_in_text_and_links():
    ps = CW.posts(page((2, f"GO &amp; buy<br/>{CA}"), (1, f'<a href="https://pump.fun/coin/{CA}">here</a>'), (3, "B" * 40)))
    assert [p["id"] for p in ps] == [1, 2, 3] and ps[0]["mints"] == ps[1]["mints"] == [CA] and ps[2]["mints"] == []
    assert ps[1]["text"] == f"GO & buy\n{CA}"


def test_first_read_is_silent_then_each_new_post_once_and_a_failed_send_is_retried(tmp_path):
    cur, sent, ok = [page((5, "old"))], [], [True]
    w = CW.CallWatch(lambda t: ok[0] and (sent.append(t) or True), tmp_path / "c.json", ["Ch"], lambda c: cur[0],
                     lambda m: {"symbol": "X<", "mcap": 1234})
    assert w.poll() == 0 and not sent
    cur[0] = page((5, "old"), (6, "GM"), (7, f"CA {CA}"))
    ok[0] = False
    assert w.poll() == 0
    ok[0] = True
    assert w.poll() == 2 and w.poll() == 0
    assert "vừa đăng" in sent[0] and "THẢ CA" in sent[1] and CA in sent[1] and "$1,234" in sent[1] and "X&lt;" in sent[1]
    again = CW.CallWatch(sent.append, tmp_path / "c.json", ["Ch"], lambda c: cur[0])
    assert again.poll() == 0 and w.stat["calls"] == 1
    cur[0] = "<html>blocked"
    assert w.poll() == 0 and w.stat["errors"] == 1
