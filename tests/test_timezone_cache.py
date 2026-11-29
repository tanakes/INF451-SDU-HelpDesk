"""Timezone lookup must be cached and invalidated when staff change it."""
import main


def test_timezone_setting_read_once_and_invalidated(monkeypatch):
    reads = []

    def fake_get_setting(key, default=""):
        reads.append(key)
        return "+03:00"

    monkeypatch.setattr(main, "get_setting", fake_get_setting)
    main._clear_timezone_cache()

    first = main._get_timezone()
    second = main._get_timezone()

    assert first == second
    assert reads == [main.TIMEZONE_SETTING_KEY]

    main._clear_timezone_cache()
    main._get_timezone()
    assert reads == [main.TIMEZONE_SETTING_KEY, main.TIMEZONE_SETTING_KEY]
