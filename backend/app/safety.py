"""Server-side safety checks: emergency phrases and the booking host allow-list.

The emergency check runs on what the caller says (the problem description and notes for the
doctor) so an emergency is caught even if the voice model misses it. It errs towards matching:
a false alarm costs a polite "please ring 999", a miss costs far more.
"""

import re
from collections.abc import Iterable
from urllib.parse import urlparse

# Product spec section 8: chest pain, trouble breathing, signs of a stroke, heavy bleeding,
# a fall with injury, thoughts of self-harm. Written in normalised form: lower case, no
# apostrophes ("can't" becomes "cant"), single spaces.
EMERGENCY_PHRASES: dict[str, tuple[str, ...]] = {
    "chest pain": (
        "chest pain",
        "chest pains",
        "pain in my chest",
        "pains in my chest",
        "chest hurts",
        "chest is hurting",
        "tight chest",
        "tightness in my chest",
        "chest feels tight",
    ),
    "trouble breathing": (
        "trouble breathing",
        "difficulty breathing",
        "struggling to breathe",
        "cant breathe",
        "cannot breathe",
        "can not breathe",
        "hard to breathe",
        "fighting for breath",
        "gasping for breath",
    ),
    "signs of a stroke": (
        "signs of a stroke",
        "having a stroke",
        "think its a stroke",
        "might be a stroke",
        "face is drooping",
        "face drooping",
        "face has dropped",
        "slurred speech",
        "speech is slurred",
        "slurring my words",
        "cant lift my arm",
        "cannot lift my arm",
        "arm is weak",
        "arm weakness",
        "arm has gone weak",
    ),
    "heavy bleeding": (
        "heavy bleeding",
        "bleeding heavily",
        "bleeding a lot",
        "bleeding badly",
        "wont stop bleeding",
        "cant stop the bleeding",
        "lot of blood",
        "losing blood",
    ),
    "a fall with injury": (
        "bad fall",
        "nasty fall",
        "fell and hurt",
        "fell over and hurt",
        "fell and cant get up",
        "fallen and cant get up",
        "cant get up off the floor",
        "hit my head",
        "banged my head",
    ),
    "thoughts of self-harm": (
        "self harm",
        "harm myself",
        "harming myself",
        "hurt myself on purpose",
        "kill myself",
        "killing myself",
        "end my life",
        "ending my life",
        "take my own life",
        "suicide",
        "suicidal",
        "want to die",
        "dont want to live",
        "dont want to be here anymore",
        "better off dead",
    ),
    "fitting": (
        "having a fit",
        "had a fit",
        "is fitting",
        "seizure",
        "seizures",
        "convulsing",
        "convulsion",
    ),
    "severe allergic reaction": (
        "anaphylaxis",
        "anaphylactic",
        "throat is swelling",
        "throat is closing",
        "tongue is swelling",
        "lips are swelling",
        "face is swelling up",
        "severe allergic reaction",
    ),
    "collapse": (
        "collapsed",
        "unconscious",
        "passed out",
        "wont wake up",
        "overdose",
    ),
}

_APOSTROPHES = re.compile(r"['‘’ʼ`]")
_NON_WORD = re.compile(r"[^a-z0-9]+")


def _normalise(text: str) -> str:
    text = _APOSTROPHES.sub("", text.lower())
    return " " + _NON_WORD.sub(" ", text).strip() + " "


_PATTERNS: tuple[tuple[str, str], ...] = tuple(
    (category, f" {phrase} ")
    for category, phrases in EMERGENCY_PHRASES.items()
    for phrase in phrases
)


def normalise_text(text: str) -> str:
    """Lower case, no apostrophes, words separated by single spaces, padded with spaces."""
    return _normalise(text)


def first_match(text: str | None, phrases: dict[str, tuple[str, ...]]) -> str | None:
    """The key of the first phrase group with a whole-phrase match in the text, or None.
    Phrases are written in normalised form (see EMERGENCY_PHRASES)."""
    if not text:
        return None
    normalised = _normalise(text)
    for key, group in phrases.items():
        if any(f" {phrase} " in normalised for phrase in group):
            return key
    return None


def find_emergency(text: str | None) -> str | None:
    """Return the emergency category the text mentions, or None.

    Matching is on whole words, case-insensitive and ignores punctuation, so "Chest pain!"
    matches and "chest of drawers" does not.
    """
    if not text:
        return None
    normalised = _normalise(text)
    for category, pattern in _PATTERNS:
        if pattern in normalised:
            return category
    return None


def booking_host(url: str) -> str | None:
    """Return the lower-case host of an http(s) URL, or None if it is not one."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    return parsed.hostname.lower() if parsed.hostname else None


def is_booking_host_allowed(url: str, allowed_hosts: Iterable[str]) -> bool:
    """True when the URL's host is exactly one of the allowed hosts. Subdomains do not count."""
    host = booking_host(url)
    if host is None:
        return False
    return host in {h.strip().lower() for h in allowed_hosts if h.strip()}


# ---------------------------------------------------------------------------
# What the caller said, from the live transcript (ported from the prototype)
# ---------------------------------------------------------------------------

_YES = re.compile(
    r"\b(yes|yeah|yep|yup|book it|go ahead|please do|do it|thats fine|that is fine|ok book|"
    r"okay book)\b"
)
_HESITATION = re.compile(r"\b(no|not|dont|wait|hold on|hang on)\b")
_STOP = re.compile(
    r"\b(stop|cancel everything|cancel it|cancel the booking|dont book|do not book|forget it)\b"
)


def is_yes(text: str | None) -> bool:
    """A clear yes. "Yes but not Thursday" and "no, wait" are not a clear yes."""
    normalised = _normalise(text or "")
    if not _YES.search(normalised):
        return False
    return not _HESITATION.search(normalised) or bool(
        re.search(r"\byes\b.*\bbook it\b", normalised)
    )


def is_stop(text: str | None) -> bool:
    """The caller asked to stop or cancel."""
    return bool(_STOP.search(_normalise(text or "")))
