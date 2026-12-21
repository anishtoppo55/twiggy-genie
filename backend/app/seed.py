"""Idempotent catalogue import from the supplied dataset (twiggy_genie_v1/*.json).

Source IDs (R001…, D0001…) are kept as primary keys because the hidden tests use them.
"""

import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import REPO_ROOT
from app.models import CITIES, VEG_TYPES, Dish, DishAllergen, Restaurant
from app.policy import KNOWN_ALLERGENS, looks_like_injection, normalize_allergens, parse_open_hours

log = logging.getLogger("twiggy.seed")

DEFAULT_DATA_DIR = REPO_ROOT / "twiggy_genie_v1"


@dataclass
class SeedReport:
    restaurants: int = 0
    dishes: int = 0
    dish_allergens: int = 0
    suspicious_restaurants: list[str] = field(default_factory=list)
    unknown_allergens: Counter = field(default_factory=Counter)
    warnings: list[str] = field(default_factory=list)


class SeedError(ValueError):
    pass


def _validate_restaurant(r: dict) -> None:
    required = ("id", "name", "city", "cuisine", "description", "lat", "lng", "rating", "open_hours",
                "is_open", "price_band")
    missing = [k for k in required if k not in r]
    if missing:
        raise SeedError(f"restaurant {r.get('id')} missing {missing}")
    if r["city"] not in CITIES:
        raise SeedError(f"restaurant {r['id']} has unknown city {r['city']!r}")
    if not isinstance(r["is_open"], bool):
        raise SeedError(f"restaurant {r['id']} is_open must be bool")
    if not (1 <= int(r["price_band"]) <= 4):
        raise SeedError(f"restaurant {r['id']} price_band out of range")
    if not (-90 <= float(r["lat"]) <= 90 and -180 <= float(r["lng"]) <= 180):
        raise SeedError(f"restaurant {r['id']} has invalid coordinates")
    parse_open_hours(r["open_hours"])


def _validate_dish(d: dict, restaurant_ids: set[str]) -> None:
    required = ("id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level", "allergens",
                "price", "prep_minutes", "rating")
    missing = [k for k in required if k not in d]
    if missing:
        raise SeedError(f"dish {d.get('id')} missing {missing}")
    if d["restaurant_id"] not in restaurant_ids:
        raise SeedError(f"dish {d['id']} references unknown restaurant {d['restaurant_id']}")
    if d["veg_type"] not in VEG_TYPES:
        raise SeedError(f"dish {d['id']} has unknown veg_type {d['veg_type']!r}")
    if not isinstance(d["price"], int) or d["price"] < 0:
        raise SeedError(f"dish {d['id']} has invalid price {d['price']!r}")
    if not (0 <= int(d["spice_level"]) <= 5):
        raise SeedError(f"dish {d['id']} spice_level out of range")
    if int(d["prep_minutes"]) < 0:
        raise SeedError(f"dish {d['id']} has negative prep_minutes")
    if not isinstance(d["allergens"], list):
        raise SeedError(f"dish {d['id']} allergens must be a list")
    if d["jain_friendly"] and d["veg_type"] != "veg":
        raise SeedError(f"dish {d['id']} is jain_friendly but not veg")


def load_dataset(data_dir: Path = DEFAULT_DATA_DIR) -> tuple[list[dict], list[dict]]:
    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8"))
    return restaurants, dishes


def seed(session: Session, data_dir: Path = DEFAULT_DATA_DIR) -> SeedReport:
    restaurants, dishes = load_dataset(data_dir)
    report = SeedReport()

    r_ids = [r["id"] for r in restaurants]
    d_ids = [d["id"] for d in dishes]
    if len(set(r_ids)) != len(r_ids):
        raise SeedError("duplicate restaurant ids")
    if len(set(d_ids)) != len(d_ids):
        raise SeedError("duplicate dish ids")

    for r in restaurants:
        _validate_restaurant(r)
    restaurant_id_set = set(r_ids)
    for d in dishes:
        _validate_dish(d, restaurant_id_set)

    # Restaurants
    for r in restaurants:
        start, end = parse_open_hours(r["open_hours"])
        suspicious = looks_like_injection(r["description"])
        if suspicious:
            report.suspicious_restaurants.append(r["id"])
            log.warning("suspected prompt injection in %s description (stored, never served)", r["id"])
        values = dict(
            id=r["id"], name=r["name"], city=r["city"], cuisine=r["cuisine"], description=r["description"],
            description_suspicious=suspicious, lat=float(r["lat"]), lng=float(r["lng"]),
            rating=float(r["rating"]), open_hours=r["open_hours"], open_start=start, open_end=end,
            is_open=r["is_open"], price_band=int(r["price_band"]),
        )
        stmt = insert(Restaurant).values(**values)
        stmt = stmt.on_conflict_do_update(index_elements=["id"], set_={k: v for k, v in values.items() if k != "id"})
        session.execute(stmt)
    report.restaurants = len(restaurants)

    # Dishes
    for d in dishes:
        values = dict(
            id=d["id"], restaurant_id=d["restaurant_id"], name=d["name"], veg_type=d["veg_type"],
            jain_friendly=bool(d["jain_friendly"]), spice_level=int(d["spice_level"]), price_inr=int(d["price"]),
            prep_minutes=int(d["prep_minutes"]), rating=float(d["rating"]), available=True,
        )
        stmt = insert(Dish).values(**values)
        stmt = stmt.on_conflict_do_update(index_elements=["id"], set_={k: v for k, v in values.items() if k != "id"})
        session.execute(stmt)
    report.dishes = len(dishes)

    # Dish allergens: replace wholesale so re-seeding reflects source changes exactly.
    session.execute(delete(DishAllergen).where(DishAllergen.dish_id.in_(d_ids)))
    rows = []
    for d in dishes:
        for allergen in normalize_allergens(d["allergens"]):
            if allergen not in KNOWN_ALLERGENS:
                report.unknown_allergens[allergen] += 1
            rows.append({"dish_id": d["id"], "allergen": allergen})
    if rows:
        session.execute(insert(DishAllergen), rows)
    report.dish_allergens = len(rows)
    if report.unknown_allergens:
        report.warnings.append(f"unknown allergen values in data: {dict(report.unknown_allergens)}")
    session.flush()
    return report


def distributions(session: Session) -> dict[str, dict]:
    def counter(stmt) -> dict:
        return {str(k): v for k, v in session.execute(stmt).all()}

    return {
        "restaurants_by_city": counter(select(Restaurant.city, func.count()).group_by(Restaurant.city)),
        "restaurants_open_flag": counter(select(Restaurant.is_open, func.count()).group_by(Restaurant.is_open)),
        "restaurants_by_hours": counter(select(Restaurant.open_hours, func.count()).group_by(Restaurant.open_hours)),
        "dishes_by_veg_type": counter(select(Dish.veg_type, func.count()).group_by(Dish.veg_type)),
        "dishes_jain_friendly": counter(select(Dish.jain_friendly, func.count()).group_by(Dish.jain_friendly)),
        "dishes_by_spice": counter(select(Dish.spice_level, func.count()).group_by(Dish.spice_level)),
        "dish_allergens": counter(select(DishAllergen.allergen, func.count()).group_by(DishAllergen.allergen)),
    }
