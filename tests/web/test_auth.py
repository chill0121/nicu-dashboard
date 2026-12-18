import pytest
from fastapi import HTTPException

from nicu.config import UserConfig, WebConfig
from nicu.web.auth import HEADER, Identity, require_parent, resolve_identity

WEB = WebConfig(
    users={
        "p@example.com": UserConfig(name="Parent 1", role="parent"),
        "f@example.com": UserConfig(name="Family 1", role="family"),
    },
    dev_user="p@example.com",
)


def test_deployed_uses_header_case_insensitive():
    ident = resolve_identity({HEADER: "F@Example.COM"}, WEB, deployed=True, verified_email="f@example.com")
    assert ident == Identity("f@example.com", "Family 1", "family")


def test_header_name_case_insensitive_mapping():
    assert resolve_identity({HEADER.lower(): "p@example.com"}, WEB, True, "p@example.com") is not None


def test_unknown_email_none():
    assert resolve_identity({HEADER: "z@example.com"}, WEB, True, "z@example.com") is None


def test_missing_header_deployed_none():
    assert resolve_identity({}, WEB, True) is None


def test_deployed_ignores_dev_user():
    assert resolve_identity({}, WEB, True) is None


def test_dev_user_when_not_deployed():
    ident = resolve_identity({}, WEB, False)
    assert ident is not None and ident.role == "parent"


def test_not_deployed_ignores_header():
    ident = resolve_identity({HEADER: "f@example.com"}, WEB, False)
    assert ident is not None and ident.email == "p@example.com"


def test_dev_user_must_exist():
    web = WebConfig(users=WEB.users, dev_user="ghost@example.com")
    assert resolve_identity({}, web, False) is None
    assert resolve_identity({}, WebConfig(users={}, dev_user=None), False) is None


def test_require_parent():
    require_parent(Identity("p@example.com", "P", "parent"))
    with pytest.raises(HTTPException) as e:
        require_parent(Identity("f@example.com", "F", "family"))
    assert e.value.status_code == 403
