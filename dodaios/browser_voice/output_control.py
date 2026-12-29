"""Session-scoped output policy for every browser voice transport."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from dodaios.core.events import VoiceSpeakerMuteChanged

log = logging.getLogger("dodaios.browser_voice.output_control")

try:
    from starlette.websockets import WebSocketDisconnect as _WebSocketDisconnect
except ImportError:  # pragma: no cover - optional server runtime extra
    _DISCONNECT_ERRORS: tuple[type[BaseException], ...] = (RuntimeError, TimeoutError, OSError)
else:
    _DISCONNECT_ERRORS = (RuntimeError, TimeoutError, OSError, _WebSocketDisconnect)


class BrowserOutputControl:
    """Serialize speaker snapshots with PCM; never queue speech across a mute."""

    def __init__(self, *, bus: Any, pipeline: Any, send_json: Any,
                 send_binary: Any, volume: float = 1.0) -> None:
        self._bus = bus
        self._pipeline = pipeline
        self._json = send_json
        self._binary = send_binary
        self._lock = asyncio.Lock()
        self._state = {"muted": volume <= 0, "volume": volume, "revision": 0}
        self._watching = False
        self._closed = False
        self._bus_captions = False
        # Older clients still consume the final transcript on this socket.
        self.transcript_via_events = False

    def snapshot(self) -> dict[str, Any]:
        getter = getattr(self._pipeline, "speaker_output_state", None)
        return getter() if callable(getter) else dict(self._state)

    async def start(self) -> None:
        if self._closed:
            return
        if self._bus is not None:
            self._bus.subscribe(VoiceSpeakerMuteChanged, self._changed)
            self._watching = True
        async with self._lock:
            if self._closed:
                return
            try:
                await self._json({"type": "output_state", **self.snapshot()})
            except _DISCONNECT_ERRORS as exc:
                self._closed = True
                log.debug("output_control: initial output_state send skipped: %s", exc)

    def close(self) -> None:
        self._closed = True
        if self._watching and self._bus is not None:
            self._bus.unsubscribe(VoiceSpeakerMuteChanged, self._changed)
            self._watching = False

    async def _changed(self, event: VoiceSpeakerMuteChanged) -> None:
        self._state = {"muted": event.muted, "volume": event.volume,
                       "revision": event.revision}
        async with self._lock:
            if not self._watching or self._closed:
                return
            try:
                await self._json({"type": "output_state", **self.snapshot()})
            except _DISCONNECT_ERRORS as exc:
                self._closed = True
                log.debug("output_control: output_state update skipped: %s", exc)

    async def send_binary(self, data: bytes) -> None:
        if self._closed:
            return
        before = self.snapshot()
        async with self._lock:
            if self._closed:
                return
            current = self.snapshot()
            if before["muted"] or current["muted"] or before["revision"] != current["revision"]:
                return
            try:
                await self._binary(data)
            except _DISCONNECT_ERRORS as exc:
                self._closed = True
                log.debug("output_control: binary send skipped: %s", exc)

    async def send_json(self, message: dict[str, Any]) -> None:
        # The browser renders these snapshots from VoiceTranscriptUpdated.
        # The session publishes that event before offering a mirror here.
        # Never start the redundant write: once a socket write is under way
        # neither cancelling it nor writing PCM concurrently is safe.
        if (
            self._bus_captions and message.get("type") == "transcript"
            and (message.get("is_final") is False
                 or (self.transcript_via_events and message.get("is_final") is True))
            and message.get("event_id")
            and "fragment" not in message and message.get("role") in {"user", "assistant"}
        ):
            return
        async with self._lock:
            if self._closed:
                return
            if message.get("type") in {"audio_ready", "audio_transport"}:
                self._bus_captions = bool(
                    self._bus is not None and message.get("output_transport") == "timed_pcm"
                    and (message.get("webrtc_answer_sdp") or message.get("reuse_webrtc"))
                )
                state = self.snapshot()
                message = {**message, "output_muted": state["muted"],
                           "output_volume": state["volume"],
                           "output_revision": state["revision"]}
            try:
                await self._json(message)
            except _DISCONNECT_ERRORS as exc:
                self._closed = True
                log.debug("output_control: json send skipped: %s", exc)
