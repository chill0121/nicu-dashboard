from nicu.ai.text import html_to_text, name_like_words


def test_html_to_text_drops_script_and_style_and_collapses_whitespace():
    html = (
        "<html><head><style>p{x:1}</style><script>alert('x')</script></head>"
        "<body><p>Line   one</p>\n\n<p>Line&nbsp;two &amp; three</p><br>end</body></html>"
    )
    assert html_to_text(html) == "Line one Line two & three end"


def test_html_to_text_handles_unclosed_tags():
    assert html_to_text("<div>a<span>b") == "a b" or html_to_text("<div>a<span>b") == "ab"


def test_name_like_words():
    words = name_like_words("Seen by Jane Doe RD. The plan: feeds. the Plan again. IV fluids")
    assert {"jane", "doe", "rd", "iv"} <= words
    assert "plan" not in words and "the" not in words and "feeds" not in words
