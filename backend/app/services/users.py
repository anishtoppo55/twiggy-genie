"""User and profile persistence."""

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Profile, User, UserAllergen
from app.policy import normalize_allergens, unverifiable_allergens


class EmailTaken(Exception):
    pass


def create_user(
    db: Session,
    *,
    email: str | None,
    password_hash: str | None,
    city: str,
    diet: str,
    allergens: list[str],
    default_budget_inr: int | None = None,
    name: str | None = None,
    address: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
    is_eval: bool = False,
) -> User:
    if email is None:
        email = f"eval-{uuid.uuid4().hex}@eval.twiggy.local"
    email = email.strip().lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise EmailTaken(email)
    user = User(email=email, password_hash=password_hash)
    user.profile = Profile(city=city, diet=diet, default_budget_inr=default_budget_inr, name=name,
                           address=address, lat=lat, lng=lng, is_eval=is_eval)
    user.allergens = [UserAllergen(allergen=a) for a in normalize_allergens(allergens)]
    db.add(user)
    db.flush()
    return user


def user_allergens(db: Session, user_id: str) -> list[str]:
    return sorted(db.scalars(select(UserAllergen.allergen).where(UserAllergen.user_id == user_id)))


def set_allergens(db: Session, user_id: str, allergens: list[str]) -> None:
    db.execute(delete(UserAllergen).where(UserAllergen.user_id == user_id))
    for a in normalize_allergens(allergens):
        db.add(UserAllergen(user_id=user_id, allergen=a))
    db.flush()


PROFILE_FIELDS = ("name", "address", "city", "lat", "lng", "diet", "default_budget_inr")


def update_profile(db: Session, user: User, changes: dict[str, Any]) -> None:
    for key in PROFILE_FIELDS:
        if key in changes:
            setattr(user.profile, key, changes[key])
    if "allergens" in changes and changes["allergens"] is not None:
        set_allergens(db, user.id, changes["allergens"])
    db.flush()


def profile_view(db: Session, user: User) -> dict[str, Any]:
    p = user.profile
    allergens = user_allergens(db, user.id)
    warnings = [
        f"Allergen '{a}' is not recorded in the Twiggy catalogue, so dishes cannot be verified free of it."
        for a in unverifiable_allergens(allergens)
    ]
    return {
        "user_id": user.id,
        "email": None if p.is_eval else user.email,
        "name": p.name,
        "address": p.address,
        "city": p.city,
        "lat": p.lat,
        "lng": p.lng,
        "diet": p.diet,
        "allergens": allergens,
        "default_budget_inr": p.default_budget_inr,
        "is_eval": p.is_eval,
        "warnings": warnings,
    }
