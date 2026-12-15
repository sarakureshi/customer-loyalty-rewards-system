import csv
import io

import pytest

from app import create_app, services
from app.db import get_db


@pytest.fixture
def app(tmp_path):
    return create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test.db"),
        "SECRET_KEY": "test-secret",
        "ADMIN_PASSWORD": "admin-pw",
        "MAX_FAILED_ATTEMPTS": 5,
        "LOCKOUT_MINUTES": 15,
        "DAILY_REDEMPTION_CAP": 20,
    })


@pytest.fixture
def ctx(app):
    with app.app_context():
        yield app


def make_customer(email="a@example.com"):
    return get_db().execute("INSERT INTO customers(email, password_hash) VALUES (?, 'x')", (email,)).lastrowid


def make_batch(qty=3, points=10, activate=True):
    bid, plain = services.create_batch("Widgets", points, qty)
    if activate:
        services.set_batch_status(bid, "active")
    return bid, plain


def csrf(client):
    client.get("/login")
    with client.session_transaction() as s:
        return s["_csrf"]


def post(client, url, data=None):
    data = dict(data or {})
    data["_csrf"] = csrf(client)
    return client.post(url, data=data)


def admin_login(client):
    return post(client, "/admin/login", {"password": "admin-pw"})


def register(client, email="u@example.com", pw="password123"):
    return post(client, "/register", {"email": email, "password": pw})
