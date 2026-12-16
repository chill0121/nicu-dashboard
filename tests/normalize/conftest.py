import base64
from datetime import UTC, datetime

import pytest

from nicu.store.db import connect
from nicu.store.raw import upsert_raw

T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def put(conn, key, resource, at=T0):
    upsert_raw(conn, key, resource, at)


def obs(oid, loinc, value, unit, when="2026-01-02T03:00:00Z", category="vital-signs", **extra):
    o = {
        "resourceType": "Observation",
        "id": oid,
        "category": [{"coding": [{"code": category}]}],
        "code": {"coding": [{"system": "http://loinc.org", "code": loinc}]},
        "valueQuantity": {"value": value, "code": unit},
    }
    if when:
        o["effectiveDateTime"] = when
    o.update(extra)
    return o


def b64(text):
    return base64.b64encode(text.encode()).decode()


def docref(did, date="2026-01-02T04:00:00Z", binary="b1", ctype="text/html", role=None, **extra):
    d = {
        "resourceType": "DocumentReference",
        "id": did,
        "date": date,
        "type": {"coding": [{"display": "Progress Notes"}]},
        "content": [{"attachment": {"contentType": ctype, "url": f"Binary/{binary}"}}],
    }
    if role:
        d["context"] = {
            "extension": [
                {
                    "valueCodeableConcept": {
                        "coding": [
                            {
                                "system": "urn:oid:2.16.840.1.113883.6.101",
                                "code": role[0],
                                "display": role[1],
                            }
                        ]
                    }
                }
            ]
        }
    d.update(extra)
    return d


def binary(bid, html):
    return {"resourceType": "Binary", "id": bid, "contentType": "text/html", "data": b64(html)}
