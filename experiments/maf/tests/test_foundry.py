import asyncio
import json

import httpx2 as httpx
import pytest
from azure.core.credentials import AccessToken
from azure.identity.aio import AzureCliCredential

from nba.foundry import connect


@pytest.fixture
def config(monkeypatch):
    for key, value in dict(
        PROJECT_ENDPOINT="https://example.services.ai.azure.com/api/projects/test",
        MODEL="demo",
        AGENT_NAME="reviewer",
        AGENT_VERSION="3",
    ).items():
        monkeypatch.setenv("FOUNDRY_" + key, value)

    async def token(*a, **kwargs):
        return AccessToken("fixture", 4102444800)

    monkeypatch.setattr(AzureCliCredential, "get_token", token)
    monkeypatch.setattr(AzureCliCredential, "get_token_info", token, raising=False)


def events():
    item = {
        "id": "msg_demo",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "OK", "annotations": []}],
    }
    response = {
        "created_at": 1750651200,
        "id": "resp_demo",
        "model": "demo",
        "object": "response",
        "status": "completed",
        "output": [item],
        "usage": {"input_tokens": 20, "output_tokens": 1, "total_tokens": 21},
    }
    for ev in [
        {
            "type": "response.created",
            "response": {**response, "status": "in_progress", "output": []},
        },
        {"type": "response.output_item.added", "output_index": 0, "item": {**item, "content": []}},
        {
            "type": "response.output_text.delta",
            "item_id": item["id"],
            "output_index": 0,
            "content_index": 0,
            "delta": "OK",
        },
        {"type": "response.output_item.done", "item": item, "output_index": 0},
        {"type": "response.completed", "response": response},
    ]:
        yield f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n"


@pytest.mark.parametrize("mode", ["model", "service"])
async def test_real_sdk_fake_transport(config, monkeypatch, mode):
    bodies = []

    async def send(self, request, **kwargs):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(events()),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with connect(mode, approved=True) as adapter:
        sdk = adapter.agent.client.client
        assert sdk.max_retries == 0
        assert await adapter.complete("review", {"draft": "OKC"}, 128) == "OK"
        assert adapter.usage[0]["input_tokens"] == 20
        assert adapter.usage[0]["output_tokens"] == 1
    assert sdk.is_closed
    (body,) = bodies
    assert body["stream"] and body["max_output_tokens"] == 128
    if mode == "model":
        assert body["model"] == "demo"
    else:
        assert (
            body["agent_reference"]["name"] == "reviewer"
            and body["agent_reference"]["version"] == "3"
        )


async def test_cancel(config, monkeypatch):
    started = asyncio.Event()

    async def send(*a, **kw):
        started.set()
        await asyncio.sleep(10)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with connect("model", approved=True) as adapter:
        sdk = adapter.agent.client.client
        work = asyncio.create_task(adapter.complete("review", {}, 128))
        await asyncio.wait_for(started.wait(), 2)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        assert adapter.usage[0]["status"] == "cancelled"
    assert sdk.is_closed


async def test_deny():
    with pytest.raises(PermissionError):
        async with connect("model"):
            pytest.fail()


@pytest.mark.parametrize("status,expected", [(403, PermissionError), (429, "Temporary")])
async def test_status(config, monkeypatch, status, expected):
    from nba.runtime import Temporary

    async def send(self, request, **kwargs):
        return httpx.Response(
            status,
            headers={"retry-after": "3"},
            json={"error": {"message": "test"}},
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with connect("model", approved=True) as adapter:
        with pytest.raises(Temporary if status == 429 else expected) as exc:
            await adapter.complete("review", {}, 128)
        if status == 429:
            assert exc.value.retry_after == 3
