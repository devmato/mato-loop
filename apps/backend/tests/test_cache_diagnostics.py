from mato_loop_backend.providers import cache_diagnostics


def test_cache_change_identifies_first_changed_item_without_exposing_text():
    first = {"messages": [{"content": "sensitive"}, {"role": "tool", "tool_call_id": "a", "content": "original"}]}
    scope = object()
    request_ref = {"runId": "previous", "modelRequest": 4}
    source = {"messageId": "result", "toolName": "read"}
    cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first, {"a": source}),
                              {"input_tokens": 24000}, request_ref=request_ref)
    first["messages"][1]["content"] = "short"
    preview = {**source, "representation": "preview", "reason": "output-budget"}
    result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first, {"a": preview}),
                                       {"input_tokens": 24500, "cached_input_tokens": 1024})
    assert (result["previousRequest"], result["prefixChanged"], result["firstDifference"]) == (
        request_ref, True, {"section": "history", "position": 2,
                            "previous": {**source, "characters": 8}, "current": {**preview, "characters": 5}},
    )


def test_changed_output_limit_still_counts_as_append():
    scope = object()
    cache_diagnostics.observe(scope, cache_diagnostics.fingerprint({"messages": [{"role": "user"}], "max_tokens": 900}),
                              {"input_tokens": 24000})
    result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(
        {"messages": [{"role": "user"}, {"role": "assistant"}], "max_tokens": 800}),
        {"input_tokens": 24500, "cached_input_tokens": 1024})
    assert (result["comparison"], result["warning"], result["prefixChanged"]) == ("append", "low-cache-reuse", False)
