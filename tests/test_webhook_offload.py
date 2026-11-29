"""Webhook processing must not block the async event loop."""
import threading

import anyio
from fastapi import Response

import main


def test_webhook_processes_in_worker_thread(monkeypatch):
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    workers = []

    def fake_process(data):
        workers.append(threading.current_thread())
        return Response(status_code=200)

    monkeypatch.setattr(main, "_process_webhook", fake_process)

    class FakeRequest:
        async def json(self):
            return {"update_id": 1}

    async def call_webhook():
        return await main.webhook(FakeRequest())

    response = anyio.run(call_webhook)

    assert response.status_code == 200
    assert workers
    assert workers[0] is not threading.current_thread()
