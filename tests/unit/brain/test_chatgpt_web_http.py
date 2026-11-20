from __future__ import annotations

import json

import httpx
import pytest

from dodaios.plugins.brain.chatgpt_web import (
    ChatGPTWebConfig,
    HttpChatGPTWebTransport,
)


def _make_transport(handler) -> HttpChatGPTWebTransport:
    cfg = ChatGPTWebConfig(cookies_file="", model="gpt-4o")
    t = HttpChatGPTWebTransport(cfg)
    # Inject a mock client.
    t._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://chatgpt.com")
    t._access_token = "tok-123"
    return t


@pytest.mark.asyncio
async def test_is_authenticated_true() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/session":
            return httpx.Response(200, json={"accessToken": "tok-xyz"})
        return httpx.Response(404)

    cfg = ChatGPTWebConfig()
    t = HttpChatGPTWebTransport(cfg)
    t._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://chatgpt.com")
    assert await t.is_authenticated() is True
    assert t._access_token == "tok-xyz"


@pytest.mark.asyncio
async def test_is_authenticated_false() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    cfg = ChatGPTWebConfig()
    t = HttpChatGPTWebTransport(cfg)
    t._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://chatgpt.com")
    assert await t.is_authenticated() is False


@pytest.mark.asyncio
async def test_send_and_receive_parses_sse() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/backend-api/conversation"
        body = (
            'data: {"conversation_id":"conv-1","message":{"id":"msg-1","content":{"parts":["Hello"]}}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    t = _make_transport(handler)
    out = await t.send_and_receive(
        "dodaios-conv",
        "hi",
        poll_interval_s=0.1,
        poll_timeout_s=5.0,
        max_polls=10,
    )
    assert out == "Hello"
    # conversation mapping stored
    assert t._conversation_map["dodaios-conv"][0] == "conv-1"


@pytest.mark.asyncio
async def test_send_and_receive_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    t = _make_transport(handler)
    with pytest.raises(RuntimeError):
        await t.send_and_receive(
            "c", "hi", poll_interval_s=0.1, poll_timeout_s=5.0, max_polls=10
        )


@pytest.mark.asyncio
async def test_send_and_receive_no_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="data: [DONE]\n\n", headers={"content-type": "text/event-stream"})

    t = _make_transport(handler)
    with pytest.raises(RuntimeError):
        await t.send_and_receive(
            "c", "hi", poll_interval_s=0.1, poll_timeout_s=5.0, max_polls=10
        )
