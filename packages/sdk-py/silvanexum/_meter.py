"""SDK-only metering — ``sx.meter``. No proxy in your request path.

You keep calling OpenAI / Anthropic / Gemini directly. Silvanexum only sees
the usage numbers you report, prices them, attributes them to an agent and a
customer, and enforces your budgets through :meth:`Meter.check`::

    with sx.meter.track("google", "gemini-2.5-flash", customer="acme", agent="matcher") as t:
        resp = httpx.post(gemini_url, json=payload, headers=headers)
        t.response(resp.json())

``track`` times the call, reads the usage off the provider response, and reports
it when the block exits (as ``error`` if the block raised). Reporting failures
are logged and swallowed by default: metering must never break your product.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from ._errors import APIConnectionError, InternalServerError, SilvanexumError
from ._http import HttpClient

log = logging.getLogger("silvanexum.meter")

# "nvidia" = NIM on NVIDIA's hosted API catalog; "nim" = a self-hosted NIM (both OpenAI-compatible).
PROVIDERS = ("openai", "anthropic", "google", "nvidia", "nim", "other")


def _as_dict(obj: Any) -> Dict[str, Any]:
    """Accept a plain dict or a provider SDK response object (pydantic/attrs)."""
    if obj is None:
        return {}
    if isinstance(obj, Mapping):
        return dict(obj)
    for attr in ("model_dump", "to_dict", "dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                out = fn()
                if isinstance(out, Mapping):
                    return dict(out)
            except Exception:  # noqa: BLE001 - fall through to the next strategy
                pass
    return dict(getattr(obj, "__dict__", {}) or {})


def _n(v: Any) -> int:
    try:
        x = int(v or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, x)


def usage_from_response(provider: str, response: Any) -> Dict[str, int]:
    """Normalize a provider response's usage block.

    Returns ``inputTokens`` (ALL prompt tokens, cache included), ``outputTokens``,
    ``cacheReadTokens`` and ``cacheWriteTokens``. Works on raw JSON dicts and on
    the official SDKs' response objects.
    """
    r = _as_dict(response)
    if provider in ("openai", "nvidia", "nim"):
        u = _as_dict(r.get("usage"))
        if "prompt_tokens" not in u and "input_tokens" in u:
            # Responses API: input_tokens / output_tokens / input_tokens_details
            return {
                "inputTokens": _n(u.get("input_tokens")),
                "outputTokens": _n(u.get("output_tokens")),
                "cacheReadTokens": _n(_as_dict(u.get("input_tokens_details")).get("cached_tokens")),
                "cacheWriteTokens": 0,
            }
        details = _as_dict(u.get("prompt_tokens_details"))
        return {
            "inputTokens": _n(u.get("prompt_tokens")),
            "outputTokens": _n(u.get("completion_tokens")),
            "cacheReadTokens": _n(details.get("cached_tokens")),
            "cacheWriteTokens": 0,
        }
    if provider == "anthropic":
        u = _as_dict(r.get("usage"))
        read = _n(u.get("cache_read_input_tokens"))
        write = _n(u.get("cache_creation_input_tokens"))
        write_1h = min(_n(_as_dict(u.get("cache_creation")).get("ephemeral_1h_input_tokens")), write)
        usage = {
            "inputTokens": _n(u.get("input_tokens")) + read + write,
            "outputTokens": _n(u.get("output_tokens")),
            "cacheReadTokens": read,
            "cacheWriteTokens": write,
        }
        if write_1h:
            usage["cacheWrite1hTokens"] = write_1h
        return usage
    if provider == "google":
        u = _as_dict(r.get("usageMetadata") or r.get("usage_metadata"))

        def get(camel: str, snake: str) -> Any:
            return u.get(camel, u.get(snake))

        return {
            "inputTokens": _n(get("promptTokenCount", "prompt_token_count")),
            "outputTokens": _n(get("candidatesTokenCount", "candidates_token_count"))
            + _n(get("thoughtsTokenCount", "thoughts_token_count")),
            "cacheReadTokens": _n(get("cachedContentTokenCount", "cached_content_token_count")),
            "cacheWriteTokens": 0,
        }
    raise ValueError(f"usage_from_response: unsupported provider {provider!r} (use one of openai, anthropic, google, nvidia, nim)")


class Tracked:
    """Handle yielded by :meth:`Meter.track`. Feed it the provider response (or usage)."""

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model
        self.usage: Optional[Dict[str, int]] = None

    def response(self, response: Any) -> None:
        """Read usage off a provider response (dict or SDK object)."""
        self.usage = usage_from_response(self.provider, response)

    def set_usage(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        cache_write_1h_tokens: int = 0,
    ) -> None:
        """Report usage you counted yourself (e.g. accumulated over a stream).

        ``cache_write_1h_tokens`` is the part of ``cache_write_tokens`` written with a
        1-hour TTL (Anthropic), priced at 2x input instead of 1.25x.
        """
        self.usage = {
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "cacheReadTokens": cache_read_tokens,
            "cacheWriteTokens": cache_write_tokens,
        }
        if cache_write_1h_tokens:
            self.usage["cacheWrite1hTokens"] = cache_write_1h_tokens


class _Track:
    def __init__(self, meter: Meter, provider: str, model: str, *, agent, customer, trace_id, check, raise_on_error, reserve=None, fail_open=False):
        self._meter = meter
        self._fail_open = fail_open
        self._reserve = reserve
        self.reservation_id: Optional[str] = None
        self._tracked = Tracked(provider, model)
        self._attr = {"agent": agent, "customer": customer, "traceId": trace_id}
        self._check = check
        self._raise = raise_on_error
        self._t0 = 0.0

    def __enter__(self) -> Tracked:
        try:
            self._preflight()
        except _UNREACHABLE as e:
            if not self._fail_open:
                raise
            log.warning("silvanexum: budget check failed (%s); fail_open=True, so the call goes ahead unchecked", e)
        self._t0 = time.monotonic()
        return self._tracked

    def _preflight(self) -> None:
        if self._reserve is not None:
            verdict = self._meter.reserve(
                agent=self._attr["agent"],
                customer=self._attr["customer"],
                trace_id=self._attr["traceId"],
                provider=self._tracked.provider,
                model=self._tracked.model,
                **self._reserve,
            )
            if not verdict.get("allowed", True):
                raise BudgetExceededError(verdict.get("message") or "Budget exhausted.", body=verdict, status=402, code="budget_exceeded")
            self.reservation_id = verdict.get("reservationId")
        elif self._check:
            verdict = self._meter.check(agent=self._attr["agent"], customer=self._attr["customer"], model=self._tracked.model)
            if not verdict.get("allowed", True):
                raise BudgetExceededError(verdict.get("message") or "Budget exhausted.", body=verdict, status=402, code="budget_exceeded")

    def __exit__(self, exc_type, exc, tb) -> bool:
        latency_ms = int((time.monotonic() - self._t0) * 1000)
        usage = self._tracked.usage or {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "cacheWriteTokens": 0}
        if not exc_type and not (usage["inputTokens"] or usage["outputTokens"]):
            log.warning(
                "silvanexum: %s/%s reported with zero tokens; pass the response with t.response() "
                "or, for a stream, call t.set_usage() once it finishes",
                self._tracked.provider,
                self._tracked.model,
            )
        event = {
            "provider": self._tracked.provider,
            "model": self._tracked.model,
            **usage,
            "latencyMs": latency_ms,
            "status": "error" if exc_type else "success",
            **{k: v for k, v in self._attr.items() if v is not None},
        }
        if self.reservation_id:
            event["reservationId"] = self.reservation_id
        try:
            self._meter.record_events([event])
        except SilvanexumError as e:
            if self._raise:
                raise
            log.warning("silvanexum: failed to report usage (%s); the call itself was unaffected", e)
        return False  # never swallow the caller's exception


class BudgetExceededError(SilvanexumError):
    """A block-mode budget would be breached by this call (raised by ``track(check=True)``)."""


# Silvanexum itself could not answer: network failure, timeout or 5xx.
_UNREACHABLE = (APIConnectionError, InternalServerError)


class Meter:
    """SDK-only metering — ``sx.meter``. See the module docstring."""

    def __init__(self, http: HttpClient) -> None:
        self._http = http

    def check(
        self,
        *,
        agent: Optional[str] = None,
        customer: Optional[str] = None,
        model: Optional[str] = None,
        projected_credits: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Budget pre-flight. Returns ``{"allowed": True}`` or ``{"allowed": False, "message": ...}``.

        Never raises for a blocked budget: you decide whether to skip the call.
        """
        return self._preflight({"agent": agent, "customer": customer, "model": model, "projectedCredits": projected_credits})

    def reserve(
        self,
        *,
        agent: Optional[str] = None,
        customer: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        input_tokens: Optional[int] = None,
        max_output_tokens: Optional[int] = None,
        projected_credits: Optional[float] = None,
        hold_seconds: Optional[int] = None,
        trace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Hold the worst-case cost of a call you are about to make against block budgets.

        Pass ``projected_credits``, or ``model`` + ``input_tokens`` + ``max_output_tokens``
        to have it priced server-side. Report the call with the returned
        ``reservationId`` to settle the hold, or :meth:`release` it if the call never
        ran. Returns ``{"allowed": False, ...}`` (never raises) when it doesn't fit;
        ``reservationId`` is None when no block budget covers the call.
        """
        return self._preflight(
            {
                "reserve": True,
                "agent": agent,
                "customer": customer,
                "provider": provider,
                "model": model,
                "inputTokens": input_tokens,
                "maxOutputTokens": max_output_tokens,
                "projectedCredits": projected_credits,
                "holdSeconds": hold_seconds,
                "traceId": trace_id,
            }
        )

    def release(self, reservation_id: str) -> Dict[str, Any]:
        """Drop a hold whose call never ran. Returns ``{"released": bool}``."""
        return self._http.request("POST", "/meter/release", json={"reservationId": reservation_id})

    def _preflight(self, body: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return self._http.request("POST", "/meter/check", json={k: v for k, v in body.items() if v is not None})
        except SilvanexumError as e:
            if e.status == 402:
                return dict(e.body or {"allowed": False, "message": e.message})
            raise

    def record(
        self,
        *,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        latency_ms: int = 0,
        status: str = "success",
        agent: Optional[str] = None,
        customer: Optional[str] = None,
        trace_id: Optional[str] = None,
        occurred_at: Optional[str] = None,
        reservation_id: Optional[str] = None,
        cache_write_1h_tokens: int = 0,
    ) -> Dict[str, Any]:
        """Report one provider call. Priced server-side. Returns ``{"recorded", "costCredits"}``.

        ``reservation_id`` settles the hold from :meth:`reserve`. ``cache_write_1h_tokens``
        is the part of ``cache_write_tokens`` written with a 1-hour TTL (Anthropic).
        """
        event = {
            "provider": provider,
            "model": model,
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "cacheReadTokens": cache_read_tokens,
            "cacheWriteTokens": cache_write_tokens,
            "cacheWrite1hTokens": cache_write_1h_tokens or None,
            "latencyMs": latency_ms,
            "status": status,
            "agent": agent,
            "customer": customer,
            "traceId": trace_id,
            "occurredAt": occurred_at,
            "reservationId": reservation_id,
        }
        return self.record_events([{k: v for k, v in event.items() if v is not None}])

    def record_response(
        self,
        provider: str,
        model: str,
        response: Any,
        *,
        latency_ms: int = 0,
        agent: Optional[str] = None,
        customer: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Report a call straight from its provider response (dict or SDK object)."""
        u = usage_from_response(provider, response)
        return self.record(
            provider=provider,
            model=model,
            input_tokens=u["inputTokens"],
            output_tokens=u["outputTokens"],
            cache_read_tokens=u["cacheReadTokens"],
            cache_write_tokens=u["cacheWriteTokens"],
            cache_write_1h_tokens=u.get("cacheWrite1hTokens", 0),
            latency_ms=latency_ms,
            agent=agent,
            customer=customer,
            trace_id=trace_id,
        )

    def record_events(self, events: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Report up to 500 pre-shaped events (camelCase keys, as the API takes them)."""
        return self._http.request("POST", "/meter/events", json={"events": events})

    def track(
        self,
        provider: str,
        model: str,
        *,
        agent: Optional[str] = None,
        customer: Optional[str] = None,
        trace_id: Optional[str] = None,
        check: bool = False,
        raise_on_error: bool = False,
        reserve: Optional[Dict[str, Any]] = None,
        fail_open: bool = False,
    ) -> _Track:
        """Context manager that times a call and reports its usage on exit.

        ``check=True`` runs :meth:`check` first and raises :class:`BudgetExceededError`
        when a block-mode budget is exhausted, so the call never happens.
        ``raise_on_error=True`` surfaces reporting failures instead of logging them.
        ``reserve={"input_tokens": ..., "max_output_tokens": ...}`` (or
        ``{"projected_credits": ...}``, optionally ``"hold_seconds"``) holds the
        call's worst case first, so parallel calls can't overshoot a block budget;
        the reported usage settles the hold. Raises :class:`BudgetExceededError`
        when it doesn't fit.
        ``fail_open=True`` lets the call go ahead (unchecked, with a warning) when
        Silvanexum can't be reached for the check or reserve. The default is to
        fail closed and raise, so a budget is never silently skipped.
        """
        if provider not in PROVIDERS:
            raise ValueError(f"provider must be one of {PROVIDERS}")
        return _Track(self, provider, model, agent=agent, customer=customer, trace_id=trace_id, check=check, raise_on_error=raise_on_error, reserve=reserve, fail_open=fail_open)
