from __future__ import annotations

import httpx
import pytest
from conftest import json_response, make_transport

from field_naturalist.http import ApiError, JsonApiClient

pytestmark = pytest.mark.anyio


def client(recorder, handler, **options):
    return JsonApiClient(
        "https://api.example.test",
        transport=make_transport(recorder, handler),
        sleep=recorder.sleep,
        **options,
    )


async def test_second_identical_request_is_served_from_cache(recorder):
    api = client(recorder, lambda r: json_response({"ok": True}))
    assert await api.get("/x", {"a": 1}) == {"ok": True}
    assert await api.get("/x", {"a": 1}) == {"ok": True}
    assert len(recorder.requests) == 1


async def test_different_params_are_not_shared_in_cache(recorder):
    api = client(recorder, lambda r: json_response({"q": r.url.params["a"]}))
    assert await api.get("/x", {"a": 1}) == {"q": "1"}
    assert await api.get("/x", {"a": 2}) == {"q": "2"}
    assert len(recorder.requests) == 2


async def test_429_is_retried_and_retry_after_is_honoured(recorder):
    replies = iter(
        [
            json_response({"message": "slow down"}, 429, {"Retry-After": "7"}),
            json_response({"ok": True}),
        ]
    )
    api = client(recorder, lambda r: next(replies))
    assert await api.get("/x") == {"ok": True}
    assert recorder.sleeps == [7.0]


async def test_retry_after_is_capped(recorder):
    replies = iter([json_response({}, 429, {"Retry-After": "9999"}), json_response({"ok": 1})])
    api = client(recorder, lambda r: next(replies), max_backoff=30)
    await api.get("/x")
    assert recorder.sleeps == [30]


async def test_backoff_grows_and_gives_up_after_max_retries(recorder):
    api = client(recorder, lambda r: json_response({}, 503), max_retries=3, backoff_base=1.0)
    with pytest.raises(ApiError) as excinfo:
        await api.get("/x")
    assert excinfo.value.status == 503
    assert len(recorder.requests) == 4
    assert len(recorder.sleeps) == 3
    assert 1.0 <= recorder.sleeps[0] <= 1.25
    assert 2.0 <= recorder.sleeps[1] <= 2.5
    assert 4.0 <= recorder.sleeps[2] <= 5.0


async def test_network_errors_are_retried(recorder):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom")
        return json_response({"ok": True})

    api = client(recorder, handler)
    assert await api.get("/x") == {"ok": True}
    assert len(recorder.sleeps) == 1


async def test_404_is_not_retried_and_message_is_cleaned(recorder):
    api = client(recorder, lambda r: json_response({"error": "not\x00 here\u202e"}, 404))
    with pytest.raises(ApiError) as excinfo:
        await api.get("/x")
    assert excinfo.value.status == 404
    assert excinfo.value.message == "HTTP 404: not here"
    assert len(recorder.requests) == 1


async def test_failures_are_not_cached(recorder):
    replies = iter([json_response({}, 404), json_response({"ok": True})])
    api = client(recorder, lambda r: next(replies))
    with pytest.raises(ApiError):
        await api.get("/x")
    assert await api.get("/x") == {"ok": True}


async def test_requests_are_spaced_by_min_interval(recorder):
    now = {"t": 100.0}
    api = client(
        recorder,
        lambda r: json_response({"p": r.url.params["p"]}),
        min_interval=1.0,
        clock=lambda: now["t"],
    )
    await api.get("/x", {"p": 1})
    now["t"] = 100.25
    await api.get("/x", {"p": 2})
    assert recorder.sleeps == [0.75]


async def test_disk_cache_survives_a_new_client_and_never_stores_the_key(recorder, tmp_path):
    secret = "s2-secret-key-value"
    options = {"headers": {"x-api-key": secret}, "cache_dir": tmp_path}
    first = client(recorder, lambda r: json_response({"ok": True}), **options)
    await first.get("/x")
    second = client(recorder, lambda r: json_response({"ok": False}), **options)
    assert await second.get("/x") == {"ok": True}
    assert len(recorder.requests) == 1
    assert recorder.requests[0].headers["x-api-key"] == secret
    for path in tmp_path.iterdir():
        assert secret not in path.name
        assert secret not in path.read_text()


async def test_redirects_are_not_followed(recorder):
    api = client(
        recorder,
        lambda r: httpx.Response(302, headers={"Location": "https://evil.example.test/"}),
    )
    with pytest.raises(ApiError):
        await api.get("/x")
    assert len(recorder.requests) == 1
