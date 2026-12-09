import pytest

from services.telegram_bot.stocks.quotes import ProviderCooldownError, _TTLCache


def test_cache_uses_stale_value_and_skips_retry_during_failure_cooldown():
    cache = _TTLCache(ttl_seconds=0, failure_cooldown_seconds=60)
    assert cache.get_or_fetch("endpoint", lambda: "latest") == "latest"

    calls = 0

    def unavailable():
        nonlocal calls
        calls += 1
        raise ConnectionError("provider unavailable")

    assert cache.get_or_fetch("endpoint", unavailable) == "latest"
    assert cache.get_or_fetch("endpoint", unavailable) == "latest"
    assert calls == 1


def test_cache_skips_new_network_request_after_failure_without_stale_value():
    cache = _TTLCache(ttl_seconds=60, failure_cooldown_seconds=60)

    def unavailable():
        raise ConnectionError("provider unavailable")

    with pytest.raises(ConnectionError):
        cache.get_or_fetch("endpoint", unavailable)
    with pytest.raises(ProviderCooldownError):
        cache.get_or_fetch("endpoint", unavailable)


def test_old_entries_are_dropped_so_daily_keys_do_not_pile_up(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("services.telegram_bot.stocks.quotes.time.monotonic", lambda: clock[0])
    cache = _TTLCache(ttl_seconds=60, failure_cooldown_seconds=60, stale_keep_seconds=3600)
    cache.get_or_fetch("zt_pool:2026-12-08", lambda: "old")
    clock[0] = 1800.0
    cache.get_or_fetch("zt_pool:2026-12-09", lambda: "mid")
    assert set(cache._store) == {"zt_pool:2026-12-08", "zt_pool:2026-12-09"}   # 장애 대비로 한동안 남긴다
    clock[0] = 3700.0
    cache.get_or_fetch("zt_pool:2026-12-10", lambda: "new")
    assert set(cache._store) == {"zt_pool:2026-12-09", "zt_pool:2026-12-10"}
