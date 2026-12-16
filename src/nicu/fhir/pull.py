"""Full pull of one patient's records. Never records content, only labels."""

from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from nicu.fhir.client import FhirClient, QueryUnavailable

QUERIES: tuple[tuple[str, str, dict[str, str]], ...] = (
    ("encounters", "Encounter", {"patient": "{patient}"}),
    ("vitals", "Observation", {"patient": "{patient}", "category": "vital-signs"}),
    ("labs", "Observation", {"patient": "{patient}", "category": "laboratory"}),
    ("reports", "DiagnosticReport", {"patient": "{patient}"}),
    (
        "notes",
        "DocumentReference",
        {"patient": "{patient}", "category": "clinical-note"},
    ),
    ("medications", "MedicationRequest", {"patient": "{patient}"}),
    ("conditions", "Condition", {"patient": "{patient}"}),
    ("procedures", "Procedure", {"patient": "{patient}"}),
)


@dataclass
class PullResult:
    resources: list[dict] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)


def pull_patient(
    client: FhirClient,
    patient_fhir_id: str,
    skip_binary: Callable[[dict, str], bool] = lambda docref, url: False,
) -> PullResult:
    result = PullResult()
    result.resources.append(client.read(f"Patient/{patient_fhir_id}"))

    attachments: dict[str, list[dict]] = {}  # url -> every DocumentReference citing it
    for label, rtype, params in QUERIES:
        query = {k: v.format(patient=patient_fhir_id) for k, v in params.items()}
        try:
            for resource in client.search(rtype, query):
                result.resources.append(resource)
                if rtype == "DocumentReference":
                    for content in resource.get("content", []):
                        url = content.get("attachment", {}).get("url")
                        if url:
                            attachments.setdefault(url, []).append(resource)
        except QueryUnavailable:
            result.unavailable.append(label)

    for url, docrefs in attachments.items():
        # Ask every citing DocumentReference; fetch if any of them needs it.
        verdicts = [skip_binary(docref, url) for docref in docrefs]
        if all(verdicts):
            continue
        try:
            result.resources.append(client.read(url))
        except (QueryUnavailable, ValueError, httpx.HTTPStatusError):
            # ValueError covers off-base URLs and JSON decode errors; network
            # errors and AuthExpired still propagate.
            if "note-content" not in result.unavailable:
                result.unavailable.append("note-content")
    return result
