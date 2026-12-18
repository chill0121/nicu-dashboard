"""Identity from a verified Cloudflare Access token (deployed) or a dev user (local)."""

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


def header_values(headers, name: str) -> list[str]:
    """Every value of a header (case-insensitive name), duplicates kept."""
    if hasattr(headers, "getlist"):
        return list(headers.getlist(name))
    return [v for k, v in headers.items() if k.lower() == name.lower()]


def resolve_identity(
    headers: Mapping[str, str],
    web: WebConfig,
    deployed: bool,
    verified_email: str | None = None,
) -> Identity | None:
    """None when the identity is missing, unverified or not in the config.

    Deployed: the identity is the email claim of a verified Access token (verified_email);
    the Access email header must be present exactly once and equal it (case-insensitive).
    Local: the configured dev user; headers and verified_email are ignored.
    """
    if deployed:
        if not verified_email:
            return None
        values = header_values(headers, HEADER)
        if len(values) != 1 or not values[0].isascii() or not verified_email.isascii():
            return None
        if values[0].strip().lower() != verified_email.strip().lower():
            return None
        email = verified_email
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
