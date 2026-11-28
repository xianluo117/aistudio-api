"""Session affinity, account failover, and request lifecycle regressions."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from aistudio_api.api import routes_gemini
from aistudio_api.application import api_service_gemini as gemini, session_affinity
from aistudio_api.application.account_orchestrator import AffinityRequest
from aistudio_api.application.account_rotator import AccountRotator
from aistudio_api.application.account_service import AccountService
from aistudio_api.application.session_affinity import SessionBindings
from aistudio_api.domain.errors import UsageLimitExceeded
from aistudio_api.domain.models import Candidate, ModelOutput
from aistudio_api.infrastructure.account.account_store import AccountStore
from aistudio_api.infrastructure.gateway.client import AIStudioClient, PreparedRequest
from aistudio_api.infrastructure.gateway.session import SessionContext

MODEL = "gemini-3.7-flash"
BODY = {"contents": [{"role": "user", "parts": [{"text": "synthetic"}]}]}


def account_id(context: SessionContext | None) -> str:
    assert context is not None and context.auth_file is not None
    return Path(context.auth_file).parent.name


@pytest.fixture
def pool(tmp_path, monkeypatch):
    store = AccountStore(tmp_path / "accounts")
    for i in range(5):
        store.save_account(
            str(i),
            None,
            {"cookies": [{"name": "SID", "value": f"sample-{i}"}]},
            account_id=f"acc_{i}",
            cookie_id=f"generation-{i}",
        )
    rotator = AccountRotator(store)
    service = AccountService(store)
    client = AIStudioClient()
    active = client.session.load_account_context(str(store.get_auth_path("acc_0")))
    client.session.set_ready_context(active)
    monkeypatch.setattr(gemini.runtime_state, "account_service", service)
    monkeypatch.setattr(gemini.runtime_state, "rotator", rotator)
    monkeypatch.setattr(gemini.runtime_state, "record", lambda *_a, **_k: None)
    monkeypatch.setattr(rotator, "_schedule_debounced_save", lambda: None)
    switch = AsyncMock(
        side_effect=AssertionError("affinity must not switch global account")
    )
    monkeypatch.setattr(gemini, "try_switch_account", switch)
    app = FastAPI()
    app.include_router(routes_gemini.router)
    app.dependency_overrides[routes_gemini.get_client] = lambda: client
    return SimpleNamespace(
        store=store, rotator=rotator, client=client, active=active, app=app
    )


def test_binding_expiry_and_inflight_tiebreak(monkeypatch):
    now = 0.0
    monkeypatch.setattr(
        session_affinity, "time", SimpleNamespace(monotonic=lambda: now)
    )
    bindings = SessionBindings(ttl=30, capacity=2)
    key = ("user", "one")
    assert bindings.acquire(key, {"a": 0, "b": 0}) == "a"
    now = 31.0
    assert bindings.acquire(("user", "two"), {"a": 0, "b": 0}) == "b"
    bindings.release(key, "a")
    assert bindings.acquire(key, {"a": 0, "b": 0}) == "a"
    assert bindings.acquire(key, {"b": 0}) == "b"
    bindings.release(key, "a")
    assert bindings.acquire(key, {"a": 0, "b": 100}) == "b"
    bindings.acquire(("user", "three"), {"a": 0})
    assert len(bindings._bindings) == 2


@pytest.mark.asyncio
async def test_balances_ten_sessions_and_keeps_existing_bindings(pool):
    def dispatch(i):
        request = AffinityRequest(("caller", str(i)))
        ctx = request.select(MODEL)
        request.release()
        return account_id(ctx)

    initial = [dispatch(i) for i in range(10)]
    assert Counter(initial) == {f"acc_{i}": 2 for i in range(5)}
    assert [dispatch(i) for i in range(10)] == initial
    assert pool.store.get_active_account().id == "acc_0"
    assert pool.client.session.active_context is pool.active


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_http_generation_failover_and_stickiness(pool, monkeypatch, stream):
    attempted = []

    async def prepare(*, ctx, model, **_kwargs):
        return PreparedRequest(
            "https://upstream.example/test", {}, "[]", model, ctx=ctx
        )

    async def generate(*, prepared, **_kwargs):
        account = account_id(prepared.ctx)
        attempted.append(account)
        await asyncio.sleep(0)
        if len(attempted) == 1:
            raise UsageLimitExceeded("synthetic 429")
        return ModelOutput(candidates=[])

    async def streaming(**kwargs):
        await generate(**kwargs)
        yield "body", "ok"
        yield "finish_reason", 1

    monkeypatch.setattr(pool.client, "prepare_request", prepare)
    monkeypatch.setattr(pool.client, "generate_content", generate)
    monkeypatch.setattr(pool.client, "stream_generate_content", streaming)
    suffix = "streamGenerateContent" if stream else "generateContent"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pool.app), base_url="http://test"
    ) as api:
        url = f"/v1beta/models/{MODEL}:{suffix}"
        bad = await api.post(url, headers={"X-Session-ID": "invalid id"}, json=BODY)
        assert bad.status_code == 400
        for _ in range(2):
            reply = await api.post(url, headers={"X-Session-ID": "chat-1"}, json=BODY)
            assert reply.status_code == 200
            assert "error" not in reply.text
    assert attempted == ["acc_0", "acc_1", "acc_1"]
    assert pool.store.get_active_account().id == "acc_0"
    assert pool.client.session.active_context is pool.active
    assert not pool.rotator.session_bindings._inflight


@pytest.mark.asyncio
async def test_concurrent_streams_keep_separate_leases_and_release_on_close(
    pool, monkeypatch
):
    async def prepare(*, ctx, model, **_kwargs):
        return PreparedRequest(
            "https://upstream.example/test", {}, "[]", model, ctx=ctx
        )

    sent = []

    async def streaming(*, prepared, **_kwargs):
        sent.append(account_id(prepared.ctx))
        yield "body", "first chunk"
        raise UsageLimitExceeded("synthetic failure after output")

    monkeypatch.setattr(pool.client, "prepare_request", prepare)
    monkeypatch.setattr(pool.client, "stream_generate_content", streaming)
    req = routes_gemini.GeminiGenerateContentRequest.model_validate(BODY)
    first, second = [
        await gemini.handle_gemini_generate_content(
            MODEL,
            req,
            pool.client,
            stream=True,
            affinity=AffinityRequest(("scope", key)),
        )
        for key in ("first", "second")
    ]
    assert isinstance(first, StreamingResponse) and isinstance(
        second, StreamingResponse
    )
    first_iter = cast(AsyncGenerator[str, None], first.body_iterator)
    second_iter = cast(AsyncGenerator[str, None], second.body_iterator)
    assert all(
        "first chunk" in part
        for part in await asyncio.gather(anext(first_iter), anext(second_iter))
    )
    assert Counter(sent) == {"acc_0": 1, "acc_1": 1}
    assert len(pool.rotator.session_bindings._inflight) == 2
    await first_iter.aclose()
    tail = [part async for part in second_iter]
    assert any('"error"' in part for part in tail)
    assert len(sent) == 2
    assert not pool.rotator.session_bindings._inflight


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_no_header_load_balance_then_match_successful_history(
    pool, monkeypatch, stream
):
    async def prepare(*, ctx, model, **_kwargs):
        return PreparedRequest(
            "https://upstream.example/test", {}, "[]", model, ctx=ctx
        )

    sent = []

    async def generate(*, prepared, **_kwargs):
        sent.append(account_id(prepared.ctx))
        return ModelOutput(
            candidates=[Candidate(text="assistant reply", finish_reason=1)]
        )

    async def streaming(**kwargs):
        await generate(**kwargs)
        yield "body", "assistant "
        yield "body", "reply"
        yield "finish_reason", 1

    monkeypatch.setattr(pool.client, "prepare_request", prepare)
    monkeypatch.setattr(pool.client, "generate_content", generate)
    monkeypatch.setattr(pool.client, "stream_generate_content", streaming)
    suffix = "streamGenerateContent" if stream else "generateContent"
    url = f"/v1beta/models/{MODEL}:{suffix}"
    followup = {
        "contents": [
            *BODY["contents"],
            {"role": "model", "parts": [{"text": "assistant reply"}]},
            {"role": "user", "parts": [{"text": "next"}]},
        ]
    }
    bindings = pool.rotator.session_bindings
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pool.app), base_url="http://test"
    ) as api:
        busy = bindings.acquire(None, {"acc_0": 0}, by_load=True)
        try:
            assert (await api.post(url, json=BODY)).status_code == 200
        finally:
            bindings.release(None, busy)
        busy = bindings.acquire(None, {"acc_1": 0}, by_load=True)
        try:
            assert (await api.post(url, json=followup)).status_code == 200
            assert (
                await api.post(
                    url, json=followup, headers={"x-goog-api-key": "other-scope"}
                )
            ).status_code == 200
        finally:
            bindings.release(None, busy)
    assert sent == ["acc_1", "acc_1", "acc_0"]
    assert not bindings._inflight
    assert pool.client.session.active_context is pool.active


def test_duplicate_history_is_ambiguous():
    bindings = SessionBindings()
    digest = ("scope", "same-history")
    first = ("internal", "first")
    bindings.remember(digest, first, "a", new=True)
    assert bindings.match(digest) == first
    bindings.remember(digest, ("internal", "second"), "b", new=True)
    assert bindings.match(digest) is None
    bindings.remember(digest, first, "a", new=False)
    assert bindings.match(digest) is None


@pytest.mark.asyncio
async def test_unsupported_tier_and_disabled_account_trigger_rebinding(pool):
    request = AffinityRequest(("caller", "switch-model"))
    assert account_id(request.select(MODEL)) == "acc_0"
    request.release()
    with pytest.raises(gemini.HTTPException) as err:
        request.select("gemini-4-argon")
    assert err.value.status_code == 503
    pool.store.update_account_tier("acc_2", "Pro")
    assert account_id(request.select("gemini-4-argon")) == "acc_2"
    request.release()
    pool.store.toggle_account_enabled("acc_2", False)
    assert account_id(request.select(MODEL)) == "acc_0"
    request.release()
