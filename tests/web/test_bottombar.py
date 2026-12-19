# ruff: noqa: F811
"""Bottom tab bar never scrolls sideways; the "Getting there" strip lives at the end of the overview only."""

import re

from tests.web.test_context_strip import build
from tests.web.test_design_r4 import CSS_CODE
from tests.web.test_overview_page import PARENT, db  # noqa: F401


def _rule(selector: str) -> str:
    return "".join(re.findall(r"(?m)^" + re.escape(selector) + r" \{([^}]*)\}", CSS_CODE))


def test_context_placeholder_is_not_on_the_detail_pages(db):
    client, _, _, _ = build(db)
    for key in ("twin_a", "twin_b"):
        html = client.get(f"/patient/{key}", headers=PARENT).text
        assert 'id="context"' not in html and 'hx-get="/context"' not in html and "Getting there" not in html


def test_context_placeholder_is_the_last_content_block_of_the_overview(db):
    client, net, _, _ = build(db)
    html = client.get("/", headers=PARENT).text
    assert html.count('hx-get="/context"') == 1 and net.calls == 0
    start = html.index('<section id="context"')
    assert html.rindex('class="card') < start  # after every twin card
    assert html.index('class="tiles"') < start
    tail = html[html.index("</section>", start) + len("</section>") :]
    assert re.match(r"\s*</main>\s*<footer", tail)  # nothing between the strip and the footer


def test_context_fragment_still_works(db):
    client, _, _, _ = build(db)
    assert "Getting there" in client.get("/context", headers=PARENT).text


def test_bottom_bar_has_no_overflow_and_items_are_flexible():
    for sel in (".sidenav", ".side-list", ".side-list li", ".nav-item"):
        assert not re.search(r"overflow(-x)?:\s*(auto|scroll)", _rule(sel)), sel
    lst = _rule(".side-list")
    assert "grid-auto-flow: column" in lst and "grid-auto-columns: minmax(0, 1fr)" in lst  # any item count
    assert "repeat(3" not in lst
    item = _rule(".nav-item")
    assert "flex: 1" in item and "min-width: 0" in item and not re.search(r"(?<!min-)width:\s*\d", item)
    assert "font-size: var(--font-size-xs)" in item  # 13 px floor
    assert re.search(r"-webkit-line-clamp: 2", _rule(".nav-label"))
    assert "env(safe-area-inset-bottom)" in _rule(".sidenav")
