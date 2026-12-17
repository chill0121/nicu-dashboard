"""Plain-text helpers for note HTML."""

import re
from html.parser import HTMLParser

_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "footer",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "ol", "p", "pre", "section",
    "table", "tbody", "tfoot", "thead", "tr", "ul",
}  # fmt: skip
_CELL_TAGS = {"td", "th"}
_SPACE = re.compile(r"\s+")
_BLANK_RUN = re.compile(r"\n{3,}")
CELL_SEPARATOR = " | "


class _TextExtractor(HTMLParser):
    """Keeps the note's structure: a block (paragraph, list item, row, ...) ends its line
    when the line has text, <br> always ends a line, table cells are joined by " | " and
    block tags inside a cell are spaces. Whitespace inside the HTML source is a space."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0
        self._line_has_text = False
        self._cells = 0  # cells started in the current row
        self._in_cell = 0

    def _newline(self, hard: bool = False) -> None:
        if hard or self._line_has_text:
            self.parts.append("\n")
            self._line_has_text = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "br":
            if self._in_cell:
                self.parts.append(" ")
            else:
                self._newline(hard=True)
        elif tag == "tr":
            self._in_cell = self._cells = 0
            self._newline()
        elif tag in _CELL_TAGS:
            if self._cells:
                self.parts.append(CELL_SEPARATOR)
                self._line_has_text = True
            self._cells += 1
            self._in_cell += 1
        elif tag in _BLOCK_TAGS:
            if self._in_cell:
                self.parts.append(" ")
            else:
                self._newline()

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in _CELL_TAGS:
            self._in_cell = max(0, self._in_cell - 1)
        elif tag == "tr":
            self._in_cell = self._cells = 0
            self._newline()
        elif tag in _BLOCK_TAGS:
            if self._in_cell:
                self.parts.append(" ")
            else:
                self._newline()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)  # <br/> is one line break; <p/> has no end

    def handle_data(self, data):
        if self._skip:
            return
        data = _SPACE.sub(" ", data)
        self.parts.append(data)
        if data.strip():
            self._line_has_text = True


def html_to_text(html: str) -> str:
    """Plain text with the note's lines kept: spaces collapse within a line, at most two
    newlines in a row, no leading or trailing blank lines."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return _BLANK_RUN.sub("\n\n", "\n".join(lines)).strip("\n")


def name_like_words(text: str) -> set[str]:
    """Lowercased words the note writes only capitalized (names, credentials)."""
    words = re.findall(r"[A-Za-z]+", text)
    capitalized = {w.lower() for w in words if w[0].isupper()}
    lowercase = {w for w in words if w.islower()}
    return capitalized - lowercase
