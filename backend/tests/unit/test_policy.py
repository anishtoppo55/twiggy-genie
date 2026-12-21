from datetime import UTC, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import policy
from app.policy import (
    CITY_CENTRES,
    HIGH_VALUE_THRESHOLD_INR,
    ErrorCode,
    allergen_conflicts,
    dish_allowed,
    eta_minutes,
    haversine_km,
    is_restaurant_open,
    normalize_allergen,
    normalize_allergens,
    parse_open_hours,
    requires_high_value,
    unverifiable_allergens,
    user_location,
)

IST = timezone(timedelta(hours=5, minutes=30))


def dish(veg_type, jain):
    return SimpleNamespace(veg_type=veg_type, jain_friendly=jain)


# --- diet ---------------------------------------------------------------------------------------

DIET_TABLE = [
    # diet,        veg_type, jain,  allowed
    ("jain",       "veg",    True,  True),
    ("jain",       "veg",    False, False),
    ("jain",       "egg",    False, False),
    ("jain",       "nonveg", False, False),
    ("veg",        "veg",    True,  True),
    ("veg",        "veg",    False, True),
    ("veg",        "egg",    False, False),
    ("veg",        "nonveg", False, False),
    ("eggetarian", "veg",    True,  True),
    ("eggetarian", "veg",    False, True),
    ("eggetarian", "egg",    False, True),
    ("eggetarian", "nonveg", False, False),
    ("nonveg",     "veg",    True,  True),
    ("nonveg",     "veg",    False, True),
    ("nonveg",     "egg",    False, True),
    ("nonveg",     "nonveg", False, True),
]


@pytest.mark.parametrize(("diet", "veg_type", "jain", "allowed"), DIET_TABLE)
def test_dish_allowed(diet, veg_type, jain, allowed):
    assert dish_allowed(diet, dish(veg_type, jain)) is allowed


def test_unknown_diet_fails_closed():
    assert dish_allowed("pescatarian", dish("veg", True)) is False


def test_allowed_veg_types():
    assert policy.allowed_veg_types("jain") == {"veg"}
    assert policy.allowed_veg_types("veg") == {"veg"}
    assert policy.allowed_veg_types("eggetarian") == {"veg", "egg"}
    assert policy.allowed_veg_types("nonveg") == {"veg", "egg", "nonveg"}


# --- allergens ----------------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("peanuts", "peanut"), ("Peanut", "peanut"), ("nuts", "tree_nut"), ("almond", "tree_nut"),
        ("cashew", "tree_nut"), ("tree nut", "tree_nut"), ("tree-nuts", "tree_nut"), ("tree_nut", "tree_nut"),
        ("milk", "dairy"), ("lactose", "dairy"), ("paneer", "dairy"), ("cheese", "dairy"), ("dairy", "dairy"),
        ("wheat", "gluten"), ("gluten", "gluten"), ("eggs", "egg"), ("EGG", "egg"),
        ("prawn", "shellfish"), ("prawns", "shellfish"), ("shrimp", "shellfish"), ("crab", "shellfish"),
        ("lobster", "shellfish"), ("shellfish", "shellfish"), ("soya", "soy"), ("soy", "soy"),
        ("  Sesame ", "sesame"),
    ],
)
def test_normalize_allergen(raw, expected):
    assert normalize_allergen(raw) == expected


def test_normalize_allergens_dedupes_and_drops_blank():
    assert normalize_allergens(["Peanuts", "peanut", "", "  ", "milk"]) == ["dairy", "peanut"]
    assert normalize_allergens(None) == []


def test_allergen_conflicts():
    assert allergen_conflicts(["peanuts"], ["peanut", "soy"]) == ["peanut"]
    assert allergen_conflicts(["dairy", "soy"], ["soy", "dairy", "gluten"]) == ["dairy", "soy"]
    assert allergen_conflicts([], ["peanut"]) == []
    assert allergen_conflicts(["egg"], []) == []


def test_unverifiable_allergens():
    assert unverifiable_allergens(["peanut", "sesame", "mustard"]) == ["mustard", "sesame"]


# --- opening hours ------------------------------------------------------------------------------

def rest(hours, is_open=True):
    start, end = parse_open_hours(hours)
    return SimpleNamespace(is_open=is_open, open_start=start, open_end=end)


def at_ist(h, m=0):
    return datetime(2026, 12, 21, h, m, tzinfo=IST)


