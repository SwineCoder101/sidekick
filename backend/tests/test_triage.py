"""Table-driven tests for the call decision tree (app.triage.decide). Pure, no I/Out."""

from datetime import date

import pytest

from app.safety import EMERGENCY_PHRASES
from app.triage import (
    RED_FLAG_CATEGORIES,
    SAY,
    TriageAnswers,
    TriageOutcome,
    age_on,
    decide,
)

Out = TriageOutcome
NO_TO_ALL_ABOVE = {"life_threatening": "no", "needs_care_today": "no", "pharmacy_condition": "no"}


def answers(
    words: str, age: int | None = 78, sex: str | None = None, **given: str
) -> TriageAnswers:
    return TriageAnswers(caller_words=words, age=age, sex=sex, **given)  # type: ignore[arg-type]


CASES = [
    # (id, words, answers, age, sex, outcome, matched_rule)
    # EMERGENCY_999
    (
        "999 red flag in words",
        "I've got chest pain and feel sick",
        {},
        78,
        None,
        Out.emergency_999,
        "red_flag:chest pain",
    ),
    (
        "999 FAST stroke sign",
        "Her face is drooping on one side",
        {"life_threatening": "no"},
        78,
        None,
        Out.emergency_999,
        "red_flag:signs of a stroke",
    ),
    (
        "999 fitting",
        "My husband is having a seizure",
        {},
        78,
        None,
        Out.emergency_999,
        "red_flag:fitting",
    ),
    (
        "999 allergic reaction",
        "My lips are swelling after the nuts",
        {},
        78,
        None,
        Out.emergency_999,
        "red_flag:severe allergic reaction",
    ),
    (
        "999 answered yes",
        "I feel awful",
        {"life_threatening": "yes"},
        78,
        None,
        Out.emergency_999,
        "q1:yes",
    ),
    # URGENT_SAME_DAY
    (
        "same day: fracture words",
        "I fell and I think its broken, my wrist",
        {"life_threatening": "no"},
        78,
        None,
        Out.urgent_same_day,
        "same_day:suspected_fracture",
    ),
    (
        "same day: deep cut",
        "I have a deep cut on my hand",
        {"life_threatening": "no", "needs_care_today": "no"},
        78,
        None,
        Out.urgent_same_day,
        "same_day:deep_cut",
    ),
    (
        "same day: answered yes",
        "My knee is very swollen",
        {"life_threatening": "no", "needs_care_today": "yes"},
        78,
        None,
        Out.urgent_same_day,
        "q2:yes",
    ),
    (
        "same day: young child fever",
        "My child has a high temperature",
        {"life_threatening": "no"},
        30,
        None,
        Out.urgent_same_day,
        "same_day:high_fever_young_child",
    ),
    # PHARMACY
    (
        "pharmacy: sore throat",
        "I have a sore throat",
        {**NO_TO_ALL_ABOVE, "pharmacy_condition": "yes"},
        78,
        None,
        Out.pharmacy,
        "pharmacy_first:sore_throat",
    ),
    (
        "pharmacy: shingles",
        "I think it might be shingles",
        {**NO_TO_ALL_ABOVE, "pharmacy_condition": "yes"},
        70,
        None,
        Out.pharmacy,
        "pharmacy_first:shingles",
    ),
    (
        "pharmacy: UTI, eligible woman",
        "I have a water infection",
        {**NO_TO_ALL_ABOVE, "pharmacy_condition": "yes"},
        40,
        "female",
        Out.pharmacy,
        "pharmacy_first:uti",
    ),
    # TELEPHONE_APPOINTMENT
    (
        "telephone: repeat prescription",
        "I need a repeat prescription",
        {**NO_TO_ALL_ABOVE, "needs_in_person": "no"},
        78,
        None,
        Out.telephone_appointment,
        "telephone:repeat_prescription",
    ),
    (
        "telephone: test results",
        "I'm calling about my blood test results",
        {**NO_TO_ALL_ABOVE, "needs_in_person": "no"},
        78,
        None,
        Out.telephone_appointment,
        "telephone:test_results",
    ),
    (
        "telephone: fit note",
        "I need a fit note for work",
        {**NO_TO_ALL_ABOVE, "needs_in_person": "no"},
        50,
        None,
        Out.telephone_appointment,
        "telephone:fit_note",
    ),
    # FACE_TO_FACE
    (
        "face to face: knee",
        "My knee has been hurting for a week",
        {**NO_TO_ALL_ABOVE, "needs_in_person": "yes"},
        78,
        None,
        Out.face_to_face,
        "q4:yes",
    ),
    (
        "face to face: rash",
        "I have a rash that won't go away",
        {**NO_TO_ALL_ABOVE, "needs_in_person": "yes"},
        78,
        None,
        Out.face_to_face,
        "q4:yes",
    ),
    (
        "face to face: UTI outside age range",
        "I have a water infection",
        {**NO_TO_ALL_ABOVE, "pharmacy_condition": "yes", "needs_in_person": "yes"},
        78,
        "female",
        Out.face_to_face,
        "q4:yes",
    ),
    # URGENT_GP_CALLBACK (when unsure, escalate)
    (
        "unsure: q1 unsure",
        "I feel strange",
        {"life_threatening": "unsure"},
        78,
        None,
        Out.urgent_gp_callback,
        "unsure:q1",
    ),
    ("unsure: q1 not asked", "My knee hurts", {}, 78, None, Out.urgent_gp_callback, "unsure:q1"),
    (
        "unsure: q2 unsure",
        "My knee hurts",
        {"life_threatening": "no", "needs_care_today": "unsure"},
        78,
        None,
        Out.urgent_gp_callback,
        "unsure:q2",
    ),
    (
        "unsure: pharmacy yes but nothing named",
        "I just feel off",
        {**NO_TO_ALL_ABOVE, "pharmacy_condition": "yes"},
        78,
        None,
        Out.urgent_gp_callback,
        "unsure:q3",
    ),
    (
        "unsure: no in-person need but not phone-suitable",
        "My knee hurts",
        {**NO_TO_ALL_ABOVE, "needs_in_person": "no"},
        78,
        None,
        Out.urgent_gp_callback,
        "unsure:q4",
    ),
    (
        "unsure: q4 unsure",
        "My knee hurts",
        {**NO_TO_ALL_ABOVE, "needs_in_person": "unsure"},
        78,
        None,
        Out.urgent_gp_callback,
        "unsure:q4",
    ),
]


