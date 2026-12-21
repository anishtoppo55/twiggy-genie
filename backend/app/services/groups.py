"""Group carts. The owner's cart becomes the group cart and is shared through an invite code.

Members add, change and remove items in that cart; every change goes through the cart service, which checks
the dish against the diet and allergens of every member (and the owner's hard cap). Joining is refused if an
item already in the cart breaks the joiner's restrictions. Only the owner can check out, through the normal
two-phase checkout (preview + place); placing the order closes the group.

Lock order everywhere: the owner's cart row, then the group row (the same order checkout uses).
"""

import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CartGroup, CartGroupMember, Order, User
from app.policy import ErrorCode, PolicyError, allowed_veg_types
from app.services import cart as cart_svc
from app.services.orders import iso
from app.services.search import MenuFilters, get_menu
from app.services.users import user_allergens

INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I
INVITE_LENGTH = 8
MAX_MEMBERS = 10  # members besides the owner


def _new_code() -> str:
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_LENGTH))


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _not_found() -> PolicyError:
    return PolicyError(ErrorCode.NOT_FOUND, "No open group order with this invite code.")


def _group_by_code(db: Session, code: str, *, lock: bool = False) -> CartGroup | None:
    stmt = select(CartGroup).where(CartGroup.invite_code == normalize_code(code))
    if lock:
        stmt = stmt.with_for_update()
    return db.scalar(stmt.execution_options(populate_existing=True))


def _is_member(group: CartGroup, user_id: str) -> bool:
    return any(m.user_id == user_id for m in group.members)


def _locked_open_group(db: Session, user: User, code: str, *, member_ok: bool = True) -> tuple[CartGroup, User]:
    """Lock the owner's cart, then the group; return (group, owner) if `user` may act on this open group."""
    group = _group_by_code(db, code)
    if group is None or (group.owner_id != user.id and not (member_ok and _is_member(group, user.id))):
        raise _not_found()
    owner = db.get(User, group.owner_id)
    cart_svc.get_cart(db, owner, lock=True)
    group = _group_by_code(db, code, lock=True)
    if group is None or group.status != "open" \
            or (group.owner_id != user.id and not (member_ok and _is_member(group, user.id))):
        raise _not_found()
    return group, owner


def create_group(db: Session, owner: User) -> dict[str, Any]:
    """Turn the owner's cart into a group cart (or return the group that is already open)."""
    cart_svc.get_cart(db, owner, lock=True)
    group = cart_svc.open_group(db, owner.id, lock=True)
    if group is None:
        while True:
            code = _new_code()
            if _group_by_code(db, code) is None:
                break
        group = CartGroup(owner_id=owner.id, invite_code=code, status="open")
        db.add(group)
        db.flush()
    return group_view(db, owner, group)


def join_group(db: Session, user: User, code: str, now: datetime | None = None) -> dict[str, Any]:
    """Join with an invite code. Refused (cart unchanged) if any cart item breaks the joiner's diet or allergens."""
    now = now or datetime.now(UTC)
    group = _group_by_code(db, code)
    if group is None or group.status != "open":
        raise _not_found()
    owner = db.get(User, group.owner_id)
    cart = cart_svc.get_cart(db, owner, lock=True)
    group = _group_by_code(db, code, lock=True)
    if group is None or group.status != "open":
        raise _not_found()
    if group.owner_id == user.id or _is_member(group, user.id):
        return group_view(db, user, group)
    if len(group.members) >= MAX_MEMBERS:
        raise PolicyError(ErrorCode.VALIDATION_ERROR, f"This group order is full ({MAX_MEMBERS} members besides "
                          "the owner).", {"max_members": MAX_MEMBERS})
    allergens = user_allergens(db, user.id)
    for item in cart.items:
        try:
            cart_svc.check_dish_restrictions(user, item.dish, allergens)
        except PolicyError as e:
            raise PolicyError(e.code, f"You can't join this group order yet: {e.message} Ask the owner to remove it "
                              "first.", e.details) from None
    group.members.append(CartGroupMember(user_id=user.id, joined_at=now))
    cart.version += 1  # any pending preview was made for a different group, so it must be redone
    db.flush()
    return group_view(db, user, group)


def leave_group(db: Session, user: User, code: str) -> dict[str, Any]:
    """A member leaves. The owner can't leave; they disband instead."""
    group, owner = _locked_open_group(db, user, code)
    if group.owner_id == user.id:
        raise PolicyError(ErrorCode.VALIDATION_ERROR, "The owner can't leave the group order; disband it instead.")
    member = next(m for m in group.members if m.user_id == user.id)
    group.members.remove(member)
    db.delete(member)
    cart_svc.get_cart(db, owner).version += 1
    db.flush()
    return {"left": True, "invite_code": group.invite_code}


