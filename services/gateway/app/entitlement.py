"""Read the current plan before applying the account's request limits."""

from typing import Literal

import httpx2
from fastapi import HTTPException, status
from pydantic import BaseModel, ValidationError

from .auth import Identity, unauthorized
from .config import settings


class Entitlement(BaseModel):
    plan: Literal["free", "pro"]


async def current_entitlement(http: httpx2.AsyncClient, identity: Identity) -> Identity:
    """A checkout or cancellation applies to existing sessions immediately."""
    unavailable = HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Account plan unavailable")
    try:
        response = await http.get(
            f"{settings.core_url}/users/entitlement",
            headers={"X-User-Id": identity.user_id},
            timeout=5.0,
        )
    except httpx2.RequestError:
        raise unavailable from None
    if response.status_code == status.HTTP_404_NOT_FOUND:
        raise unauthorized("Account no longer exists")
    if response.status_code != status.HTTP_200_OK:
        raise unavailable
    try:
        entitlement = Entitlement.model_validate_json(response.content)
    except ValidationError:
        raise unavailable from None
    return Identity(user_id=identity.user_id, plan=entitlement.plan)
