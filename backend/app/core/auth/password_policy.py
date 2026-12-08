"""Password length rules by account kind.

Admins: at least 12 characters (owner decision, 8 Dec) for every new or
changed password -- an invite accepted, a change, a reset, an owner setting
one. Existing shorter passwords keep working until they are changed: the rule
is checked where a password is set, never at sign-in.
"""
from app.response import CustomHTTPException

MIN_ADMIN_PASSWORD = 12


def _is_admin(user) -> bool:
    kind = getattr(user, "user_type", None)
    return getattr(kind, "value", kind) == "admin"


def ensure_strong_enough(user, password: str | None) -> None:
    """422 WEAK_PASSWORD when `user` is an admin and `password` is too short."""
    if _is_admin(user) and len(password or "") < MIN_ADMIN_PASSWORD:
        raise CustomHTTPException(
            422, message=f"Use at least {MIN_ADMIN_PASSWORD} characters.", error_code="WEAK_PASSWORD",
        )
