"""Shared Pydantic types for REST and MCP inputs."""

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field

from app.models import CITIES

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]

_CITY_ALIASES = {c.lower(): c for c in CITIES} | {
    "bangalore": "Bengaluru", "bengalooru": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi",
    "ncr": "Delhi", "madras": "Chennai", "poona": "Pune", "secunderabad": "Hyderabad",
}

_DIET_ALIASES = {
    "veg": "veg", "vegetarian": "veg", "jain": "jain", "eggetarian": "eggetarian", "egg": "eggetarian",
    "ovo-vegetarian": "eggetarian", "nonveg": "nonveg", "non-veg": "nonveg", "non_veg": "nonveg",
    "non veg": "nonveg", "non-vegetarian": "nonveg", "nonvegetarian": "nonveg",
}


def _canon_city(v: object) -> object:
    if isinstance(v, str):
        return _CITY_ALIASES.get(v.strip().lower(), v)
    return v


def _canon_diet(v: object) -> object:
    if isinstance(v, str):
        return _DIET_ALIASES.get(v.strip().lower(), v)
    return v


CityIn = Annotated[City, BeforeValidator(_canon_city)]
DietIn = Annotated[Diet, BeforeValidator(_canon_diet)]
AllergenList = Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=20)]
BudgetInr = Annotated[int, Field(gt=0, le=1_000_000)]
