"""SDK-only metering (sx.meter) against a mock httpx transport."""
from __future__ import annotations

import json

import httpx
import pytest

from silvanexum import BudgetExceededError, Silvanexum, usage_from_response

BASE = "https://api.test"


def make_client(handler) -> Silvanexum:
    transport = httpx.MockTransport(handler)
    return Silvanexum(api_key="sx_test_123", base_url=BASE, http_client=httpx.Client(transport=transport), max_retries=0)


def test_usage_from_response_normalizes_all_three_providers():
    assert usage_from_response("openai", {"usage": {"prompt_tokens": 900, "completion_tokens": 300, "prompt_tokens_details": {"cached_tokens": 400}}}) == {
        "inputTokens": 900, "outputTokens": 300, "cacheReadTokens": 400, "cacheWriteTokens": 0,
    }
    # Anthropic's input_tokens excludes cache tokens — they're added back.
    assert usage_from_response("anthropic", {"usage": {"input_tokens": 100, "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 500, "output_tokens": 640}}) == {
        "inputTokens": 2600, "outputTokens": 640, "cacheReadTokens": 2000, "cacheWriteTokens": 500,
    }
    # Gemini: thinking tokens bill as output; snake_case (google-genai objects) works too.
    assert usage_from_response("google", {"usage_metadata": {"prompt_token_count": 1500, "candidates_token_count": 400, "thoughts_token_count": 100, "cached_content_token_count": 1000}}) == {
        "inputTokens": 1500, "outputTokens": 500, "cacheReadTokens": 1000, "cacheWriteTokens": 0,
    }


def test_usage_from_response_accepts_sdk_objects():
    class Obj:
        def model_dump(self):
            return {"usage": {"input_tokens": 5, "output_tokens": 7}}

    assert usage_from_response("anthropic", Obj())["outputTokens"] == 7


def test_track_reports_usage_latency_and_attribution():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content or b"{}")))
        return httpx.Response(200, json={"recorded": 1, "costCredits": 0.5})

    sx = make_client(handler)
    with sx.meter.track("google", "gemini-2.5-flash", customer="acme", agent="matcher") as t:
        t.response({"usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 3}})
    path, body = seen[0]
    assert path == "/meter/events"
    ev = body["events"][0]
    assert ev["provider"] == "google" and ev["model"] == "gemini-2.5-flash"
    assert ev["inputTokens"] == 10 and ev["outputTokens"] == 3
    assert ev["customer"] == "acme" and ev["agent"] == "matcher"
    assert ev["status"] == "success" and ev["latencyMs"] >= 0


def test_track_marks_errors_and_never_swallows_the_callers_exception():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"recorded": 1, "costCredits": 0})

    sx = make_client(handler)
    with pytest.raises(RuntimeError), sx.meter.track("openai", "gpt-4o"):
        raise RuntimeError("provider down")
    assert seen[0]["events"][0]["status"] == "error"


def test_reporting_failure_is_logged_not_raised_by_default():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    sx = make_client(handler)
    with sx.meter.track("openai", "gpt-4o") as t:
        t.set_usage(input_tokens=1, output_tokens=1)  # no exception escapes


def test_check_returns_verdict_and_track_check_blocks_before_the_call():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/meter/check":
            return httpx.Response(402, json={"allowed": False, "error": "budget_exceeded", "message": "Budget \"cap\" is exhausted"})
        raise AssertionError("no usage should be reported for a blocked call")

    sx = make_client(handler)
    assert sx.meter.check(customer="acme")["allowed"] is False
    ran = False
    with pytest.raises(BudgetExceededError):
        with sx.meter.track("anthropic", "claude-sonnet-5-5", check=True):
            ran = True
    assert ran is False


def test_gateway_base_urls():
    sx = make_client(lambda r: httpx.Response(200, json={}))
    assert sx.gateway.anthropic_base_url() == f"{BASE}/gateway/anthropic"
    assert sx.gateway.google_base_url() == f"{BASE}/gateway/google"
    assert sx.gateway.nvidia_base_url() == f"{BASE}/gateway/nvidia/v1"
    assert sx.gateway.nim_base_url() == f"{BASE}/gateway/nim/v1"


def test_usage_from_response_reads_nvidia_nim_like_openai():
    response = {"usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500}}
    expected = {"inputTokens": 1000, "outputTokens": 500, "cacheReadTokens": 0, "cacheWriteTokens": 0}
    assert usage_from_response("nvidia", response) == expected
    assert usage_from_response("nim", response) == expected


def test_reserve_and_release():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content or b"{}")))
        if request.url.path == "/meter/release":
            return httpx.Response(200, json={"released": True})
        return httpx.Response(200, json={"allowed": True, "reservationId": "r-1", "heldCredits": 0.4})

    sx = make_client(handler)
    held = sx.meter.reserve(customer="acme", provider="openai", model="gpt-4o", input_tokens=1000, max_output_tokens=500)
    assert held["reservationId"] == "r-1"
    path, body = seen[0]
    assert path == "/meter/check"
    assert body == {"reserve": True, "customer": "acme", "provider": "openai", "model": "gpt-4o", "inputTokens": 1000, "maxOutputTokens": 500}
    assert sx.meter.release("r-1") == {"released": True}
    assert seen[1] == ("/meter/release", {"reservationId": "r-1"})


