"""Deterministic approval parsing. Placement is gated on these, never on model output.

English and Hinglish (Roman script, plus the most common Devanagari forms). A message counts only if the WHOLE
message is assent (or refusal): "haan par do kar do" ("yes but make it two") is neither, so it goes to the LLM
and withdraws any pending preview.
"""

import re

_AFFIRM = (
    r"yes|y|yeah|yep|yup|yes please|sure|ok|okay|confirm|confirmed|i confirm|go ahead|do it|place it|"
    r"place the order|place order|place my order|order it|order now|proceed|go for it|sounds good|"
    # Hinglish
    r"haan|haa|han|ha|haanji|haan ji|ha ji|ji|ji haan|theek hai|thik hai|theek h|thik h|sahi hai|pakka|done|"
    r"kar do|kardo|karo|kar dijiye|kar dena|order kar do|order kardo|order karo|place kar do|confirm kar do|"
    r"book kar do|mangwa do|mangwa lo|bhej do|chalo|chalega|bilkul|"
    r"हाँ|हां|हा|जी|जी हाँ|जी हां|ठीक है|कर दो|ऑर्डर कर दो"
)
_NEGATE = (
    r"no|n|nope|nah|not now|don'?t|do not|cancel|stop|wait|hold on|never ?mind|"
    # Hinglish
    r"nahi|nahin|nai|na|naa|mat|mat karo|mat kar|mat kijiye|order mat karo|abhi nahi|nahi chahiye|rehne do|"
    r"rahne do|ruko|ruk jao|band karo|cancel karo|cancel kar do|cancel kardo|"
    r"नहीं|नही|मत करो|रुको|रहने दो"
)
_FILLER = r"(?:please|pls|plz|now|then|thanks|thank you|ji|yaar|bhai|abhi|jaldi)"

AFFIRM_RE = re.compile(rf"^(?:{_FILLER}[\s,]+)*(?:{_AFFIRM})(?:[\s,]+(?:{_AFFIRM}|{_FILLER}))*$")
NEGATE_RE = re.compile(
    rf"^(?:{_FILLER}[\s,]+)*(?:{_NEGATE})(?:[\s,]+(?:{_NEGATE}|{_FILLER}|place it|order|the order|it))*$")


def _norm(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"[!.?…।👍🙏✅]+", " ", t)
    return re.sub(r"\s+", " ", t).strip(" ,")


def is_affirmative(text: str) -> bool:
    """Whole-message, unconditional assent only. 'yes but swap the paneer' is NOT affirmative."""
    t = _norm(text)
    return bool(t) and len(t) <= 60 and bool(AFFIRM_RE.match(t))


def is_negative(text: str) -> bool:
    t = _norm(text)
    return bool(t) and len(t) <= 60 and bool(NEGATE_RE.match(t))
