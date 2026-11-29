"""Readiness endpoint must answer both browsers and HEAD-based monitors."""
from fastapi.testclient import TestClient

import main


def test_health_get_and_head_are_public():
    client = TestClient(main.app)

    get_response = client.get("/health")
    head_response = client.head("/health")

    assert get_response.status_code == 200
    assert get_response.json() == {"status": "ok", "service": "sdu-helpdesk-bot"}
    assert head_response.status_code == 200
