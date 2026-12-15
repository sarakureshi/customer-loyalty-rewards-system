import threading

import pytest

from app import services
from app.db import balance, get_db
from conftest import make_batch, make_customer


def events(kind):
    return get_db().execute("SELECT * FROM events WHERE kind=?", (kind,)).fetchall()


def test_valid_code_awards_points(ctx):
    cid = make_customer()
    _, plain = make_batch(points=15)
    res = services.redeem_code(cid, plain[0], "1.1.1.1")
    assert res["points"] == 15
    assert balance(cid) == 15


def test_code_cannot_be_reused_by_same_customer(ctx):
    cid = make_customer()
    _, plain = make_batch()
    services.redeem_code(cid, plain[0], "1.1.1.1")
    with pytest.raises(services.RedeemError, match="already been used"):
        services.redeem_code(cid, plain[0], "1.1.1.1")
    assert balance(cid) == 10


def test_code_cannot_be_reused_by_another_customer_and_is_flagged(ctx):
    a, b = make_customer("a@x.com"), make_customer("b@x.com")
    _, plain = make_batch()
    services.redeem_code(a, plain[0], "1.1.1.1")
    with pytest.raises(services.RedeemError):
        services.redeem_code(b, plain[0], "2.2.2.2")
    assert balance(b) == 0
    flags = events("flag_reuse")
    assert len(flags) == 1 and flags[0]["customer_id"] == b
    assert f"customer {a}" in flags[0]["detail"]


def test_inactive_batch_code_is_rejected_until_activated(ctx):
    cid = make_customer()
    bid, plain = make_batch(activate=False)
    with pytest.raises(services.RedeemError):
        services.redeem_code(cid, plain[0], "1.1.1.1")
    services.set_batch_status(bid, "active")
    assert services.redeem_code(cid, plain[0], "1.1.1.1")["points"] == 10


def test_voided_batch_rejects_codes_but_keeps_redeemed(ctx):
    cid = make_customer()
    bid, plain = make_batch()
    services.redeem_code(cid, plain[0], "1.1.1.1")
    services.set_batch_status(bid, "void")
    with pytest.raises(services.RedeemError):
        services.redeem_code(cid, plain[1], "1.1.1.1")
    st = {r["status"] for r in get_db().execute("SELECT status FROM codes WHERE batch_id=?", (bid,))}
    assert st == {"redeemed", "void"}
    assert balance(cid) == 10  # earned points are not clawed back
    assert events("flag_void_code")


def test_unknown_and_malformed_codes_fail_with_generic_message(ctx):
    cid = make_customer()
    make_batch()
    for bad in ["nonsense", "ABCD-EFGH-JKMN"]:
        with pytest.raises(services.RedeemError, match="not valid"):
            services.redeem_code(cid, bad, "1.1.1.1")


def test_account_locked_after_repeated_failures(ctx):
    cid = make_customer()
    _, plain = make_batch()
    for _ in range(5):
        with pytest.raises(services.RedeemError):
            services.redeem_code(cid, "WRONGCODE123", "1.1.1.1")
    with pytest.raises(services.RedeemError) as e:
        services.redeem_code(cid, plain[0], "1.1.1.1")  # a VALID code is refused while locked
    assert e.value.status == 429
    assert balance(cid) == 0


def test_lockout_is_per_account_not_global(ctx):
    a, b = make_customer("a@x.com"), make_customer("b@x.com")
    _, plain = make_batch()
    for _ in range(5):
        with pytest.raises(services.RedeemError):
            services.redeem_code(a, "WRONGCODE123", "1.1.1.1")
    assert services.redeem_code(b, plain[0], "9.9.9.9")["points"] == 10


def test_ip_lockout_across_many_accounts(ctx):
    _, plain = make_batch()
    for i in range(20):  # 4x per-account limit, spread over fresh accounts
        with pytest.raises(services.RedeemError):
            services.redeem_code(make_customer(f"u{i}@x.com"), "WRONGCODE123", "6.6.6.6")
    with pytest.raises(services.RedeemError) as e:
        services.redeem_code(make_customer("fresh@x.com"), plain[0], "6.6.6.6")
    assert e.value.status == 429


def test_daily_cap_blocks_and_flags(ctx):
    ctx.config["DAILY_REDEMPTION_CAP"] = 3
    cid = make_customer()
    _, plain = make_batch(qty=5)
    for c in plain[:3]:
        services.redeem_code(cid, c, "1.1.1.1")
    with pytest.raises(services.RedeemError) as e:
        services.redeem_code(cid, plain[3], "1.1.1.1")
    assert e.value.status == 429
    assert events("flag_daily_cap")


def test_blocked_customer_cannot_redeem(ctx):
    cid = make_customer()
    _, plain = make_batch()
    get_db().execute("UPDATE customers SET blocked=1 WHERE id=?", (cid,))
    with pytest.raises(services.RedeemError) as e:
        services.redeem_code(cid, plain[0], "1.1.1.1")
    assert e.value.status == 403


def test_many_accounts_one_ip_is_flagged(ctx):
    _, plain = make_batch(qty=5)
    for i in range(3):
        services.redeem_code(make_customer(f"u{i}@x.com"), plain[i], "7.7.7.7")
    assert events("flag_multi_account_ip")


def test_concurrent_redemption_of_one_code_has_exactly_one_winner(app):
    """Race test: 8 threads, 8 customers, one code. Only one may succeed."""
    with app.app_context():
        ids = [make_customer(f"t{i}@x.com") for i in range(8)]
        _, plain = make_batch(qty=1)
    code, results = plain[0], []
    barrier = threading.Barrier(8)

    def worker(cid):
        with app.app_context():
            barrier.wait()
            try:
                services.redeem_code(cid, code, f"10.0.0.{cid}")
                results.append("ok")
            except services.RedeemError:
                results.append("fail")

    ts = [threading.Thread(target=worker, args=(i,)) for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("ok") == 1 and results.count("fail") == 7
    with app.app_context():
        total = get_db().execute("SELECT COALESCE(SUM(delta),0) s FROM ledger").fetchone()["s"]
        assert total == 10  # points were granted once only


def test_plaintext_codes_are_not_stored(ctx):
    _, plain = make_batch()
    dump = " ".join(str(tuple(r)) for r in get_db().execute("SELECT * FROM codes"))
    for c in plain:
        assert c not in dump and c.replace("-", "") not in dump
