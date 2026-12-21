from typing import Annotated

from fastapi import APIRouter, Query

from app.auth import CurrentUser, DbSession
from app.services.search import MenuFilters, SearchFilters, get_menu, search

router = APIRouter(prefix="/api", tags=["catalog"])


@router.get("/restaurants")
def list_restaurants(user: CurrentUser, db: DbSession, filters: Annotated[SearchFilters, Query()]) -> dict:
    return search(db, user, filters)


@router.get("/restaurants/{restaurant_id}/menu")
def restaurant_menu(restaurant_id: str, user: CurrentUser, db: DbSession,
                    filters: Annotated[MenuFilters, Query()]) -> dict:
    return get_menu(db, user, restaurant_id, filters)
