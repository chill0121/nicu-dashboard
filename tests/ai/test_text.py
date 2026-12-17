from nicu.ai.text import html_to_text, name_like_words
from nicu.extract.quotes import verify


def test_html_to_text_drops_script_and_style_and_keeps_line_breaks():
    html = (
        "<html><head><style>p{x:1}</style><script>alert('x')</script></head>"
        "<body><p>Line   one</p>\n\n<p>Line&nbsp;two &amp; three</p><br>end</body></html>"
    )
    assert html_to_text(html) == "Line one\nLine two & three\n\nend"


def test_html_to_text_handles_unclosed_tags():
    assert html_to_text("<div>a<span>b") == "a\nb" or html_to_text("<div>a<span>b") == "ab"


def test_table_cells_joined_and_rows_on_their_own_line():
    html = (
        "<p>Intake</p><table><thead><tr><th>Source</th><th> Day </th><th>24 Hour Total</th></tr>"
        "</thead><tbody><tr><td>NG</td><td>120(80.1)</td><td>240(160.2)</td></tr>"
        "<tr><td>Oral</td><td></td><td>10</td></tr></tbody></table><p>After</p>"
    )
    assert html_to_text(html) == (
        "Intake\nSource | Day | 24 Hour Total\nNG | 120(80.1) | 240(160.2)\nOral | | 10\nAfter"
    )


def test_block_tags_inside_a_cell_do_not_break_the_row():
    html = "<table><tr><td><p>Calories</p></td><td><div>24 kcal/oz</div></td></tr></table>"
    assert html_to_text(html) == "Calories | 24 kcal/oz"


def test_list_items_and_br_end_lines_and_source_newlines_are_spaces():
    html = "<ul><li>first\n  item</li><li>second</li></ul>a<br>b<br/>c"
    assert html_to_text(html) == "first item\nsecond\na\nb\nc"


def test_spaces_collapse_within_lines_and_blank_lines_are_capped():
    html = "<p>a \t  b</p><p></p><p></p><div></div><p>  c  </p>"
    assert html_to_text(html) == "a b\nc"
    assert html_to_text("x<br><br><br><br>y") == "x\n\ny"  # at most 2 newlines in a row


def test_no_leading_or_trailing_newlines():
    assert html_to_text("<p>x</p>") == "x"
    assert html_to_text("") == ""


def test_quotes_spanning_a_line_break_still_verify():
    text = html_to_text("<p>Most Recent Readiness and Quality Score:</p><p>IDFS Readiness: 2</p>"
                        "<p>IDFS Quality: 3</p>")
    assert "\n" in text
    assert verify("IDFS Readiness: 2 IDFS Quality: 3", text)
    assert verify("NG | 120(80.1)", html_to_text("<table><tr><td>NG</td><td>120(80.1)</td></tr></table>"))


def test_name_like_words():
    words = name_like_words("Seen by Jane Doe RD. The plan: feeds. the Plan again. IV fluids")
    assert {"jane", "doe", "rd", "iv"} <= words
    assert "plan" not in words and "the" not in words and "feeds" not in words
