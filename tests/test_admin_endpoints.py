"""Operational endpoints must not be reachable without an admin token."""
from fastapi.testclient import TestClient

import main


PROTECTED = ("/debug", "/test_send", "/check_deadlines")


def test_protected_endpoints_disabled_without_any_secret(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_TOKEN", "")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    client = TestClient(main.app)

    for path in PROTECTED:
        response = client.get(path)
        assert response.status_code == 503
        assert response.json()["detail"] == "admin endpoints disabled"


def test_protected_endpoints_reject_wrong_token(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_TOKEN", "admin-secret")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    client = TestClient(main.app)

    for path in PROTECTED:
        response = client.get(path, headers={"x-admin-token": "wrong"})
        assert response.status_code == 401
        assert response.json()["detail"] == "unauthorized"


def test_debug_requires_token_and_hides_bot_token(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_TOKEN", "admin-secret")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    monkeypatch.setattr(main, "BOT_TOKEN", "super-secret-token")
    client = TestClient(main.app)

    ok = client.get("/debug", headers={"x-admin-token": "admin-secret"})

    assert ok.status_code == 200
    assert ok.json()["bot_token_set"] is True
    assert "super-secret-token" not in ok.text
    assert "bot_token_prefix" not in ok.json()


def test_webhook_secret_is_accepted_when_admin_token_is_unset(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_TOKEN", "")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "webhook-secret")
    monkeypatch.setattr(main, "_dispatch_due_deadlines", lambda hours: 0)
    client = TestClient(main.app)

    debug = client.get("/debug", headers={"x-admin-token": "webhook-secret"})
    dispatch = client.get("/check_deadlines", headers={"x-admin-token": "webhook-secret"})

    assert debug.status_code == 200
    assert dispatch.status_code == 200
    assert dispatch.json() == {"status": "ok", "reminders_sent": 0}
