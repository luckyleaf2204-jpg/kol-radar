"""Paper plans of the dev side at a coin's birth (2026-11-29): DH / DHR (a dev wallet with a past high ATH, seen before
the create, sane curve prices only) and DS / DSR (the create signed by another wallet than the creator)."""
import base64
import struct

from insiders import pumplog as P
from test_newcoins import CURVE, DEV, MINT, T0, W, drain, eng, key, logs, s

OLD = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"


def create(mint, user, creator, ts):
    b = P.CREATE + s("Megan Fox") + s("FOX") + s("ipfs://x") + key(mint) + key(CURVE) + key(user) + key(creator) + \
        struct.pack("<q", ts) + struct.pack("<QQ", 1_073_000_000_000_000, 30_000_000_000)
    return "Program data: " + base64.b64encode(b).decode()


def plans(st, mint):
    return {r["cfg"]: r for r in st.q("SELECT cfg, status, due_t, signal_t, note FROM nc_paper WHERE mint=?", (mint,))}


def past_coin(st, creator, peak_mc_sol, taken_at, mint=OLD):
    st.db.execute("INSERT INTO nc_coin (mint, symbol, creator, t_create, platform, signals) VALUES (?, 'OLDIE', ?, ?, 'pump.fun', '[]')",
                  (mint, creator, taken_at - 3600))
    st.db.execute("INSERT INTO nc_obs (mint, horizon, t, taken_at, max_price) VALUES (?, '1h', ?, ?, ?)",
                  (mint, taken_at, taken_at, peak_mc_sol / 1e9))
    st.db.commit()


def test_dh_needs_a_past_high_ath_seen_before_the_create(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 100.0                                          # $20K = 200 SOL MC
    past_coin(st, DEV, 250, T0 - 60)
    e.put("c", 100, logs(create(MINT, DEV, DEV, T0)), T0 + 1)
    e.step(drain(e))
    got = plans(st, MINT)
    assert {"DH", "DHR"} <= set(got) and "DS" not in got
    assert got["DH"]["status"] == "pending" and abs(got["DH"]["due_t"] - (got["DH"]["signal_t"] + 3)) < 1e-6
    assert "OLDIE" in got["DH"]["note"] and "25.0K" in got["DH"]["note"]


def test_dh_ignores_future_low_and_impossible_peaks(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 100.0
    past_coin(st, DEV, 250, T0 + 600, mint="11111111111111111111111111111112")   # seen AFTER the create: not known yet
    past_coin(st, DEV, 150, T0 - 60, mint="So11111111111111111111111111111111111111112")   # $15K: under the line
    past_coin(st, DEV, 900, T0 - 60, mint="Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB")  # above a standard curve: bad data
    e.put("c", 100, logs(create(MINT, DEV, DEV, T0)), T0 + 1)
    e.step(drain(e))
    assert not ({"DH", "DHR"} & set(plans(st, MINT)))


def test_ds_when_another_wallet_signs_and_dh_through_the_signer(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 100.0
    signer = W[5]
    past_coin(st, signer, 300, T0 - 60)                        # the SIGNER made a coin that went high (as creator)
    e.put("c", 100, logs(create(MINT, signer, DEV, T0)), T0 + 1)
    e.step(drain(e))
    got = plans(st, MINT)
    assert {"DS", "DSR", "DH", "DHR"} <= set(got)
    assert "ví bấm tạo" in got["DH"]["note"] and "khác người tạo" in got["DS"]["note"]


def test_db_and_df_open_both_variants_when_devinfo_calls(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 100.0
    e.put("c", 100, logs(create(MINT, DEV, DEV, T0)), T0 + 1)
    e.step(drain(e))
    e.dev_hit("DB", MINT, "người tạo có 25.0 SOL lúc tạo coin", T0)
    e.dev_hit("DB", MINT, "again", T0)                          # one position per plan per coin
    got = st.q("SELECT cfg, note FROM nc_paper WHERE mint=? AND cfg IN ('DB','DBR')", (MINT,))
    assert sorted(r["cfg"] for r in got) == ["DB", "DBR"] and "25.0 SOL" in got[0]["note"] and "biết sau" in got[0]["note"]
