"""
Refuses a search query that visibly carries private data.

What it finds: personal numbers and addresses, secrets, characters a person cannot see, and a run of words copied
from the user's own texts. What it does NOT find: a paraphrase. "The mayor's kidney illness" passes, although the
document says it in other words. So do a name on its own, a translation, and text that was encoded or spelled out.
The person's approval of the exact query is the real control. This filter only catches slips before that.

When in doubt it refuses: a row of years can look like a phone number, and the person can word the query differently.

Pure: the caller supplies the private texts, and this module opens nothing.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Iterable

from backend.contracts import Decision

MAX_QUERY = 200  # characters
RUN = 5  # words in a row that count as copied

# Cyrillic and Greek letters that look like Latin ones, after casefold. Used on both sides of every comparison,
# so a text that really is Russian or Greek still matches itself.
_LOOK_ALIKES = str.maketrans(
    "авекмнорстухіјѕһԁԛԝӏ" "αβεζηικμνορτυχ" "ıɑɡ",
    "abekmhopctyxijshdqwl" "abezhikmnoptyx" "iag",
)
# Chinese and Japanese do not put spaces between words, so there each character counts as one.
_WORD = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]|[^\W_\u3040-\u30ff\u3400-\u9fff]+")

_EMAIL = re.compile(r"[\w.%+'-]+\s*(?:@|[(\[]\s*at\s*[)\]])\s*[\w-]+(?:\.[\w-]+)+")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\.?\d)")  # also a version number with four parts
_IPV6 = re.compile(r"(?<![\w:])[0-9a-f:.]*:[0-9a-f:.]*:[0-9a-f:.]*")
_PAN = re.compile(r"\b[a-z]{5}\d{4}[a-z]\b")
_NUMBER = re.compile(r"\+?\d(?:[\s()._-]{0,3}\d)*")
_PHONE_WORD = re.compile(r"\b(?:phone|tel|telephone|mobile|cell|call|fax|whatsapp)\b\D{0,12}\d(?:[\s().-]{0,3}\d){5}")
_SECRETS = re.compile(
    r"-----begin"
    r"|\b(?:sk-|sk_|pk_|rk_|gh[a-z]_|github_pat_|glpat-|xox[a-z]-|aiza|hf_|tvly-|eyj)(?=[\w-]*\d)[\w-]{10,}"
    r"|\b(?:akia|asia)[a-z0-9]{16}\b"
    r"|\b(?:password|passwd|pwd|passcode|passphrase|pin|secret|token|api[ _-]?key)\s*(?:[:=]\s*\S|is\s+(?=\S*\d))"
    r"|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b"
    r"|(?=[a-z]*\d)(?=\d*[a-z])[a-z0-9]{20,}"  # a long mix of letters and digits is a key, a hash or an identifier
)


def screen(query: str, private_texts: Iterable[str], *, limit: int = MAX_QUERY) -> Decision:
    """
    Refuse a query with personal data, secrets, or RUN words in a row from a private text (or all of a shorter one).

    A paraphrase passes: see the module docstring. The reason never repeats what was found.
    """
    if not isinstance(query, str) or not query.strip():
        return Decision(False, "The query is empty.")
    if len(query) > limit:
        return Decision(False, f"The query is longer than {limit} characters.")
    if any(_unseen(character) for character in query):
        # The person approves what they see. Such characters can carry text that is not on the screen.
        return Decision(False, "The query contains characters that cannot be seen.")
    text = _fold(query)
    found = _personal(text)
    if found:
        return Decision(False, f"The query seems to contain {found}.")
    if isinstance(private_texts, str):  # iterating it would compare single letters and find nothing
        private_texts = [private_texts]
    # Without the spaces, so that joining or splitting words does not hide a copy.
    squeezed = "".join(_WORD.findall(text))
    if any(_copied(squeezed, _WORD.findall(_fold(private))) for private in private_texts):
        return Decision(False, "The query repeats words from your own documents.")
    return Decision(True, "Nothing private was recognised in the query.")


def _copied(squeezed: str, words: list[str]) -> bool:
    if len(words) < 2:  # one word is no run
        return False
    return any("".join(words[start:start + RUN]) in squeezed for start in range(max(1, len(words) - RUN + 1)))


def _unseen(character: str) -> bool:
    if character == " ":
        return False
    return (unicodedata.category(character) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zs", "Zl", "Zp")
            or "\ufe00" <= character <= "\ufe0f" or "\U000e0100" <= character <= "\U000e01ef"  # variation selectors
            or character in "\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")  # letters and marks drawn as nothing


def _fold(text: str) -> str:
    """One form for all ways to write the same text: case, width, accents, digits of other scripts, look-alikes."""
    if text.isascii():
        return text.lower()
    kept = []
    for character in unicodedata.normalize("NFKD", text):
        category = unicodedata.category(character)
        if category == "Nd":
            kept.append(str(unicodedata.decimal(character)))
        elif category[0] != "M" and category != "Cf":  # accents and zero-width characters
            kept.append(character)
    return "".join(kept).casefold().translate(_LOOK_ALIKES)


def _personal(text: str) -> str | None:
    if _EMAIL.search(text):
        return "an email address"
    if _PAN.search(text):
        return "a PAN"
    if _has_iban(text):
        return "an IBAN"
    if _SECRETS.search(text):
        return "a password, key or identifier"
    if _IPV4.search(text) or any(_is_ipv6(match) for match in _IPV6.findall(text)):
        return "an IP address"
    if _PHONE_WORD.search(text):
        return "a phone number"
    for number in _NUMBER.findall(text):
        digits = re.sub(r"\D", "", number)
        if any(_luhn(digits[start:start + size]) for size in range(13, 20) for start in range(len(digits) - size + 1)):
            return "a payment card number"
        if len(digits) == 12 and digits[0] in "23456789" and re.fullmatch(r"\d{4}\D?\d{4}\D?\d{4}", number):
            return "an Aadhaar number"
        if number[0] == "+" and len(digits) >= 7 or 10 <= len(digits) <= 13:
            return "a phone number"
        if len(digits) >= 9:
            return "a long number"
    return None


def _luhn(digits: str) -> bool:
    doubled = [int(digit) * (1 + place % 2) for place, digit in enumerate(reversed(digits))]
    return sum(value - 9 if value > 9 else value for value in doubled) % 10 == 0


def _is_ipv6(text: str) -> bool:
    try:
        return any(character.isalnum() for character in text) and bool(ipaddress.IPv6Address(text.rstrip(".")))
    except ValueError:
        return False


def _has_iban(text: str) -> bool:
    """In one piece or in the usual groups of four."""
    words = re.split(r"[\s-]+", text)
    for start, word in enumerate(words):
        if not re.match(r"[a-z]{2}\d{2}", word):
            continue
        joined = ""
        for part in words[start:]:
            joined += part
            if 15 <= len(joined) <= 34 and re.fullmatch(r"[a-z0-9]+", joined) \
                    and int("".join(str(int(character, 36)) for character in joined[4:] + joined[:4])) % 97 == 1:
                return True
            if len(part) != 4:
                break
    return False
