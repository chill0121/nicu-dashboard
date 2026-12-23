"""The day's intake read straight from the note's table when the notes AI skips it (invented numbers)."""
import pytest

from nicu.extract.facts import rebuild_fact_tables
from nicu.extract.quotes import day_total_intake
from tests.extract.samples import payload
from tests.extract.test_facts import add_facts, add_note, conn, dump  # noqa: F401

HEAD = "Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total"


def table(total="Shift Total(mL/kg) | 100(50) | 101(50.5) | 60(30) | 261(130.5) | 70(35) | | | 70(35)", head=HEAD,
          weight="Weight (kg) | 2 | 2 | 2 | 2 | 2 | 2 | 2 | 2"):
    return (f"I&O:\nDate | a | b\n{head}\nINTAKE\nI.V.(mL/kg) | | 1(0.5) | | 1(0.5) | | | |\n{total}\n"
            f"OUTPUT\nShift Total(mL/kg) | 9(4) | 9(4) | 9(4) | 27(12) | | | |\n{weight}\nDiet:")


def test_the_finished_day_is_read_with_its_row_as_the_quote():
    total, per_kg, quote = day_total_intake(table())
    assert (total, per_kg) == (261, 130.5) and quote.startswith("Shift Total(mL/kg) | 100(50)")


def test_a_table_without_ml_per_kg_is_checked_against_the_weight():
    plain = "Shift Total | 100 | 101 | 60 | 261 | 70 | | | 70"
    assert day_total_intake(table(plain))[:2] == (261, None)
    assert day_total_intake(table(plain, weight="")) is None


@pytest.mark.parametrize("row", [
    "Shift Total(mL/kg) | 1201(600.5) | 101(50.5) | 60(30) | 1362(681) | 70(35) | | | 70(35)",  # charting slip
    "Shift Total | 1201 | 101 | 60 | 1362 | 70 | | | 70",
    "Shift Total(mL/kg) | 100(50) | 101(50.5) | 60(30) | | 70(35) | | | 70(35)",  # no total
    "Shift Total(mL/kg) | 100(50) | 101(50.5) | 261(130.5)",  # columns do not line up
])
def test_implausible_or_misaligned_rows_are_not_read(row):
    assert day_total_intake(table(row)) is None


def test_the_output_total_and_an_unfinished_day_are_never_read():
    assert day_total_intake(table("NG/GT(mL/kg) | 100(50) | 101(50.5) | 60(30) | 261(130.5) | | | |")) is None
    one = "Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total"
    assert day_total_intake(table("Shift Total(mL/kg) | 100(50) | | | 100(50)", head=one)) is None
    assert day_total_intake("No table here.") is None


def test_rebuild_fills_a_skipped_table_and_keeps_what_was_read(conn):  # noqa: F811
    none = {**payload(), "intakes": []}
    add_note(conn, "d1", text=table())
    add_facts(conn, "d1", none)
    rebuild_fact_tables(conn, "twin_a")
    rows = dump(conn, "intakes")
    assert [(r["doc_id"], r["total_ml"], r["ml_per_kg"]) for r in rows] == [("d1", 261, 130.5)]
    read = {**none, "intakes": [{"quote": "Shift Total(mL/kg) | 100(50) | 101(50.5) | 60(30) | 261(130.5)",
                                 "total_ml_24h": 261, "ml_per_kg_24h": 130.5}]}
    add_facts(conn, "d1", read, created="2026-02-02T12:00:00+00:00", model="m2")
    rebuild_fact_tables(conn, "twin_a")
    assert len(dump(conn, "intakes")) == 1
