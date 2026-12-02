"""Wake-phrase quality hints (Phase 4 of the false-activation plan).

A TV in the room saying the phrase is indistinguishable from the person saying
it, so a phrase taken from a film/song or built only from everyday words earns
a warning on save. The hint never blocks the save.
"""
from __future__ import annotations

import pytest

from dodaios.speech.wake_phrase_quality import (
    QUALITY_MEDIA_QUOTE,
    QUALITY_TOO_COMMON,
    assess_phrase_quality,
)


def test_wake_phrase_quality_warns_on_media_quote() -> None:
    quality = assess_phrase_quality("Hakuna matata")
    assert quality is not None
    assert quality.code == QUALITY_MEDIA_QUOTE
    assert "film" in quality.message
    assert quality.suggestion


@pytest.mark.parametrize(
    "phrase",
    ["Hakuna Matata!", "  let it go ", "I'll be back", "May the force be with you"],
)
def test_media_quote_warning_survives_case_and_punctuation(phrase: str) -> None:
    quality = assess_phrase_quality(phrase)
    assert quality is not None and quality.code == QUALITY_MEDIA_QUOTE


@pytest.mark.parametrize("phrase", ["hey computer", "Hello", "okay assistant"])
def test_everyday_words_warn_as_too_common(phrase: str) -> None:
    quality = assess_phrase_quality(phrase)
    assert quality is not None
    assert quality.code == QUALITY_TOO_COMMON


@pytest.mark.parametrize("phrase", ["Hey Inaya", "Anaya", "Zeitmaschine"])
def test_a_distinct_phrase_gets_no_warning(phrase: str) -> None:
    assert assess_phrase_quality(phrase) is None


@pytest.mark.parametrize("phrase", ["", "   ", "!!!"])
def test_empty_or_junk_input_is_not_an_error(phrase: str) -> None:
    assert assess_phrase_quality(phrase) is None
