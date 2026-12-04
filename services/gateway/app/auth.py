from dataclasses import dataclass
from typing import Final

import jwt
from fastapi import HTTPException, Request, status

from .config import settings

PLANS: Final = frozenset({"free", "pro"})
MAX_USER_ID: Final = 2_147_483_647  # Core uses PostgreSQL INTEGER primary keys.
MAX_USER_ID_DIGITS: Final = len(str(MAX_USER_ID))


@dataclass(frozen=True)
class Identity:
    """Who is calling, as proven by a valid token."""

    user_id: str
    plan: str


def unauthorized(message: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, message)


def identity_from_claims(user_id: object, plan: object) -> Identity:
    if not isinstance(user_id, str) or not user_id.isascii() or not user_id.isdecimal():
        raise unauthorized("Invalid token claims")
    if len(user_id) > MAX_USER_ID_DIGITS or not 0 < int(user_id) <= MAX_USER_ID:
        raise unauthorized("Invalid token claims")
    if not isinstance(plan, str) or plan not in PLANS:
        raise unauthorized("Invalid token claims")
    return Identity(user_id=user_id, plan=plan)


def authenticate(request: Request) -> Identity:
    """Verify the Bearer JWT and return the caller's identity.

    The signature proves the caller's identity. The plan claim is retained
    for compatibility. A protected route reads the current plan separately.
    """
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise unauthorized("Missing bearer token")
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub"]},  # no token lives forever
        )
    except jwt.ExpiredSignatureError:
        raise unauthorized("Token expired") from None
    except jwt.InvalidTokenError:
        raise unauthorized("Invalid token") from None
    # A valid signature proves who issued the token, not that its contents
    # have the shape we expect. Check them too (JPL rule 5).
    return identity_from_claims(claims.get("sub"), claims.get("plan", "free"))
