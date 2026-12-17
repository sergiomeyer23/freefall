"""Hands-free: Live acts only on what is said after the assistant's name.

The microphone stays open, so the model also hears a video, a colleague or a
phone call. The prompt asks it to stay quiet then; this gate makes sure in code.
"""

from __future__ import annotations

import re
import unicodedata

NAME_ALONE_S = 8.0  # "Computador" ... pause ... the request
SLEEP, WAKE = "dormir", "acordar"  # "Computador, dormir": hear nothing until "Computador, acordar"

# Answers to what Freefall itself asked (its confirmation card, its stop).
# The app handles them; they never start an action.
CONTROL = frozenset(
    {
        "confirmar",
        "confirmo",
        "confirma",
        "confirmado",
        "cancelar",
        "cancela",
        "cancele",
        "nao",
        "pare",
        "para",
        "parar",
        "pare tudo",
        "parar tudo",
        "stop",
    }
)


def plain(text: str) -> str:
    """Lower case, no accents, single spaces, no punctuation at the ends."""
    norm = unicodedata.normalize("NFD", text.lower())
    norm = "".join(c for c in norm if not unicodedata.combining(c))
    return " ".join(norm.split()).strip(" .!?,;:\"'")


class WakeGate:
    def __init__(self, word: str = ""):
        self.word = plain(word)
        self.addressed = not self.word  # may the model act on what was last heard?
        self._armed_until = float("-inf")  # the name was said alone
        self._open = False  # this utterance is the one the name announced
        self.asleep = False
        if self.word:
            self._name = re.compile(rf"\W*(?:(?:ok|ei|oi)\W+)?{re.escape(self.word)}\b\W*(.*)", re.DOTALL)

    def new_utterance(self, now: float) -> None:
        self._open = now < self._armed_until

    def heard(self, text: str, now: float) -> None:
        """`text`: everything transcribed so far in the current utterance."""
        if not self.word:
            return
        said = plain(text)
        if not said:
            return
        if m := self._name.match(said):
            rest = m.group(1).strip()
            self._armed_until = float("-inf") if rest else now + NAME_ALONE_S
        elif self._open or now < self._armed_until:
            rest = said
            self._open, self._armed_until = True, float("-inf")
        else:
            rest = ""
        if rest in (SLEEP, WAKE):
            self.asleep = rest == SLEEP
        self.addressed = bool(rest) and not self.asleep and rest not in CONTROL | {SLEEP, WAKE}
