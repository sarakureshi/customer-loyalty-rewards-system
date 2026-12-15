import os
import secrets

from flask import Flask, abort, request, session
from werkzeug.security import generate_password_hash

from . import db


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-insecure-key"),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", "admin"),
        DATABASE=os.environ.get("DATABASE", os.path.join(app.instance_path, "loyalty.db")),
        MAX_FAILED_ATTEMPTS=int(os.environ.get("MAX_FAILED_ATTEMPTS", 5)),
        LOCKOUT_MINUTES=int(os.environ.get("LOCKOUT_MINUTES", 15)),
        DAILY_REDEMPTION_CAP=int(os.environ.get("DAILY_REDEMPTION_CAP", 20)),
        # Number of reverse proxies in front of the app (0 = none). Needed so per-IP limits
        # see the real client IP and not the proxy's. Only set it if a proxy really sets X-Forwarded-For.
        TRUST_PROXY=int(os.environ.get("TRUST_PROXY", 0)),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)
    if not app.config["DATABASE"] == ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(app.config["DATABASE"])), exist_ok=True)
    if app.config["SECRET_KEY"] == "dev-only-insecure-key" and not app.debug and not app.testing:
        app.logger.warning("SECRET_KEY is the insecure default. Set it in .env before real use.")
    if app.config["TRUST_PROXY"]:
        from werkzeug.middleware.proxy_fix import ProxyFix
        n = app.config["TRUST_PROXY"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n)
    app.config["ADMIN_PASSWORD_HASH"] = generate_password_hash(app.config["ADMIN_PASSWORD"])

    app.teardown_appcontext(db.close_db)
    with app.app_context():
        db.init_db()

    # ---- CSRF: every POST must carry the per-session token
    def csrf_token():
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_urlsafe(32)
        return session["_csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            sent = request.form.get("_csrf", "")
            if not sent or not secrets.compare_digest(sent, session.get("_csrf", "")):
                abort(400, "Invalid or missing CSRF token")

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    from . import customer, admin
    app.register_blueprint(customer.bp)
    app.register_blueprint(admin.bp, url_prefix="/admin")
    return app
