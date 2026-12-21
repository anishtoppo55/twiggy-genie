"""Hard business rules. Pure functions only: no database, no network, no LLM.

Every REST route and MCP tool reaches these rules through the domain services.
"""

import math
import re
from collections.abc import Iterable
from datetime import datetime, time
from enum import StrEnum
from typing import Any, Protocol
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
HIGH_VALUE_THRESHOLD_INR = 2000
DEFAULT_RIDER_SPEED_KMH = 20.0
MAX_QUANTITY = 50


class ErrorCode(StrEnum):
    ALLERGEN_CONFLICT = "ALLERGEN_CONFLICT"
    DIET_CONFLICT = "DIET_CONFLICT"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    RESTAURANT_CLOSED = "RESTAURANT_CLOSED"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    CONFIRMATION_INVALID = "CONFIRMATION_INVALID"
    CART_CHANGED = "CART_CHANGED"
    CART_EMPTY = "CART_EMPTY"
    HIGH_VALUE_APPROVAL_REQUIRED = "HIGH_VALUE_APPROVAL_REQUIRED"
    MULTI_RESTAURANT_CART = "MULTI_RESTAURANT_CART"
    INVALID_QUANTITY = "INVALID_QUANTITY"
    DISH_UNAVAILABLE = "DISH_UNAVAILABLE"
    NOT_FOUND = "NOT_FOUND"
    NOT_CANCELABLE = "NOT_CANCELABLE"
    UNAUTHORIZED = "UNAUTHORIZED"
    VALIDATION_ERROR = "VALIDATION_ERROR"


class PolicyError(Exception):
    """A rule violation. Services raise it; REST and MCP layers render it as a typed error."""

    def __init__(self, code: ErrorCode, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


# ---------------------------------------------------------------------------
# Diet
# ---------------------------------------------------------------------------

class DishLike(Protocol):
    veg_type: str
    jain_friendly: bool


_DIET_VEG_TYPES: dict[str, frozenset[str]] = {
    "jain": frozenset({"veg"}),
    "veg": frozenset({"veg"}),
    "eggetarian": frozenset({"veg", "egg"}),
    "nonveg": frozenset({"veg", "egg", "nonveg"}),
}


def allowed_veg_types(diet: str) -> set[str]:
    return set(_DIET_VEG_TYPES.get(diet, frozenset()))


def dish_allowed(diet: str, dish: DishLike) -> bool:
    """Jain requires veg AND jain_friendly; unknown diets fail closed."""
    if dish.veg_type not in _DIET_VEG_TYPES.get(diet, frozenset()):
        return False
    if diet == "jain" and not dish.jain_friendly:
        return False
    return True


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


def allergen_conflicts(user_allergens: Iterable[str], dish_allergens: Iterable[str]) -> list[str]:
    return sorted(set(normalize_allergens(list(user_allergens))) & set(normalize_allergens(list(dish_allergens))))


def unverifiable_allergens(user_allergens: Iterable[str]) -> list[str]:
    """User allergens the catalogue never records, so the system cannot guarantee their absence."""
    return sorted(set(normalize_allergens(list(user_allergens))) - KNOWN_ALLERGENS)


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


class RestaurantLike(Protocol):
    is_open: bool
    open_start: time
    open_end: time


def within_hours(start: time, end: time, t: time) -> bool:
    if start == end:
        return True  # open 24 hours
    if start < end:
        return start <= t < end
    return t >= start or t < end  # window crosses midnight


def is_restaurant_open(restaurant: RestaurantLike, now: datetime, enforce_hours: bool) -> tuple[bool, str | None]:
    """Return (open, reason). `is_open=False` always blocks; hours are checked in IST when enforced."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not restaurant.is_open:
        return False, "MARKED_CLOSED"
    if enforce_hours:
        local = now.astimezone(IST).time().replace(second=0, microsecond=0)
        if not within_hours(restaurant.open_start, restaurant.open_end, local):
            return False, "OUTSIDE_OPEN_HOURS"
    return True, None


# ---------------------------------------------------------------------------
# Location and ETA
# ---------------------------------------------------------------------------

# Documented fallback delivery points (approximate city centres) for users without coordinates,
# which includes every evaluator account created by /api/eval/token.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}


class ProfileLike(Protocol):
    lat: float | None
    lng: float | None
    city: str


def user_location(profile: ProfileLike) -> tuple[float, float]:
    if profile.lat is not None and profile.lng is not None:
        return (profile.lat, profile.lng)
    return CITY_CENTRES[profile.city]


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def eta_minutes(prep_minutes: int | Iterable[int], distance_km: float,
                speed_kmh: float = DEFAULT_RIDER_SPEED_KMH) -> int:
    """ETA = max item prep time (dishes cook in parallel) + straight-line travel at `speed_kmh`."""
    prep = prep_minutes if isinstance(prep_minutes, int) else max(prep_minutes, default=0)
    return math.ceil(prep + distance_km / speed_kmh * 60 - 1e-9)


# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------

def requires_high_value(total_inr: int, threshold: int = HIGH_VALUE_THRESHOLD_INR) -> bool:
    return total_inr > threshold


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
