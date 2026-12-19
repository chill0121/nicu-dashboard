import pytest

from nicu.web.units import GRAMS_PER_LB, GRAMS_PER_OZ, fmt_lb_oz, fmt_lb_oz_words


def test_constants():
    assert GRAMS_PER_LB == 453.59237
    assert GRAMS_PER_OZ == 28.349523125


@pytest.mark.parametrize(
    "grams, text",
    [
        (3150, "6 lb 15 oz"),
        (1000, "2 lb 3 oz"),
        (453.59237, "1 lb 0 oz"),  # exact pound
        (907.18474, "2 lb 0 oz"),
        (28.349523125, "1 oz"),  # exact ounce
        (400, "14 oz"),  # under a pound: ounces only, never "0 lb"
        (0, "0 oz"),
    ],
)
def test_format(grams, text):
    assert fmt_lb_oz(grams) == text


def test_carry_sixteen_ounces_into_a_pound():
    g = 15.6 * GRAMS_PER_OZ  # rounds to 16 oz
    assert fmt_lb_oz(g) == "1 lb 0 oz"
    assert fmt_lb_oz(31.6 * GRAMS_PER_OZ) == "2 lb 0 oz"


def test_boundaries_round_half_up():
    assert fmt_lb_oz(15.49 * GRAMS_PER_OZ) == "15 oz"
    assert fmt_lb_oz(15.5 * GRAMS_PER_OZ + 0.01) == "1 lb 0 oz"
    assert fmt_lb_oz(0.49 * GRAMS_PER_OZ) == "0 oz"
    assert fmt_lb_oz(0.51 * GRAMS_PER_OZ) == "1 oz"
    assert fmt_lb_oz(GRAMS_PER_LB - 0.01) == "1 lb 0 oz"
    assert fmt_lb_oz(GRAMS_PER_LB + 14) == "1 lb 0 oz"
    assert fmt_lb_oz(GRAMS_PER_LB + 15) == "1 lb 1 oz"


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), -5.0])
def test_missing_or_invalid_renders_nothing(bad):
    assert fmt_lb_oz(bad) == ""
    assert fmt_lb_oz_words(bad) == ""


def test_words_read_naturally():
    assert fmt_lb_oz_words(3150) == "6 pounds 15 ounces"
    assert fmt_lb_oz_words(453.59237) == "1 pound 0 ounces"
    assert fmt_lb_oz_words(28.349523125) == "1 ounce"
    assert fmt_lb_oz_words(400) == "14 ounces"