@pytest.mark.parametrize(
    ("words", "given", "age", "sex", "outcome", "rule"),
    [c[1:] for c in CASES],
    ids=[c[0] for c in CASES],
)
def test_decide(
    words: str,
    given: dict[str, str],
    age: int | None,
    sex: str | None,
    outcome: TriageOutcome,
    rule: str,
) -> None:
    decision = decide(answers(words, age=age, sex=sex, **given))
    assert (decision.outcome, decision.matched_rule) == (outcome, rule)
    assert decision.reason
    assert decision.red_flags_checked == RED_FLAG_CATEGORIES


def test_at_least_two_cases_per_outcome() -> None:
    counts = {o: sum(1 for c in CASES if c[5] == o) for o in TriageOutcome}
    assert all(n >= 2 for n in counts.values()), counts


def test_order_red_flag_beats_pharmacy_condition() -> None:
    decision = decide(
        answers(
            "I have a sore throat and now I can't breathe",
            **NO_TO_ALL_ABOVE | {"pharmacy_condition": "yes", "needs_in_person": "yes"},
        )
    )
    assert decision.outcome == Out.emergency_999


def test_order_same_day_beats_pharmacy_and_face_to_face() -> None:
    decision = decide(
        answers(
            "My sore throat is getting worse fast",
            **NO_TO_ALL_ABOVE | {"pharmacy_condition": "yes", "needs_in_person": "yes"},
        )
    )
    assert decision.outcome == Out.urgent_same_day


def test_words_never_pull_down_to_a_lower_branch() -> None:
    # She said no to a pharmacy condition; a pharmacy word must not override that.
    decision = decide(answers("I have a sore throat", **NO_TO_ALL_ABOVE, needs_in_person="yes"))
    assert decision.outcome == Out.face_to_face


def test_unknown_age_is_not_pharmacy_eligible() -> None:
    decision = decide(
        answers(
            "I have a sore throat",
            age=None,
            **NO_TO_ALL_ABOVE | {"pharmacy_condition": "yes", "needs_in_person": "yes"},
        )
    )
    assert decision.outcome == Out.face_to_face


def test_every_red_flag_category_goes_to_999() -> None:
    for category, phrases in EMERGENCY_PHRASES.items():
        decision = decide(answers(f"well, {phrases[0]}", **NO_TO_ALL_ABOVE, needs_in_person="yes"))
        assert decision.outcome == Out.emergency_999, category


@pytest.mark.parametrize(
    ("travel", "needs_taxi"), [("yes", False), ("no", True), ("unsure", True), (None, False)]
)
def test_needs_taxi_only_for_face_to_face(travel: str | None, needs_taxi: bool) -> None:
    given = {**NO_TO_ALL_ABOVE, "needs_in_person": "yes"}
    if travel:
        given["can_travel_alone"] = travel
    assert decide(answers("My knee hurts", **given)).needs_taxi is needs_taxi


def test_needs_taxi_is_ignored_for_other_outcomes() -> None:
    decision = decide(
        answers(
            "I need a repeat prescription",
            **NO_TO_ALL_ABOVE,
            needs_in_person="no",
            can_travel_alone="no",
        )
    )
    assert decision.outcome == Out.telephone_appointment and decision.needs_taxi is False


def test_spoken_sentences_route_and_never_diagnose() -> None:
    assert set(SAY) == set(TriageOutcome)
    banned = ("diagnos", "you have", "it is probably", "sounds like", "take ", "tablet", "medicine")
    for outcome, sentence in SAY.items():
        lowered = sentence.lower()
        assert not any(b in lowered for b in banned), (outcome, sentence)
    assert "999" in SAY[Out.emergency_999]
    assert "111" in SAY[Out.urgent_same_day]


def test_age_on() -> None:
    assert age_on(date(1948, 3, 14), date(2026, 11, 28)) == 78
    assert age_on(date(1948, 12, 1), date(2026, 11, 28)) == 77
