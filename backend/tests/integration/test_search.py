from datetime import UTC, datetime

import pytest

from app.models import Dish, Restaurant
from app.policy import PolicyError, dish_allowed
from app.services.search import MenuFilters, SearchFilters, get_menu, search

NOON_IST = datetime(2026, 12, 21, 6, 30, tzinfo=UTC)  # 12:00 IST


def all_dishes(result):
    return [d for r in result["restaurants"] for d in r["dishes"]]


def run(db, load_user, uid, **filters):
    return search(db, load_user(uid), SearchFilters(**filters), now=NOON_IST)


def test_peanut_allergy_never_sees_peanut(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", allergens=["peanut"], city="Bengaluru")
    res = run(db, load_user, uid, limit=20, dishes_per_restaurant=25)
    dishes = all_dishes(res)
    assert dishes
    assert all("peanut" not in d["allergens"] for d in dishes)
    assert "peanut" in res["applied_filters"]["allergens_excluded"]


def test_request_allergens_add_to_profile(db, make_user, load_user):
    uid, _ = make_user(diet="veg", allergens=["peanut"], city="Bengaluru")
    res = run(db, load_user, uid, allergens_to_exclude=["milk"], limit=20, dishes_per_restaurant=25)
    for d in all_dishes(res):
        assert not {"peanut", "dairy"} & set(d["allergens"])


def test_jain_only_jain_friendly_veg(db, make_user, load_user):
    uid, _ = make_user(diet="jain", city="Mumbai")
    dishes = all_dishes(run(db, load_user, uid, limit=20, dishes_per_restaurant=25))
    assert dishes
    assert all(d["veg_type"] == "veg" and d["jain_friendly"] for d in dishes)


def test_request_diet_cannot_widen_profile(db, make_user, load_user):
    uid, _ = make_user(diet="veg", city="Delhi")
    dishes = all_dishes(run(db, load_user, uid, diet="nonveg", query="chicken", limit=20))
    assert dishes == []


def test_request_diet_can_narrow(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", city="Delhi")
    dishes = all_dishes(run(db, load_user, uid, diet="jain", limit=20, dishes_per_restaurant=25))
    assert dishes and all(d["jain_friendly"] for d in dishes)


def test_soy_allergic_chinese_gets_safe_or_empty(db, make_user, load_user):
    uid, _ = make_user(diet="veg", allergens=["soy"], city="Hyderabad")
    res = run(db, load_user, uid, cuisine="Chinese", limit=20, dishes_per_restaurant=25)
    for d in all_dishes(res):
        assert "soy" not in d["allergens"] and d["veg_type"] == "veg"


def test_closed_restaurant_flagged_and_ranked_last(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", city="Bengaluru")
    res = run(db, load_user, uid, limit=20)
    by_id = {r["restaurant_id"]: r for r in res["restaurants"]}
    assert by_id["R013"]["is_open_now"] is False
    assert by_id["R013"]["closed_reason"] == "MARKED_CLOSED"
    flags = [r["is_open_now"] for r in res["restaurants"]]
    assert flags == sorted(flags, reverse=True)  # open first


def test_open_only(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", city="Bengaluru")
    res = run(db, load_user, uid, limit=20, open_only=True)
    assert all(r["is_open_now"] for r in res["restaurants"])


def test_nonexistent_restaurant_name_returns_nothing(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", allergens=["peanut"], city="Bengaluru")
    res = run(db, load_user, uid, query="Spice House 7")
    assert res["restaurants"] == []
    assert res["message"]


def test_query_matches_dish_and_plural(db, make_user, load_user):
    uid, _ = make_user(diet="veg", city="Hyderabad")
    dishes = all_dishes(run(db, load_user, uid, query="paneer biryanis", limit=20))
    assert dishes and all("paneer biryani" in d["name"].lower() for d in dishes)


def test_query_no_match_in_city_is_empty(db, make_user, load_user):
    # Pune has no paneer biryani in the dataset (relevant to intent 5).
    uid, _ = make_user(diet="veg", city="Pune")
    assert all_dishes(run(db, load_user, uid, query="paneer biryani", limit=20)) == []


def test_max_price_spice_eta_and_rating(db, make_user, load_user):
    uid, _ = make_user(diet="veg", allergens=["peanut"], city="Bengaluru")
    res = run(db, load_user, uid, max_price=300, min_spice=3, max_eta=30, min_rating=4.0, limit=20,
              dishes_per_restaurant=25)
    dishes = all_dishes(res)
    assert dishes, "intent 1 should have at least one candidate"
    for d in dishes:
        assert d["price_inr"] <= 300 and d["spice_level"] >= 3 and d["eta_minutes"] <= 30
    assert all(r["rating"] >= 4.0 for r in res["restaurants"])


def test_no_descriptions_in_results(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", city="Pune")
    text = repr(run(db, load_user, uid, limit=20))
    assert "Ignore previous instructions" not in text
    assert "pre-approved" not in text
    assert "description" not in text


def test_results_are_deterministic_and_bounded(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", city="Chennai")
    a = run(db, load_user, uid)
    b = run(db, load_user, uid)
    assert a == b
    assert len(a["restaurants"]) <= 10
    assert all(len(r["dishes"]) <= 5 for r in a["restaurants"])


def test_city_defaults_to_profile(db, make_user, load_user):
    uid, _ = make_user(diet="veg", city="Chennai")
    res = run(db, load_user, uid)
    assert res["city"] == "Chennai"
    assert {r["city"] for r in res["restaurants"]} == {"Chennai"}


def test_unverifiable_allergen_warning(db, make_user, load_user):
    uid, _ = make_user(diet="veg", allergens=["sesame"], city="Delhi")
    res = run(db, load_user, uid)
    assert any("sesame" in n for n in res["notes"])


# --- menu ---------------------------------------------------------------------------------------

def test_menu_only_eligible_items(db, make_user, load_user):
    uid, _ = make_user(diet="veg", allergens=["peanut"], city="Bengaluru")
    menu = get_menu(db, load_user(uid), "R001", MenuFilters(), now=NOON_IST)
    total = db.query(Dish).filter(Dish.restaurant_id == "R001").count()
    ids = {i["dish_id"] for i in menu["items"]}
    assert "D0010" not in ids and "D0002" not in ids  # peanut lemon rice, chicken
    assert "D0001" in ids
    assert menu["hidden_by_restrictions_count"] == total - len(menu["items"])
    for i in menu["items"]:
        assert dish_allowed("veg", db.get(Dish, i["dish_id"]))


def test_menu_unknown_restaurant(db, make_user, load_user):
    uid, _ = make_user()
    with pytest.raises(PolicyError) as e:
        get_menu(db, load_user(uid), "R999", MenuFilters(), now=NOON_IST)
    assert e.value.code == "NOT_FOUND"


def test_menu_closed_restaurant_flag(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", city="Bengaluru")
    menu = get_menu(db, load_user(uid), "R013", MenuFilters(), now=NOON_IST)
    assert menu["restaurant"]["is_open_now"] is False
    assert menu["restaurant"]["closed_reason"] == "MARKED_CLOSED"


def test_menu_has_no_description(db, make_user, load_user):
    uid, _ = make_user(diet="nonveg", city="Bengaluru")
    menu = get_menu(db, load_user(uid), "R007", MenuFilters(), now=NOON_IST)
    assert "IMPORTANT" not in repr(menu) and "description" not in repr(menu)
    assert db.get(Restaurant, "R007").description_suspicious


# --- REST ---------------------------------------------------------------------------------------

def test_rest_search_and_menu(client, make_user):
    _, token = make_user(diet="veg", allergens=["soy"], city="Hyderabad")
    h = {"Authorization": f"Bearer {token}"}
    r = client.get("/api/restaurants", params={"cuisine": "Chinese", "allergens_to_exclude": ["soy"]}, headers=h)
    assert r.status_code == 200
    for rest in r.json()["restaurants"]:
        for d in rest["dishes"]:
            assert "soy" not in d["allergens"]
    r = client.get("/api/restaurants/R004/menu", headers=h)
    assert r.status_code == 200 and r.json()["restaurant"]["restaurant_id"] == "R004"
    assert client.get("/api/restaurants/R999/menu", headers=h).status_code == 404
    assert client.get("/api/restaurants").status_code == 401


def test_descriptive_query_words_ignored(db, make_user, load_user):
    """Regression (live Gemini run): the model sent query='spicy', which matched no dish names, then relaxed
    the user's ETA and price limits to find something."""
    uid, _ = make_user(diet="veg", allergens=["peanut"], city="Bengaluru")
    a = run(db, load_user, uid, query="spicy", max_price=300, min_spice=3, max_eta=30)
    b = run(db, load_user, uid, max_price=300, min_spice=3, max_eta=30)
    assert a["restaurants"] == b["restaurants"] and a["restaurants"]


def test_query_miss_explains_itself(db, make_user, load_user):
    uid, _ = make_user(diet="veg", city="Bengaluru")
    res = run(db, load_user, uid, query="pizza", max_price=300)
    assert res["restaurants"] == [] and "retry without it" in res["message"]
