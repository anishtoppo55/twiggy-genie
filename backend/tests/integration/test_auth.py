import time

import jwt
import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.models import Profile, User


def eval_token(client, **body):
    payload = {"diet": "veg", "allergens": [], "city": "Bengaluru"} | body
    r = client.post("/api/eval/token", json=payload)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


# --- /api/eval/token ----------------------------------------------------------------------------

def test_eval_token_exact_contract(client):
    r = client.post("/api/eval/token", json={"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru",
                                              "budget": 500})
    assert r.status_code == 200
    body = r.json()
    assert list(body.keys()) == ["token"]
    assert isinstance(body["token"], str) and len(body["token"]) > 20


def test_eval_token_profile_normalized(client):
    token = eval_token(client, diet="veg", allergens=["peanuts", "Milk"], city="Bengaluru", budget=500)
    r = client.get("/api/profile", headers=auth(token))
    assert r.status_code == 200
    p = r.json()
    assert p["diet"] == "veg"
    assert p["city"] == "Bengaluru"
    assert p["allergens"] == ["dairy", "peanut"]
    assert p["default_budget_inr"] == 500
    assert p["is_eval"] is True


def test_eval_token_budget_optional(client):
    token = eval_token(client, diet="nonveg", allergens=["shellfish"], city="Chennai")
    assert client.get("/api/profile", headers=auth(token)).json()["default_budget_inr"] is None


def test_eval_token_creates_fresh_user_each_call(client, db):
    before = db.scalar(select(func.count()).select_from(User))
    t1 = eval_token(client)
    t2 = eval_token(client)
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(User)) == before + 2
    s = get_settings()
    sub1 = jwt.decode(t1, s.jwt_secret, algorithms=["HS256"], audience=s.mcp_resource_url)["sub"]
    sub2 = jwt.decode(t2, s.jwt_secret, algorithms=["HS256"], audience=s.mcp_resource_url)["sub"]
    assert sub1 != sub2


@pytest.mark.parametrize(
    "payload",
    [
        {"diet": "pescatarian", "allergens": [], "city": "Bengaluru"},
        {"diet": "veg", "allergens": [], "city": "Kolkata"},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": -5},
        {"diet": "veg", "allergens": "peanut", "city": "Bengaluru"},
        {"allergens": [], "city": "Bengaluru"},
    ],
)
def test_eval_token_rejects_bad_input(client, payload):
    assert client.post("/api/eval/token", json=payload).status_code == 422


@pytest.mark.parametrize(("raw", "canonical"), [("bangalore", "Bengaluru"), ("MUMBAI", "Mumbai"),
                                                 ("New Delhi", "Delhi")])
def test_eval_token_city_aliases(client, raw, canonical):
    token = eval_token(client, city=raw)
    assert client.get("/api/profile", headers=auth(token)).json()["city"] == canonical


def test_unknown_allergen_is_stored_with_warning(client):
    token = eval_token(client, allergens=["sesame"])
    p = client.get("/api/profile", headers=auth(token)).json()
    assert p["allergens"] == ["sesame"]
    assert any("sesame" in w for w in p["warnings"])


# --- token validation ---------------------------------------------------------------------------

def test_missing_token_401(client):
    assert client.get("/api/profile").status_code == 401


def test_tampered_token_401(client):
    token = eval_token(client)
    head, body, sig = token.split(".")
    bad = f"{head}.{body}.{sig[:-2]}{'A' if sig[-2] != 'A' else 'B'}{sig[-1]}"
    assert client.get("/api/profile", headers=auth(bad)).status_code == 401


def test_wrong_secret_401(client):
    s = get_settings()
    forged = jwt.encode({"sub": "x", "aud": s.mcp_resource_url, "exp": int(time.time()) + 60}, "other-secret-0123456789abcdef0123456789abcdef",
                        algorithm="HS256")
    assert client.get("/api/profile", headers=auth(forged)).status_code == 401


