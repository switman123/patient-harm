"""HTML from the item bank -> the plain text the engine reviews.

Why its own module: MOCAPeds stores stems, options, rationales and references as HTML, and the
things a harm review must not lose live in exactly that markup: lab values in tables, units in
superscripts (m<sup>2</sup>, 10<sup>9</sup>/L), micro and degree signs as character codes. The
models and the code checks (dose, quotes) must see the same text, so conversion happens once,
here, when an item is read; quotes are then verified against this text.

Rules: block tags and table rows start a new line; table cells are joined with " | "; <sup> becomes
"^x" so units stay readable (mg/m^2); <sub> is plain (CO2); character codes are decoded; non-breaking
and em spaces become plain spaces; images become "[image not shown]" and are listed, because no
model here can see them. Malformed markup degrades to text, never to an error.
"""

import re
from html.parser import HTMLParser

IMAGE_PLACEHOLDER = "[image not shown]"
_BLOCK = {"p", "div", "br", "li", "tr", "table", "tbody", "thead", "tfoot", "ul", "ol", "h1", "h2", "h3", "h4",
          "h5", "h6", "blockquote", "pre", "hr", "caption", "dl", "dt", "dd"}
_SKIP = {"script", "style", "head", "title"}
_SPACES = re.compile(r"[ \t  -​  　]+")


class _Converter(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.images: list[str] = []
        self.links: list[str] = []
        self._skip = 0
        self._in_cell = 0
        self._row_cells = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in _SKIP:
            self._skip += 1
        elif tag in ("td", "th"):
            if self._row_cells:
                self.parts.append(" | ")
            self._row_cells += 1
            self._in_cell += 1
        elif tag == "tr":
            self.parts.append("\n")
            self._row_cells = 0
        elif tag == "sup":
            self.parts.append("^")
        elif tag == "img":
            self.parts.append(" %s " % IMAGE_PLACEHOLDER)
            self.images.append((attrs.get("src") or attrs.get("alt") or "inline image").strip())
        elif tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"].strip())
        elif tag in _BLOCK and self._in_cell:
            self.parts.append(" ")  # a paragraph inside a table cell stays in its row
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in ("td", "th"):
            self._in_cell = max(0, self._in_cell - 1)
        elif tag in _BLOCK and tag not in ("br", "hr"):
            self.parts.append(" " if self._in_cell else "\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data.replace("\r", " ").replace("\n", " "))


def convert(html: str | None) -> tuple[str, list[str], list[str]]:
    """(text, image sources, link targets) for one HTML fragment."""
    if not html:
        return "", [], []
    parser = _Converter()
    parser.feed(html)
    parser.close()
    lines = []
    for line in "".join(parser.parts).split("\n"):
        line = _SPACES.sub(" ", line).strip()
        line = re.sub(r"\s+\^", "^", line)  # "m ^2" from "m <sup>2</sup>" -> "m^2"
        if line and line not in ("-", "|"):
            lines.append(line)
    return "\n".join(lines), parser.images, parser.links


def to_text(html: str | None) -> str:
    return convert(html)[0]


def paragraphs(html: str | None) -> list[tuple[str, list[str]]]:
    """Split on paragraph and line breaks: one (text, links) per non-empty paragraph. Used for
    reference lists, where each paragraph is usually one citation."""
    if not html:
        return []
    out = []
    for chunk in re.split(r"</p\s*>|<br\s*/?>", html, flags=re.I):
        text, _, links = convert(chunk)
        text = " ".join(text.split("\n")).strip()
        if text:
            out.append((text, links))
    return out
