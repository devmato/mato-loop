from mato_loop_backend.providers import cache_diagnostics


def test_cache_change_identifies_first_changed_item_without_exposing_text():
    first = {"input": [{"content": "sensitive"}, {"content": "original"}]}
    scope = object()
    cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first), {"input_tokens": 24000})
    first["input"][1] = {"content": "changed"}
    result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first),
                                       {"input_tokens": 24500, "cached_input_tokens": 1024})
    assert result == {"comparison": "history", "matchingHistoryItems": 1,
                      "secondsSincePrevious": 0, "warning": "low-cache-reuse"}
