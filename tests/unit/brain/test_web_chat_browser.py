from __future__ import annotations

import asyncio
import http.server
import socket
import threading

import pytest

from dodaios.plugins.brain.chatgpt_web import (
    BrowserWebChatTransport,
    WebChatBrowserConfig,
)


HTML = """<!doctype html>
<html>
<body>
  <div id="messages"></div>
  <textarea id="chat-input"></textarea>
  <button id="send-btn">Send</button>
  <script>
    document.getElementById('send-btn').addEventListener('click', function () {
      const input = document.getElementById('chat-input');
      const text = input.value;
      const messages = document.getElementById('messages');
      const u = document.createElement('div');
      u.className = 'message user';
      u.textContent = text;
      messages.appendChild(u);
      input.value = '';
      setTimeout(function () {
        const a = document.createElement('div');
        a.className = 'message assistant';
        a.textContent = 'Echo: ' + text;
        messages.appendChild(a);
      }, 200);
    });
  </script>
</body>
</html>
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def local_chat_url():
    port = _free_port()
    handler = type(
        "H",
        (http.server.BaseHTTPRequestHandler,),
        {"do_GET": lambda self: (self.send_response(200), self.send_header("Content-Type", "text/html"), self.end_headers(), self.wfile.write(HTML.encode()))},
    )
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.asyncio
async def test_browser_transport_local_chat(local_chat_url: str) -> None:
    cfg = WebChatBrowserConfig(
        url=local_chat_url,
        headless=True,
        input_selector="#chat-input",
        send_selector="#send-btn",
        response_selector=".assistant",
        settle_ms=100,
        timeout_ms=10_000,
    )
    transport = BrowserWebChatTransport(cfg)
    try:
        out = await transport.send_and_receive(
            "conv1", "hello", poll_interval_s=0.1, poll_timeout_s=10.0, max_polls=50
        )
        assert out == "Echo: hello"
        out2 = await transport.send_and_receive(
            "conv1", "world", poll_interval_s=0.1, poll_timeout_s=10.0, max_polls=50
        )
        assert out2 == "Echo: world"
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_browser_transport_discovery(local_chat_url: str) -> None:
    cfg = WebChatBrowserConfig(
        url=local_chat_url,
        headless=True,
        # rely on auto-discovery
        settle_ms=100,
        timeout_ms=10_000,
    )
    transport = BrowserWebChatTransport(cfg)
    try:
        out = await transport.send_and_receive(
            "conv1", "hi", poll_interval_s=0.1, poll_timeout_s=10.0, max_polls=50
        )
        assert out == "Echo: hi"
    finally:
        await transport.close()
