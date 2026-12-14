"""A single dropped connection must not lose the bot's answer."""
from __future__ import annotations

import main


class FakeResponse:
    def __init__(self, ok: bool, status: int = 200):
        self._ok = ok
        self.status_code = status
        self.text = "rejected"

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            request = httpx.Request("POST", "https://api.telegram.org/botX/sendMessage")
            raise httpx.HTTPStatusError("bad", request=request, response=self)

    def json(self):
        return {"ok": self._ok}


def test_transient_network_error_is_retried(monkeypatch):
    calls = []

    def flaky_post(url, **kwargs):
        calls.append(kwargs.get("json"))
        if len(calls) == 1:
            raise OSError(101, "Network is unreachable")
        return FakeResponse(True)

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main.httpx, "post", flaky_post)
    monkeypatch.setattr(main, "SEND_RETRY_DELAY", 0.0)

    result = main._send_message(123, "hello")

    assert result["success"]
    assert len(calls) == 2


def test_a_rejected_request_is_not_retried(monkeypatch):
    calls = []

    def refusing_post(url, **kwargs):
        calls.append(kwargs.get("json"))
        return FakeResponse(False, status=400)

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main.httpx, "post", refusing_post)
    monkeypatch.setattr(main, "SEND_RETRY_DELAY", 0.0)

    result = main._send_message(123, "hello")

    assert not result["success"]
    assert len(calls) == 1


def test_transient_error_classification():
    assert main._is_transient_send_error("[Errno 101] Network is unreachable")
    assert main._is_transient_send_error("HTTP 503: Service Unavailable")
    assert not main._is_transient_send_error("HTTP 400: Bad Request: chat not found")
