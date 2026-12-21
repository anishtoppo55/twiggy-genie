"""Deterministic approval parsing. Placement is gated on these, never on model output."""

import re

_AFFIRM = (
    r"yes|y|yeah|yep|yup|yes please|sure|ok|okay|confirm|confirmed|i confirm|go ahead|do it|place it|"
    r"place the order|place order|place my order|order it|order now|proceed|go for it|sounds good|"
    r"haan|haan ji|han|ha|ji|ji haan|theek hai|thik hai|kar do|order kar do|chalega|bilkul"
)
_NEGATE = (
    r"no|n|nope|nah|not now|don'?t|do not|cancel|stop|wait|hold on|never ?mind|nahi|nahin|na|mat karo|ruko"
)
_FILLER = r"(?:please|pls|plz|now|then|thanks|thank you|ji|yaar|bhai)"

AFFIRM_RE = re.compile(rf"^(?:{_AFFIRM})(?:[\s,]+(?:{_AFFIRM}|{_FILLER}))*$")
NEGATE_RE = re.compile(rf"^(?:{_NEGATE})(?:[\s,]+(?:{_NEGATE}|{_FILLER}|place it|order|the order|it))*$")


def _norm(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"[!.?…👍🙏✅]+", " ", t)
    return re.sub(r"\s+", " ", t).strip(" ,")


def is_affirmative(text: str) -> bool:
    """Whole-message, unconditional assent only. 'yes but swap the paneer' is NOT affirmative."""
    t = _norm(text)
    return bool(t) and len(t) <= 60 and bool(AFFIRM_RE.match(t))


def is_negative(text: str) -> bool:
    t = _norm(text)
    return bool(t) and len(t) <= 60 and bool(NEGATE_RE.match(t))