def disband_group(db: Session, owner: User, code: str, now: datetime | None = None) -> dict[str, Any]:
    """The owner ends the group without ordering. The items stay in the owner's (now solo) cart."""
    now = now or datetime.now(UTC)
    group, _ = _locked_open_group(db, owner, code, member_ok=False)
    group.status, group.closed_at = "disbanded", now
    cart_svc.get_cart(db, owner).version += 1
    db.flush()
    return {"disbanded": True, "invite_code": group.invite_code, "cart": cart_svc.view_cart(db, owner)}


def add_item(db: Session, user: User, code: str, dish_id: str, quantity: int = 1) -> dict[str, Any]:
    group, owner = _locked_open_group(db, user, code)
    cart_svc.add_item(db, owner, dish_id, quantity)  # checks every member; the owner's cap applies
    return group_view(db, user, group)


def update_item(db: Session, user: User, code: str, dish_id: str, quantity: int) -> dict[str, Any]:
    group, owner = _locked_open_group(db, user, code)
    cart_svc.update_item(db, owner, dish_id, quantity)
    return group_view(db, user, group)


def remove_item(db: Session, user: User, code: str, dish_id: str) -> dict[str, Any]:
    group, owner = _locked_open_group(db, user, code)
    cart_svc.remove_item(db, owner, dish_id)
    return group_view(db, user, group)


def group_menu(db: Session, user: User, code: str) -> dict[str, Any]:
    """The group cart's restaurant menu, showing only dishes every member can eat."""
    group = get_group(db, user, code)
    if group.status != "open":
        raise _not_found()
    owner = db.get(User, group.owner_id)
    cart = cart_svc.get_cart(db, owner)
    if cart.restaurant_id is None:
        return {"restaurant": None, "items": [], "item_count": 0,
                "message": "The owner hasn't picked a restaurant yet. Items can be added once the cart has one."}
    menu = get_menu(db, owner, cart.restaurant_id, MenuFilters())  # owner's restrictions include the group's
    if user.id != owner.id:
        for item in menu["items"]:
            item.pop("within_default_budget", None)
    return menu


def get_group(db: Session, user: User, code: str) -> CartGroup:
    """The group (any status) if `user` is its owner or a member; NOT_FOUND otherwise, without details."""
    group = _group_by_code(db, code)
    if group is None or (group.owner_id != user.id and not _is_member(group, user.id)):
        raise _not_found()
    return group


def my_groups(db: Session, user: User) -> dict[str, Any]:
    """Open groups the user owns or has joined."""
    stmt = (select(CartGroup).outerjoin(CartGroupMember, CartGroupMember.group_id == CartGroup.id)
            .where(CartGroup.status == "open", (CartGroup.owner_id == user.id) | (CartGroupMember.user_id == user.id))
            .order_by(CartGroup.created_at).distinct())
    return {"groups": [group_view(db, user, g) for g in db.scalars(stmt)]}


def group_view(db: Session, user: User, group: CartGroup) -> dict[str, Any]:
    owner = db.get(User, group.owner_id)
    is_owner = user.id == owner.id
    people = [(owner, "owner", cart_svc.member_label(owner, "the group owner"))]
    people += [(m.user, "member", cart_svc.member_label(m.user, f"group member {i}"))
               for i, m in enumerate(group.members, start=1)]
    members = []
    veg_types = {"veg", "egg", "nonveg"}
    jain = False
    allergens: set[str] = set()
    for u, role, label in people:
        ua = user_allergens(db, u.id)
        members.append({"name": label, "role": role, "diet": u.profile.diet, "allergens": ua, "is_you": u.id == user.id})
        veg_types &= allowed_veg_types(u.profile.diet)
        jain = jain or u.profile.diet == "jain"
        allergens |= set(ua)

    out: dict[str, Any] = {
        "invite_code": group.invite_code,
        "status": group.status,
        "role": "owner" if is_owner else "member",
        "members": members,
        "max_members": MAX_MEMBERS,
        "restrictions": {"veg_types_allowed": sorted(veg_types), "jain_only": jain,
                         "allergens_excluded": sorted(allergens)},
        "cart": None,
        "order": None,
        "can_checkout": is_owner,
    }
    if group.status == "open":
        cart = cart_svc.view_cart(db, owner)
        if not is_owner:  # the owner's usual budget is their own business
            cart.pop("default_budget_inr", None)
            cart["warnings"] = [w for w in cart["warnings"] if w["code"] != "EXCEEDS_DEFAULT_BUDGET"]
        out["cart"] = cart
    elif group.status == "ordered" and group.order_id:
        order = db.get(Order, group.order_id)
        out["order"] = {"order_id": order.id if is_owner else None, "status": order.status,
                        "total_inr": order.total_inr, "placed_at": iso(order.placed_at)}
    return out
