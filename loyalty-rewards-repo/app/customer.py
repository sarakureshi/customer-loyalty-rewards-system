import re
from functools import wraps

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import services
from .db import balance, get_db, log_event

bp = Blueprint("customer", __name__)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def client_ip():
    # With TRUST_PROXY set, ProxyFix has already put the real client IP in remote_addr.
    return request.remote_addr or "unknown"


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        cid = session.get("customer_id")
        if not cid:
            return redirect(url_for("customer.login"))
        g.customer = get_db().execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
        if g.customer is None:
            session.clear()
            return redirect(url_for("customer.login"))
        return view(*a, **kw)
    return wrapped


@bp.route("/")
def home():
    return render_template("home.html")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        if not EMAIL_RE.match(email):
            flash("Enter a valid email address.", "error")
        elif len(pw) < 8:
            flash("Password must be at least 8 characters.", "error")
        else:
            db = get_db()
            if db.execute("SELECT 1 FROM customers WHERE email=?", (email,)).fetchone():
                flash("That email is already registered.", "error")
            else:
                cid = db.execute("INSERT INTO customers(email, password_hash) VALUES (?,?)",
                                 (email, generate_password_hash(pw))).lastrowid
                log_event("register", cid, client_ip())
                session.clear()
                session["customer_id"] = cid
                return redirect(url_for("customer.redeem"))
    return render_template("register.html")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        ip = client_ip()
        if services.is_locked("login_fail", ip=ip):
            flash("Too many failed logins. Try again later.", "error")
            return render_template("login.html"), 429
        row = get_db().execute("SELECT * FROM customers WHERE email=?", (email,)).fetchone()
        if row and check_password_hash(row["password_hash"], pw):
            session.clear()
            session["customer_id"] = row["id"]
            return redirect(url_for("customer.redeem"))
        log_event("login_fail", row["id"] if row else None, ip, email[:80])
        flash("Wrong email or password.", "error")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("customer.home"))


@bp.route("/redeem", methods=["GET", "POST"])
@login_required
def redeem():
    status = 200
    if request.method == "POST":
        try:
            res = services.redeem_code(g.customer["id"], request.form.get("code", ""), client_ip())
            flash(f"+{res['points']} points for your {res['product']}!", "ok")
            return redirect(url_for("customer.redeem"))
        except services.RedeemError as e:
            flash(e.message, "error")
            status = e.status
    return render_template("redeem.html", balance=balance(g.customer["id"])), status


@bp.route("/rewards")
@login_required
def rewards():
    rows = get_db().execute("SELECT * FROM rewards WHERE active=1 ORDER BY cost").fetchall()
    return render_template("rewards.html", rewards=rows, balance=balance(g.customer["id"]))


@bp.route("/rewards/<int:rid>/claim", methods=["POST"])
@login_required
def claim(rid):
    try:
        services.claim_reward(g.customer["id"], rid, client_ip())
        flash("Reward claimed! The factory will contact you to deliver it.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("customer.rewards"))


@bp.route("/history")
@login_required
def history():
    db = get_db()
    cid = g.customer["id"]
    ledger = db.execute("SELECT * FROM ledger WHERE customer_id=? ORDER BY id DESC LIMIT 100", (cid,)).fetchall()
    claims = db.execute(
        "SELECT c.*, r.name FROM claims c JOIN rewards r ON r.id=c.reward_id "
        "WHERE c.customer_id=? ORDER BY c.id DESC", (cid,)).fetchall()
    return render_template("history.html", ledger=ledger, claims=claims, balance=balance(cid))
