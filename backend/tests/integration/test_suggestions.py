"""Time- and weather-aware suggestions (Task 20): soft ranking only, never a change to eligibility."""

from datetime import UTC, datetime

import httpx
import pytest

from app.config import get_settings
from app.db import session_scope
from app.models import Restaurant, User
from app.services import context as ctx
from app.services.search import SearchFilters, search

ALL = {"limit": 20, "dishes_per_restaurant": 25}
EVENING_IST = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)  # 17:30 IST
RAIN = ctx.Weather("rain", 24.0, 3.1, 63)


def ist(hour, minute=0):
    return datetime(2026, 12, 21, hour, minute, tzinfo=ctx.IST)


def run(uid, context=None, now=EVENING_IST, **filters):
    with session_scope() as s:
        return search(s, s.get(User, uid), SearchFilters(**{**ALL, **filters}), now=now, context=context)


def eligible_everywhere(uid, db, context=None, city="Bengaluru", **filters):
    """restaurant -> (eligible count, dish IDs) across the city, one cuisine at a time to stay under the limit."""
    cuisines = db.scalars(db.query(Restaurant.cuisine).where(Restaurant.city == city).distinct().statement).all()
    out = {}
    for c in cuisines:
        res = run(uid, context, cuisine=c, **filters)
        assert res["restaurant_count"] < ALL["limit"]
        out.update({r["restaurant_id"]: (r["eligible_dish_count"], frozenset(d["dish_id"] for d in r["dishes"]))
                    for r in res["restaurants"]})
    return out


def top_dish_names(res):
    return [r["dishes"][0]["name"] for r in res["restaurants"]]


@pytest.mark.parametrize(("when", "slot"), [
    (ist(6), "breakfast"), (ist(10, 59), "breakfast"), (ist(11), "lunch"), (ist(15, 59), "lunch"),
    (ist(16), "evening_snack"), (ist(19), "dinner"), (ist(22, 59), "dinner"), (ist(23), "late_night"),
    (ist(1), "late_night"), (ist(5, 59), "late_night"),
])
def test_time_of_day_slots_in_ist(when, slot):
    assert ctx.time_context(when).time_of_day == slot
    # A UTC timestamp maps to the same IST slot.
    assert ctx.time_context(when.astimezone(UTC)).time_of_day == slot


@pytest.mark.parametrize(("temp", "rain", "code", "condition"), [
    (24, 0, 61, "rain"), (30, 0.5, 3, "rain"), (35, 0, 95, "rain"), (34, 0, 0, "hot"), (12, 0, 2, "cold"),
    (25, 0, 1, "mild"), (25, 0.1, 3, "mild"),
])
def test_classify_weather(temp, rain, code, condition):
    assert ctx.classify_weather(temp, rain, code) == condition


def test_dish_score_combines_time_and_weather():
    class D:
        def __init__(self, name):
            self.name = name

    evening_rain = ctx.time_context(ist(17, 30), RAIN)
    assert evening_rain.dish_score(D("Vada Pav (Regular)")) == 2
    assert evening_rain.dish_score(D("Pani Puri (Large)")) == 1
    assert evening_rain.dish_score(D("Veg Manchurian (Regular)")) == 1
    assert evening_rain.dish_score(D("Quinoa Salad (Regular)")) == 0
    assert ctx.time_context(ist(8)).dish_score(D("Masala Dosa (Regular)")) == 1
    assert ctx.time_context(ist(8)).dish_score(D("Vada Pav (Regular)")) == 0  # "medu vada" only, not "vada pav"


class FakeHttp:
    def __init__(self, payload=None, exc=None):
        self.payload, self.exc, self.calls = payload, exc, []

    def __call__(self, url, timeout, params):
        self.calls.append((url, timeout, params))
        if self.exc:
            raise self.exc
        return httpx.Response(200, json=self.payload, request=httpx.Request("GET", url))


@pytest.fixture
def fake_http(monkeypatch):
    def _install(**kw):
        fake = FakeHttp(**kw)
        monkeypatch.setattr(ctx.httpx, "get", fake)
        monkeypatch.setattr(ctx, "_cache", {})
        return fake
    return _install


def test_fetch_weather_parses_rounds_and_caches(fake_http):
    fake = fake_http(payload={"current": {"temperature_2m": 23.4, "precipitation": 1.2, "weather_code": 63}})
    w = ctx.fetch_weather(12.97194, 77.59369)
    assert w == ctx.Weather("rain", 23.4, 1.2, 63)
    assert ctx.fetch_weather(12.98, 77.61) == w  # same ~11 km cell: served from cache
    assert len(fake.calls) == 1
    url, timeout, params = fake.calls[0]
    assert url == get_settings().open_meteo_url and timeout == get_settings().weather_timeout_seconds
    assert (params["latitude"], params["longitude"]) == (13.0, 77.6)  # precise location never sent