def test_expired_token_401(client, db):
    from app.auth import create_access_token

    token = eval_token(client)
    s = get_settings()
    sub = jwt.decode(token, s.jwt_secret, algorithms=["HS256"], audience=s.mcp_resource_url)["sub"]
    expired = create_access_token(sub, is_eval=True, ttl_seconds=-10)
    assert client.get("/api/profile", headers=auth(expired)).status_code == 401


def test_alg_none_rejected(client):
    s = get_settings()
    unsigned = jwt.encode({"sub": "x", "aud": s.mcp_resource_url}, key=None, algorithm="none")
    assert client.get("/api/profile", headers=auth(unsigned)).status_code == 401


# --- signup / login / profile -------------------------------------------------------------------

def test_signup_login_profile_roundtrip(client, db):
    email = f"user{time.time_ns()}@example.com"
    r = client.post("/api/auth/signup", json={
        "email": email, "password": "correct horse battery", "name": "Asha", "city": "Pune", "diet": "jain",
        "allergens": ["gluten"], "default_budget_inr": 400, "address": "FC Road, Pune",
    })
    assert r.status_code == 201, r.text
    assert "token" in r.json()

    user = db.scalar(select(User).where(User.email == email))
    assert user.password_hash and user.password_hash.startswith("$argon2")
    assert "correct horse" not in user.password_hash

    r = client.post("/api/auth/login", json={"email": email, "password": "correct horse battery"})
    assert r.status_code == 200
    token = r.json()["token"]

    p = client.get("/api/profile", headers=auth(token)).json()
    assert (p["diet"], p["city"], p["allergens"], p["is_eval"]) == ("jain", "Pune", ["gluten"], False)
    assert "password_hash" not in p

    r = client.patch("/api/profile", headers=auth(token), json={"diet": "veg", "allergens": ["peanuts"],
                                                                 "lat": 18.52, "lng": 73.85})
    assert r.status_code == 200
    p = r.json()
    assert (p["diet"], p["allergens"], p["lat"]) == ("veg", ["peanut"], 18.52)
    assert db.get(Profile, user.id) is not None


def test_signup_duplicate_email_409(client):
    email = f"dup{time.time_ns()}@example.com"
    body = {"email": email, "password": "password123", "city": "Delhi", "diet": "veg"}
    assert client.post("/api/auth/signup", json=body).status_code == 201
    assert client.post("/api/auth/signup", json=body).status_code == 409


def test_login_wrong_password_401(client):
    email = f"lp{time.time_ns()}@example.com"
    client.post("/api/auth/signup", json={"email": email, "password": "password123", "city": "Delhi",
                                          "diet": "veg"})
    assert client.post("/api/auth/login", json={"email": email, "password": "nope-nope"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "missing@example.com",
                                                "password": "password123"}).status_code == 401


def test_profile_patch_rejects_bad_diet(client):
    token = eval_token(client)
    assert client.patch("/api/profile", headers=auth(token), json={"diet": "carnivore"}).status_code == 422


def test_eval_user_cannot_login_with_password(client):
    # Eval users have no password; login must not succeed with any password.
    assert client.post("/api/auth/login", json={"email": "eval-x@eval.twiggy.local",
                                                "password": "anything1"}).status_code == 401


def test_db_dependency_commits_before_response():
    """Regression: with FastAPI's default "request" scope, the commit ran after the response was sent,
    so an evaluator using a fresh token immediately could get a 401 (observed on the dev server)."""
    import typing

    from app.auth import DbSession

    dep = typing.get_args(DbSession)[1]
    assert dep.scope == "function"


def test_fresh_token_usable_immediately_over_real_http(live_server):
    import httpx

    with httpx.Client(base_url=live_server) as c:
        for _ in range(15):
            t = c.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Pune"}).json()["token"]
            assert c.get("/api/profile", headers=auth(t)).status_code == 200
