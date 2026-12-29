"""The browser output policy covers native Live, WebRTC and classic TTS."""

import asyncio

import pytest

from dodaios.browser_voice.output_control import BrowserOutputControl
from dodaios.core.bus import EventBus
from dodaios.core.events import VoiceSpeakerMuteChanged


class Pipeline:
    def __init__(self):
        self.muted = True
        self.revision = 1

    def speaker_output_state(self):
        return {"muted": self.muted, "volume": 0.6, "revision": self.revision}


async def test_initial_state_reconnect_audio_transport_and_unsubscribe():
    bus = EventBus()
    pipeline = Pipeline()
    messages, audio = [], []

    async def send_json(msg):
        messages.append(msg)

    async def send_binary(data):
        audio.append(data)

    control = BrowserOutputControl(bus=bus, pipeline=pipeline, send_json=send_json,
                                   send_binary=send_binary)
    await control.start()
    assert messages[-1] == {"type": "output_state", **pipeline.speaker_output_state()}
    await control.send_binary(b"muted")
    assert audio == []
    for kind in ("audio_transport", "audio_ready"):
        await control.send_json({"type": kind})
        assert messages[-1]["output_muted"] is True
        assert messages[-1]["output_volume"] == 0.6
    pipeline.muted = False
    pipeline.revision = 2
    await bus.publish(VoiceSpeakerMuteChanged(muted=False, revision=2))
    assert messages[-1]["muted"] is False
    await control.send_binary(b"fresh")
    assert audio == [b"fresh"]
    control.close()
    count = len(messages)
    await bus.publish(VoiceSpeakerMuteChanged(muted=True, revision=3))
    assert len(messages) == count


async def test_pcm_waiting_for_transport_does_not_cross_a_mute_cycle():
    pipeline = Pipeline()
    pipeline.muted = False
    heard = []

    async def send_binary(data):
        heard.append(data)

    async def send_json(msg):
        pass  # This test only exercises the binary send ordering.

    control = BrowserOutputControl(bus=None, pipeline=pipeline, send_json=send_json,
                                   send_binary=send_binary)
    async with control._lock:
        pending = asyncio.create_task(control.send_binary(b"stale"))
        await asyncio.sleep(0)
        pipeline.revision += 2
    await pending
    assert heard == []
    await control.send_binary(b"fresh")
    assert heard == [b"fresh"]


async def test_closed_socket_error_on_speaker_mute_unsubscribes_safely():
    bus = EventBus()
    pipeline = Pipeline()
    pipeline.muted = False
    send_calls = 0

    async def send_json(_msg):
        nonlocal send_calls
        send_calls += 1
        if send_calls >= 2:
            raise RuntimeError(
                "Unexpected ASGI message 'websocket.send', after sending 'websocket.close'"
            )

    async def send_binary(_data):
        raise RuntimeError("socket closed")

    control = BrowserOutputControl(
        bus=bus, pipeline=pipeline, send_json=send_json, send_binary=send_binary
    )
    await control.start()
    pipeline.muted = True
    pipeline.revision = 2
    await bus.publish(VoiceSpeakerMuteChanged(muted=True, volume=0.6, revision=2))
    assert send_calls == 2
    # Subsequent speaker mute/unmute events and audio writes are skipped cleanly.
    pipeline.muted = False
    pipeline.revision = 3
    await bus.publish(VoiceSpeakerMuteChanged(muted=False, volume=0.6, revision=3))
    await control.send_binary(b"after-close")
    await control.send_json({"type": "audio_closed"})
    assert send_calls == 2
    control.close()


async def test_close_during_pending_speaker_mute_skips_stale_send():
    bus = EventBus()
    pipeline = Pipeline()
    messages = []

    async def send_json(msg):
        messages.append(msg)

    async def send_binary(_data):
        pass

    control = BrowserOutputControl(
        bus=bus, pipeline=pipeline, send_json=send_json, send_binary=send_binary
    )
    await control.start()
    before = len(messages)
    async with control._lock:
        pending = asyncio.create_task(
            control._changed(VoiceSpeakerMuteChanged(muted=False, volume=0.6, revision=2))
        )
        await asyncio.sleep(0)
        control.close()
    await pending
    assert len(messages) == before


async def test_cancelled_socket_waiter_never_writes_after_clear_or_close():
    entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
    frames = []

    async def write(frame):
        frames.append(frame["type"])
        if frame["type"] == "transcript":
            entered.set()
            await release.wait()

    output = BrowserOutputControl(bus=None, pipeline=None, send_json=write, send_binary=write)
    await output.start()

    async def audio():
        queued.set()
        await output.send_json({"type": "audio_timed"})

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(output.send_json({"type": "transcript"}))
        await entered.wait()
        waiting = tasks.create_task(audio())
        await queued.wait()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        tasks.create_task(output.send_json({"type": "audio_clear"}))
        release.set()
    output.close()
    assert frames == ["output_state", "transcript", "audio_clear"]