def test_parse_open_hours():
    assert parse_open_hours("10:00-23:00") == (time(10), time(23))
    assert parse_open_hours("18:00-02:00") == (time(18), time(2))
    with pytest.raises(ValueError):
        parse_open_hours("10-23")


@pytest.mark.parametrize(
    ("hours", "h", "m", "expected"),
    [
        ("10:00-23:00", 9, 59, False),
        ("10:00-23:00", 10, 0, True),
        ("10:00-23:00", 22, 59, True),
        ("10:00-23:00", 23, 0, False),
        ("18:00-02:00", 1, 0, True),     # overnight window, after midnight
        ("18:00-02:00", 3, 0, False),
        ("18:00-02:00", 17, 59, False),
        ("18:00-02:00", 18, 0, True),
        ("18:00-02:00", 23, 30, True),
        ("00:00-00:00", 4, 0, True),     # equal start/end means 24h
    ],
)
def test_is_open_hours(hours, h, m, expected):
    is_open, reason = is_restaurant_open(rest(hours), at_ist(h, m), enforce_hours=True)
    assert is_open is expected
    assert (reason is None) is expected
    if not expected:
        assert reason == "OUTSIDE_OPEN_HOURS"


def test_is_open_uses_ist_for_utc_input():
    # 19:30 UTC == 01:00 IST next day -> inside 18:00-02:00
    utc = datetime(2026, 12, 21, 19, 30, tzinfo=UTC)
    assert is_restaurant_open(rest("18:00-02:00"), utc, enforce_hours=True) == (True, None)
    # 04:00 UTC == 09:30 IST -> before 10:00
    assert is_restaurant_open(rest("10:00-23:00"), datetime(2026, 12, 21, 4, 0, tzinfo=UTC), True)[0] is False


def test_is_open_flag_always_blocks():
    assert is_restaurant_open(rest("10:00-23:00", is_open=False), at_ist(12), True) == (False, "MARKED_CLOSED")
    assert is_restaurant_open(rest("10:00-23:00", is_open=False), at_ist(12), False) == (False, "MARKED_CLOSED")


def test_hours_flag_off_ignores_hours():
    assert is_restaurant_open(rest("10:00-23:00"), at_ist(3), enforce_hours=False) == (True, None)


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        is_restaurant_open(rest("10:00-23:00"), datetime(2026, 1, 1, 12), True)


# --- distance / ETA -----------------------------------------------------------------------------

def test_haversine_known_distance():
    # Bengaluru centre to Mysuru is ~128 km great-circle.
    assert haversine_km(12.9716, 77.5946, 12.2958, 76.6394) == pytest.approx(128, abs=3)
    assert haversine_km(10, 10, 10, 10) == 0


def test_eta_guide_example():
    # 15 min preparation + 4 km at 20 km/h = 27 minutes
    assert eta_minutes(15, 4.0) == 27


def test_eta_rounds_up_and_uses_max_prep():
    assert eta_minutes([10, 25, 18], 1.0) == 28   # 25 + 3
    assert eta_minutes(10, 0.1) == 11              # 10 + 0.3 -> ceil


def test_city_centres_cover_all_cities():
    from app.models import CITIES

    assert set(CITY_CENTRES) == set(CITIES)


def test_user_location_fallback():
    p = SimpleNamespace(lat=None, lng=None, city="Pune")
    assert user_location(p) == CITY_CENTRES["Pune"]
    p2 = SimpleNamespace(lat=18.6, lng=73.9, city="Pune")
    assert user_location(p2) == (18.6, 73.9)


# --- money --------------------------------------------------------------------------------------

def test_high_value_threshold():
    assert HIGH_VALUE_THRESHOLD_INR == 2000
    assert requires_high_value(2000) is False
    assert requires_high_value(2001) is True


def test_error_codes_present():
    expected = {
        "ALLERGEN_CONFLICT", "DIET_CONFLICT", "BUDGET_EXCEEDED", "RESTAURANT_CLOSED", "CONFIRMATION_EXPIRED",
        "CONFIRMATION_INVALID", "CART_CHANGED", "CART_EMPTY", "HIGH_VALUE_APPROVAL_REQUIRED",
        "MULTI_RESTAURANT_CART", "INVALID_QUANTITY", "NOT_FOUND", "NOT_CANCELABLE", "UNAUTHORIZED",
    }
    assert expected <= {e.value for e in ErrorCode}
