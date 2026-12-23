from datetime import date

import pytest

from nicu.summary import guard
from nicu.summary.inputs import NoteInput, SummaryInputs
from nicu.summary.schema import SummaryFacts, SummaryItem
from nicu.summary.timeline import TimelineItem


def inputs():
    return SummaryInputs(
        timeline=[
            TimelineItem("wt:2026-12-10", date(2026, 12, 10), "weight", "Weight 25 g"),
            TimelineItem("wt:2026-12-11", date(2026, 12, 11), "weight", "Weight 1,250 g"),
        ],
        recent_notes=[NoteInput("note:n1", "2026-12-10 08:00", "Progress", "Physician",
                                "Gained 30 g overnight. Eye exam planned 12/14. Weight 1.2 kg.")],
        first_physician_note=None, latest_dietitian_note=None,
        through_note_at=None, est_tokens=1)


def facts(**sections):
    base = {"progress": [], "concerns": [], "goals": [], "questions_for_team": []}
    base.update({k: [SummaryItem(text=t, refs=r) for t, r in v] for k, v in sections.items()})
    return SummaryFacts(**base)


def run(items, section="progress"):
    out, drops = guard.apply(facts(**{section: items}), inputs())
    return getattr(out, section), drops


def test_keeps_item_without_numbers_and_returns_all_reason_keys():
    kept, drops = run([("Doing well with feeds.", ["note:n1"])])
    assert [i.text for i in kept] == ["Doing well with feeds."]
    assert drops == {"no_refs": 0, "unknown_ref": 0, "number_not_in_source": 0, "empty_text": 0,
                     "not_new": 0, "not_current": 0}


def test_drop_no_refs():
    kept, drops = run([("Fine.", [])])
    assert kept == [] and drops["no_refs"] == 1


def test_drop_unknown_ref():
    kept, drops = run([("Fine.", ["note:n1", "note:zzz"])])
    assert kept == [] and drops["unknown_ref"] == 1


def test_drop_empty_text():
    kept, drops = run([("   ", ["note:n1"])])
    assert kept == [] and drops["empty_text"] == 1


def test_wrong_number_dropped():
    kept, drops = run([("Weight is 52 g.", ["wt:2026-12-10"])])
    assert kept == [] and drops["number_not_in_source"] == 1


def test_number_in_cited_note_kept():
    kept, _ = run([("Up 30 g overnight.", ["note:n1"])])
    assert len(kept) == 1


def test_number_in_one_of_several_cited_sources_kept():
    kept, _ = run([("Weight 1,250 g on the 11th.", ["wt:2026-12-10", "wt:2026-12-11"])])
    assert len(kept) == 1


def test_number_only_in_uncited_source_dropped():
    kept, drops = run([("Weight 1250 g.", ["wt:2026-12-10"])])
    assert kept == [] and drops["number_not_in_source"] == 1


def test_cited_sources_sharing_no_numbers_dropped_when_item_has_numbers():
    kept, _ = run([("Gained 7 g.", ["note:n1"])])
    assert kept == []


def test_date_numbers_count():
    assert len(run([("Eye exam on 12/14.", ["note:n1"])])[0]) == 1
    assert run([("Eye exam on 12/15.", ["note:n1"])])[0] == []


def test_timeline_day_is_part_of_the_source():
    assert len(run([("Weighed 25 g on 12-10.", ["wt:2026-12-10"])])[0]) == 1


def test_units_are_not_converted():
    assert run([("Weight 1.25 kg.", ["wt:2026-12-11"])])[0] == []
    assert len(run([("Weight 1.2 kg.", ["note:n1"])])[0]) == 1


def test_thousands_separator_and_trailing_zero_normalised():
    assert len(run([("Weight 1250 g.", ["wt:2026-12-11"])])[0]) == 1
    assert len(run([("Gained 30.0 g.", ["note:n1"])])[0]) == 1


def test_ref_ids_do_not_count_as_numbers_in_source():
    kept, _ = run([("Seen on day 1.", ["note:n1"])])
    assert kept == []


@pytest.mark.parametrize("section", ["progress", "concerns", "goals", "questions_for_team"])
def test_every_section_guarded_and_may_end_empty(section):
    kept, drops = run([("Weight 99 g", ["wt:2026-12-10"])], section)
    assert kept == [] and drops["number_not_in_source"] == 1


def test_drop_counts_sum_across_sections():
    f = facts(progress=[("a", [])], concerns=[("b", [])], goals=[("c", ["note:n1"])])
    out, drops = guard.apply(f, inputs())
    assert drops["no_refs"] == 2 and [i.text for i in out.goals] == ["c"]


def test_a_cited_notes_own_date_is_a_source_number():
    kept, _ = run([("Stable as of Dec 10.", ["note:n1"])])
    assert len(kept) == 1
    kept, drops = run([("Stable as of Dec 9.", ["note:n1"])])  # not the day it was written
    assert kept == [] and drops["number_not_in_source"] == 1


def test_a_notes_time_of_day_is_not_a_source_number():
    assert run([("Took 8 mL.", ["note:n1"])])[0] == []  # written at 08:00
