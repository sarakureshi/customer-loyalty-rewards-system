import threading

import pytest

from app import services
from app.db import balance, get_db
from conftest import admin_login, make_batch, make_customer, post, register


def add_reward(name="Mug", cost=20, stock=2):
    return get_db().execute("INSERT INTO rewards(name,cost,stock) VALUES (?,?,?)", (name, cost, stock)).lastrowid


def fund(cid, pts):
    services.adjust_points(cid, pts, "test")


# ---------------------------------------------------------------- claims
def test_claim_deducts_points_and_stock(ctx):
    cid, rid = make_customer(), add_reward()
    fund(cid, 50)
    services.claim_reward(cid, rid)
    assert balance(cid) == 30
    assert get_db().execute("SELECT stock FROM rewards WHERE id=?", (rid,)).fetchone()[0] == 1


def test_claim_with_insufficient_points_changes_nothing(ctx):
    cid, rid = make_customer(), add_reward()
    fund(cid, 5)
    with pytest.raises(ValueError, match="Not enough points"):
        services.claim_reward(cid, rid)
    assert balance(cid) == 5
    assert get_db().execute("SELECT stock FROM rewards WHERE id=?", (rid,)).fetchone()[0] == 2  # rolled back


def test_out_of_stock_and_inactive_rewards_cannot_be_claimed(ctx):
    cid = make_customer()
    fund(cid, 100)
    with pytest.raises(ValueError):
        services.claim_reward(cid, add_reward(stock=0))
    rid = add_reward()
    get_db().execute("UPDATE rewards SET active=0 WHERE id=?", (rid,))
    with pytest.raises(ValueError):
        services.claim_reward(cid, rid)


def test_cancel_refunds_once_and_restores_stock(ctx):
    cid, rid = make_customer(), add_reward()
    fund(cid, 20)
    claim = services.claim_reward(cid, rid)
    services.set_claim_status(claim, "cancelled")
    assert balance(cid) == 20
    with pytest.raises(ValueError):
        services.set_claim_status(claim, "cancelled")  # no double refund
    assert balance(cid) == 20
    assert get_db().execute("SELECT stock FROM rewards WHERE id=?", (rid,)).fetchone()[0] == 2


def test_fulfilled_claim_cannot_be_cancelled(ctx):
    cid, rid = make_customer(), add_reward()
    fund(cid, 20)
    claim = services.claim_reward(cid, rid)
    services.set_claim_status(claim, "fulfilled")
    with pytest.raises(ValueError):
        services.set_claim_status(claim, "cancelled")
    assert balance(cid) == 0


def test_last_item_race_only_one_customer_gets_it(app):
    with app.app_context():
        ids = [make_customer(f"c{i}@x.com") for i in range(6)]
        for i in ids:
            fund(i, 50)
        rid = add_reward(stock=1)
    out, barrier = [], threading.Barrier(6)

    def w(cid):
        with app.app_context():
            barrier.wait()
            try:
                services.claim_reward(cid, rid)
                out.append(1)
            except ValueError:
                out.append(0)

    ts = [threading.Thread(target=w, args=(i,)) for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(out) == 1
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 1


def test_admin_cannot_push_balance_negative(ctx):
    cid = make_customer()
    fund(cid, 10)
    with pytest.raises(ValueError):
        services.adjust_points(cid, -11, "oops")


# ---------------------------------------------------------------- batches
def test_batch_quantity_bounds(ctx):
    for q in (0, 100_001):
        with pytest.raises(ValueError):
            services.create_batch("X", 5, q)


# ---------------------------------------------------------------- HTTP: auth + CSRF + CSV
def test_admin_pages_require_login(client):
    for url in ["/admin/", "/admin/batches", "/admin/rewards", "/admin/claims", "/admin/customers", "/admin/events"]:
        r = client.get(url)
        assert r.status_code == 302 and "/admin/login" in r.headers["Location"], url


def test_admin_post_requires_login(client):
    r = post(client, "/admin/batches", {"product": "x", "points": "5", "quantity": "2"})
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def test_customer_cannot_reach_admin(client):
    register(client)
    assert client.get("/admin/").status_code == 302


def test_wrong_admin_password_rejected_and_locks_out(client):
    for _ in range(25):
        post(client, "/admin/login", {"password": "nope"})
    r = admin_login(client)  # even the right password is refused while locked
    assert r.status_code == 429


def test_post_without_csrf_token_is_rejected(client):
    assert client.post("/login", data={"email": "a@b.co", "password": "x"}).status_code == 400
    assert client.post("/admin/login", data={"password": "admin-pw"}).status_code == 400


def test_admin_flow_generate_csv_activate_and_customer_redeems(client, app):
    assert admin_login(client).status_code == 302
    r = post(client, "/admin/batches", {"product": "Gizmo", "points": "7", "quantity": "3"})
    assert r.status_code == 200 and r.mimetype == "text/csv"
    lines = r.get_data(as_text=True).strip().splitlines()
    assert lines[0].startswith("code,") and len(lines) == 4
    code = lines[1].split(",")[0]

    assert post(client, "/admin/batches/1/active").status_code == 302
    assert "Dashboard" in client.get("/admin/").get_data(as_text=True)

    from flask.testing import FlaskClient
    cust = app.test_client()
    register(cust)
    r = post(cust, "/redeem", {"code": code})
    assert r.status_code == 302
    assert "+7 points" in cust.get("/redeem").get_data(as_text=True)
    r = post(cust, "/redeem", {"code": code})
    assert r.status_code == 400 and "already been used" in r.get_data(as_text=True)


def test_customer_pages_require_login(client):
    for url in ["/redeem", "/rewards", "/history"]:
        assert client.get(url).status_code == 302


def test_registration_validation_and_duplicate(client):
    assert "valid email" in post(client, "/register", {"email": "bad", "password": "password123"}).get_data(as_text=True)
    assert "8 characters" in post(client, "/register", {"email": "a@b.co", "password": "short"}).get_data(as_text=True)
    assert register(client, "dup@x.com").status_code == 302
    c2 = client.application.test_client()
    assert "already registered" in register(c2, "dup@x.com").get_data(as_text=True)


@pytest.fixture
def client(app):
    return app.test_client()


def test_trust_proxy_uses_forwarded_ip(tmp_path):
    from app import create_app
    a = create_app({"TESTING": True, "DATABASE": str(tmp_path / "p.db"), "TRUST_PROXY": 1})
    c = a.test_client()
    post(c, "/login", {"email": "x@y.co", "password": "nope"})  # logged with the proxy-supplied IP
    with c.session_transaction() as s:
        tok = s["_csrf"]
    c.post("/login", data={"email": "x@y.co", "password": "nope", "_csrf": tok},
           headers={"X-Forwarded-For": "203.0.113.9"})
    with a.app_context():
        ips = {r["ip"] for r in get_db().execute("SELECT ip FROM events WHERE kind='login_fail'")}
    assert "203.0.113.9" in ips


def test_without_trust_proxy_forwarded_header_is_ignored(client):
    tok = None
    client.get("/login")
    with client.session_transaction() as s:
        tok = s["_csrf"]
    client.post("/login", data={"email": "x@y.co", "password": "nope", "_csrf": tok},
                headers={"X-Forwarded-For": "203.0.113.9"})
    with client.application.app_context():
        ips = {r["ip"] for r in get_db().execute("SELECT ip FROM events WHERE kind='login_fail'")}
    assert "203.0.113.9" not in ips  # spoofing the header must not evade rate limits
