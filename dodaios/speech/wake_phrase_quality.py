"""Wake-phrase quality check — warn on save, never block it.

Phase 4 of ``docs/plans/wake-false-activation.md``. The reported false
activations came from a phrase the room itself says: a film/song line the TV
plays, or a phrase built from everyday words. No detector can separate "the TV
said it" from "I said it" when both produce the same audio, so the cheapest fix
is to tell the person BEFORE they rely on it.

Two shapes are worth a word of warning:

* **A known media line** (``Hakuna matata`` is the motivating example). A
  series, advert or song can say it in the same room, and the wake engine has
  no idea who spoke.
* **Everyday words only** (``hello``, ``hey computer``). Ordinary conversation
  carries these constantly, so the phrase fires on the room.

The check returns a message; it never rejects a save. AP-27 (a spelling rule
deciding whether a wake word may exist) applies here too: the phrase is the
person's choice, and the runtime gates — silence, room noise, speech-likeness,
two-signal confirmation — are what actually protect them. This is a hint shown
next to the saved phrase, not a gate in front of it.
"""
from __future__ import annotations

from dataclasses import dataclass

from dodaios.speech.wake_constants import normalize_phrase_for_match

#: Stable codes the Settings UI translates (``settings_view.wake_word.quality.<code>``).
QUALITY_MEDIA_QUOTE = "media_quote"
QUALITY_TOO_COMMON = "too_common"

#: Well-known lines from films, series and songs. Kept short and folded like the
#: matcher's own normalisation; a phrase is a media quote when it IS one of these
#: (not when it merely contains a common word — that is the other rule).
_MEDIA_QUOTES: tuple[str, ...] = (
    "hakuna matata",
    "may the force be with you",
    "to infinity and beyond",
    "i ll be back",
    "just keep swimming",
    "let it go",
    "here s looking at you kid",
    "wax on wax off",
    "beam me up scotty",
    "et phone home",
    "show me the money",
    "you can t handle the truth",
    "houston we have a problem",
    "live long and prosper",
    "the truth is out there",
    "i am your father",
    "who you gonna call",
    "life is like a box of chocolates",
    "do you feel lucky punk",
    "hasta la vista baby",
    "frankly my dear i don t give a damn",
    "there s no place like home",
    "you talking to me",
    "all you need is love",
    "we are the champions",
    "eye of the tiger",
    "hello darkness my old friend",
)

#: Words that occur in ordinary speech so often that a phrase made only of them
#: will fire on the room. Function words, greetings and the everyday commands a
#: TV/phone/conversation is full of.
_COMMON_WORDS: frozenset[str] = frozenset(
    """
    a about after again all also am an and another any are as ask at away back
    be because been before big but by call can come computer could day did do
    does don t done down each even evening ever every find first for from get
    give go going good got had has have he hello help her here hey hi him his
    home how i if in into is it its just know last like listen little look love
    made make many may me might more morning most much must my name need never
    new next night no not now of off ok okay on once one only open or other our
    out over own people play please put really right robot said same say see
    she should show so some start still stop such take talk tell than thank
    thanks that the their them then there these they thing think this those
    time to today too try turn two up us use very want was watch way we well
    were what when where which while who why will with word work would yes you
    your assistant
    """.split()
)


@dataclass(frozen=True)
class PhraseQuality:
    """One warning about a wake phrase, with a concrete suggestion."""

    code: str
    #: English sentence shown when the UI has no translation for ``code``.
    message: str
    #: English suggestion, the same for both codes.
    suggestion: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "message": self.message,
            "suggestion": self.suggestion,
        }


_SUGGESTION = (
    "Pick two or three words nobody else says, ideally with a rare word or a "
    "made-up name."
)


def assess_phrase_quality(phrase: str) -> PhraseQuality | None:
    """Warn about a phrase the room itself is likely to say; ``None`` if fine.

    Never raises on odd input (punctuation, digits, an empty string): the caller
    is a save path, and a quality hint must not be able to fail one.
    """
    try:
        tokens = normalize_phrase_for_match(phrase)
    except Exception:  # noqa: BLE001 — a hint may never break the save
        return None
    if not tokens:
        return None
    folded = " ".join(tokens)
    if folded in _MEDIA_QUOTES:
        return PhraseQuality(
            code=QUALITY_MEDIA_QUOTE,
            message=(
                f"“{phrase.strip()}” is a well-known line from a film, series "
                "or song, so a TV or speaker in the room can say it too."
            ),
            suggestion=_SUGGESTION,
        )
    if all(token in _COMMON_WORDS for token in tokens):
        return PhraseQuality(
            code=QUALITY_TOO_COMMON,
            message=(
                f"Every word in “{phrase.strip()}” also occurs in everyday "
                "conversation, so the room can trigger it by accident."
            ),
            suggestion=_SUGGESTION,
        )
    return None
