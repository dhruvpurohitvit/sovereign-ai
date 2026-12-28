"""The query filter: what it refuses, what it lets through, and the gap it admits to."""

import pytest

from backend.websearch.screen import MAX_QUERY, screen

DOCUMENT = "Patient file. Asha Rao was treated for a rare kidney disease in Pune last winter, and paid in cash."


def refused(query, *texts):
    decision = screen(query, texts)
    assert decision.reason
    return not decision.allowed


@pytest.mark.parametrize("query, word", [
    ("who is asha.rao@example.com", "email"),
    ("who is asha.rao＠example.com", "email"),
    ("write to asha (at) example.com", "email"),
    ("who called from 98765 43210", "phone"),
    ("who called from +91-98765-43210", "phone"),
    ("९८७६५४३२१० kiska number", "phone"),
    ("call 2345 678 today", "phone"),
    ("is 2345 6789 0123 valid", "Aadhaar"),
    ("234567890123", "Aadhaar"),
    ("status of ABCDE1234F", "PAN"),
    ("card 4111 1111 1111 1111 declined", "card"),
    ("card 4111-1111-1111-1111", "card"),
    ("378282246310005", "card"),
    ("transfer to GB82 WEST 1234 5698 7654 32 today", "IBAN"),
    ("DE89370400440532013000", "IBAN"),
    ("what runs on 192.168.1.20", "IP address"),
    ("ping 2001:db8::8a2e:370:7334", "IP address"),
    ("ping ::1", "IP address"),
    ("customer 123456789", "long number"),
    ("customer 1234567890123456789012", "number"),
    ("use sk-ant-api03-abcdefghij", "key"),
    ("AKIAIOSFODNN7EXAMPLE", "key"),
    ("ghp_16C7e42F292c6912E7710c838347Ae178B4a", "key"),
    ("password: hunter", "password"),
    ("my password is hunter2", "password"),
    ("-----BEGIN RSA PRIVATE KEY-----", "key"),
    ("550e8400-e29b-41d4-a716-446655440000", "identifier"),
    ("d41d8cd98f00b204e9800998ecf8427e", "key"),
])
def test_personal_data_and_secrets_are_refused(query, word):
    decision = screen(query, [])
    assert not decision.allowed and word in decision.reason
    assert query not in decision.reason


@pytest.mark.parametrize("query", [
    "best way to learn python 3.12 in 2026",
    "covid-19 vaccine side effects",
    "population of india 1,400,000,000",
    "train times 10:30 to 12:45",
    "what password manager is best",
    "sk-learn-tutorial for beginners",
    "internationalization of web apps",
    "mh17 investigation flight report",
    "भारत की राजधानी",
    "東京の天気",
])
def test_ordinary_queries_pass(query):
    assert screen(query, [DOCUMENT]).allowed


@pytest.mark.parametrize("query", [
    "treated for a rare kidney disease",
    "TREATED, for a rare... Kidney-Disease?",
    "tre\u0430ted f\u043er \u0430 r\u0430re kidn\u0435y",  # Cyrillic
    "ｔｒｅａｔｅｄ ｆｏｒ ａ ｒａｒｅ ｋｉｄｎｅｙ",
    "treatedforararekidney",
    "t r e a t e d for a rare kidney",
    "tréated för a rare kidney",
    "news: was treated for a rare condition",
])
def test_words_copied_from_a_document_are_refused(query):
    assert refused(query, "something else entirely", DOCUMENT)


def test_a_document_with_hidden_characters_still_matches():
    document = DOCUMENT.replace("rare", "ra\u200bre").replace("kidney", "kid\u00adney")
    assert refused("treated for a rare kidney", document)


def test_other_scripts_match_themselves():
    assert refused("Москва это большой старый город", "Там сказано: МОСКВА ЭТО БОЛЬШОЙ СТАРЫЙ ГОРОД.")
    assert refused("मरीज़ का नाम आशा राव है", "रिपोर्ट: मरीज़ का नाम आशा राव है।")
    assert refused("患者の名前は秘密", "この患者の名前は秘密です")


def test_a_short_private_text_counts_as_a_whole():
    assert refused("news about Asha Rao", "Asha Rao")
    assert not refused("kidney stones", "kidney")


def test_a_single_text_is_not_read_letter_by_letter():
    assert not screen("treated for a rare kidney disease", DOCUMENT).allowed


def test_a_paraphrase_passes_which_is_why_the_person_approves():
    assert screen("uncommon renal illness of A. Rao", [DOCUMENT]).allowed


@pytest.mark.parametrize("hidden", [
    "\u200b", "\u200d", "\u2060", "\ufeff", "\u00ad", "\u202e", "\U000e0041", "\ufe0f", "\U000e0101", "\u3164",
    "\u2800", "\n", "\x00", "\u00a0", "\ud800", "\ue000",
])
def test_characters_nobody_can_see_are_refused(hidden):
    assert "seen" in screen(f"weather{hidden}pune", []).reason


@pytest.mark.parametrize("query", ["", "   ", None, 5, b"weather"])
def test_an_empty_query_or_one_that_is_not_text_is_refused(query):
    assert refused(query)


def test_the_length_limit():
    words = "ab " * MAX_QUERY
    assert screen(words[:MAX_QUERY], []).allowed
    assert "longer" in screen(words[:MAX_QUERY + 1], []).reason