@pytest.mark.parametrize("kw", [
    {"exc": httpx.ConnectTimeout("timed out")},
    {"payload": {"error": True, "reason": "bad"}},
    {"payload": {"current": {"temperature_2m": None, "precipitation": 0, "weather_code": 0}}},
])
def test_fetch_weather_failure_means_no_weather(fake_http, kw):
    fake = fake_http(**kw)
    assert ctx.fetch_weather(19.07, 72.87) is None
    assert ctx.fetch_weather(19.07, 72.87) is None  # failure cached briefly; no retry storm
    assert len(fake.calls) == 1


def test_settings_switch_signals_off(fake_http, monkeypatch):
    fake = fake_http(payload={"current": {"temperature_2m": 35, "precipitation": 0, "weather_code": 0}})
    s = get_settings()
    monkeypatch.setattr(s, "suggestions_enabled", False)
    assert ctx.suggestion_context(EVENING_IST, 12.97, 77.59) is None
    monkeypatch.setattr(s, "suggestions_enabled", True)
    monkeypatch.setattr(s, "weather_enabled", False)
    assert ctx.suggestion_context(EVENING_IST, 12.97, 77.59).weather is None
    assert fake.calls == []
    monkeypatch.setattr(s, "weather_enabled", True)
    assert ctx.suggestion_context(EVENING_IST, 12.97, 77.59).weather.condition == "hot"


def test_search_reports_context_from_settings_and_profile_location(make_user, fake_http, monkeypatch):
    fake = fake_http(payload={"current": {"temperature_2m": 24, "precipitation": 2.0, "weather_code": 61}})
    monkeypatch.setattr(get_settings(), "suggestions_enabled", True)
    monkeypatch.setattr(get_settings(), "weather_enabled", True)
    uid, _ = make_user(diet="veg", city="Mumbai", lat=19.1136, lng=72.8697)
    res = run(uid, limit=3)
    sc = res["suggestion_context"]
    assert sc["local_time_ist"] == "17:30" and sc["time_of_day"] == "evening_snack"
    assert sc["weather"] == {"condition": "rain", "temperature_c": 24.0, "precipitation_mm": 2.0,
                             "source": "open-meteo"}
    assert any("Rainy weather" in h for h in sc["hints"])
    assert fake.calls[0][2]["latitude"] == 19.1
    # Searching another city uses that city's centre, not the user's coordinates.
    run(uid, city="Delhi", limit=1)
    assert fake.calls[-1][2]["latitude"] == 28.6


def test_context_off_by_default_in_search(make_user):
    uid, _ = make_user(diet="veg", city="Bengaluru")
    assert run(uid, limit=1)["suggestion_context"] is None


def test_context_boosts_ranking_without_changing_eligibility(make_user, db):
    uid, _ = make_user(diet="veg", allergens=["peanut"], city="Mumbai")
    rain_evening = ctx.time_context(EVENING_IST, RAIN)
    before, after = run(uid, city="Mumbai"), run(uid, rain_evening, city="Mumbai")
    assert before["suggestion_context"] is None
    assert after["suggestion_context"]["time_of_day"] == "evening_snack"
    # Same eligible restaurants, dish counts and dish IDs everywhere: only the order differs.
    assert (eligible_everywhere(uid, db, rain_evening, city="Mumbai")
            == eligible_everywhere(uid, db, None, city="Mumbai"))
    assert after["restaurant_count"] == before["restaurant_count"]
    boosted = ("vada pav", "pav bhaji", "pani puri", "bhel", "dabeli", "medu vada", "manchurian", "noodles")
    hits = lambda res: sum(any(k in n.lower() for k in boosted) for n in top_dish_names(res))  # noqa: E731
    assert hits(after) > hits(before)
    for r in after["restaurants"]:
        for d in r["dishes"]:
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]


def test_context_never_beats_the_query_or_hard_filters(make_user):
    uid, _ = make_user(diet="veg", city="Mumbai")
    rain_evening = ctx.time_context(EVENING_IST, RAIN)
    res = run(uid, rain_evening, city="Mumbai", query="paneer biryani", max_price=300, max_spice=2)
    assert res["restaurant_count"] > 0
    for r in res["restaurants"]:
        assert "paneer biryani" in r["dishes"][0]["name"].lower()
        for d in r["dishes"]:
            assert d["price_inr"] <= 300 and d["spice_level"] <= 2 and d["veg_type"] == "veg"
    plain = run(uid, None, city="Mumbai", query="paneer biryani", max_price=300, max_spice=2)
    assert [r["restaurant_id"] for r in res["restaurants"]] == [r["restaurant_id"] for r in plain["restaurants"]]
