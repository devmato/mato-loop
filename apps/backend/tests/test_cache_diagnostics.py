from mato_loop_backend.providers import cache_diagnostics


def test_repeated_call_ids_identify_the_changed_occurrence():
    scope = object()
    rows = []
    for name in ("read", "glob"):
        rows.extend([{"role": "assistant", "tool_calls": [{"id": "same", "name": name}]},
                     {"role": "tool", "tool_call_id": "same", "source_message_id": name + "-result", "content": "ok"}])
    sources = cache_diagnostics.tool_sources(rows)
    for text in ("ok", "changed"):
        rows[1]["content"] = text
        result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint({"messages": rows}, sources), {})
    assert result["firstDifference"]["current"] == {"toolName": "read", "messageId": "read-result", "characters": 7}


def test_cache_change_identifies_first_changed_item_without_exposing_text():
    first = {"messages": [{"content": "sensitive"}, {"role": "tool", "tool_call_id": "a", "content": "original"}]}
    scope = object()
    request_ref = {"runId": "previous", "modelRequest": 4}
    source = {"messageId": "result", "toolName": "read"}
    cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first, {("a", 1): source}),
                              {"input_tokens": 24000}, request_ref=request_ref)
    first["messages"][1]["content"] = "short"
    preview = {**source, "representation": "preview", "reason": "output-budget"}
    result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(first, {("a", 1): preview}),
                                       {"input_tokens": 24500, "cached_input_tokens": 1024})
    assert (result["previousRequest"], result["prefixChanged"], result["firstDifference"]) == (
        request_ref, True, {"section": "history", "position": 2,
                            "previous": {**source, "characters": 8}, "current": {**preview, "characters": 5}},
    )


def test_assistant_difference_distinguishes_key_order_without_logging_provider_fields():
    scope = object()

    def compare(**details):
        message = {"role": "assistant", "reasoning_details": [details], "private-key": "secret"}
        fingerprint = cache_diagnostics.fingerprint({"messages": [message]})
        return cache_diagnostics.observe(scope, fingerprint, {}).get("firstDifference")

    compare(id="one", data="value")
    location = {"section": "history", "position": 1}
    assert compare(data="value", id="one") == {**location, "changedFields": [], "keyOrderOnly": True}
    assert compare(data="changed", id="one") == {**location, "changedFields": ["reasoning_details"], "keyOrderOnly": False}


def test_changed_output_limit_still_counts_as_append():
    scope = object()
    cache_diagnostics.observe(scope, cache_diagnostics.fingerprint({"messages": [{"role": "user"}], "max_tokens": 900}),
                              {"input_tokens": 24000})
    result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(
        {"messages": [{"role": "user"}, {"role": "assistant"}], "max_tokens": 800}),
        {"input_tokens": 24500, "cached_input_tokens": 1024})
    assert (result["comparison"], result["warning"], result["prefixChanged"]) == ("append", "low-cache-reuse", False)
    assert (result["inputTokenDelta"], result["uncachedBeyondGrowthTokens"]) == (500, 22976)


def test_enabling_diagnostics_does_not_infer_field_changes_from_a_minimal_sample():
    scope = object()
    for details in (False, True):
        body = {"messages": [{"role": "assistant", "content": str(details)}]}
        result = cache_diagnostics.observe(scope, cache_diagnostics.fingerprint(body, details=details), {})
    assert result["firstDifference"] == {"section": "history", "position": 1}


def test_committed_checkpoint_after_cancel_is_not_a_replay_warning():
    scope = object()
    before = cache_diagnostics.fingerprint({'input': [{'role': 'developer', 'content': 'before'}]})
    after = cache_diagnostics.fingerprint({'input': [{'role': 'developer', 'content': 'after'}]})
    cache_diagnostics.observe(scope, before, {'input_tokens': 234183}, checkpoint='old')
    # No completed chat sample for the cancelled turn. The next chat sees its new checkpoint.
    result = cache_diagnostics.observe(scope, after, {'input_tokens': 96474, 'cached_input_tokens': 18084}, checkpoint='new')
    warm = cache_diagnostics.observe(scope, after, {'input_tokens': 96474}, checkpoint='new')
    assert (result['comparison'], result.get('warning'), warm['comparison']) == ('compaction', None, 'append')


def test_media_rotation_and_turn_removal_use_host_evidence_not_role_changes():
    scope = object()
    image = {"role": "user", "content": [{"type": "input_image", "image_url": "private"}]}
    reasoning = {"type": "reasoning", "encrypted_content": "opaque"}

    def observe(item, turn, **kwargs):
        return cache_diagnostics.observe(scope, cache_diagnostics.fingerprint({"input": [item]}), {},
                                         messages=[{"role": "user", "source_message_id": turn}], **kwargs)

    observe(image, "one")
    rotation = observe(reasoning, "one", evicted=4)
    branch = observe(image, "two")
    switched = observe(image, "two", destination={"modelConfigId": "other"})
    assert (rotation["reason"], rotation["mediaEvictedCount"], branch["reason"], switched) == (
        "media-eviction", 4, "turn-not-retained", {"comparison": "destination-changed", "cacheReadStatus": "missing"},
    )
