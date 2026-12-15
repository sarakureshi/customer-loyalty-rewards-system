"""Business logic: redemption, claims, batches. All money-like operations are transactional."""
from contextlib import contextmanager
from flask import current_app

from . import codes
from .db import get_db, log_event, balance


class RedeemError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


@contextmanager
def transaction():
    """BEGIN IMMEDIATE takes the write lock up front, so check-then-write sequences are safe."""
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    else:
        db.execute("COMMIT")


# ---------------------------------------------------------------- rate limiting
def _count(db, kind, window, customer_id=None, ip=None):
    sql = "SELECT COUNT(*) c FROM events WHERE kind=? AND created_at >= datetime('now', ?)"
    args = [kind, window]
    if customer_id is not None:
        sql += " AND customer_id=?"
        args.append(customer_id)
    if ip is not None:
        sql += " AND ip=?"
        args.append(ip)
    return db.execute(sql, args).fetchone()["c"]


def is_locked(kind, customer_id=None, ip=None):
    cfg = current_app.config
    window = f"-{cfg['LOCKOUT_MINUTES']} minutes"
    db = get_db()
    limit = cfg["MAX_FAILED_ATTEMPTS"]
    if customer_id is not None and _count(db, kind, window, customer_id=customer_id) >= limit:
        return True
    # IPs may be shared (offices, mobile carriers), so the per-IP limit is looser.
    if ip is not None and _count(db, kind, window, ip=ip) >= limit * 4:
        return True
    return False


# ---------------------------------------------------------------- redemption
def redeem_code(customer_id, raw_code, ip):
    cfg = current_app.config
    db = get_db()

    cust = db.execute("SELECT blocked FROM customers WHERE id=?", (customer_id,)).fetchone()
    if cust is None or cust["blocked"]:
        raise RedeemError("This account is not allowed to redeem codes. Contact the factory.", 403)

    if is_locked("redeem_fail", customer_id, ip):
        raise RedeemError(f"Too many failed attempts. Try again in {cfg['LOCKOUT_MINUTES']} minutes.", 429)

    if _count(db, "redeem_ok", "-1 day", customer_id=customer_id) >= cfg["DAILY_REDEMPTION_CAP"]:
        log_event("flag_daily_cap", customer_id, ip, "daily redemption cap reached")
        raise RedeemError("Daily redemption limit reached. Try again tomorrow.", 429)

    def fail(msg, detail):
        log_event("redeem_fail", customer_id, ip, detail)
        raise RedeemError(msg, 400)

    generic = "That code is not valid."
    if not codes.is_well_formed(raw_code):
        fail(generic, "malformed")

    h = codes.hash_code(raw_code, cfg["SECRET_KEY"])
    with transaction() as tx:
        # Atomic single-use: only one concurrent request can flip active -> redeemed.
        cur = tx.execute(
            "UPDATE codes SET status='redeemed', redeemed_by=?, redeemed_at=datetime('now') "
            "WHERE code_hash=? AND status='active'",
            (customer_id, h),
        )
        if cur.rowcount == 1:
            row = tx.execute(
                "SELECT c.id, b.points, b.product FROM codes c JOIN batches b ON b.id=c.batch_id "
                "WHERE c.code_hash=?", (h,)).fetchone()
            tx.execute(
                "INSERT INTO ledger(customer_id, delta, reason) VALUES (?,?,?)",
                (customer_id, row["points"], f"Code redeemed: {row['product']} (code #{row['id']})"),
            )
            log_event("redeem_ok", customer_id, ip, f"code #{row['id']} +{row['points']}")
            result = {"points": row["points"], "product": row["product"]}
        else:
            result = None
    if result:
        _check_multi_account(customer_id, ip)
        return result

    # Failure path: find out why (for the owner's log only; the customer gets a vague message).
    row = db.execute(
        "SELECT id, status, redeemed_by FROM codes WHERE code_hash=?", (h,)).fetchone()
    if row is None:
        fail(generic, "unknown code")
    if row["status"] == "redeemed":
        log_event("flag_reuse", customer_id, ip,
                  f"code #{row['id']} already redeemed by customer {row['redeemed_by']}")
        fail("This code has already been used.", f"reuse of code #{row['id']}")
    if row["status"] == "void":
        log_event("flag_void_code", customer_id, ip, f"void code #{row['id']} presented")
        fail(generic, f"void code #{row['id']}")
    fail(generic, f"inactive code #{row['id']}")  # not yet shipped / batch not activated


def _check_multi_account(customer_id, ip):
    """Flag an IP that redeems for many different accounts in 24h."""
    db = get_db()
    n = db.execute(
        "SELECT COUNT(DISTINCT customer_id) n FROM events WHERE kind='redeem_ok' AND ip=? "
        "AND created_at >= datetime('now','-1 day')", (ip,)).fetchone()["n"]
    if n >= 3:
        log_event("flag_multi_account_ip", customer_id, ip, f"{n} accounts redeemed from this IP in 24h")


