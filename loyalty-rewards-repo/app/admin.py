import csv
import io
from functools import wraps

from flask import (Blueprint, Response, current_app, flash, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash

from . import services
from .db import balance, get_db, log_event
from .customer import client_ip

bp = Blueprint("admin", __name__)


def admin_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not session.get("is_admin"):
            return redirect(url_for("admin.login"))
        return view(*a, **kw)
    return wrapped


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip = client_ip()
        if services.is_locked("admin_login_fail", ip=ip):
            flash("Too many failed attempts. Try again later.", "error")
            return render_template("admin/login.html"), 429
        if check_password_hash(current_app.config["ADMIN_PASSWORD_HASH"], request.form.get("password", "")):
            session.clear()
            session["is_admin"] = True
            log_event("admin_login", None, ip)
            return redirect(url_for("admin.dashboard"))
        log_event("admin_login_fail", None, ip)
        flash("Wrong password.", "error")
    return render_template("admin/login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("admin.login"))


@bp.route("/")
@admin_required
def dashboard():
    db = get_db()
    one = lambda sql, *a: db.execute(sql, a).fetchone()[0]
    stats = {
        "codes_total": one("SELECT COUNT(*) FROM codes"),
        "codes_active": one("SELECT COUNT(*) FROM codes WHERE status='active'"),
        "codes_redeemed": one("SELECT COUNT(*) FROM codes WHERE status='redeemed'"),
        "codes_void": one("SELECT COUNT(*) FROM codes WHERE status='void'"),
        "customers": one("SELECT COUNT(*) FROM customers"),
        "points_issued": one("SELECT COALESCE(SUM(delta),0) FROM ledger WHERE delta>0 AND reason LIKE 'Code redeemed%'"),
        "points_spent": one("SELECT COALESCE(-SUM(delta),0) FROM ledger WHERE reason LIKE 'Claimed:%'"),
        "points_outstanding": one("SELECT COALESCE(SUM(delta),0) FROM ledger"),
        "claims_pending": one("SELECT COUNT(*) FROM claims WHERE status='pending'"),
        "redeems_24h": one("SELECT COUNT(*) FROM events WHERE kind='redeem_ok' AND created_at >= datetime('now','-1 day')"),
        "fails_24h": one("SELECT COUNT(*) FROM events WHERE kind='redeem_fail' AND created_at >= datetime('now','-1 day')"),
        "flags_7d": one("SELECT COUNT(*) FROM events WHERE kind LIKE 'flag_%' AND created_at >= datetime('now','-7 days')"),
    }
    daily = db.execute(
        "SELECT date(created_at) d, COUNT(*) n FROM events WHERE kind='redeem_ok' "
        "AND created_at >= datetime('now','-14 days') GROUP BY d ORDER BY d").fetchall()
    flags = db.execute(
        "SELECT e.*, c.email FROM events e LEFT JOIN customers c ON c.id=e.customer_id "
        "WHERE e.kind LIKE 'flag_%' ORDER BY e.id DESC LIMIT 10").fetchall()
    return render_template("admin/dashboard.html", s=stats, daily=daily, flags=flags)


# ------------------------------------------------------------- batches
@bp.route("/batches", methods=["GET", "POST"])
@admin_required
def batches():
    if request.method == "POST":
        try:
            product = request.form.get("product", "").strip()
            if not product:
                raise ValueError("Product name is required.")
            bid, plain = services.create_batch(
                product, int(request.form.get("points", "")), int(request.form.get("quantity", "")))
        except ValueError as e:
            flash(str(e) if str(e) and "invalid literal" not in str(e) else "Points and quantity must be whole numbers.", "error")
        else:
            # One-time delivery of plaintext codes. They are not stored anywhere readable.
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["code", "product", "points", "batch_id"])
            for c in plain:
                w.writerow([c, product, request.form["points"], bid])
            return Response(buf.getvalue(), mimetype="text/csv", headers={
                "Content-Disposition": f"attachment; filename=batch-{bid}-codes.csv"})
    rows = get_db().execute(
        "SELECT b.*, "
        "SUM(c.status='redeemed') redeemed, SUM(c.status='active') active, SUM(c.status='inactive') inactive, "
        "SUM(c.status='void') void FROM batches b LEFT JOIN codes c ON c.batch_id=b.id "
        "GROUP BY b.id ORDER BY b.id DESC").fetchall()
    return render_template("admin/batches.html", batches=rows)


@bp.route("/batches/<int:bid>/<action>", methods=["POST"])
@admin_required
def batch_action(bid, action):
    if action not in ("active", "void"):
        return ("Unknown action", 404)
    try:
        services.set_batch_status(bid, action)
        flash(f"Batch {bid} is now {action}.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("admin.batches"))


# ------------------------------------------------------------- rewards
@bp.route("/rewards", methods=["GET", "POST"])
@admin_required
def rewards():
    db = get_db()
    if request.method == "POST":
        try:
            name, cost, stock = request.form["name"].strip(), int(request.form["cost"]), int(request.form["stock"])
            if not name or cost < 1 or stock < 0:
                raise ValueError
            rid = request.form.get("id")
            if rid:
                db.execute("UPDATE rewards SET name=?, cost=?, stock=?, active=? WHERE id=?",
                           (name, cost, stock, 1 if request.form.get("active") else 0, int(rid)))
            else:
                db.execute("INSERT INTO rewards(name, cost, stock) VALUES (?,?,?)", (name, cost, stock))
            log_event("admin_reward_save", None, None, name)
            flash("Reward saved.", "ok")
        except (ValueError, KeyError):
            flash("Name, a positive cost and a non-negative stock are required.", "error")
        return redirect(url_for("admin.rewards"))
    return render_template("admin/rewards.html", rewards=db.execute("SELECT * FROM rewards ORDER BY id").fetchall())


# ------------------------------------------------------------- claims
@bp.route("/claims")
@admin_required
def claims():
    status = request.args.get("status", "pending")
    sql = ("SELECT c.*, r.name, u.email FROM claims c JOIN rewards r ON r.id=c.reward_id "
           "JOIN customers u ON u.id=c.customer_id ")
    args = []
    if status in ("pending", "fulfilled", "cancelled"):
        sql += "WHERE c.status=? "
        args.append(status)
    rows = get_db().execute(sql + "ORDER BY c.id DESC LIMIT 200", args).fetchall()
    return render_template("admin/claims.html", claims=rows, status=status)


@bp.route("/claims/<int:cid>/<action>", methods=["POST"])
@admin_required
def claim_action(cid, action):
    status = {"fulfil": "fulfilled", "cancel": "cancelled"}.get(action)
    if not status:
        return ("Unknown action", 404)
    try:
        services.set_claim_status(cid, status)
        flash(f"Claim #{cid} marked {status}.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("admin.claims"))


# ------------------------------------------------------------- customers
@bp.route("/customers")
@admin_required
def customers():
    q = request.args.get("q", "").strip().lower()
    rows = get_db().execute(
        "SELECT u.*, COALESCE((SELECT SUM(delta) FROM ledger WHERE customer_id=u.id),0) bal, "
        "(SELECT COUNT(*) FROM codes WHERE redeemed_by=u.id) n_codes "
        "FROM customers u WHERE email LIKE ? ORDER BY u.id DESC LIMIT 200", (f"%{q}%",)).fetchall()
    return render_template("admin/customers.html", customers=rows, q=q)


@bp.route("/customers/<int:cid>", methods=["GET", "POST"])
@admin_required
def customer(cid):
    db = get_db()
    u = db.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    if u is None:
        return ("Not found", 404)
    if request.method == "POST":
        act = request.form.get("action")
        try:
            if act == "block":
                blocked = 1 if request.form.get("blocked") == "1" else 0
                db.execute("UPDATE customers SET blocked=? WHERE id=?", (blocked, cid))
                log_event("admin_block" if blocked else "admin_unblock", cid)
                flash("Customer blocked." if blocked else "Customer unblocked.", "ok")
            elif act == "adjust":
                services.adjust_points(cid, int(request.form["delta"]), request.form.get("reason", "").strip() or "no reason given")
                flash("Points adjusted.", "ok")
        except (ValueError, KeyError) as e:
            flash(str(e) if "literal" not in str(e) else "Enter a whole number.", "error")
        return redirect(url_for("admin.customer", cid=cid))
    ledger = db.execute("SELECT * FROM ledger WHERE customer_id=? ORDER BY id DESC LIMIT 100", (cid,)).fetchall()
    evs = db.execute("SELECT * FROM events WHERE customer_id=? ORDER BY id DESC LIMIT 50", (cid,)).fetchall()
    return render_template("admin/customer.html", u=u, ledger=ledger, events=evs, balance=balance(cid))


# ------------------------------------------------------------- monitoring
@bp.route("/events")
@admin_required
def events():
    kind = request.args.get("kind", "flags")
    sql = "SELECT e.*, c.email FROM events e LEFT JOIN customers c ON c.id=e.customer_id "
    args = []
    if kind == "flags":
        sql += "WHERE e.kind LIKE 'flag_%' "
    elif kind == "fails":
        sql += "WHERE e.kind='redeem_fail' "
    elif kind == "admin":
        sql += "WHERE e.kind LIKE 'admin_%' "
    rows = get_db().execute(sql + "ORDER BY e.id DESC LIMIT 300", args).fetchall()
    return render_template("admin/events.html", events=rows, kind=kind)
