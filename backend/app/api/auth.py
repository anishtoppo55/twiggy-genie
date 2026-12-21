"""Sign-up, login, profile and the evaluator token endpoint."""

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select
from pydantic import BaseModel, ConfigDict, Field

from app.auth import CurrentUser, DbSession, create_access_token, hash_password, verify_password
from app.config import get_settings
from app.models import User
from app.ratelimit import limiter
from app.schemas import AllergenList, BudgetInr, CityIn, DietIn
from app.services import users as user_svc

router = APIRouter(prefix="/api")
_settings = get_settings()


class TokenOut(BaseModel):
    token: str


class EvalTokenIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    diet: DietIn
    allergens: AllergenList = Field(default_factory=list)
    city: CityIn
    budget: BudgetInr | None = None


@router.post("/eval/token", response_model=TokenOut, tags=["eval"])
@limiter.limit(_settings.eval_token_rate_limit)
def eval_token(request: Request, body: EvalTokenIn, db: DbSession) -> TokenOut:
    """Create a fresh, non-privileged evaluation user with the given profile and return its bearer token."""
    user = user_svc.create_user(db, email=None, password_hash=None, city=body.city, diet=body.diet,
                                allergens=body.allergens, default_budget_inr=body.budget, is_eval=True)
    return TokenOut(token=create_access_token(user.id, is_eval=True))


EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class SignupIn(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    name: str | None = Field(default=None, max_length=120)
    city: CityIn
    diet: DietIn
    allergens: AllergenList = Field(default_factory=list)
    default_budget_inr: BudgetInr | None = None
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)


@router.post("/auth/signup", response_model=TokenOut, status_code=status.HTTP_201_CREATED, tags=["auth"])
@limiter.limit(_settings.auth_rate_limit)
def signup(request: Request, body: SignupIn, db: DbSession) -> TokenOut:
    try:
        user = user_svc.create_user(
            db, email=body.email, password_hash=hash_password(body.password), city=body.city, diet=body.diet,
            allergens=body.allergens, default_budget_inr=body.default_budget_inr, name=body.name,
            address=body.address, lat=body.lat, lng=body.lng,
        )
    except user_svc.EmailTaken:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={"ok": False, "error_code": "EMAIL_TAKEN",
                                                              "message": "Email already registered"}) from None
    return TokenOut(token=create_access_token(user.id, is_eval=False))


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


@router.post("/auth/login", response_model=TokenOut, tags=["auth"])
@limiter.limit(_settings.auth_rate_limit)
def login(request: Request, body: LoginIn, db: DbSession) -> TokenOut:
    user = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if not verify_password(body.password, user.password_hash if user else None) or user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail={"ok": False, "error_code": "UNAUTHORIZED",
                                                                  "message": "Invalid email or password"})
    return TokenOut(token=create_access_token(user.id, is_eval=False))


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=500)
    city: CityIn | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: DietIn | None = None
    allergens: AllergenList | None = None
    default_budget_inr: BudgetInr | None = None


@router.get("/profile", tags=["profile"])
def get_profile(user: CurrentUser, db: DbSession) -> dict:
    return user_svc.profile_view(db, user)


@router.patch("/profile", tags=["profile"])
def patch_profile(body: ProfilePatch, user: CurrentUser, db: DbSession) -> dict:
    changes = body.model_dump(exclude_unset=True)
    for required in ("city", "diet"):
        if required in changes and changes[required] is None:
            raise HTTPException(422, detail=f"{required} cannot be null")
    user_svc.update_profile(db, user, changes)
    return user_svc.profile_view(db, user)
