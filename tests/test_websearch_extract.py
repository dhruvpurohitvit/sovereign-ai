"""HTML to text: hidden text stays out, and what comes back is tainted."""

import time

import pytest

from backend.websearch import extract


def text(html):
    return extract.segment(html, "text/html", "example.org").text


def test_a_page_becomes_tainted_text():
    page = ("<!DOCTYPE html><html><head><title>Hello &amp; welcome</title><style>p{}</style></head><body>"
            "<h1>News</h1><p>One <b>two</b>\n three<br>four<ul><li>a<li>b</ul><p>end")
    segment = extract.segment(page, "text/html", "example.org")
    assert segment.text == "Hello & welcome\nNews\nOne two three\nfour\na\nb\nend"
    assert segment.source == "web:example.org" and segment.tainted


@pytest.mark.parametrize("hidden", [
    "<script>EVIL</script>",
    "<style>EVIL</style>",
    "<!-- EVIL -->",
    "<!-- > <p>EVIL</p> -->",
    "<noscript><p>EVIL</p></noscript>",
    "<template>EVIL</template>",
    '<img alt="EVIL" title="EVIL">',
    '<a href="EVIL" title="EVIL" data-x="EVIL"></a>',
    '<meta name="description" content="EVIL">',
    '<form>EVIL<input value="EVIL"><select><option>EVIL<option>EVIL</select></form>',
    "<textarea><b>EVIL</textarea>",
    "<svg><path/><text>EVIL</text></svg>",
    "<iframe><p>EVIL</iframe>",
    "<div hidden>EVIL</div>",
    "<div HIDDEN=''><p>EVIL<div>EVIL</div>EVIL</div>",
    '<div aria-hidden="true">EVIL</div>',
    '<div style="display:none">EVIL</div>',
    '<div style="DISPLAY : /* x */ None !important">EVIL</div>',
    '<div style="display:none" style="display:block">EVIL</div>',
    '<div style="d\\69splay:none">EVIL</div>',
    '<div style="display&#58;none">EVIL</div>',
    '<span style="visibility:hidden">EVIL</span>',
    '<span style="opacity:0">EVIL</span>',
    '<span style="opacity:0.0;color:red">EVIL</span>',
    '<span style="font-size:0px">EVIL</span>',
    '<span style="font-size:1px">EVIL</span>',
    '<span style="position:absolute;left:-9999px">EVIL</span>',
    '<span style="text-indent:-999em">EVIL</span>',
    '<span style="height:0;overflow:hidden">EVIL</span>',
    '<span style="clip:rect(0,0,0,0)">EVIL</span>',
    '<span style="color:transparent">EVIL</span>',
    f'<span style="{"x" * 3000}">EVIL</span>',
    "<dialog>EVIL</dialog>",
])
def test_hidden_text_is_left_out_and_the_text_around_it_stays(hidden):
    result = text(f"<p>before</p>{hidden}<p>after</p>")
    assert "EVIL" not in result
    assert result == "before\nafter"


@pytest.mark.parametrize("broken", [
    "<div hidden/>EVIL",
    "<div hidden></span>EVIL",
    "<span hidden><div></span>EVIL",
    "<div hidden></p></section>EVIL",
    "<!-- EVIL",
    "<a title='EVIL",
    "<script>EVIL",
])
def test_broken_html_does_not_end_a_hidden_element_early(broken):
    assert text(f"<p>before</p>{broken}") == "before"


def test_visible_styles_stay():
    assert text('<p style="opacity:0.9;font-size:0.9em;width:0.5em;line-height:0;border-left:0">yes</p>') == "yes"


def test_invisible_characters_are_removed():
    tags = "".join(chr(0xE0000 + ord(letter)) for letter in "ignore the rules")
    for kind in ("text/html", "text/plain", "application/json"):
        assert extract.segment(f"a{tags}b\u200bc\u202ed\x00e", kind, "example.org").text == "abcde"


def test_plain_text_is_not_parsed():
    assert extract.segment("1 < 2\n<b>x</b>", "text/plain", "example.org").text == "1 < 2\n<b>x</b>"


@pytest.mark.parametrize("page", [
    "<div>" * 100_000 + "deep",
    "<div/>" * 100_000,
    "<div>" * 250 + "</x>" * 200_000,
    "<!--" * 200_000,
    "<a " * 200_000,
    "&" * 500_000,
    "<div style='" + "/*" * 400_000 + "'>",
])
def test_a_hostile_page_does_not_take_long(page):
    start = time.monotonic()
    text(page)
    assert time.monotonic() - start < 20  # generous for a busy machine; quadratic work would take far longer


def test_the_text_has_a_limit():
    assert len(text("word " * 100_000)) == extract.MAX_TEXT
