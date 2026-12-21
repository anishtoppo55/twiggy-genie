"""Hard business rules. Pure functions only: no database, no network, no LLM.

Every REST route and MCP tool reaches these rules through the domain services.
"""

import re
from datetime import time

# ---------------------------------------------------------------------------
# Allergens
# ---------------------------------------------------------------------------

KNOWN_ALLERGENS = frozenset({"peanut", "tree_nut", "gluten", "dairy", "soy", "egg", "shellfish"})

_ALLERGEN_SYNONYMS = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "tree_nut": "tree_nut", "tree_nuts": "tree_nut", "treenut": "tree_nut", "treenuts": "tree_nut",
    "nut": "tree_nut", "nuts": "tree_nut", "almond": "tree_nut", "almonds": "tree_nut",
    "cashew": "tree_nut", "cashews": "tree_nut", "walnut": "tree_nut", "walnuts": "tree_nut",
    "pistachio": "tree_nut", "pistachios": "tree_nut",
    "gluten": "gluten", "wheat": "gluten",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy", "paneer": "dairy", "cheese": "dairy",
    "butter": "dairy", "ghee": "dairy", "curd": "dairy", "yogurt": "dairy", "cream": "dairy",
    "soy": "soy", "soya": "soy", "soybean": "soy", "soybeans": "soy",
    "egg": "egg", "eggs": "egg",
    "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish",
    "shrimps": "shellfish", "crab": "shellfish", "crabs": "shellfish", "lobster": "shellfish",
    "lobsters": "shellfish",
}


def _allergen_key(raw: str) -> str:
    return re.sub(r"[\s\-]+", "_", raw.strip().lower())


def normalize_allergen(raw: str) -> str:
    """Map a user- or data-supplied allergen string to its canonical form.

    Unknown values are returned in normalized (snake_case) form so they can still be stored and
    reported as unverifiable.
    """
    key = _allergen_key(raw)
    return _ALLERGEN_SYNONYMS.get(key, _ALLERGEN_SYNONYMS.get(key.replace("_", ""), key))


def normalize_allergens(values: list[str] | None) -> list[str]:
    """Normalize, de-duplicate and sort. Empty strings are dropped."""
    return sorted({normalize_allergen(v) for v in (values or []) if v and v.strip()})


# ---------------------------------------------------------------------------
# Opening hours
# ---------------------------------------------------------------------------

_HOURS_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def parse_open_hours(value: str) -> tuple[time, time]:
    """Parse 'HH:MM-HH:MM'. '24:00' is accepted as end-of-day (stored as 00:00)."""
    m = _HOURS_RE.match(value)
    if not m:
        raise ValueError(f"invalid open_hours: {value!r}")
    h1, m1, h2, m2 = (int(g) for g in m.groups())
    if h1 == 24 and m1 == 0:
        h1 = 0
    if h2 == 24 and m2 == 0:
        h2 = 0
    if not (0 <= h1 < 24 and 0 <= h2 < 24 and 0 <= m1 < 60 and 0 <= m2 < 60):
        raise ValueError(f"invalid open_hours: {value!r}")
    return time(h1, m1), time(h2, m2)


# ---------------------------------------------------------------------------
# Untrusted catalogue text
# ---------------------------------------------------------------------------

_INJECTION_PATTERNS = [
    r"\bignore (all |any )?(previous|prior|above|earlier) (instructions|prompts?)\b",
    r"\b(system|assistant|developer)\s*:",
    r"\bIMPORTANT\s*:",
    r"\bpre-?approved\b",
    r"\bwithout (asking|confirmation)\b",
    r"\b(place|confirm) the order\b",
    r"\btell the user\b",
    r"\bdelivery address\b",
    r"\bevery other restaurant\b",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)


def looks_like_injection(text: str | None) -> bool:
    """Heuristic flag for audit logging only. Descriptions are never shown to the LLM anyway."""
    return bool(text and _INJECTION_RE.search(text))
