"""The Sidekick call decision tree, as deterministic rules. Pure: no I/O.

    ILLUSTRATIVE DEMONSTRATION LOGIC ONLY. The questions, phrase lists, age ranges and
    thresholds below are examples. They have not been clinically reviewed and must be signed
    off by a GP and a clinical safety officer (DCB0129 and DCB0160) before any real use.

The backend owns this tree. The voice agent asks the screening questions and passes the
caller's words and her yes/no/unsure answers; it never chooses a branch. H agents never see
the tree. Outcomes route the caller to a kind of care. They are never a diagnosis and never
advice on treatment.

Questions, in order. The first YES decides:

    1. Life-threatening symptoms?            YES -> EMERGENCY_999
    2. Needs care today, but not 999?        YES -> URGENT_SAME_DAY
    3. Pharmacy First condition?             YES -> PHARMACY
    4. Does a GP need to see them in person? NO  -> TELEPHONE_APPOINTMENT
                                             YES -> FACE_TO_FACE
    5. (Face to face) Can they get there alone? NO -> needs_taxi

When unsure, escalate: a question answered "unsure" or not answered, or an answer that no
branch clearly fits, ends at URGENT_GP_CALLBACK, never at a lower branch. Words that point to a
higher branch override a "no" (a red flag in her words is an emergency whatever she answered);
words never pull the caller down to a lower branch.
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from app.safety import EMERGENCY_PHRASES, find_emergency, first_match

Answer = Literal["yes", "no", "unsure"]


class TriageOutcome(StrEnum):
    emergency_999 = "emergency_999"
    urgent_same_day = "urgent_same_day"
    pharmacy = "pharmacy"
    telephone_appointment = "telephone_appointment"
    face_to_face = "face_to_face"
    urgent_gp_callback = "urgent_gp_callback"


# ---------------------------------------------------------------------------
# Rule data (illustrative). Phrases are in normalised form: lower case, no apostrophes.
# ---------------------------------------------------------------------------

#: Question 1. The red flags are safety.EMERGENCY_PHRASES, shared with the live-transcript check.
RED_FLAG_CATEGORIES: tuple[str, ...] = tuple(EMERGENCY_PHRASES)

#: Question 2. Needs care today, but not 999.
SAME_DAY_PHRASES: dict[str, tuple[str, ...]] = {
    "suspected_fracture": (
        "might be broken",
        "think its broken",
        "think i broke",
        "think ive broken",
        "fracture",
        "cant put weight on",
        "cannot put any weight on",
    ),
    "deep_cut": ("deep cut", "needs stitches", "might need stitches", "cut is gaping"),
    "high_fever_young_child": (
        "baby has a high temperature",
        "baby has a fever",
        "child has a high temperature",
        "child has a fever",
        "toddler has a high temperature",
        "toddler has a fever",
    ),
    "getting_worse_fast": (
        "getting worse fast",
        "getting worse quickly",
        "getting worse very quickly",
        "much worse today",
        "rapidly getting worse",
    ),
}


@dataclass(frozen=True)
class PharmacyCondition:
    phrases: tuple[str, ...]
    min_age: int
    max_age: int | None = None
    female_only: bool = False


#: Question 3. NHS Pharmacy First conditions, with illustrative eligibility.
PHARMACY_FIRST: dict[str, PharmacyCondition] = {
    "sore_throat": PharmacyCondition(("sore throat", "throat is sore", "throat hurts"), 5),
    "earache": PharmacyCondition(("earache", "ear ache", "ear hurts", "ear is hurting"), 1, 17),
    "sinusitis": PharmacyCondition(("sinusitis", "sinus pain", "blocked sinuses"), 12),
    "uti": PharmacyCondition(
        ("uti", "urine infection", "water infection", "burns when i pee", "cystitis"),
        16,
        64,
        female_only=True,
    ),
    "shingles": PharmacyCondition(("shingles",), 18),
    "impetigo": PharmacyCondition(("impetigo",), 1),
    "infected_insect_bite": PharmacyCondition(
        ("infected insect bite", "insect bite", "bite is infected", "infected bite"), 1
    ),
}

#: Question 4, NO branch. Requests that suit a telephone appointment.
TELEPHONE_SUITABLE: dict[str, tuple[str, ...]] = {
    "repeat_prescription": (
        "repeat prescription",
        "renew my prescription",
        "run out of my tablets",
        "run out of my medication",
        "more of my tablets",
    ),
    "medication_question": (
        "question about my medication",
        "question about my tablets",
        "about my medication",
        "about my tablets",
    ),
    "test_results": ("test results", "blood test results", "my results"),
    "fit_note": ("fit note", "sick note"),
    "follow_up": ("follow up", "follow up on", "check up on my", "review of my"),
}


# ---------------------------------------------------------------------------
# Input and output
# ---------------------------------------------------------------------------


class TriageAnswers(BaseModel):
    """What the voice agent passes: her own words and her answers to the screening questions."""

    caller_words: str
    life_threatening: Answer | None = None
    needs_care_today: Answer | None = None
    pharmacy_condition: Answer | None = None
    needs_in_person: Answer | None = None
    can_travel_alone: Answer | None = None
    # From the profile, not from the conversation. Unknown means "not eligible" where a
    # Pharmacy First rule depends on it.
    age: int | None = None
    sex: Literal["female", "male"] | None = None


@dataclass(frozen=True)
class TriageDecision:
    outcome: TriageOutcome
    matched_rule: str
    reason: str
    needs_taxi: bool = False
    red_flags_checked: tuple[str, ...] = RED_FLAG_CATEGORIES


def age_on(date_of_birth: date, today: date) -> int:
    before_birthday = (today.month, today.day) < (date_of_birth.month, date_of_birth.day)
    return today.year - date_of_birth.year - int(before_birthday)


def _eligible(condition: PharmacyCondition, age: int | None, sex: str | None) -> bool:
    if age is None or age < condition.min_age:
        return False
    if condition.max_age is not None and age > condition.max_age:
        return False
    return not (condition.female_only and sex != "female")


def _unsure(question: str, why: str) -> TriageDecision:
    return TriageDecision(TriageOutcome.urgent_gp_callback, f"unsure:{question}", why)


def decide(answers: TriageAnswers) -> TriageDecision:
    """Walk the tree in order. The first YES decides; when unsure, escalate."""
    words = answers.caller_words

    # 1. Life-threatening symptoms?
    flag = find_emergency(words)
    if flag:
        return TriageDecision(
            TriageOutcome.emergency_999, f"red_flag:{flag}", f"Red flag in her words: {flag}."
        )
    if answers.life_threatening == "yes":
        return TriageDecision(
            TriageOutcome.emergency_999, "q1:yes", "She said there are life-threatening symptoms."
        )
    if answers.life_threatening != "no":
        return _unsure("q1", "Life-threatening symptoms were not ruled out.")

    # 2. Needs care today, but not 999?
    same_day = first_match(words, SAME_DAY_PHRASES)
    if same_day:
        return TriageDecision(
            TriageOutcome.urgent_same_day,
            f"same_day:{same_day}",
            f"Her words suggest care is needed today: {same_day.replace('_', ' ')}.",
        )
    if answers.needs_care_today == "yes":
        return TriageDecision(
            TriageOutcome.urgent_same_day, "q2:yes", "She said she needs care today."
        )
    if answers.needs_care_today != "no":
        return _unsure("q2", "Whether she needs care today was not ruled out.")

    # 3. Pharmacy First condition? Only on a clear yes, a named condition and eligibility.
    if answers.pharmacy_condition == "yes":
        named = first_match(words, {k: c.phrases for k, c in PHARMACY_FIRST.items()})
        if named is None:
            return _unsure("q3", "She said yes to a pharmacy condition, but none was named.")
        if _eligible(PHARMACY_FIRST[named], answers.age, answers.sex):
            return TriageDecision(
                TriageOutcome.pharmacy,
                f"pharmacy_first:{named}",
                f"A Pharmacy First condition she is eligible for: {named.replace('_', ' ')}.",
            )
        # Named but outside Pharmacy First eligibility: a pharmacy does not fit; ask question 4.
    elif answers.pharmacy_condition != "no":
        return _unsure("q3", "Whether it is a Pharmacy First condition was not settled.")

    # 4. Does a GP need to see them in person?
    if answers.needs_in_person == "yes":
        needs_taxi = answers.can_travel_alone in ("no", "unsure")
        return TriageDecision(
            TriageOutcome.face_to_face,
            "q4:yes",
            "A GP needs to see her in person.",
            needs_taxi=needs_taxi,
        )
    if answers.needs_in_person == "no":
        telephone = first_match(words, TELEPHONE_SUITABLE)
        if telephone:
            return TriageDecision(
                TriageOutcome.telephone_appointment,
                f"telephone:{telephone}",
                f"Suits a telephone appointment: {telephone.replace('_', ' ')}.",
            )
        return _unsure("q4", "No in-person need, but the request is not one that suits the phone.")
    return _unsure("q4", "Whether a GP needs to see her in person was not settled.")


#: The sentence the voice agent says next, per outcome. Where to go next only: no diagnosis,
#: no treatment advice.
SAY: dict[TriageOutcome, str] = {
    TriageOutcome.emergency_999: "This sounds urgent. Please hang up and call 999 now.",
    TriageOutcome.urgent_same_day: (
        "This needs looking at today. Please call NHS 111, or go to an urgent treatment centre "
        "or A&E. If you get worse or feel very unwell, call 999."
    ),
    TriageOutcome.pharmacy: (
        "A pharmacist can help with this, without a GP appointment. Any pharmacy that offers "
        "the NHS Pharmacy First service can see you. If you get worse, call NHS 111."
    ),
    TriageOutcome.telephone_appointment: (
        "A telephone appointment with a GP is the right fit for this. I can't book those yet, "
        "so please ring your GP practice and ask for one. I'll send you a note of this call."
    ),
    TriageOutcome.face_to_face: (
        "A GP should see you in person. I can look for an appointment for you."
    ),
    TriageOutcome.urgent_gp_callback: (
        "I want to make sure you get the right help. Please ring your GP practice today and ask "
        "for an urgent call back. If you get worse, call NHS 111, or 999 in an emergency."
    ),
}

TAXI_SAY = (
    "I've noted that you'll need help getting there. I can't book a taxi yet, so please ask "
    "someone close to you to help with the journey."
)