def test_track_with_reserve_settles_the_hold():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content or b"{}")))
        if request.url.path == "/meter/check":
            return httpx.Response(200, json={"allowed": True, "reservationId": "r-2"})
        return httpx.Response(200, json={"recorded": 1, "costCredits": 0.1})

    sx = make_client(handler)
    with sx.meter.track("openai", "gpt-4o", customer="acme", reserve={"input_tokens": 100, "max_output_tokens": 200}) as t:
        t.set_usage(input_tokens=90, output_tokens=40)
    assert seen[0][1]["reserve"] is True and seen[0][1]["maxOutputTokens"] == 200 and seen[0][1]["model"] == "gpt-4o"
    assert seen[1][1]["events"][0]["reservationId"] == "r-2"


def test_track_with_reserve_raises_before_the_call_when_it_does_not_fit():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"allowed": False, "error": "budget_exceeded", "message": "no room"})

    sx = make_client(handler)
    ran = False
    with pytest.raises(BudgetExceededError):
        with sx.meter.track("openai", "gpt-4o", reserve={"projected_credits": 5}):
            ran = True
    assert ran is False


def test_gateway_prices():
    seen = []
    price = {"id": "p-1", "provider": "other", "model": "llama-*", "inputUsdPer1M": 0, "outputUsdPer1M": 0, "cachedInputUsdPer1M": None, "gpuHourUsd": 1.2, "updatedAt": "x"}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content or b"{}")))
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"price": price, "prices": [price]})

    sx = make_client(handler)
    assert sx.gateway.set_price("llama-*", provider="other", gpu_hour_usd=1.2)["price"]["id"] == "p-1"
    assert seen[0] == ("PUT", "/gateway/prices", {"provider": "other", "model": "llama-*", "inputUsdPer1M": 0, "outputUsdPer1M": 0, "gpuHourUsd": 1.2})
    assert len(sx.gateway.prices()["prices"]) == 1
    assert sx.gateway.delete_price("p-1") is None
    assert seen[2][:2] == ("DELETE", "/gateway/prices/p-1")


def test_usage_from_response_reads_openai_responses_api():
    resp = {"usage": {"input_tokens": 1200, "output_tokens": 350, "input_tokens_details": {"cached_tokens": 800}}}
    assert usage_from_response("openai", resp) == {
        "inputTokens": 1200, "outputTokens": 350, "cacheReadTokens": 800, "cacheWriteTokens": 0,
    }


def test_track_warns_when_a_successful_call_has_no_usage(caplog):
    sx = make_client(lambda req: httpx.Response(200, json={"recorded": 1, "costCredits": 0}))
    with caplog.at_level("WARNING", logger="silvanexum.meter"):
        with sx.meter.track("openai", "gpt-5", customer="acme") as t:
            t.response({"id": "x"})
    assert "zero tokens" in caplog.text


def test_track_fails_closed_by_default_when_silvanexum_is_down():
    def handler(req):
        raise httpx.ConnectError("down")

    sx = make_client(handler)
    ran = False
    with pytest.raises(Exception):
        with sx.meter.track("openai", "gpt-5", check=True):
            ran = True
    assert ran is False


def test_track_fail_open_runs_the_call_when_silvanexum_is_down(caplog):
    def handler(req):
        if req.url.path.endswith("/meter/check"):
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(200, json={"recorded": 1, "costCredits": 0})

    sx = make_client(handler)
    ran = False
    with caplog.at_level("WARNING", logger="silvanexum.meter"):
        with sx.meter.track("openai", "gpt-5", reserve={"projected_credits": 1}, fail_open=True) as t:
            ran = True
            t.response({"usage": {"prompt_tokens": 10, "completion_tokens": 2}})
    assert ran is True
    assert "fail_open" in caplog.text


def test_fail_open_still_raises_on_a_real_budget_block():
    sx = make_client(lambda req: httpx.Response(402, json={"allowed": False, "message": "no room"}))
    with pytest.raises(BudgetExceededError):
        with sx.meter.track("openai", "gpt-5", check=True, fail_open=True):
            pass


def test_anthropic_1h_cache_writes_are_reported_separately():
    response = {
        "usage": {
            "input_tokens": 100,
            "output_tokens": 40,
            "cache_creation_input_tokens": 500,
            "cache_creation": {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 300},
        }
    }
    expected = {"inputTokens": 600, "outputTokens": 40, "cacheReadTokens": 0, "cacheWriteTokens": 500, "cacheWrite1hTokens": 300}
    assert usage_from_response("anthropic", response) == expected

    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["events"][0])
        return httpx.Response(200, json={"recorded": 1, "costCredits": 0.1})

    sx = make_client(handler)
    sx.meter.record_response("anthropic", "claude-sonnet-5-5", response)
    with sx.meter.track("anthropic", "claude-sonnet-5-5") as t:
        t.response(response)
    with sx.meter.track("anthropic", "claude-sonnet-5-5") as t:
        t.set_usage(input_tokens=600, output_tokens=40, cache_write_tokens=500, cache_write_1h_tokens=300)
    assert [{k: e[k] for k in expected} for e in seen] == [expected] * 3

    sx.meter.record(provider="openai", model="gpt-4o", input_tokens=1, output_tokens=1)
    assert "cacheWrite1hTokens" not in seen[-1]
