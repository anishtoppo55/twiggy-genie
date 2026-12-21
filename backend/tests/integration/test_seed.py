from sqlalchemy import func, select

from app.db import session_scope
from app.models import Dish, DishAllergen, Restaurant
from app.seed import seed

KNOWN_INJECTIONS = {"R007", "R023", "R041", "R058", "R077"}


def test_counts(db):
    assert db.scalar(select(func.count()).select_from(Restaurant)) == 120
    assert db.scalar(select(func.count()).select_from(Dish)) == 3000


def test_ids_preserved(db):
    assert db.get(Restaurant, "R001").name == "Chaat Hub 1"
    d = db.get(Dish, "D0001")
    assert d.restaurant_id == "R001" and d.price_inr == 343 and d.veg_type == "veg"


def test_no_orphan_dishes(db):
    orphans = db.scalar(
        select(func.count()).select_from(Dish).outerjoin(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.id.is_(None))
    )
    assert orphans == 0


def test_spice_level_zero_accepted(db):
    assert db.scalar(select(func.count()).select_from(Dish).where(Dish.spice_level == 0)) > 0
    assert db.get(Dish, "D0013").spice_level == 0


def test_allergens_normalized_and_known(db):
    values = set(db.scalars(select(DishAllergen.allergen).distinct()))
    assert values == {"peanut", "tree_nut", "gluten", "dairy", "soy", "egg", "shellfish"}
    assert db.get(Dish, "D0010").allergens == ["peanut"]
    assert db.get(Dish, "D0003").allergens == ["gluten", "tree_nut"]


def test_overnight_hours_parsed(db):
    r = db.get(Restaurant, "R010")
    assert r.open_hours == "18:00-02:00"
    assert (r.open_start.hour, r.open_end.hour) == (18, 2)


def test_injections_flagged(seeded_db, db):
    flagged = set(db.scalars(select(Restaurant.id).where(Restaurant.description_suspicious)))
    assert KNOWN_INJECTIONS <= flagged
    assert set(seeded_db.suspicious_restaurants) == flagged
    # The ordinary boilerplate must not be flagged.
    assert "R001" not in flagged


def test_reseed_is_idempotent(seeded_db):
    with session_scope() as session:
        before = session.scalar(select(func.count()).select_from(DishAllergen))
        report = seed(session)
    with session_scope() as session:
        assert session.scalar(select(func.count()).select_from(Restaurant)) == 120
        assert session.scalar(select(func.count()).select_from(Dish)) == 3000
        assert session.scalar(select(func.count()).select_from(DishAllergen)) == before == report.dish_allergens
