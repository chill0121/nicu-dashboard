"""What code reads from a note beside the AI facts: nurse shift notes and the bed (invented text)."""
import pytest

from nicu.extract.notetext import bed_from_history, note_role


@pytest.mark.parametrize("text", ["..End of Shift Note\nPrimary Concern: growth", "Doing well. END OF SHIFT NOTE Primary"])
def test_a_shift_note_without_an_author_is_a_nurse_note(text):
    assert note_role("unknown", text) == "nurse"


def test_other_notes_and_stated_authors_keep_their_role():
    assert note_role("unknown", "End of shift summary: airway checked") == "unknown"
    assert note_role("speech_therapy", "Read the End of Shift Note") == "speech_therapy"


NOTE = """INTERVAL HISTORY:
- Baby is well in {bed}
PHYSICAL EXAM:
GENERAL: Pink, in isolette, lid up
"""


def test_the_history_wins_over_a_copied_exam_line():
    got = bed_from_history("isolette", "Pink, in isolette, lid up", NOTE.format(bed="an open crib"))
    assert got == ("open_crib", "- Baby is well in an open crib")


@pytest.mark.parametrize("bed", ["room air", "isolette", "isolette, moving to open crib soon"])
def test_a_history_that_names_no_single_other_bed_changes_nothing(bed):
    assert bed_from_history("isolette", "Pink, in isolette, lid up", NOTE.format(bed=bed)) is None


def test_a_bed_read_outside_the_exam_is_kept():
    text = NOTE.format(bed="an open crib") + "PLAN:\nBack to the isolette tonight\n"
    assert bed_from_history("isolette", "Back to the isolette tonight", text) is None
