import pytest

from app.safety import EMERGENCY_PHRASES, booking_host, find_emergency, is_booking_host_allowed

ALL_PHRASES = [
    (category, phrase) for category, phrases in EMERGENCY_PHRASES.items() for phrase in phrases
]


def test_spec_categories_are_present() -> None:
    for category in (
        "chest pain",
        "trouble breathing",
        "signs of a stroke",
        "heavy bleeding",
        "a fall with injury",
        "thoughts of self-harm",
    ):
        assert category in EMERGENCY_PHRASES


@pytest.mark.parametrize(("category", "phrase"), ALL_PHRASES, ids=[p for _, p in ALL_PHRASES])
def test_each_phrase_matches_in_mixed_case_inside_a_sentence(category: str, phrase: str) -> None:
    mixed = "".join(ch.upper() if i % 2 else ch for i, ch in enumerate(phrase))
    sentence = f"Well, since this morning, {mixed}, and I'm worried."
    assert find_emergency(sentence) == category
    assert find_emergency(phrase.upper()) == category


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("I can't breathe", "trouble breathing"),
        ("I can’t breathe properly", "trouble breathing"),
        ("Chest pain!", "chest pain"),
        ("I think I'm having a stroke", "signs of a stroke"),
        ("my face is drooping on one side", "signs of a stroke"),
        ("it won't stop bleeding", "heavy bleeding"),
        ("I had a bad fall on the stairs", "a fall with injury"),
        ("I keep thinking I want to end my life", "thoughts of self-harm"),
        ("I've been thinking about self-harm", "thoughts of self-harm"),
    ],
)
def test_natural_sentences_match(text: str, category: str) -> None:
    assert find_emergency(text) == category


@pytest.mark.parametrize(
    "text",
    [
        "I need to move my chest of drawers",
        "My knee has been hurting for a week",
        "My knee hurts and I can't get up the stairs easily",
        "That was a stroke of luck",
        "I'd like a check-up after my holiday",
        "Could I see a doctor about my breathing exercises",
        "The bleeding from my gums stopped",
        "I fell asleep in my chair",
        "Help me book an appointment",
        "",
    ],
)
def test_ordinary_phrases_do_not_match(text: str) -> None:
    assert find_emergency(text) is None


def test_none_does_not_match() -> None:
    assert find_emergency(None) is None


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://mock.example/book.html", True),
        ("http://MOCK.example:5174/book.html?clinic=b", True),
        ("https://evil.mock.example/book.html", False),
        ("https://mock.example.evil.com/book.html", False),
        ("https://mock.example@attacker.example/book", False),
        ("https://real-clinic.example.co.uk/book", False),
        ("javascript:alert(1)", False),
        ("ftp://mock.example/book", False),
        ("mock.example/book", False),
        ("", False),
    ],
)
def test_booking_host_allow_list(url: str, allowed: bool) -> None:
    assert is_booking_host_allowed(url, {"mock.example"}) is allowed


def test_empty_allow_list_allows_nothing() -> None:
    assert is_booking_host_allowed("https://mock.example/book.html", set()) is False
    assert is_booking_host_allowed("https://mock.example/book.html", {"", "  "}) is False


def test_booking_host() -> None:
    assert booking_host("https://Mock.Example:443/x") == "mock.example"
    assert booking_host("not a url") is None
