"""The webhook watchdog: a 403 blocked queue must be dropped, a healthy one kept."""
import main


def test_healthy_webhook_is_left_alone():
    info = {"ok": True, "result": {"pending_update_count": 0}}

    assert not main._webhook_needs_reset(info)


def test_one_pending_update_does_not_trigger_a_drop():
    info = {"ok": True, "result": {"pending_update_count": 2, "last_error_message": "Wrong response from the webhook: 403 Forbidden"}}

    assert not main._webhook_needs_reset(info)


def test_blocked_queue_with_403_is_reset():
    info = {
        "ok": True,
        "result": {
            "pending_update_count": 8,
            "last_error_message": "Wrong response from the webhook: 403 Forbidden",
        },
    }

    assert main._webhook_needs_reset(info)


def test_auth_errors_do_not_drop_student_messages():
    info = {
        "ok": True,
        "result": {
            "pending_update_count": 9,
            "last_error_message": "Wrong response from the webhook: 401 Unauthorized",
        },
    }

    assert not main._webhook_needs_reset(info)


def test_malformed_info_is_ignored():
    assert not main._webhook_needs_reset({})
    assert not main._webhook_needs_reset({"result": {"pending_update_count": "many"}})
