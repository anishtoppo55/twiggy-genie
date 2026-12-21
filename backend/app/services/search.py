"""Catalogue discovery. Hard constraints (diet, allergens) are applied in SQL and can only be narrowed
by request filters, never widened. Descriptions are never returned.
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Dish, DishAllergen, Restaurant, User
from app.policy import (
    ErrorCode,
    PolicyError,
    allowed_veg_types,
    eta_minutes,
    haversine_km,
    CITY_CENTRES,
    is_restaurant_open,
    normalize_allergens,
    unverifiable_allergens,
    user_location,
)
from app.schemas import Diet
from app.services.context import SuggestionContext, suggestion_context
from app.services.cart import cart_diners
from app.services.preferences import derive_preferences
from app.services.users import user_allergens


class SearchFilters(BaseModel):
    query: str | None = Field(default=None, max_length=100)
    cuisine: str | None = Field(default=None, max_length=64)
    max_price: int | None = Field(default=None, gt=0)
    diet: Diet | None = None
    allergens_to_exclude: list[str] = Field(default_factory=list, max_length=20)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_eta: int | None = Field(default=None, gt=0, le=240)
    city: str | None = None
    open_only: bool = False
    limit: int = Field(default=10, ge=1, le=20)
    dishes_per_restaurant: int = Field(default=5, ge=1, le=25)


class MenuFilters(BaseModel):
    max_price: int | None = Field(default=None, gt=0)
    diet: Diet | None = None
    allergens_to_exclude: list[str] = Field(default_factory=list, max_length=20)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    max_eta: int | None = Field(default=None, gt=0, le=240)


@dataclass
class Restrictions:
    veg_types: set[str]
    require_jain: bool
    allergens: list[str]
    notes: list[str] = field(default_factory=list)


def effective_restrictions(db: Session, user: User, request_diet: str | None,
                           request_allergens: list[str]) -> Restrictions:
    """Combine profile and request constraints; the result is always at least as strict as the profile.
    While the user's cart is a group order, every member's diet and allergens are applied as well."""
    profile_diet = user.profile.diet
    veg_types = allowed_veg_types(profile_diet)
    require_jain = profile_diet == "jain"
    notes: list[str] = []
    if request_diet:
        narrowed = veg_types & allowed_veg_types(request_diet)
        if narrowed != veg_types or (request_diet == "jain" and not require_jain):
            notes.append(f"Request diet '{request_diet}' narrowed the results.")
        elif request_diet != profile_diet:
            notes.append(f"Profile diet '{profile_diet}' is enforced; request diet '{request_diet}' cannot relax it.")
        veg_types = narrowed
        require_jain = require_jain or request_diet == "jain"
    diners = cart_diners(db, user)
    group_allergens: set[str] = set()
    if len(diners) > 1:
        for d in diners:
            veg_types &= allowed_veg_types(d.user.profile.diet)
            require_jain = require_jain or d.user.profile.diet == "jain"
            group_allergens |= set(d.allergens)
        notes.append(f"Group order: the diets and allergens of all {len(diners)} members are applied.")
    allergens = sorted(set(user_allergens(db, user.id)) | group_allergens | set(normalize_allergens(request_allergens)))
    for a in unverifiable_allergens(allergens):
        notes.append(f"'{a}' is not recorded in Twiggy dish data, so dishes cannot be verified free of it.")
    return Restrictions(veg_types=veg_types, require_jain=require_jain, allergens=allergens, notes=notes)


def _eligibility_conditions(r: Restrictions) -> list[Any]:
    conds = [Dish.available.is_(True), Dish.veg_type.in_(sorted(r.veg_types) or ["__none__"])]
    if r.require_jain:
        conds.append(Dish.jain_friendly.is_(True))
    if r.allergens:
        conds.append(~exists().where(DishAllergen.dish_id == Dish.id, DishAllergen.allergen.in_(r.allergens)))
    return conds


_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {"a", "an", "the", "some", "from", "for", "of", "and", "with", "me", "please", "order", "get", "i",
              "want", "food", "dish", "dishes",
              # Descriptive words: these are attributes (use spice/price/ETA filters), not dish names.
              "spicy", "spice", "hot", "mild", "light", "nice", "tasty", "good", "best", "cheap", "something",
              "anything", "meal", "lunch", "dinner", "breakfast", "snack", "quick", "fast", "delicious",
              "vegetarian", "veg", "nonveg", "non", "jain", "eggetarian", "under", "within", "free", "no",
              "without", "item", "items", "two", "one"}


def _query_words(query: str | None) -> list[str]:
    words = []
    for w in _WORD_RE.findall((query or "").lower()):
        if w in _STOPWORDS:
            continue
        if len(w) > 3 and w.endswith("es") and w[:-2].endswith(("ch", "sh", "x")):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        words.append(w)
    return words


def _word_pattern(w: str) -> str:
    return rf"\m{w}\M" if w.isdigit() else rf"\m{w}"


def _dish_view(d: Dish, eta: int, default_budget: int | None) -> dict[str, Any]:
    view = {
        "dish_id": d.id,
        "name": d.name,
        "price_inr": d.price_inr,
        "veg_type": d.veg_type,
        "jain_friendly": d.jain_friendly,
        "spice_level": d.spice_level,
        "allergens": d.allergens,
        "prep_minutes": d.prep_minutes,
        "eta_minutes": eta,
        "rating": d.rating,
    }
    if default_budget is not None:
        view["within_default_budget"] = d.price_inr <= default_budget
    return view


def _restaurant_view(r: Restaurant, now: datetime, distance_km: float) -> dict[str, Any]:
    open_now, reason = is_restaurant_open(r, now, get_settings().enforce_open_hours)
    return {
        "restaurant_id": r.id,
        "name": r.name,
        "city": r.city,
        "cuisine": r.cuisine,
        "rating": r.rating,
        "price_band": r.price_band,
        "open_hours": r.open_hours,
        "is_open_now": open_now,
        "closed_reason": reason,
        "distance_km": round(distance_km, 2),
    }


def search(db: Session, user: User, f: SearchFilters, now: datetime | None = None,
           context: SuggestionContext | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    settings = get_settings()
    from app.schemas import _canon_city  # local import to avoid cycle at module import

    city = _canon_city(f.city) if f.city else user.profile.city
    rs = effective_restrictions(db, user, f.diet, f.allergens_to_exclude)
    ulat, ulng = user_location(user.profile)
    default_budget = user.profile.default_budget_inr
    prefs = derive_preferences(db, user.id)  # soft ranking signal only; never filters
    if context is None:  # time of day + weather near the searched city; soft ranking signal only
        wlat, wlng = (ulat, ulng) if city == user.profile.city else CITY_CENTRES[city]
        context = suggestion_context(now, wlat, wlng)

    stmt = select(Dish, Restaurant).join(Restaurant, Dish.restaurant_id == Restaurant.id).where(
        Restaurant.city == city, *_eligibility_conditions(rs)
    )
    if f.cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine) == f.cuisine.strip().lower())
    if f.max_price is not None:
        stmt = stmt.where(Dish.price_inr <= f.max_price)
    if f.min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= f.min_spice)
    if f.max_spice is not None:
        stmt = stmt.where(Dish.spice_level <= f.max_spice)
    if f.min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= f.min_rating)

    words = _query_words(f.query)
    if words:
        dish_l = func.lower(Dish.name)
        rest_l = func.lower(Restaurant.name + " " + Restaurant.cuisine)
        dish_match = and_(*[dish_l.op("~")(_word_pattern(w)) for w in words])
        rest_match = and_(*[rest_l.op("~")(_word_pattern(w)) for w in words])
        stmt = stmt.where(or_(dish_match, rest_match))

    rows = db.execute(stmt).all()

    groups: dict[str, dict[str, Any]] = {}
    for dish, rest in rows:
        g = groups.get(rest.id)
        if g is None:
            dist = haversine_km(ulat, ulng, rest.lat, rest.lng)
            g = groups[rest.id] = {"rest": rest, "dist": dist, "view": _restaurant_view(rest, now, dist), "dishes": []}
        eta = eta_minutes(dish.prep_minutes, g["dist"], settings.rider_speed_kmh)
        if f.max_eta is not None and eta > f.max_eta:
            continue
        name_l = dish.name.lower()
        score = sum(1 for w in words if re.search(rf"\b{re.escape(w)}", name_l))
        g["dishes"].append((score, dish, eta, prefs.dish_score(dish) if prefs else 0,
                            context.dish_score(dish) if context else 0))

    results = []
    for g in groups.values():
        if not g["dishes"] or (f.open_only and not g["view"]["is_open_now"]):
            continue
        g["dishes"].sort(key=lambda t: (
            -t[0],
            0 if default_budget is None or t[1].price_inr <= default_budget else 1,
            -t[3], -t[4], -t[1].rating, t[2], t[1].price_inr, t[1].id,
        ))
        best_score = g["dishes"][0][0]
        pref_score = (2 * prefs.cuisine_score(g["rest"].cuisine) + g["dishes"][0][3]) if prefs else 0
        context_score = g["dishes"][0][4]
        best_eta = min(t[2] for t in g["dishes"])
        view = dict(g["view"])
        view["eligible_dish_count"] = len(g["dishes"])
        view["dishes"] = [_dish_view(d, eta, default_budget) for _, d, eta, *_ in g["dishes"][: f.dishes_per_restaurant]]
        results.append(((not view["is_open_now"], -best_score, -pref_score, -context_score, best_eta, -g["rest"].rating,
                         view["dishes"][0]["price_inr"], g["rest"].id), view))
    results.sort(key=lambda t: t[0])
    restaurants = [v for _, v in results[: f.limit]]

    message = None
    if not restaurants:
        message = ("No restaurants or dishes match these filters within your dietary and allergen restrictions. "
                   "Hard restrictions are never relaxed; consider changing a flexible filter "
                   "(price, spice, ETA, cuisine or query).")
        if words:
            without_query = search(db, user, f.model_copy(update={"query": None, "limit": 1,
                                                                   "dishes_per_restaurant": 1}), now, context)
            if without_query["restaurant_count"]:
                message = (f"No dish or restaurant name matches the query {f.query!r}, but other dishes match the "
                           "remaining filters. The query is only for dish or restaurant names; retry without it.")
    return {
        "city": city,
        "applied_filters": {
            "city": city,
            "diet_profile": user.profile.diet,
            "veg_types_allowed": sorted(rs.veg_types),
            "jain_only": rs.require_jain,
            "allergens_excluded": rs.allergens,
            "query": f.query, "cuisine": f.cuisine, "max_price": f.max_price, "min_spice": f.min_spice,
            "max_spice": f.max_spice, "min_rating": f.min_rating, "max_eta": f.max_eta, "open_only": f.open_only,
        },
        "default_budget_inr": default_budget,
        # Derived from past orders; used only to order results, never to include or exclude anything.
        "preferences": prefs.view() if prefs else None,
        # Time of day and weather; used only to order results, never to include or exclude anything.
        "suggestion_context": context.view() if context else None,
        "restaurant_count": len(restaurants),
        "restaurants": restaurants,
        "notes": rs.notes,
        "message": message,
    }


def get_menu(db: Session, user: User, restaurant_id: str, f: MenuFilters,
             now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    settings = get_settings()
    rest = db.get(Restaurant, restaurant_id.strip().upper()) if restaurant_id else None
    if rest is None:
        raise PolicyError(ErrorCode.NOT_FOUND, f"Restaurant {restaurant_id!r} not found")
    rs = effective_restrictions(db, user, f.diet, f.allergens_to_exclude)
    ulat, ulng = user_location(user.profile)
    dist = haversine_km(ulat, ulng, rest.lat, rest.lng)

    stmt = select(Dish).where(Dish.restaurant_id == rest.id, *_eligibility_conditions(rs)).order_by(Dish.id)
    eligible = list(db.scalars(stmt))
    total = db.scalar(select(func.count()).select_from(Dish).where(Dish.restaurant_id == rest.id))

    items = []
    for d in eligible:
        eta = eta_minutes(d.prep_minutes, dist, settings.rider_speed_kmh)
        if f.max_price is not None and d.price_inr > f.max_price:
            continue
        if f.min_spice is not None and d.spice_level < f.min_spice:
            continue
        if f.max_spice is not None and d.spice_level > f.max_spice:
            continue
        if f.max_eta is not None and eta > f.max_eta:
            continue
        items.append(_dish_view(d, eta, user.profile.default_budget_inr))

    return {
        "restaurant": _restaurant_view(rest, now, dist),
        "items": items,
        "item_count": len(items),
        "hidden_by_restrictions_count": total - len(eligible),
        "filtered_out_count": len(eligible) - len(items),
        "applied_restrictions": {"veg_types_allowed": sorted(rs.veg_types), "jain_only": rs.require_jain,
                                 "allergens_excluded": rs.allergens},
        "notes": rs.notes,
    }
