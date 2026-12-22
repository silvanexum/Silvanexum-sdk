"""Ids go into request paths, so an id must never be able to change the endpoint."""
from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

import silvanexum
from silvanexum import Silvanexum, SilvanexumError

BASE = "https://api.test"

BAD_IDS = [
    "../budgets/abc",
    "..",
    ".",
    "",
    "a/b",
    "a\\b",
    "x#y",
    "x?y=1",
    "%2e%2e%2fbudgets",
    "a\nb",
]


def recording_client() -> tuple[Silvanexum, list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    return Silvanexum(api_key="sx_test_123", base_url=BASE, http_client=http_client), sent


@pytest.mark.parametrize("bad", BAD_IDS)
@pytest.mark.parametrize(
    "call",
    [
        lambda sx, i: sx.agents.get(i),
        lambda sx, i: sx.agents.delete(i),
        lambda sx, i: sx.runs.get(i),
        lambda sx, i: sx.templates.deploy(i, params={}),
        lambda sx, i: sx.budgets.delete(i),
    ],
    ids=["agents.get", "agents.delete", "runs.get", "templates.deploy", "budgets.delete"],
)
def test_unsafe_id_is_rejected_before_any_request(call, bad):
    sx, sent = recording_client()
    with pytest.raises(SilvanexumError, match="Invalid id"):
        call(sx, bad)
    assert sent == []


def test_ordinary_ids_reach_their_endpoint():
    sx, sent = recording_client()
    for good in ("3f2b8c1e-7a4d-4e0b-9c55-0d1f2a3b4c5d", "agt_demo.v1-2", "1.0.0-beta+build"):
        sx.agents.delete(good)
        assert sent[-1].url.path == f"/agents/{good}"


@pytest.mark.parametrize("path", ["agents", "/a/../b", "/a#b", "/a?b", "/a\\b", "/a/%2E%2e/b", "/a%2fb"])
def test_transport_rejects_unsafe_paths(path):
    sx, sent = recording_client()
    with pytest.raises(SilvanexumError, match="Invalid request path"):
        sx._http.request("GET", path)
    assert sent == []


def test_every_interpolated_path_value_is_checked():
    source = (Path(silvanexum.__file__).parent / "resources.py").read_text(encoding="utf-8")
    placeholders = [p for path in re.findall(r'f"(/[^"]*)"', source) for p in re.findall(r"\{([^}]*)\}", path)]
    assert placeholders
    assert [p for p in placeholders if not p.startswith("path_id(")] == []
