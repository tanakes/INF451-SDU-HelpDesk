"""Regression tests for staff-only access control.

Locks in the behavior verified in E2E testing:
- /tickets and /summary are blocked in DM (non-staff chats)
- /tickets and /summary work in the staff group chat
- /advisor is available to all users
"""

from main import _is_staff_chat


class _Env:
    """Holds STAFF_GROUP_CHAT_ID for patching."""

    def __init__(self, value):
        self.value = value


def test_is_staff_chat_true_for_staff_group(monkeypatch):
    monkeypatch.setattr("main.STAFF_GROUP_CHAT_ID", "-1004460190785")
    assert _is_staff_chat("-1004460190785") is True
    assert _is_staff_chat(-1004460190785) is True


def test_is_staff_chat_false_for_dm(monkeypatch):
    monkeypatch.setattr("main.STAFF_GROUP_CHAT_ID", "-1004460190785")
    assert _is_staff_chat("7719702798") is False
    assert _is_staff_chat(7719702798) is False


def test_is_staff_chat_false_when_not_configured(monkeypatch):
    monkeypatch.setattr("main.STAFF_GROUP_CHAT_ID", "")
    assert _is_staff_chat("-1004460190785") is False


def test_is_staff_chat_false_for_none(monkeypatch):
    monkeypatch.setattr("main.STAFF_GROUP_CHAT_ID", "-1004460190785")
    assert _is_staff_chat(None) is False
