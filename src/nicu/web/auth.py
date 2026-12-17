"""Identity from the Cloudflare Access header (deployed) or a dev user (local)."""

from collections.abc import Mapping
from dataclasses import dataclass

from fastapi import HTTPException

from nicu.config import WebConfig

HEADER = "Cf-Access-Authenticated-User-Email"


@dataclass(frozen=True)
class Identity:
    email: str
    name: str
    role: str


def resolve_identity(
    headers: Mapping[str, str], web: WebConfig, deployed: bool
) -> Identity | None:
    """None when the email is missing or not in the config."""
    if deployed:
        email = next((v for k, v in headers.items() if k.lower() == HEADER.lower()), None)
    else:
        email = web.dev_user
    if not email:
        return None
    email = email.strip().lower()
    user = web.users.get(email)
    if user is None:
        return None
    return Identity(email=email, name=user.name, role=user.role)


def require_parent(identity: Identity) -> None:
    if identity.role != "parent":
        raise HTTPException(status_code=403, detail="Not allowed")
