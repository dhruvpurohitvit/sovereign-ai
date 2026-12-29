"""
Turns a web page into plain text for the model, always as a tainted ContextSegment.

Left out: scripts, styles, comments, attributes, forms, and elements that the page itself hides with an attribute or
an inline style, because hidden text is the usual place for instructions aimed at a model. Not noticed: text hidden
by a stylesheet or a script, or written in the colour of the background. So the result stays untrusted, whatever is
left in it.

HTML in the wild is broken. Where it is unclear whether a hidden element has ended, the text is left out.
"""

from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser

from backend.contracts import ContextSegment

MAX_TEXT = 50_000  # characters
MAX_HTML = 1_000_000  # characters read; with MAX_DEPTH it bounds the work a hostile page can cause
MAX_DEPTH = 256  # elements inside each other; deeper text is left out
MAX_STYLE = 2_000  # a longer inline style counts as hiding something

_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_DROPPED = frozenset("script style noscript template form button select textarea datalist svg math iframe object "
                     "canvas audio video noembed noframes xmp".split())
_RAW = frozenset("script style title textarea noscript iframe noembed noframes xmp".split())  # tags inside are text
_MAY_STAY_OPEN = frozenset("p li dt dd option optgroup tr td th tbody thead tfoot".split())
_INLINE = frozenset("a abbr b bdi bdo cite code data dfn em font i kbd mark q s samp small span strong sub sup time u "
                    "var wbr".split())
_HIDDEN_STYLE = re.compile(
    r"\\"  # an escape, which can spell any of these words
    r"|display:none|visibility:(?:hidden|collapse)|content-visibility:hidden|(?<![a-z-])opacity:0*(?:\.0+)?(?![\d.])"
    r"|font-size:(?:0*(?:\.0+)?(?![\d.])|0*\.\d+px|[12]px)|(?<![a-z-])(?:max-)?(?:width|height):0(?![\d.])"
    r"|text-indent:-|(?<![a-z-])(?:left|right|top|bottom|margin-left|margin-top):-\d{3}|clip:rect|clip-path:"
    r"|scale[xy]?\(0(?![\d.])|translate[xy]?\(-\d{3}|(?<![a-z-])color:transparent"
)


def segment(text: str, content_type: str, host: str) -> ContextSegment:
    """`content_type` is one the broker lets through. Only text/html is parsed."""
    text = text[:MAX_HTML]
    if content_type == "text/html":
        reader = _Reader()
        reader.feed(text)
        # What is left begins with "<" when a tag or comment never ends. close() would hand it out as text.
        if not reader.rawdata.startswith("<"):
            reader.close()
        text = "".join(reader.found)
    return ContextSegment(_tidy(text)[:MAX_TEXT], f"web:{host}", tainted=True)


def _tidy(text: str) -> str:
    # Also zero-width characters and Unicode "tags", which a model reads and a person does not see.
    text = "".join(character for character in text
                   if character in "\n\t" or unicodedata.category(character) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def _is_hidden(tag: str, attributes: dict[str, str | None]) -> bool:
    if tag in _DROPPED or "hidden" in attributes or tag == "dialog" and "open" not in attributes:
        return True
    if (attributes.get("aria-hidden") or "").strip().lower() == "true":
        return True
    style = attributes.get("style") or ""
    return len(style) > MAX_STYLE or \
        bool(_HIDDEN_STYLE.search(re.sub(r"/\*.*?\*/|\s", "", style, flags=re.DOTALL).lower()))


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []
        self._open: list[tuple[str, bool, bool]] = []  # tag, hidden itself, hidden itself or inside a hidden one
        self._too_deep = False

    def handle_starttag(self, tag, attributes):
        if self._too_deep or self._open and self._open[-1][0] in _RAW:
            return
        if tag in _VOID:
            self._break_line(tag)
            return
        first: dict[str, str | None] = {}
        for name, value in attributes:  # a browser uses the first of two attributes with the same name
            first.setdefault(name, value)
        hidden = _is_hidden(tag, first)
        if not hidden:
            self._break_line(tag)
        self._open.append((tag, hidden, hidden or self._hidden()))
        self._too_deep = len(self._open) > MAX_DEPTH

    def handle_startendtag(self, tag, attributes):
        # In HTML the slash of <div hidden/> means nothing and the element stays open. In SVG and MathML it counts.
        if not any(name in ("svg", "math") for name, _, _ in self._open):
            self.handle_starttag(tag, attributes)

    def handle_endtag(self, tag):
        if self._too_deep:
            return
        place = next((i for i in range(len(self._open) - 1, -1, -1) if self._open[i][0] == tag), None)
        if place is None:
            return
        inside = self._open[place:]
        if any(hidden for _, hidden, _ in inside) and any(name not in _MAY_STAY_OPEN for name, _, _ in inside[1:]):
            return  # a browser may ignore this end tag, and then the hidden element goes on
        if not inside[0][1]:
            self._break_line(tag)
        del self._open[place:]

    def handle_data(self, data):
        if not self._hidden():
            self.found.append(re.sub(r"\s", " ", data))

    def _break_line(self, tag: str) -> None:
        if tag not in _INLINE and not self._hidden():
            self.found.append("\n")

    def _hidden(self) -> bool:
        return self._too_deep or bool(self._open) and self._open[-1][2]
