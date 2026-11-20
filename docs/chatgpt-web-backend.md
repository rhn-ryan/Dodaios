# ChatGPT Web Integration: Persistent Conversational Backend

Status: implemented on feature branch `feature/chatgpt-web-complete` (not merged to `main`).

## Summary

Dodaios gained an optional conversational backend that drives ChatGPT's web
chat surface. It reuses the existing provider/call architecture by implementing
the standard `Brain` protocol and registering under the `jarvis.brain`
entry-point slot as `chatgpt-web`. It is independent of the voice pipeline and
other providers.

## Components

- `dodaios/plugins/brain/chatgpt_web.py`
  - `ChatGPTWebConfig` — configurable limits and safeguards.
  - `ChatGPTWebConversation` + `ConversationRegistry` — independent
    conversations with context isolation, lifecycle (create/resume/archive/switch)
    and automatic context handoff when size limits are exceeded.
  - `RequestTracker` — request tracking, bounded retention, duplicate-submission
    protection, rate limiting.
  - `ChatGPTWebTransport` — abstract transport (honest stub by default).
  - `HttpChatGPTWebTransport` — httpx-based transport using ChatGPT's web
    backend session API, with cookie persistence and SSE response extraction.
  - `ChatGPTWebSession` — shared identity across conversations.
  - `ChatGPTWebBrain` — Brain adapter; opt-in `http=True` selects the HTTP
    transport.
- `dodaios/ui/web/provider_spec.py` — `chatgpt-web` provider spec for the GUI.
- Tests: `tests/unit/brain/test_chatgpt_web_backend.py`,
  `tests/unit/brain/test_chatgpt_web_http.py`.

## Usage

```python
from dodaios.plugins.brain.chatgpt_web import ChatGPTWebBrain
brain = ChatGPTWebBrain(http=True)  # requires an authenticated session cookie file
```

## Notes

- Default transport is a stub that reports no automation layer configured.
- HTTP transport requires a valid ChatGPT session (cookies file / access token).
- Terms-of-service and platform restrictions must be reviewed before enabling.