# ---------------------------------------------------------------- batches
def create_batch(product, points, quantity):
    cfg = current_app.config
    if not (1 <= quantity <= 100_000):
        raise ValueError("Quantity must be between 1 and 100,000.")
    if points < 1:
        raise ValueError("Points must be at least 1.")
    plain = []
    with transaction() as tx:
        bid = tx.execute(
            "INSERT INTO batches(product, points, quantity) VALUES (?,?,?)",
            (product, points, quantity)).lastrowid
        while len(plain) < quantity:
            code = codes.generate_code()
            h = codes.hash_code(code, cfg["SECRET_KEY"])
            try:
                tx.execute("INSERT INTO codes(batch_id, code_hash) VALUES (?,?)", (bid, h))
            except Exception:  # astronomically rare hash collision: just draw again
                continue
            plain.append(codes.pretty(code))
        log_event("admin_batch_create", None, None, f"batch {bid} {product} x{quantity} @{points}pts")
    return bid, plain


def set_batch_status(batch_id, status):
    code_status = {"active": "active", "void": "void"}[status]
    with transaction() as tx:
        b = tx.execute("SELECT status FROM batches WHERE id=?", (batch_id,)).fetchone()
        if b is None:
            raise ValueError("No such batch.")
        if b["status"] == "void":
            raise ValueError("A voided batch cannot be changed.")
        tx.execute("UPDATE batches SET status=? WHERE id=?", (status, batch_id))
        # Never touch codes that were already redeemed.
        tx.execute("UPDATE codes SET status=? WHERE batch_id=? AND status IN ('inactive','active')",
                   (code_status, batch_id))
        log_event(f"admin_batch_{status}", None, None, f"batch {batch_id}")


# ---------------------------------------------------------------- rewards
def claim_reward(customer_id, reward_id, ip=None):
    with transaction() as tx:
        # Stock decrement is conditional, so two buyers cannot take the last item.
        cur = tx.execute("UPDATE rewards SET stock=stock-1 WHERE id=? AND active=1 AND stock>0", (reward_id,))
        if cur.rowcount != 1:
            raise ValueError("That reward is unavailable or out of stock.")
        r = tx.execute("SELECT name, cost FROM rewards WHERE id=?", (reward_id,)).fetchone()
        bal = tx.execute("SELECT COALESCE(SUM(delta),0) b FROM ledger WHERE customer_id=?",
                         (customer_id,)).fetchone()["b"]
        if bal < r["cost"]:
            raise ValueError(f"Not enough points: you have {bal}, need {r['cost']}.")  # rolls back stock
        cid = tx.execute("INSERT INTO claims(customer_id, reward_id, cost) VALUES (?,?,?)",
                         (customer_id, reward_id, r["cost"])).lastrowid
        tx.execute("INSERT INTO ledger(customer_id, delta, reason) VALUES (?,?,?)",
                   (customer_id, -r["cost"], f"Claimed: {r['name']} (claim #{cid})"))
        log_event("claim_create", customer_id, ip, f"claim #{cid}")
    return cid


def set_claim_status(claim_id, status):
    with transaction() as tx:
        # Only pending claims can move on; this also makes cancel-refund idempotent.
        cur = tx.execute("UPDATE claims SET status=? WHERE id=? AND status='pending'", (status, claim_id))
        if cur.rowcount != 1:
            raise ValueError("Claim is not pending.")
        if status == "cancelled":
            c = tx.execute("SELECT customer_id, reward_id, cost FROM claims WHERE id=?", (claim_id,)).fetchone()
            tx.execute("INSERT INTO ledger(customer_id, delta, reason) VALUES (?,?,?)",
                       (c["customer_id"], c["cost"], f"Refund: claim #{claim_id} cancelled"))
            tx.execute("UPDATE rewards SET stock=stock+1 WHERE id=?", (c["reward_id"],))
        log_event(f"admin_claim_{status}", None, None, f"claim #{claim_id}")


def adjust_points(customer_id, delta, reason):
    if delta == 0:
        raise ValueError("Adjustment cannot be zero.")
    with transaction() as tx:
        if tx.execute("SELECT 1 FROM customers WHERE id=?", (customer_id,)).fetchone() is None:
            raise ValueError("No such customer.")
        if balance(customer_id) + delta < 0:
            raise ValueError("Balance cannot go below zero.")
        tx.execute("INSERT INTO ledger(customer_id, delta, reason) VALUES (?,?,?)",
                   (customer_id, delta, f"Admin adjustment: {reason}"))
        log_event("admin_adjust", customer_id, None, f"{delta:+d} {reason}")
