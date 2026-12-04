from mato_loop_backend.providers import cache_diagnostics


def test_cache_change_identifies_first_changed_item_without_exposing_text():
    first = {"input": [{"content": "sensitive"}, {"role": "tool", "content": "original"}]}
    scope = object()
    cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first), {"input_tokens": 24000})
    first["input"][1] = {"content": "changed"}
    result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first),
                                       {"input_tokens": 24500, "cached_input_tokens": 1024})
    assert result == {"comparison": "history", "matchingHistoryItems": 1,
                      "previousItemKind": "tool", "currentItemKind": "other",
                      "secondsSincePrevious": 0, "warning": "low-cache-reuse"}


def test_changed_output_limit_still_counts_as_append():
    scope = object()
    cache_diagnostics.observe(scope, cache_diagnostics.fingerprint({"messages": [{"role": "user"}], "max_tokens": 900}), {})
    result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(
        {"messages": [{"role": "user"}, {"role": "assistant"}], "max_tokens": 800}), {})
    assert result["comparison"] == "append"
