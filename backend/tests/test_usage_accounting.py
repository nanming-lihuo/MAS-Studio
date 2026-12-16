from mas.telemetry import run_metrics, settled_tokens, usage


def test_teleai_report_reconciles_confirmed_usage_and_uncertain_reservations():
    # Aggregated counters from the 12/15 demo, with no prompts or project data.
    calls = [
        {"data": {"protocol": "anthropic", "usage_known": True, "usage": {
            "input_tokens": 87787, "output_tokens": 19904,
            "cache_read_input_tokens": 107776,
            "prompt_tokens_details": {"cached_tokens": 107776},
        }, "reservation_tokens": 1267516}},
        {"data": {"usage_known": False, "reservation_tokens": 28503}},
        {"data": {"usage_known": False, "usage": {"input_tokens": 50},
                  "reservation_tokens": 10636}},
    ]
    result = usage(calls)
    assert result["actual_tokens"] == 107691
    assert result["cached_input_tokens"] == result["separate_cache_read_tokens"] == 107776
    assert result["reserved_tokens"] == 39139
    assert result["unknown_calls"] == 2
    assert result["budget_tokens"] == 146830
    historical, _ = run_metrics(None, {"data": {"tokens_charged": 150000}}, [], calls)
    assert historical["budget_tokens"] == 150000
    assert historical["actual_tokens"] == result["actual_tokens"]


def test_cache_subsets_and_separate_cache_counters_are_not_added_to_totals():
    rows = [
        ("anthropic", {"input_tokens": 11, "output_tokens": 4,
                       "cache_creation_input_tokens": 20, "cache_read_input_tokens": 9,
                       "total_tokens": 44}),
        ("responses", {"input_tokens": 30, "output_tokens": 7, "total_tokens": 37,
                       "input_tokens_details": {"cached_tokens": 8}}),
        ("gemini", {"promptTokenCount": 20, "candidatesTokenCount": 2,
                    "thoughtsTokenCount": 8, "totalTokenCount": 30, "cachedContentTokenCount": 12}),
    ]
    result = usage([{"data": {"usage_known": True, "protocol": p, "usage": u}}
                    for p, u in rows])
    assert result["actual_tokens"] == 82
    assert result["actual_tokens"] == sum(settled_tokens(p, u) for p, u in rows)
    assert result["cache_write_tokens"] == 20
    assert result["separate_cache_read_tokens"] == 9
    assert result["cached_input_tokens"] == 29
    assert result["reasoning_tokens"] == 8


def test_missing_or_partial_usage_is_not_a_confirmed_zero():
    assert settled_tokens("anthropic", {"input_tokens": 4}) is None
    assert settled_tokens("anthropic", {"input_tokens": 4, "output_tokens": False}) is None
    assert settled_tokens("anthropic", {"input_tokens": 0, "output_tokens": 0}) == 0
    result = usage([
        {"data": {"usage_known": True, "usage": {}, "reservation_tokens": 45,
                  "reservation_released": 45}},
        {"data": {"usage_known": False}},
        {"data": {"usage_known": True, "usage": {"input_tokens": 8, "output_tokens": 3}}},
    ])
    assert result["unknown_calls"] == result["missing_reservations"] == 1
    assert result["actual_tokens"] == result["budget_tokens"] == 11
    assert result["reserved_tokens"] == 0
